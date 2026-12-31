"""Art Mode / Ambient app protocol over the ``com.samsung.art-app`` MSF channel."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, Literal, get_args

from ._listeners import ListenerTasks
from .art_events import ArtEvent, _art_event
from .art_models import (
    ArtContent,
    ArtContentMatte,
    ArtCossResponse,
    ArtCurrentApp,
    ArtCurrentArtwork,
    ArtDeleteResult,
    ArtDeviceInfo,
    ArtMatteChangeResult,
    ArtMatteColor,
    ArtMatteList,
    ArtPhotoFilter,
    ArtSelectionResult,
    ArtSetting,
    ArtSlideshowStatus,
    ArtStatResponse,
    ArtSubscriptionResponse,
    ArtTvInformation,
    _json_value,
)
from .exceptions import ArtError, ProtocolError, TVConnectionError, UnsupportedFeatureError
from .msf import MsfChannel

LOGGER = logging.getLogger(__name__)

ART_CHANNEL = "com.samsung.art-app"
ART_REQUEST_EVENT = "art_app_request"
ART_RESPONSE_EVENT = "d2d_service_message"

ArtRequestName = Literal[
    "api_version",
    "bl_auto_wall_pattern",
    "bl_image",
    "bl_marker",
    "buy_content",
    "change_favorite",
    "change_matte",
    "current_app",
    "delete_image_list",
    "enabled_routine",
    "get_art_picture_mode",
    "get_artmode_settings",
    "get_artmode_status",
    "get_content_list",
    "get_content_matte_list",
    "get_current_artwork",
    "get_current_rotation",
    "get_device_info",
    "get_matte_list",
    "get_photo_filter_list",
    "get_slideshow_status",
    "get_sso_login_status",
    "get_subscription_list",
    "get_subscription_user_list",
    "routine_available_app_list",
    "reset_brightness",
    "select_image",
    "set_art_picture_mode",
    "set_artmode_status",
    "set_bl_adjustment",
    "set_brightness",
    "set_brightness_sensor_setting",
    "set_color_temperature",
    "set_motion_sensitivity",
    "set_motion_timer",
    "set_photo_filter",
    "set_slideshow_status",
    "start_preview",
    "stop_preview",
    "subscribe",
    "tv_information",
    "unsubscribe",
    "update_ambient_frame",
    "update_ambient_setting",
    "update_ambient_wallpaper",
    "update_routine",
    "update_template_config",
    "get_thumbnail_list",
    "get_photo_filter_thumbnail_list",
    "send_image",
    "preview_image",
    "send_image_list",
    "send_image_list_with_launch",
    "cancel_image_list",
]

ART_REQUESTS: tuple[str, ...] = get_args(ArtRequestName)

ART_DISCLAIMER_GATED = frozenset(
    {
        "send_image",
        "preview_image",
        "send_image_list",
        "send_image_list_with_launch",
        "select_image",
        "start_preview",
        "set_artmode_status",
        "set_slideshow_status",
        "update_template_config",
        "update_ambient_wallpaper",
        "change_favorite",
    }
)


BroadcastCallback = Callable[[str, Mapping[str, Any]], Awaitable[None] | None]


class Art:
    """Typed client for the built-in Art Mode app's MSF channel."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 8002,
        alternate_ports: Iterable[int] = (8001,),
        name: str | None = None,
        timeout: float = 10.0,
        channel: MsfChannel | None = None,
        on_port: Callable[[int], None] | None = None,
    ) -> None:
        self.channel = channel or MsfChannel(
            host,
            ART_CHANNEL,
            port=port,
            alternate_ports=alternate_ports,
            name=name,
            on_port=on_port,
            timeout=timeout,
        )
        self.channel.add_event_listener(self._handle_event)
        self.channel.add_disconnect_listener(self._disconnect)
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._ids = itertools.count(1)
        self._broadcast_listeners: list[BroadcastCallback] = []
        self._typed_listeners: list[Callable[[ArtEvent], Awaitable[None] | None]] = []
        self._event_tasks = ListenerTasks()
        self._mode_lock = asyncio.Lock()

    def add_broadcast_listener(self, callback: BroadcastCallback) -> None:
        """Register a listener for Art broadcasts not tied to a pending request."""

        if callback not in self._broadcast_listeners:
            self._broadcast_listeners.append(callback)

    def remove_broadcast_listener(self, callback: BroadcastCallback) -> None:
        with contextlib.suppress(ValueError):
            self._broadcast_listeners.remove(callback)

    def add_event_listener(self, callback: Callable[[ArtEvent], Awaitable[None] | None]) -> None:
        """Register a listener for typed Art broadcast models."""

        if callback not in self._typed_listeners:
            self._typed_listeners.append(callback)

    def remove_event_listener(self, callback: Callable[[ArtEvent], Awaitable[None] | None]) -> None:
        with contextlib.suppress(ValueError):
            self._typed_listeners.remove(callback)

    def _disconnect(self) -> None:
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(TVConnectionError("Art channel closed", ambiguous=True))

    def _handle_event(self, event: str, response: Mapping[str, Any]) -> None:
        if event != ART_RESPONSE_EVENT:
            return
        data = response.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return
        if not isinstance(data, Mapping):
            return
        inner_event = data.get("event")
        request_id = data.get("request_id")
        key = str(request_id) if request_id is not None else None
        if inner_event == "error":
            try:
                code = int(data.get("error_code"))
            except (TypeError, ValueError):
                future = self._pending.pop(key, None) if key is not None else None
                if future is not None and not future.done():
                    future.set_exception(ProtocolError("Invalid Art error code", ambiguous=True))
                return
            error = ArtError(
                code,
                request_id=key,
                request_data=str(data.get("request_data")) if data.get("request_data") is not None else None,
            )
            if key is not None and key in self._pending:
                future = self._pending.pop(key)
                if not future.done():
                    future.set_exception(error)
                return
            LOGGER.debug("Art error without pending request: %s", error)
            return
        if key is not None and key in self._pending:
            future = self._pending.pop(key)
            if not future.done():
                future.set_result(dict(data))
            return
        typed = _art_event(data)
        self._event_tasks.emit(self._typed_listeners, typed)
        self._event_tasks.emit(self._broadcast_listeners, str(inner_event or ""), data)

    async def request(
        self,
        request: ArtRequestName,
        *,
        timeout: float | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """Send one documented inner request and return its direct response."""

        if request not in ART_REQUESTS:
            raise UnsupportedFeatureError(f"{request} is not in the Art app request map")
        request_id = str(params.pop("request_id", None) or f"art-{next(self._ids)}")
        payload: dict[str, Any] = dict(params)
        payload["request"] = request
        payload.setdefault("id", request_id)
        payload["request_id"] = request_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        if request_id in self._pending:
            raise ValueError("Art request_id already in use")
        self._pending[request_id] = future
        try:
            await self.channel.emit(ART_REQUEST_EVENT, json.dumps(payload), to="host")
            return await asyncio.wait_for(
                future, timeout=self.channel.timeout if timeout is None else timeout
            )
        except TimeoutError as exc:
            raise TVConnectionError(f"Art {request} timed out", ambiguous=True) from exc
        finally:
            if self._pending.get(request_id) is future:
                self._pending.pop(request_id)
            if future.done() and not future.cancelled():
                future.exception()

    def is_disclaimer_gated(self, request: str) -> bool:
        return request in ART_DISCLAIMER_GATED

    async def api_version(self, *, timeout: float | None = None) -> str:
        response = await self.request("api_version", timeout=timeout)
        version = response.get("version")
        if not isinstance(version, str) or not version:
            raise ProtocolError("Missing Art API version")
        return version

    async def get_artmode_status(self, *, timeout: float | None = None) -> str:
        response = await self.request("get_artmode_status", timeout=timeout)
        value = response.get("value") or response.get("status")
        if value not in ("off", "nav", "on"):
            raise ProtocolError("Invalid Art UI status")
        return value

    async def set_artmode_status(self, value: str, *, timeout: float | None = None) -> dict[str, Any] | None:
        status = value.strip().lower()
        if status not in {"on", "off"}:
            raise ValueError("value must be on or off")
        # A redundant setter receives no response. Recheck even if a previous
        # call cached a state, since another remote may have changed the TV.
        async with self._mode_lock:
            if await self.get_artmode_status(timeout=timeout) == status:
                return None
            response = await self.request("set_artmode_status", timeout=timeout, value=status)
            if response.get("status") != status:
                raise ProtocolError(f"TV did not confirm Art Mode {status}", ambiguous=True)
            return response

    async def get_artmode_settings(self) -> list[ArtSetting]:
        response = await self.request("get_artmode_settings")
        raw = _json_value(response.get("data"))
        if not isinstance(raw, list):
            raise ProtocolError("Expected a list of Art settings")
        settings: list[ArtSetting] = []
        for item in raw:
            if not isinstance(item, Mapping) or not item.get("item"):
                continue
            valid = _json_value(item.get("valid_values"))
            valid_values = tuple(str(v) for v in valid) if isinstance(valid, list) else ()
            settings.append(
                ArtSetting(
                    item=str(item["item"]),
                    value=None if item.get("value") is None else str(item["value"]),
                    minimum=None if item.get("min") is None else str(item["min"]),
                    maximum=None if item.get("max") is None else str(item["max"]),
                    valid_values=valid_values,
                )
            )
        return settings

    async def get_device_info(self) -> ArtDeviceInfo:
        return ArtDeviceInfo.from_raw(await self.request("get_device_info"))

    async def get_content_list(self, category_id: str = "") -> list[ArtContent]:
        response = await self.request("get_content_list", category_id=category_id)
        raw = _json_value(response.get("content_list"))
        if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
            raise ProtocolError("Invalid Art content list")
        return [ArtContent.from_raw(item) for item in raw]

    async def get_current_artwork(self) -> ArtCurrentArtwork:
        return ArtCurrentArtwork.from_raw(await self.request("get_current_artwork"))

    async def get_current_rotation(self) -> int | None:
        response = await self.request("get_current_rotation")
        try:
            return int(response.get("current_rotation_status"))
        except (TypeError, ValueError):
            return None

    async def get_art_picture_mode(self) -> Any:
        response = await self.request("get_art_picture_mode")
        return response.get("art_picture_mode")

    async def set_art_picture_mode(self, value: int) -> dict[str, Any]:
        return await self.request("set_art_picture_mode", art_picture_mode=value)

    async def get_matte_list(self) -> ArtMatteList:
        response = await self.request("get_matte_list")
        types = _json_value(response.get("matte_type_list"))
        colors = _json_value(response.get("matte_color_list"))
        matte_types = (
            tuple(item for item in types if isinstance(item, Mapping)) if isinstance(types, list) else ()
        )
        matte_colors = (
            tuple(ArtMatteColor.from_raw(item) for item in colors if isinstance(item, Mapping))
            if isinstance(colors, list)
            else ()
        )
        return ArtMatteList(matte_types=matte_types, matte_colors=matte_colors)

    async def get_content_matte_list(
        self, category_id: str, sub_category_id: str = ""
    ) -> tuple[ArtContentMatte, ...]:
        response = await self.request(
            "get_content_matte_list",
            category_id=category_id,
            sub_category_id=sub_category_id,
        )
        raw = _json_value(response.get("content_matte_list"))
        if not isinstance(raw, list):
            return ()
        return tuple(
            ArtContentMatte(
                content_id=str(item.get("content_id") or ""),
                matte_id=item.get("matte_id"),
                portrait_matte_id=item.get("portrait_matte_id"),
                raw=dict(item),
            )
            for item in raw
            if isinstance(item, Mapping)
        )

    async def get_photo_filter_list(self) -> tuple[ArtPhotoFilter, ...]:
        response = await self.request("get_photo_filter_list")
        raw = _json_value(response.get("filter_list"))
        if not isinstance(raw, list):
            return ()
        return tuple(
            ArtPhotoFilter(filter_id=str(item.get("filter_id") or ""), raw=dict(item))
            for item in raw
            if isinstance(item, Mapping)
        )

    async def get_slideshow_status(self) -> ArtSlideshowStatus:
        return ArtSlideshowStatus.from_raw(await self.request("get_slideshow_status"))

    async def get_sso_login_status(self) -> bool:
        response = await self.request("get_sso_login_status")
        value = response.get("is_logged_in")
        match str(value).strip().lower():
            case "yes" | "true" | "1" | "on":
                return True
            case "no" | "false" | "0" | "off":
                return False
            case _:
                raise ProtocolError("Invalid Art SSO login status")

    async def get_current_app(self) -> ArtCurrentApp:
        response = await self.request("current_app")
        return ArtCurrentApp(
            stat=str(response.get("stat") or ""),
            current_app_id=str(response.get("current_app_id") or ""),
            ambient_mode=None if response.get("ambient_mode") is None else str(response.get("ambient_mode")),
            raw=dict(response),
        )

    async def get_tv_information(self) -> ArtTvInformation:
        response = await self.request("tv_information")
        return ArtTvInformation(
            stat=str(response.get("stat") or ""),
            lang=str(response.get("lang") or ""),
            country_code=str(response.get("countrycode") or ""),
            model_id=str(response.get("modelid") or ""),
            firm_code=str(response.get("firmcode") or ""),
            resolution=str(response.get("resolution") or ""),
            smart_tv_client=str(response.get("smartTVclient") or ""),
            duid=str(response.get("DUID") or ""),
            color_sensor=response.get("color_sensor"),
            lifestyle_type=str(response.get("lifeStyleType") or ""),
            serif=None if response.get("serif") is None else str(response.get("serif")),
            raw=dict(response),
        )

    async def set_brightness(self, value: int, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.request("set_brightness", timeout=timeout, value=value)

    async def set_color_temperature(self, value: int, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.request("set_color_temperature", timeout=timeout, value=value)

    async def set_motion_sensitivity(
        self, value: str | int, *, timeout: float | None = None
    ) -> dict[str, Any]:
        return await self.request("set_motion_sensitivity", timeout=timeout, value=str(value))

    async def set_motion_timer(self, value: str | int, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.request("set_motion_timer", timeout=timeout, value=str(value))

    async def set_brightness_sensor_setting(
        self, value: str | bool, *, timeout: float | None = None
    ) -> dict[str, Any]:
        text_value = ("on" if value else "off") if isinstance(value, bool) else value
        if text_value not in {"on", "off"}:
            raise ValueError("brightness sensor must be on or off")
        return await self.request("set_brightness_sensor_setting", timeout=timeout, value=text_value)

    async def reset_brightness(self, *, timeout: float | None = None) -> dict[str, Any]:
        return await self.request("reset_brightness", timeout=timeout)

    async def set_photo_filter(
        self, content_id: str, filter_id: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        return await self.request(
            "set_photo_filter", timeout=timeout, content_id=content_id, filter_id=filter_id
        )

    async def change_favorite(
        self, content_id: str, status: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        if status not in {"on", "off"}:
            raise ValueError("status must be on or off")
        return await self.request("change_favorite", timeout=timeout, content_id=content_id, status=status)

    async def select_image(
        self,
        content_id: str,
        category_id: str,
        *,
        sub_category_id: str = "",
        show: bool = True,
        timeout: float | None = None,
    ) -> ArtSelectionResult:
        raw = await self.request(
            "select_image",
            timeout=timeout,
            content_id=content_id,
            category_id=category_id,
            sub_category_id=sub_category_id,
            show=show,
        )
        return ArtSelectionResult(
            content_id=str(raw.get("content_id") or ""),
            category_id=str(raw.get("category_id") or ""),
            sub_category_id=str(raw.get("sub_category_id") or ""),
            matte_id=raw.get("matte_id"),
            portrait_matte_id=raw.get("portrait_matte_id"),
            is_shown=raw.get("is_shown"),
            raw=dict(raw),
        )

    async def delete_image_list(
        self, content_ids: Iterable[str], *, timeout: float | None = None
    ) -> ArtDeleteResult:
        requested = list(content_ids)
        raw = await self.request("delete_image_list", timeout=timeout, content_id_list=requested)
        ids = _json_value(raw.get("content_id_list"))
        if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
            raise ProtocolError("Invalid Art deletion response", ambiguous=True)
        return ArtDeleteResult(content_ids=tuple(ids), raw=dict(raw))

    async def start_preview(
        self,
        content_id: str,
        category_id: str,
        *,
        sub_category_id: str = "",
        matte_id: str = "",
        portrait_matte_id: str = "",
        timeout: float | None = None,
    ) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request(
                "start_preview",
                timeout=timeout,
                content_id=content_id,
                category_id=category_id,
                sub_category_id=sub_category_id,
                matte_id=matte_id,
                portrait_matte_id=portrait_matte_id,
            )
        )

    async def stop_preview(self, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(await self.request("stop_preview", timeout=timeout))

    async def subscribe(self, subscribe_id: str, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request("subscribe", timeout=timeout, subscribe_id=subscribe_id)
        )

    async def unsubscribe(self, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(await self.request("unsubscribe", timeout=timeout))

    async def get_thumbnail_list(
        self,
        content_id_list: Iterable[str],
        conn_info: Mapping[str, Any] | str,
        *,
        timeout: float | None = None,
    ) -> ArtCossResponse:
        response = await self.request(
            "get_thumbnail_list",
            timeout=timeout,
            content_id_list=list(content_id_list),
            conn_info=conn_info,
        )
        return ArtCossResponse.from_raw(response)

    async def get_photo_filter_thumbnail_list(
        self,
        filter_id_list: Iterable[str],
        conn_info: Mapping[str, Any] | str,
        *,
        timeout: float | None = None,
    ) -> ArtCossResponse:
        response = await self.request(
            "get_photo_filter_thumbnail_list",
            timeout=timeout,
            filter_id_list=list(filter_id_list),
            conn_info=conn_info,
        )
        return ArtCossResponse.from_raw(response)

    async def send_image(
        self,
        *,
        file_size: int,
        file_type: str,
        matte_id: str = "",
        portrait_matte_id: str = "",
        conn_info: Mapping[str, Any] | str | None = None,
        image_date: str | None = None,
        timeout: float | None = None,
    ) -> ArtCossResponse:
        params: dict[str, Any] = {
            "file_size": file_size,
            "file_type": file_type,
            "matte_id": matte_id,
            "portrait_matte_id": portrait_matte_id,
        }
        if conn_info is not None:
            params["conn_info"] = conn_info
        if image_date is not None:
            params["image_date"] = image_date
        return ArtCossResponse.from_raw(await self.request("send_image", timeout=timeout, **params))

    async def preview_image(
        self,
        *,
        file_size: int,
        matte_id: str = "",
        portrait_matte_id: str = "",
        conn_info: Mapping[str, Any] | str | None = None,
        timeout: float | None = None,
    ) -> ArtCossResponse:
        params: dict[str, Any] = {
            "file_size": file_size,
            "matte_id": matte_id,
            "portrait_matte_id": portrait_matte_id,
        }
        if conn_info is not None:
            params["conn_info"] = conn_info
        return ArtCossResponse.from_raw(await self.request("preview_image", timeout=timeout, **params))

    async def send_image_list(
        self,
        *,
        file_size: int,
        content_list: Iterable[Mapping[str, Any]],
        conn_info: Mapping[str, Any] | str | None = None,
        launch: bool = False,
        timeout: float | None = None,
    ) -> ArtCossResponse:
        params: dict[str, Any] = {
            "file_size": file_size,
            "content_list": [dict(item) for item in content_list],
        }
        if conn_info is not None:
            params["conn_info"] = conn_info
        name: ArtRequestName = "send_image_list_with_launch" if launch else "send_image_list"
        return ArtCossResponse.from_raw(await self.request(name, timeout=timeout, **params))

    async def cancel_image_list(self, request_id: str, *, timeout: float | None = None) -> ArtCossResponse:
        return ArtCossResponse.from_raw(
            await self.request("cancel_image_list", timeout=timeout, request_id=request_id)
        )

    async def bl_auto_wall_pattern(self, key: str, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(await self.request("bl_auto_wall_pattern", timeout=timeout, key=key))

    async def bl_image(self, *, key: str, fileid: str, type: str = "", **params: Any) -> ArtStatResponse:
        payload = {"type": type, "key": key, "fileid": fileid, **params}
        return ArtStatResponse.from_raw(await self.request("bl_image", **payload))

    async def bl_marker(self, key: str, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(await self.request("bl_marker", timeout=timeout, key=key))

    async def set_bl_adjustment(
        self, function: str, value: int, *, timeout: float | None = None
    ) -> ArtStatResponse:
        if function not in {"brightness", "colortone"}:
            raise ValueError("function must be brightness or colortone")
        return ArtStatResponse.from_raw(
            await self.request("set_bl_adjustment", timeout=timeout, function=function, value=value)
        )

    async def buy_content(self, content_id: str, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request("buy_content", timeout=timeout, content_id=content_id)
        )

    async def change_matte(
        self,
        content_id: str,
        matte_id: str,
        *,
        portrait_matte_id: str = "",
        timeout: float | None = None,
    ) -> ArtMatteChangeResult:
        raw = await self.request(
            "change_matte",
            timeout=timeout,
            content_id=content_id,
            matte_id=matte_id,
            portrait_matte_id=portrait_matte_id,
        )
        return ArtMatteChangeResult(
            content_id=str(raw.get("content_id") or ""),
            matte_id=raw.get("matte_id"),
            portrait_matte_id=raw.get("portrait_matte_id"),
            raw=dict(raw),
        )

    async def enabled_routine(
        self, routines: Iterable[str | Mapping[str, Any]], *, timeout: float | None = None
    ) -> ArtStatResponse:
        entries = [
            dict(item) if isinstance(item, Mapping) else {"routine_id": str(item)} for item in routines
        ]
        return ArtStatResponse.from_raw(
            await self.request("enabled_routine", timeout=timeout, routine=entries)
        )

    async def update_routine(self, routine_id: str, *, timeout: float | None = None) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request("update_routine", timeout=timeout, routine_id=routine_id)
        )

    async def get_subscription_list(self, *, timeout: float | None = None) -> ArtSubscriptionResponse:
        raw = await self.request("get_subscription_list", timeout=timeout)
        return ArtSubscriptionResponse(rsp=raw.get("rsp"), raw=dict(raw))

    async def get_subscription_user_list(self, *, timeout: float | None = None) -> ArtSubscriptionResponse:
        raw = await self.request("get_subscription_user_list", timeout=timeout)
        return ArtSubscriptionResponse(rsp=raw.get("rsp"), raw=dict(raw))

    async def routine_available_app_list(self, *, timeout: float | None = None) -> tuple[Any, ...]:
        raw = await self.request("routine_available_app_list", timeout=timeout)
        value = _json_value(raw.get("routine_app"))
        return tuple(value) if isinstance(value, list) else ()

    async def set_slideshow_status(
        self,
        value: str | int,
        category_id: str = "",
        *,
        sub_category_id: str = "",
        slideshow_type: str = "slideshow",
        timeout: float | None = None,
    ) -> ArtSlideshowStatus:
        if str(value).strip() == "off":
            raw = await self.request("set_slideshow_status", timeout=timeout, value="off")
            return ArtSlideshowStatus.from_raw(raw)
        if not category_id:
            raise ValueError("A slideshow requires a category_id")
        if slideshow_type not in {"slideshow", "shuffleslideshow"}:
            raise ValueError("slideshow_type must be slideshow or shuffleslideshow")
        raw = await self.request(
            "set_slideshow_status",
            timeout=timeout,
            value=str(value),
            category_id=category_id,
            sub_category_id=sub_category_id,
            type=slideshow_type,
        )
        return ArtSlideshowStatus.from_raw(raw)

    async def update_ambient_frame(
        self, type: str, wallpaperid: str, *, timeout: float | None = None
    ) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request("update_ambient_frame", timeout=timeout, type=type, wallpaperid=wallpaperid)
        )

    async def update_ambient_setting(
        self,
        *,
        brightness: Any = None,
        colortone: Any = None,
        saturation: Any = None,
        color_r: Any = None,
        color_g: Any = None,
        color_b: Any = None,
        auto_brightness: Any = None,
        timeout: float | None = None,
    ) -> ArtStatResponse:
        allowed = {
            "brightness": brightness,
            "colortone": colortone,
            "saturation": saturation,
            "color_r": color_r,
            "color_g": color_g,
            "color_b": color_b,
            "auto_brightness": auto_brightness,
        }
        params = {key: value for key, value in allowed.items() if value is not None}
        if not params:
            raise ValueError("at least one ambient setting is required")
        return ArtStatResponse.from_raw(
            await self.request("update_ambient_setting", timeout=timeout, **params)
        )

    async def update_ambient_wallpaper(self, type: str, wallpaperid: str, **params: Any) -> ArtStatResponse:
        return ArtStatResponse.from_raw(
            await self.request("update_ambient_wallpaper", type=type, wallpaperid=wallpaperid, **params)
        )

    async def update_template_config(
        self,
        template_app_id: str,
        template_config_id: str,
        *,
        content_info: Any = None,
        timeout: float | None = None,
    ) -> ArtStatResponse:
        params: dict[str, Any] = {
            "template_app_id": template_app_id,
            "template_config_id": template_config_id,
        }
        if content_info is not None:
            params["content_info"] = content_info
        return ArtStatResponse.from_raw(
            await self.request("update_template_config", timeout=timeout, **params)
        )

    async def close(self) -> None:
        self._disconnect()
        await self._event_tasks.close()
        await self.channel.close()
