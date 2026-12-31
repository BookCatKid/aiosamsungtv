"""The high-level :class:`SamsungTV` facade."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from typing import Any, Literal

from .apps import AppInventory, AppScanMode, match_app
from .art import Art
from .capabilities import (
    ArtFeatureFlags,
    Capabilities,
    ModelFlags,
    RefusalCache,
    SettingGate,
    discover,
    discover_art_feature_flags,
    discover_model_flags,
    picture_setting_gate,
    support_flags,
)
from .dial import Dial
from .events import TVEvent
from .exceptions import (
    AuthenticationError,
    IpControlError,
    MobileBFFError,
    SamsungTVError,
    TVConnectionError,
    UnsupportedFeatureError,
    UpnpError,
)
from .ipcontrol import IpControl
from .mobilebff import MobileBFF
from .models import (
    AppInfo,
    DeviceInfo,
    ImeState,
    PlaybackState,
    PowerState,
    Source,
    TVState,
)
from .monitor import StateMonitor
from .net import wake_on_lan
from .remote import Remote
from .rest import Rest
from .tokens import (
    ART_PORT,
    IP_CONTROL_PORT,
    IP_CONTROL_TOKEN,
    MAC_ADDRESS,
    MOBILEBFF_PORT,
    REMOTE_PORT,
    REMOTE_TOKEN,
    REST_PORT,
    TokenStore,
)
from .upnp import Upnp

LOGGER = logging.getLogger(__name__)


def _valid_mac(value: str | None) -> bool:
    """Accept a unicast address in a format supported by wakeonlan."""
    if not isinstance(value, str):
        return False
    try:
        address = bytes.fromhex(value.replace(":", "").replace("-", ""))
    except ValueError:
        return False
    if len(address) != 6 or not any(address) or address[0] & 1:
        return False
    return value.lower() in (address.hex(), address.hex(":"), address.hex("-"))


def _resolve_port(
    store: TokenStore | None,
    key: str,
    explicit: int | None,
    default: int,
    alternate: int,
) -> tuple[int, tuple[int, ...]]:
    if explicit is not None:
        return explicit, ()
    saved = store.get(key) if store is not None else None
    if saved:
        try:
            port = int(saved)
        except ValueError:
            port = 0
        if port == alternate:
            return alternate, (default,)
        if port > 0:
            return port, (default, alternate)
    return default, (alternate,)


class SamsungTV:
    """Local control and state for a Samsung Tizen TV.

    Every protocol adapter is available as a public attribute
    (``mobilebff``, ``remote``, ``rest``, ``ip_control``, ``upnp``, ``dial``),
    and the common operations are exposed directly on the TV.

    Example::

        async with SamsungTV("192.168.1.50", token_store=store) as tv:
            await tv.launch_app("Netflix", wait=15)
            print(tv.snapshot.app)
            async for event in tv.watch():
                print(event)

    The context manager opens adapters on demand. ``connect()`` opens the
    unauthenticated MobileBFF websocket and UPnP event subscriptions; the
    remote channel opens lazily on the first key.

    Power, source and foreground-app state are polled; volume, mute and DLNA
    playback use UPnP GENA events. ``state().app`` identifies the foreground
    app.
    """

    def __init__(
        self,
        host: str,
        *,
        remote_token: str | None = None,
        ip_token: str | None = None,
        ip_port: int | None = None,
        rest_port: int | None = None,
        remote_port: int | None = None,
        mobilebff_port: int | None = None,
        art_port: int | None = None,
        token_store: TokenStore | None = None,
        mac: str | None = None,
        name: str = "aiosamsungtv",
        callback_host: str | None = None,
        callback_port: int = 0,
        app_catalog: Mapping[str, str] | None = None,
        app_scan: AppScanMode = "standard",
        remote_timeout: float = 10.0,
        key_press_delay: float = 0.0,
    ) -> None:
        self.host = host
        self.refusal_cache = RefusalCache()
        self.mac = mac or (token_store.get(MAC_ADDRESS) if token_store is not None else None)
        self._token_store = token_store
        if remote_token is None and token_store is not None:
            remote_token = token_store.get(REMOTE_TOKEN)
        if ip_token is None and token_store is not None:
            ip_token = token_store.get(IP_CONTROL_TOKEN)

        mob_port, mob_alt = _resolve_port(token_store, MOBILEBFF_PORT, mobilebff_port, 8002, 8001)
        remote_port_value, remote_alt = _resolve_port(token_store, REMOTE_PORT, remote_port, 8002, 8001)
        rest_port_value, rest_alt = _resolve_port(token_store, REST_PORT, rest_port, 8001, 8002)
        ip_port_value, ip_alt = _resolve_port(token_store, IP_CONTROL_PORT, ip_port, 1516, 1515)
        self.mobilebff = MobileBFF(
            host,
            name=name,
            port=mob_port,
            alternate_ports=mob_alt,
            on_port=lambda port: self._remember_token(MOBILEBFF_PORT, str(port)),
        )
        art_primary, art_alt = _resolve_port(token_store, ART_PORT, art_port, 8002, 8001)
        self.art = Art(
            host,
            port=art_primary,
            alternate_ports=art_alt,
            name=name,
            on_port=lambda port: self._remember_token(ART_PORT, str(port)),
        )
        self.remote = Remote(
            host,
            token=remote_token,
            name=name,
            port=remote_port_value,
            alternate_ports=remote_alt,
            on_port=lambda port: self._remember_token(REMOTE_PORT, str(port)),
            timeout=remote_timeout,
            key_press_delay=key_press_delay,
            on_token=lambda token: self._remember_token(REMOTE_TOKEN, token),
        )
        self.rest = Rest(
            host,
            port=rest_port_value,
            alternate_ports=rest_alt,
            on_port=lambda port: self._remember_token(REST_PORT, str(port)),
            timeout=2.5,
        )
        self.ip_control = IpControl(
            host,
            token=ip_token,
            port=ip_port_value,
            alternate_ports=ip_alt,
            on_port=lambda port: self._remember_token(IP_CONTROL_PORT, str(port)),
            on_token=lambda token: self._remember_token(IP_CONTROL_TOKEN, token),
            refusal_cache=self.refusal_cache,
        )
        self.upnp = Upnp(
            host,
            callback_host=callback_host,
            callback_port=callback_port,
            on_update=self._handle_upnp_update,
        )
        self.dial = Dial(host)

        self._apps = AppInventory(app_catalog, scan=app_scan, store=token_store)
        self._device_info: DeviceInfo | None = None
        self._model_flags: ModelFlags | None = None
        self._art_feature_flags: ArtFeatureFlags | None = None
        self._state = TVState()
        self._monitor = StateMonitor(self)

    async def __aenter__(self) -> SamsungTV:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open the MobileBFF websocket and subscribe to UPnP GENA events.

        Raises :class:`TVConnectionError` if MobileBFF cannot be reached.
        A failure to connect UPnP is logged and does not abort the connection;
        the TV can still be controlled, just without volume/playback state.
        """

        await self.mobilebff.connect()
        if not self.upnp.connected:
            try:
                await self._ensure_upnp()
            except UpnpError as exc:
                LOGGER.warning("UPnP MediaRenderer unavailable: %s", exc)

    async def close(self) -> None:
        """Close every protocol adapter and release owned sessions."""

        await self._monitor.stop()
        self._state = TVState()
        self._apps.invalidate()
        self._device_info = None
        self._model_flags = None
        self._art_feature_flags = None
        self.refusal_cache.clear()
        results = await asyncio.gather(
            self.upnp.close(),
            self.mobilebff.close(),
            self.art.close(),
            self.remote.close(),
            self.rest.close(),
            self.ip_control.close(),
            self.dial.close(),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                LOGGER.debug("error during close: %r", result)

    def _remember_token(self, kind: str, token: str) -> None:
        if self._token_store is not None:
            self._token_store.set(kind, token)

    def _apply_state(self, **changes: Any) -> None:
        if changes.get("power") in (PowerState.OFF, PowerState.STANDBY, PowerState.UNKNOWN):
            changes.update(source=None, app=None, volume=None, muted=None, playback=None)
        elif changes.get("source") is not None:
            changes["app"] = None
        new_state = replace(self._state, **changes)
        if new_state != self._state:
            self._state = new_state
            source_id = new_state.source.id if new_state.source is not None else None
            app_id = new_state.app.id if new_state.app is not None else None
            self.refusal_cache.set_context(state=f"{new_state.power}|{source_id}|{app_id}")
            self._monitor.changed.set()

    def _handle_upnp_update(self) -> None:
        if self._state.power in (PowerState.STANDBY, PowerState.OFF, PowerState.UNKNOWN):
            return
        snapshot = self.upnp.snapshot
        self._apply_state(
            volume=snapshot.volume,
            muted=snapshot.muted,
            playback=snapshot.playback,
        )

    async def _support(self, feature: str) -> bool | None:
        try:
            info = await self.device_info()
        except SamsungTVError:
            return None
        return support_flags(info.raw).get(feature)

    async def _ensure_upnp(self) -> None:
        if not self.upnp.connected:
            if await self._support("DMP_available") is False:
                raise UpnpError("TV reports DMP_available=false")
            await self.upnp.connect()
            self._handle_upnp_update()

    async def capabilities(self) -> Capabilities:
        """Read Samsung flags, renderer actions and DIAL capabilities concurrently."""
        return await discover(self.rest, self.upnp, self.dial)

    async def model_flags(self, *, refresh: bool = False) -> ModelFlags:
        """Read documented MobileBFF model flags, cached per client."""

        if self._model_flags is None or refresh:
            self._model_flags = await discover_model_flags(self.mobilebff)
        return self._model_flags

    async def art_feature_flags(self, *, refresh: bool = False) -> ArtFeatureFlags:
        """Read documented Art featureconf flags, cached per client."""

        if self._art_feature_flags is None or refresh:
            self._art_feature_flags = await discover_art_feature_flags(self.mobilebff)
        return self._art_feature_flags

    async def picture_setting_gate(self, method: str, *, refresh: bool = False) -> SettingGate:
        """Return model/state gating hints for a picture control method."""

        return picture_setting_gate(method, await self.model_flags(refresh=refresh))

    @property
    def snapshot(self) -> TVState:
        """Last known state without network I/O."""
        return self._state

    async def device_info(self, *, refresh: bool = False) -> DeviceInfo:
        """Return ``GET /api/v2/`` metadata, cached after the first call."""

        if self._device_info is None or refresh:
            info = await self.rest.device_info()
            self._device_info = info
            self.refusal_cache.set_context(model=info.model, firmware=info.firmware_version or "")
            if not self.mac and info.wifi_mac and _valid_mac(info.wifi_mac):
                self.mac = info.wifi_mac
                self._persist_mac()
        return self._device_info

    async def power_state(self) -> PowerState:
        """Return the current power state (``OFF`` if the TV is unreachable)."""

        try:
            return await self.rest.power_state()
        except TVConnectionError:
            return PowerState.OFF

    async def wake(self, *, broadcast: str | None = None) -> None:
        """Send a Wake-on-LAN magic packet.

        Requires the TV's MAC address (stored, discovered or explicit) and
        "Power On with Mobile" enabled on the TV. When ``broadcast`` is omitted
        the limited broadcast address and a ``/24`` directed broadcast derived
        from ``host`` are both tried.
        """

        mac = self.mac
        if not mac:
            try:
                await self.device_info(refresh=True)
            except SamsungTVError as exc:
                raise TVConnectionError(
                    "no MAC address known and the TV is unreachable; pass mac=..."
                ) from exc
            mac = self.mac
        if not mac:
            raise TVConnectionError("the TV did not report a Wi-Fi MAC address; pass mac=...")
        targets = [broadcast] if broadcast else ["255.255.255.255"]
        if broadcast is None and self.host.count(".") == 3:
            directed = self.host.rsplit(".", 1)[0] + ".255"
            if directed not in targets:
                targets.append(directed)
        for target in targets:
            await asyncio.to_thread(wake_on_lan, mac, broadcast=target)

    async def power_on(
        self,
        *,
        method: Literal["auto", "ip", "wol"] = "auto",
        timeout: float = 30.0,
        interval: float = 0.5,
    ) -> bool:
        """Wait for confirmed power. Auto sends Wake-on-LAN alongside paired IP Control."""

        if method not in ("auto", "ip", "wol"):
            raise ValueError("method must be auto, ip or wol")
        if timeout <= 0 or interval <= 0:
            raise ValueError("timeout and interval must be positive")

        ip_wake = None
        try:
            async with asyncio.timeout(timeout):
                if method == "ip":
                    await self.ip_control.set_power("powerOn")
                elif method == "wol" or not self.ip_control.token:
                    await self.wake()
                else:
                    # The IP server can disappear at any point during standby.
                    ip_wake = asyncio.create_task(self.ip_control.set_power("powerOn"))
                    try:
                        await self.wake()
                    except (SamsungTVError, OSError, ValueError) as exc:
                        # A paired client can still wake a reachable TV without a MAC.
                        try:
                            await ip_wake
                        except SamsungTVError as ip_error:
                            raise TVConnectionError(
                                f"IP wake failed and Wake-on-LAN was unavailable: {exc}"
                            ) from ip_error
                while await self.power_state() is not PowerState.ON:
                    await asyncio.sleep(interval)
                return True
        except TimeoutError:
            return False
        finally:
            if ip_wake is not None:
                ip_wake.cancel()
                await asyncio.gather(ip_wake, return_exceptions=True)

    async def power_off(
        self,
        *,
        method: Literal["auto", "ip", "remote"] = "auto",
        timeout: float = 15.0,
        interval: float = 0.5,
    ) -> bool | None:
        """Turn the TV off and wait for it to leave ``on``.

        ``auto`` uses paired discrete IP Control ``powerOff`` and falls back to
        the remote ``KEY_POWER`` toggle only when IP Control is not paired.
        Returns ``True`` when the TV reports standby/off, ``False`` when it is
        still on after ``timeout`` and ``None`` when the power state is unknown.
        """

        if method not in ("auto", "ip", "remote"):
            raise ValueError("method must be auto, ip or remote")
        if timeout <= 0 or interval <= 0:
            raise ValueError("timeout and interval must be positive")
        try:
            current = await self.rest.power_state()
        except TVConnectionError:
            return None
        if current in (PowerState.STANDBY, PowerState.OFF):
            self._apply_state(power=current)
            return True
        if method == "ip" or (method == "auto" and self.ip_control.token):
            if not self.ip_control.token:
                raise AuthenticationError("IP Control is not paired")
            try:
                await self.ip_control.set_power("powerOff")
            except IpControlError as exc:
                if method != "auto" or exc.code not in (-32601, -32002):
                    raise
                if await self._support("remote_available") is False:
                    raise UnsupportedFeatureError(
                        "IP Control powerOff is unsupported and the TV reports remote_available=false"
                    ) from exc
                await self.remote.send_key("KEY_POWER")
            except TVConnectionError:
                # The request may have reached the TV; poll instead of toggling.
                pass
        else:
            if method == "auto" and await self._support("remote_available") is False:
                raise UnsupportedFeatureError(
                    "TV reports remote_available=false and IP Control is not paired"
                )
            await self.remote.send_key("KEY_POWER")
        deadline = asyncio.get_running_loop().time() + timeout
        observed_on = False
        while True:
            try:
                state = await self.rest.power_state()
            except TVConnectionError:
                state = PowerState.UNKNOWN
            if state in (PowerState.STANDBY, PowerState.OFF):
                self._apply_state(power=state)
                return True
            if state is PowerState.ON:
                observed_on = True
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False if observed_on else None
            await asyncio.sleep(min(interval, remaining))

    async def send_key(self, key: str, *, cmd: str = "Click") -> None:
        """Send a remote key such as ``KEY_HOME`` or ``KEY_ENTER``."""

        await self.remote.send_key(key, cmd=cmd)

    async def hold_key(self, key: str, seconds: float) -> None:
        """Press and hold a remote key for ``seconds``."""

        await self.remote.hold(key, seconds)

    async def send_text(self, text: str, *, end: bool = True) -> None:
        """Type text into the focused TV input field (IME)."""

        await self.remote.send_text(text, end=end)

    async def end_text(self) -> None:
        """End an IME text input session."""

        await self.remote.end_text()

    async def send_password(self, text: str, *, end: bool = True) -> None:
        """Send text to a focused password field."""

        await self.remote.send_password(text, end=end)

    async def mouse_move(self, x: int, y: int, *, duration: float = 0.0) -> None:
        """Move the virtual cursor to ``(x, y)``."""

        await self.remote.mouse_move(x, y, duration=duration)

    async def mouse_click(self, button: str = "left") -> None:
        """Click the virtual cursor button."""

        await self.remote.mouse_click(button)

    async def mouse_press(self) -> None:
        """Press and hold the virtual cursor button."""

        await self.remote.mouse_press()

    async def mouse_release(self) -> None:
        """Release the held virtual cursor button."""

        await self.remote.mouse_release()

    def _persist_mac(self) -> None:
        if self._token_store is not None and self.mac:
            try:
                self._token_store.set(MAC_ADDRESS, self.mac)
            except OSError as exc:
                LOGGER.warning("Could not save the Wake-on-LAN address: %s", exc)

    async def _save_wake_address(self) -> None:
        """Keep pairing usable even when the optional metadata endpoint is offline."""
        if self.mac:
            self._persist_mac()
            return
        try:
            await self.device_info(refresh=True)
            if not self.mac:
                LOGGER.warning("Paired but the TV did not report a usable Wi-Fi MAC for Wake-on-LAN")
        except SamsungTVError as exc:
            LOGGER.warning("Paired but could not read the Wake-on-LAN address: %s", exc)

    async def pair_remote(self, *, timeout: float = 45.0) -> str:
        """Pair the remote channel; accept the prompt on the TV and return the token."""

        token = await self.remote.pair(timeout=timeout)
        await self._save_wake_address()
        return token

    async def pair_ip_control(self, *, timeout: float = 45.0) -> str:
        """Pair IP Control; accept the prompt on the TV and return the token."""

        token = await self.ip_control.pair(timeout=timeout)
        await self._save_wake_address()
        return token

    async def resolve_app_id(self, target: str | AppInfo) -> str:
        """Accept an installed name, a SmartHub ID, or an app from installed_apps()."""
        if isinstance(target, AppInfo):
            return target.id
        target = target.strip()
        if target.isdigit():
            return target
        return match_app(await self.installed_apps(), target)

    async def launch_app(self, app_id: str | AppInfo, *, wait: float = 0) -> AppInfo | None:
        """Launch by name or ID. Set wait to a timeout in seconds to verify visibility."""
        if wait < 0:
            raise ValueError("wait must be nonnegative")
        target = await self.resolve_app_id(app_id)
        try:
            await self.mobilebff.app_start(target)
        except (TVConnectionError, MobileBFFError) as exc:
            if exc.ambiguous:
                raise
            try:
                if not await self.rest.app_run(target):
                    raise MobileBFFError(f"TV rejected app launch of {target}") from exc
            except SamsungTVError as rest_exc:
                if rest_exc.ambiguous:
                    raise
                raise exc from rest_exc
        self._apps.remember(target)
        if not wait:
            return None
        async with asyncio.timeout(wait):
            while True:
                app = await self.app_status(target)
                if app and app.visible:
                    self._apply_state(app=app, source=None)
                    return app
                await asyncio.sleep(0.2)

    async def stop_app(self, app_id: str | AppInfo) -> None:
        """Stop an app by name or ID."""
        target = await self.resolve_app_id(app_id)
        try:
            await self.mobilebff.app_stop(target)
        except (TVConnectionError, MobileBFFError) as exc:
            if exc.ambiguous:
                raise
            try:
                if not await self.rest.app_close(target):
                    raise MobileBFFError(f"TV rejected app close of {target}") from exc
            except SamsungTVError as rest_exc:
                if rest_exc.ambiguous:
                    raise
                raise exc from rest_exc

    async def app_status(self, app_id: str | AppInfo) -> AppInfo | None:
        """Read live status. An uninstalled numeric ID returns None."""
        target = await self.resolve_app_id(app_id)
        try:
            app = await self.mobilebff.app_get(target)
        except (TVConnectionError, MobileBFFError) as exc:
            try:
                raw = await self.rest.app_status(target)
            except SamsungTVError as rest_exc:
                if rest_exc.ambiguous:
                    raise
                raise exc from rest_exc
            app = AppInfo.from_raw(raw, app_id=target) if raw is not None else None
        return self._apps.named(app) if app else None

    async def installed_apps(
        self,
        *,
        refresh: bool = False,
        scan: AppScanMode | None = None,
        allow_partial: bool = False,
    ) -> list[AppInfo]:
        """Return the cached inventory, loading the saved result when available.

        Pass ``refresh=True`` or ``scan="extensive"`` to rescan.
        ``allow_partial`` returns answered apps when some IDs miss the scan;
        the missed IDs remain available through :attr:`app_scan_missing`.
        """

        return await self._apps.installed(self.mobilebff, refresh, scan, allow_partial)

    @property
    def app_scan_missing(self) -> tuple[str, ...]:
        """IDs missed by the latest scan or saved inventory."""

        return self._apps.missing

    def invalidate_app_inventory(self) -> None:
        """Drop the cached and saved app inventory."""

        self._apps.invalidate(clear_saved=True)

    def app_installed(self, app_id: str, name: str = "") -> None:
        """Invalidate the app inventory after an app is installed."""

        self._apps.app_installed(app_id, name)

    def app_removed(self, app_id: str) -> None:
        """Invalidate the app inventory after an app is removed."""

        self._apps.app_removed(app_id)
        if self._state.app is not None and self._state.app.id == app_id:
            self._apply_state(app=None)

    async def foreground_app(self) -> AppInfo | None:
        """Read fresh visibility across known apps using one pipelined batch."""
        return await self._apps.foreground(self.mobilebff)

    async def sources(self) -> list[Source]:
        """Return all source tiles from ``get.extsources``."""

        return await self.mobilebff.sources()

    async def current_source(self) -> Source | None:
        """Return the current source tile, or ``None`` while an app is foreground."""

        return await self.mobilebff.current_source()

    async def resolve_source(self, source: str | Source) -> Source:
        """Resolve an input name, unique display title or full tile ID."""
        if isinstance(source, Source):
            return source
        name = source.strip().casefold()
        if not name:
            raise ValueError("Source cannot be blank")
        sources = await self.sources()
        matches = [s for s in sources if name in {s.id.casefold(), (s.input or "").casefold()}]
        if not matches:
            matches = [s for s in sources if s.title.casefold() == name]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous source {source!r}. Use a source ID.")
        return matches[0]

    async def _launch_source_tile(self, source: str | Source) -> str:
        tile = await self.resolve_source(source)
        if not tile.id:
            raise ValueError("Missing source ID")
        if not await self.mobilebff.launch_ext_source(tile.id):
            raise MobileBFFError(f"TV rejected source {tile.id!r}")
        return tile.id

    async def set_source(self, source: str | Source, *, wait: float = 0) -> Source | None:
        """Switch input. A positive wait bounds verification of the selected tile."""
        if wait < 0:
            raise ValueError("wait must be nonnegative")
        name = source.strip().upper() if isinstance(source, str) else ""
        if self.ip_control.token and name.startswith("HDMI") and name[4:].isdigit():
            try:
                await self.ip_control.set_input(name)
                target_id = None
            except IpControlError as exc:
                if exc.code not in (-32601, -32002):
                    raise
                target_id = await self._launch_source_tile(source)
            except TVConnectionError as exc:
                if exc.ambiguous:
                    raise
                target_id = await self._launch_source_tile(source)
        else:
            target_id = await self._launch_source_tile(source)
        if not wait:
            return None
        async with asyncio.timeout(wait):
            while True:
                current = await self.current_source()
                if current and (current.id == target_id if target_id else current.input == name):
                    self._apply_state(source=current)
                    return current
                await asyncio.sleep(0.2)

    @property
    def ime_state(self) -> ImeState:
        """Last IME state reported by the remote channel."""

        return self.remote.ime_state

    @property
    def volume(self) -> int | None:
        """Last TV internal-speaker volume (0-100) from GENA."""

        return self.upnp.volume

    @property
    def muted(self) -> bool | None:
        """Last TV internal-speaker mute state from GENA."""

        return self.upnp.muted

    @property
    def playback(self) -> PlaybackState:
        """Last DLNA/DMR playback state and metadata from GENA."""

        return self.upnp.playback

    async def set_volume(self, volume: int) -> None:
        """Set TV internal-speaker volume (0-100). Not available on optical output."""

        try:
            await self._ensure_upnp()
            await self.upnp.set_volume(volume)
        except UpnpError as exc:
            if exc.ambiguous or not self.ip_control.token:
                raise
            await self.ip_control.set_volume(volume)

    async def set_muted(self, muted: bool) -> None:
        """Mute or unmute the TV internal speaker."""

        try:
            await self._ensure_upnp()
            await self.upnp.set_muted(muted)
        except UpnpError as exc:
            if exc.ambiguous or not self.ip_control.token:
                raise
            await self.ip_control.set_muted(muted)

    async def play_url(
        self,
        url: str,
        title: str | None = None,
        *,
        mime_type: str | None = None,
        upnp_class: str | None = None,
    ) -> None:
        """Play a media URL through the UPnP MediaRenderer."""

        await self._ensure_upnp()
        await self.upnp.play_url(url, title, mime_type=mime_type, upnp_class=upnp_class)

    async def pause_playback(self) -> None:
        """Pause DLNA playback."""

        await self._ensure_upnp()
        await self.upnp.pause()

    async def resume_playback(self) -> None:
        """Resume DLNA playback."""

        await self._ensure_upnp()
        await self.upnp.play()

    async def stop_playback(self) -> None:
        """Stop DLNA playback."""

        await self._ensure_upnp()
        await self.upnp.stop()

    async def seek_playback(self, seconds: float) -> None:
        """Seek DLNA playback to an absolute position in seconds."""

        await self._ensure_upnp()
        await self.upnp.seek(seconds)

    async def state(self) -> TVState:
        """Take a fresh snapshot.

        Polls power, source and foreground app; reads the current UPnP
        snapshot for volume/mute/playback. When the TV is unreachable the
        returned state has ``power=OFF``.
        """

        power = await self.power_state()
        updates: dict[str, Any] = {"power": power, "source": None, "app": None}
        if power is PowerState.ON:
            try:
                await self.mobilebff.connect()
                updates["source"] = await self.current_source()
                updates["app"] = None if updates["source"] else await self.foreground_app()
            except SamsungTVError as exc:
                LOGGER.debug("state: MobileBFF refresh failed: %s", exc)
            try:
                await self._ensure_upnp()
            except UpnpError as exc:
                LOGGER.debug("state: UPnP unavailable: %s", exc)
        else:
            await self.upnp.close()
        if power is PowerState.ON and self.upnp.connected:
            snapshot = self.upnp.snapshot
            updates.update(
                volume=snapshot.volume,
                muted=snapshot.muted,
                playback=snapshot.playback,
            )
        elif power is PowerState.ON and self.ip_control.token:
            try:
                states = await self.ip_control.get_tv_states()
            except SamsungTVError as exc:
                LOGGER.debug("state: IP Control fallback failed: %s", exc)
            else:
                if isinstance(states, dict):
                    if isinstance(states.get("volume"), (int, float)):
                        updates["volume"] = int(states["volume"])
                    mute = states.get("mute")
                    if mute in ("muteOn", "muteOff"):
                        updates["muted"] = mute == "muteOn"
        self._apply_state(**updates)
        return self._state

    def watch(
        self,
        *,
        app_interval: float = 1.5,
        source_interval: float = 0.5,
        power_interval: float = 0.5,
    ) -> AsyncIterator[TVEvent]:
        """Return an async iterator of state-change events.

        UPnP GENA events (volume, mute, DLNA playback) arrive as soon as the
        TV pushes them. Power, source and foreground-app changes are detected
        by polling at the given intervals, because this firmware has no push
        for them.

        Only one watcher may be active per instance. Use
        ``contextlib.aclosing(tv.watch())`` if the loop may exit early.
        """

        for name, interval in (
            ("app_interval", app_interval),
            ("source_interval", source_interval),
            ("power_interval", power_interval),
        ):
            if interval <= 0:
                raise ValueError(f"{name} must be positive")
        return self._monitor.events(app_interval, source_interval, power_interval)
