"""UPnP MediaRenderer (port 9197) client built on ``async-upnp-client``.

MediaRenderer exposes RenderingControl, ConnectionManager and AVTransport with
GENA eventing. RenderingControl targets the TV internal speakers; AVTransport
describes DLNA/DMR playback. App playback is reported by ``state().app``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import aiohttp
from async_upnp_client.aiohttp import AiohttpNotifyServer, AiohttpSessionRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.exceptions import UpnpActionError as AsyncUpnpActionError
from async_upnp_client.exceptions import UpnpError as AsyncUpnpError
from async_upnp_client.profiles.dlna import DmrDevice

from .exceptions import UpnpError
from .models import PlaybackState, TransportState
from .net import local_ip_for

LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

_SERVICE_IDS = {
    "RenderingControl": "urn:upnp-org:serviceId:RenderingControl",
    "ConnectionManager": "urn:upnp-org:serviceId:ConnectionManager",
    "AVTransport": "urn:upnp-org:serviceId:AVTransport",
}


@dataclass(frozen=True, slots=True)
class UpnpSnapshot:
    """Last state received from the MediaRenderer."""

    volume: int | None = None
    muted: bool | None = None
    playback: PlaybackState = field(default_factory=PlaybackState)


def _empty_snapshot() -> UpnpSnapshot:
    return UpnpSnapshot()


def _ambiguous_transport(exc: BaseException) -> bool:
    if isinstance(exc, (AsyncUpnpActionError, aiohttp.ClientConnectorError)):
        return False
    return isinstance(exc, (TimeoutError, aiohttp.ClientError, OSError))


class Upnp:
    """DMR client with GENA subscriptions, built on ``async-upnp-client``."""

    def __init__(
        self,
        host: str,
        *,
        description_url: str | None = None,
        callback_host: str | None = None,
        callback_port: int = 0,
        timeout: float = 5.0,
        on_update: Callable[[], None] | None = None,
    ) -> None:
        self.host = host
        self.description_url = description_url or f"http://{host}:9197/dmr"
        self.callback_host = callback_host
        self.callback_port = callback_port
        self.timeout = timeout
        self.on_update = on_update
        self._session: aiohttp.ClientSession | None = None
        self._notify_server: AiohttpNotifyServer | None = None
        self._dmr: DmrDevice | None = None
        self._snapshot: UpnpSnapshot | None = None
        self._connect_lock = asyncio.Lock()
        self._subscription_failed = False

    @property
    def connected(self) -> bool:
        return self._dmr is not None and self._snapshot is not None and not self._subscription_failed

    @property
    def snapshot(self) -> UpnpSnapshot:
        return self._snapshot or _empty_snapshot()

    @property
    def volume(self) -> int | None:
        """TV internal-speaker volume, 0-100 (or ``None`` if unknown)."""

        return self.snapshot.volume

    @property
    def muted(self) -> bool | None:
        return self.snapshot.muted

    @property
    def playback(self) -> PlaybackState:
        """Last DLNA playback state and metadata."""

        return self.snapshot.playback

    async def connect(self) -> None:
        """Subscribe to MediaRenderer eventing and read the initial state."""

        if self.connected:
            return
        async with self._connect_lock:
            if self.connected:
                return
            await self._close_locked()
            session = aiohttp.ClientSession()
            notify_server: AiohttpNotifyServer | None = None
            dmr = None
            try:
                callback_host = self.callback_host or local_ip_for(self.host)
                requester = AiohttpSessionRequester(session, timeout=self.timeout)
                notify_server = AiohttpNotifyServer(
                    requester,
                    (callback_host, self.callback_port),
                )
                await notify_server.async_start_server()
                factory = UpnpFactory(requester, non_strict=True)
                device = await factory.async_create_device(self.description_url)
                dmr = DmrDevice(device, notify_server.event_handler)
                dmr.on_event = self._handle_event
                await dmr.async_subscribe_services(auto_resubscribe=True)
                # Poll the baseline once after subscribing. GENA only delivers
                # state changes on this renderer, so without this the first
                # event could leave transport state empty.
                with contextlib.suppress(AsyncUpnpError, TimeoutError, aiohttp.ClientError):
                    await dmr.async_update()
                snapshot = self._read(dmr)
            except BaseException as exc:
                if dmr is not None:
                    dmr.on_event = None
                    with contextlib.suppress(Exception):
                        await dmr.async_unsubscribe_services()
                if notify_server is not None:
                    with contextlib.suppress(Exception):
                        await notify_server.async_stop_server()
                with contextlib.suppress(Exception):
                    await session.close()
                if not isinstance(exc, (AsyncUpnpError, aiohttp.ClientError, TimeoutError, OSError)):
                    raise
                raise UpnpError(
                    f"cannot connect to UPnP MediaRenderer at {self.description_url}: {exc}"
                ) from exc
            self._session = session
            self._notify_server = notify_server
            self._dmr = dmr
            self._snapshot = snapshot
            self._subscription_failed = False
            LOGGER.debug("UPnP connected: %s", self._snapshot)

    def _read(self, dmr: DmrDevice) -> UpnpSnapshot:
        volume_level = dmr.volume_level
        transport = dmr.transport_state
        playback = PlaybackState(
            transport_state=TransportState.parse(transport.value if transport is not None else None),
            title=dmr.media_title or None,
            artist=dmr.media_artist or None,
            album=dmr.media_album_name or None,
            uri=dmr.av_transport_uri or dmr.current_track_uri or None,
            duration=dmr.media_duration,
            position=dmr.media_position,
        )
        return UpnpSnapshot(
            volume=None if volume_level is None else round(volume_level * 100),
            muted=dmr.is_volume_muted,
            playback=playback,
        )

    def _handle_event(self, service: object, state_variables: object) -> None:
        dmr = self._dmr
        if dmr is None:
            return
        previous = self._snapshot
        # async-upnp-client documents an empty variable list as its notification
        # that automatic renewal failed. Rebuild all subscriptions rather
        # than silently retaining a partially subscribed renderer.
        if not state_variables:
            self._subscription_failed = True
        snapshot = UpnpSnapshot() if self._subscription_failed else self._read(dmr)
        self._snapshot = snapshot
        if previous is not None and snapshot != previous and self.on_update is not None:
            try:
                self.on_update()
            except Exception:
                LOGGER.debug("UPnP on_update callback failed", exc_info=True)

    def _require_dmr(self) -> DmrDevice:
        if self._dmr is None:
            raise UpnpError("UPnP MediaRenderer is not connected; call connect() first")
        return self._dmr

    @staticmethod
    async def _run(action: str, awaitable: Awaitable[_T]) -> _T:
        try:
            return await awaitable
        except (AsyncUpnpError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise UpnpError(f"UPnP {action} failed: {exc}", ambiguous=_ambiguous_transport(exc)) from exc

    async def set_volume(self, volume: int) -> None:
        """Set TV internal-speaker volume (0-100)."""

        if not 0 <= int(volume) <= 100:
            raise ValueError("volume must be between 0 and 100")
        dmr = self._require_dmr()
        await self._run("SetVolume", dmr.async_set_volume_level(int(volume) / 100))

    async def set_muted(self, muted: bool) -> None:
        """Mute or unmute the TV internal speaker."""

        dmr = self._require_dmr()
        await self._run("SetMute", dmr.async_mute_volume(bool(muted)))

    async def play_url(
        self,
        url: str,
        title: str | None = None,
        *,
        mime_type: str | None = None,
        upnp_class: str | None = None,
    ) -> None:
        """Queue a URL on the DMR and start playing it."""

        dmr = self._require_dmr()
        media_title = title or url.rsplit("/", 1)[-1].split("?", 1)[0] or "Media"
        try:
            if mime_type is None and upnp_class is None:
                await dmr.async_set_transport_uri(url, media_title)
            else:
                metadata = await dmr.construct_play_media_metadata(
                    url,
                    media_title,
                    override_mime_type=mime_type,
                    override_upnp_class=upnp_class,
                    override_dlna_features="*",
                )
                await dmr.async_set_transport_uri(url, media_title, meta_data=metadata)
            await self.play()
        except (AsyncUpnpError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise UpnpError(f"UPnP PlayMedia failed: {exc}", ambiguous=_ambiguous_transport(exc)) from exc

    async def play(self) -> None:
        """Resume or start DLNA playback."""

        await self.invoke("AVTransport", "Play")

    async def pause(self) -> None:
        """Pause DLNA playback."""

        await self.invoke("AVTransport", "Pause")

    async def stop(self) -> None:
        """Stop DLNA playback."""

        await self.invoke("AVTransport", "Stop")

    async def seek(self, seconds: float) -> None:
        """Seek to an absolute position in seconds."""

        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("seconds must be finite and non-negative")
        # DmrDevice silently skips actions absent from CurrentTransportActions.
        # Send the advertised SOAP command so callers receive the renderer's fault.
        hours, remainder = divmod(round(seconds * 1000), 3600000)
        minutes, remainder = divmod(remainder, 60000)
        whole, millis = divmod(remainder, 1000)
        target = f"{hours:02}:{minutes:02}:{whole:02}"
        if millis:
            target += f".{millis:03}"
        await self.invoke("AVTransport", "Seek", Unit="ABS_TIME", Target=target)

    # ------------------------------------------------------------------ generic SOAP actions

    async def actions(self) -> dict[str, tuple[str, ...]]:
        """Read service descriptions without starting a callback server."""
        if self._dmr is not None:
            device = self._dmr.device
        else:
            async with aiohttp.ClientSession() as session:
                requester = AiohttpSessionRequester(session, timeout=self.timeout)
                factory = UpnpFactory(requester, non_strict=True)
                device = await self._run("description", factory.async_create_device(self.description_url))
        return {
            service.service_id.rsplit(":", 1)[-1]: tuple(sorted(service.actions))
            for service in device.all_services
        }

    def _service(self, service: str) -> Any:
        dmr = self._require_dmr()
        target = _SERVICE_IDS.get(service, service)
        for candidate in dmr.device.all_services:
            if target in (candidate.service_id, candidate.service_type) or candidate.service_id.endswith(
                ":" + service
            ):
                return candidate
        raise UpnpError(f"UPnP service {service!r} not found on {self.description_url}")

    async def invoke(self, service: str, action: str, **arguments: Any) -> dict[str, Any]:
        """Invoke any MediaRenderer SOAP action and return its output arguments.

        ``service`` may be ``"RenderingControl"``, ``"ConnectionManager"``,
        ``"AVTransport"`` or a full service id/type. ``InstanceID=0`` is added
        automatically when the action takes it and the caller omitted it.
        Unknown argument names raise ``ValueError`` before a request is sent.
        """

        svc = self._service(service)
        act = svc.actions.get(action)
        if act is None:
            raise UpnpError(f"UPnP action {service}/{action} not found")
        arg_names = {arg.name for arg in act.arguments}
        in_names = {arg.name for arg in act.arguments if getattr(arg, "direction", None) == "in"}
        args = dict(arguments)
        if "InstanceID" in in_names and "InstanceID" not in args:
            args["InstanceID"] = 0
        unknown = set(args) - arg_names
        if unknown:
            raise ValueError(f"unknown arguments for {service}/{action}: {sorted(unknown)}")
        missing = {
            name for name in in_names if name not in args and name not in {"InstanceID", "Speed", "Channel"}
        }
        if missing:
            raise ValueError(f"missing arguments for {service}/{action}: {sorted(missing)}")
        if "Channel" in in_names and "Channel" not in args:
            args["Channel"] = "Master"
        if "Speed" in in_names and "Speed" not in args:
            args["Speed"] = "1"
        try:
            result = await act.async_call(**args)
        except (AsyncUpnpError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise UpnpError(
                f"UPnP {service}/{action} failed: {exc}", ambiguous=_ambiguous_transport(exc)
            ) from exc
        return dict(result)

    # ------------------------------------------------------------------ RenderingControl extras

    async def list_presets(self) -> list[str]:
        """Return RenderingControl preset names (``ListPresets``)."""

        result = await self.invoke("RenderingControl", "ListPresets")
        raw = result.get("CurrentPresetNameList")
        return [item.strip() for item in str(raw or "").split(",") if item.strip()]

    async def select_preset(self, preset_name: str) -> None:
        """Select a RenderingControl preset (``SelectPreset``)."""

        await self.invoke("RenderingControl", "SelectPreset", PresetName=preset_name)

    async def get_aspect_ratio(self) -> str | None:
        """Return ``X_GetAspectRatio``."""

        result = await self.invoke("RenderingControl", "X_GetAspectRatio")
        return None if result.get("AspectRatio") is None else str(result["AspectRatio"])

    async def set_aspect_ratio(self, aspect_ratio: str) -> None:
        """Set ``X_SetAspectRatio``."""

        await self.invoke("RenderingControl", "X_SetAspectRatio", AspectRatio=aspect_ratio)

    async def get_caption_state(self) -> dict[str, Any]:
        """Return ``X_GetCaptionState`` (Captions, EnabledCaptions)."""

        return await self.invoke("RenderingControl", "X_GetCaptionState")

    async def get_service_capabilities(self) -> str | None:
        """Return ``X_GetServiceCapabilities``."""

        result = await self.invoke("RenderingControl", "X_GetServiceCapabilities")
        value = result.get("ServiceCapabilities")
        return None if value is None else str(value)

    async def get_tv_slideshow(self) -> dict[str, Any]:
        """Return ``X_GetTVSlideShow`` state."""

        return await self.invoke("RenderingControl", "X_GetTVSlideShow")

    async def set_tv_slideshow(self, state: str, theme_id: int = 0) -> None:
        """Set ``X_SetTVSlideShow``."""

        await self.invoke(
            "RenderingControl", "X_SetTVSlideShow", CurrentShowState=state, CurrentShowTheme=theme_id
        )

    async def set_zoom(self, x: int, y: int, w: int, h: int) -> None:
        """Set ``X_SetZoom``."""

        await self.invoke("RenderingControl", "X_SetZoom", x=x, y=y, w=w, h=h)

    async def move_360_view(self, latitude_offset: float, longitude_offset: float) -> None:
        """Set ``X_Move360View``."""

        await self.invoke(
            "RenderingControl",
            "X_Move360View",
            LatitudeOffset=latitude_offset,
            LongitudeOffset=longitude_offset,
        )

    async def origin_360_view(self) -> None:
        """Call ``X_Origin360View``."""

        await self.invoke("RenderingControl", "X_Origin360View")

    async def zoom_360_view(self, scale_factor_offset: float) -> None:
        """Set ``X_Zoom360View``."""

        await self.invoke("RenderingControl", "X_Zoom360View", ScaleFactorOffset=scale_factor_offset)

    async def control_caption(
        self,
        operation: str,
        name: str = "",
        resource_uri: str = "",
        caption_uri: str = "",
        caption_type: str = "",
        language: str = "",
        encoding: str = "",
    ) -> None:
        """Call ``X_ControlCaption``."""

        await self.invoke(
            "RenderingControl",
            "X_ControlCaption",
            Operation=operation,
            Name=name,
            ResourceURI=resource_uri,
            CaptionURI=caption_uri,
            CaptionType=caption_type,
            Language=language,
            Encoding=encoding,
        )

    # ------------------------------------------------------------------ ConnectionManager

    async def get_protocol_info(self) -> dict[str, Any]:
        """Return ConnectionManager ``GetProtocolInfo`` (Source, Sink)."""

        return await self.invoke("ConnectionManager", "GetProtocolInfo")

    async def get_current_connection_ids(self) -> list[int]:
        """Return ConnectionManager ``GetCurrentConnectionIDs``."""

        result = await self.invoke("ConnectionManager", "GetCurrentConnectionIDs")
        raw = result.get("ConnectionIDs")
        ids: list[int] = []
        for part in str(raw or "").split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                ids.append(int(part))
        return ids

    async def get_current_connection_info(self, connection_id: int = 0) -> dict[str, Any]:
        """Return ConnectionManager ``GetCurrentConnectionInfo``."""

        return await self.invoke("ConnectionManager", "GetCurrentConnectionInfo", ConnectionID=connection_id)

    async def prepare_for_connection(
        self,
        remote_protocol_info: str,
        peer_connection_manager: str,
        peer_connection_id: int,
        direction: str,
    ) -> dict[str, Any]:
        """Call ConnectionManager ``PrepareForConnection``."""

        return await self.invoke(
            "ConnectionManager",
            "PrepareForConnection",
            RemoteProtocolInfo=remote_protocol_info,
            PeerConnectionManager=peer_connection_manager,
            PeerConnectionID=peer_connection_id,
            Direction=direction,
        )

    async def connection_complete(self, connection_id: int) -> None:
        """Call ConnectionManager ``ConnectionComplete``."""

        await self.invoke("ConnectionManager", "ConnectionComplete", ConnectionID=connection_id)

    # ------------------------------------------------------------------ AVTransport extras

    async def get_transport_info(self) -> dict[str, Any]:
        """Return AVTransport ``GetTransportInfo``."""

        return await self.invoke("AVTransport", "GetTransportInfo")

    async def get_media_info(self) -> dict[str, Any]:
        """Return AVTransport ``GetMediaInfo``."""

        return await self.invoke("AVTransport", "GetMediaInfo")

    async def get_position_info(self) -> dict[str, Any]:
        """Return AVTransport ``GetPositionInfo``."""

        return await self.invoke("AVTransport", "GetPositionInfo")

    async def get_device_capabilities(self) -> dict[str, Any]:
        """Return AVTransport ``GetDeviceCapabilities``."""

        return await self.invoke("AVTransport", "GetDeviceCapabilities")

    async def get_transport_settings(self) -> dict[str, Any]:
        """Return AVTransport ``GetTransportSettings``."""

        return await self.invoke("AVTransport", "GetTransportSettings")

    async def get_current_transport_actions(self) -> list[str]:
        """Return the action names advertised by ``GetCurrentTransportActions``."""

        result = await self.invoke("AVTransport", "GetCurrentTransportActions")
        raw = result.get("Actions")
        return [item.strip() for item in str(raw or "").split(",") if item.strip()]

    async def get_stopped_reason(self) -> dict[str, Any]:
        """Return Samsung ``X_GetStoppedReason``."""

        return await self.invoke("AVTransport", "X_GetStoppedReason")

    async def get_dlna_byte_position_info(self) -> dict[str, Any]:
        """Return Samsung ``X_DLNA_GetBytePositionInfo``."""

        return await self.invoke("AVTransport", "X_DLNA_GetBytePositionInfo")

    async def next(self) -> None:
        """Skip to the next track (``Next``)."""

        await self.invoke("AVTransport", "Next")

    async def previous(self) -> None:
        """Go to the previous track (``Previous``)."""

        await self.invoke("AVTransport", "Previous")

    async def set_play_mode(self, play_mode: str) -> None:
        """Set ``CurrentPlayMode`` (for example ``"NORMAL"``)."""

        await self.invoke("AVTransport", "SetPlayMode", NewPlayMode=play_mode)

    async def _build_metadata(
        self,
        url: str,
        title: str | None,
        mime_type: str | None,
        upnp_class: str | None,
    ) -> str:
        dmr = self._require_dmr()
        media_title = title or url.rsplit("/", 1)[-1].split("?", 1)[0] or "Media"
        try:
            if mime_type is None and upnp_class is None:
                return await dmr.construct_play_media_metadata(url, media_title)
            return await dmr.construct_play_media_metadata(
                url,
                media_title,
                override_mime_type=mime_type,
                override_upnp_class=upnp_class,
                override_dlna_features="*",
            )
        except (AsyncUpnpError, aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise UpnpError(f"UPnP metadata construction failed: {exc}") from exc

    async def set_next_transport_uri(
        self,
        url: str,
        title: str | None = None,
        *,
        mime_type: str | None = None,
        upnp_class: str | None = None,
        metadata: str | None = None,
    ) -> None:
        """Queue the next media item (``SetNextAVTransportURI``)."""

        next_metadata = metadata
        if next_metadata is None:
            next_metadata = await self._build_metadata(url, title, mime_type, upnp_class)
        await self.invoke("AVTransport", "SetNextAVTransportURI", NextURI=url, NextURIMetaData=next_metadata)

    async def prefetch_uri(
        self,
        url: str,
        title: str | None = None,
        *,
        metadata: str | None = None,
    ) -> None:
        """Call Samsung ``X_PrefetchURI``."""

        prefetch_metadata = metadata
        if prefetch_metadata is None:
            prefetch_metadata = await self._build_metadata(url, title, None, None)
        await self.invoke(
            "AVTransport",
            "X_PrefetchURI",
            PrefetchURI=url,
            PrefetchURIMetaData=prefetch_metadata,
        )

    async def player_app_hint(self, upnp_class: str, player_hint: str) -> None:
        """Call Samsung ``X_PlayerAppHint``."""

        await self.invoke(
            "AVTransport",
            "X_PlayerAppHint",
            UpnpClass=upnp_class,
            PlayerHint=player_hint,
        )

    async def close(self) -> None:
        """Unsubscribe from GENA, stop the callback server and close the session."""

        async with self._connect_lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        dmr, notify_server, session = self._dmr, self._notify_server, self._session
        self._dmr = None
        self._notify_server = None
        self._session = None
        self._snapshot = None
        self._subscription_failed = False
        try:
            if dmr is not None:
                dmr.on_event = None
                with contextlib.suppress(Exception):
                    await dmr.async_unsubscribe_services()
        finally:
            try:
                if notify_server is not None:
                    with contextlib.suppress(Exception):
                        await notify_server.async_stop_server()
            finally:
                if session is not None:
                    with contextlib.suppress(Exception):
                        await session.close()
