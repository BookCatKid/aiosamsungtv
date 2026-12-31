"""MobileBFF websocket channel (port 8002, no token required).

The TV runs its MobileBFF app behind the channel ``com.samsung.tv.mobilebff``.
Requests are sent as ``ms.channel.emit`` events carrying a JSON envelope, and
replies come back on the same event. The base MSF methods
(``ms.application.get|start|stop``) work on this channel too.
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from ._channel import close_socket, open_channel
from ._listeners import ListenerTasks
from .events import NotifyUpdate, ServiceStatusChanged, SettingUpdate, VconfUpdate
from .exceptions import MobileBFFError, ProtocolError, TVConnectionError
from .models import (
    AppInfo,
    FunctionSection,
    FunctionTile,
    Icon,
    MultiviewTile,
    PowerConsumption,
    PreviewSection,
    PreviewTile,
    SettingLayer,
    SettingsSnapshot,
    Source,
    Tile,
)

LOGGER = logging.getLogger(__name__)

BFF_CHANNEL = "com.samsung.tv.mobilebff"
BFF_EVENT = "/sec/tv/appdata/mobilebff"
_SUCCESS_CODES = (None, 0, "0", 100, "100", 200, "200")


EventCallback = Callable[[str, Mapping[str, Any]], Awaitable[None] | None]
MobileBFFEvent = ServiceStatusChanged | NotifyUpdate | SettingUpdate | VconfUpdate
TypedEventCallback = Callable[[MobileBFFEvent], Awaitable[None] | None]

_BFF_READ_HANDLERS = frozenset(
    {
        "get.apptiles",
        "get.icon",
        "get.recent.apptiles",
        "get.recommended.apptiles",
        "get.apptile.previews",
        "get.apptile.functions",
        "get.extsources",
        "get.system.info.bool",
        "get.system.info.int",
        "get.system.info.string",
        "get.system.info.values",
        "get.systemInfo.getValue.bool",
        "get.systemInfo.getValue.int",
        "get.systemInfo.getValue.string",
        "get.RotatorSupport",
        "get.aitech.enable",
        "get.aitech.support",
        "get.dataForAmbient",
        "get.dataForAmbient.Apps",
        "get.gamepad.support",
        "get.multiview.saved.tiles",
        "get.settings.data",
        "request.isAppInstalled",
        "request.vconf.info.bool",
        "request.vconf.info.int",
        "request.vconf.info.string",
    }
)


def _is_control_write(event_id: str) -> bool:
    return event_id == "request.files" or event_id.startswith(("launch.", "set.", "req_launch."))


class _PriorityLock:
    """Async lock where lower priority numbers acquire first."""

    def __init__(self) -> None:
        self._locked = False
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []
        self._sequence = itertools.count()

    async def acquire(self, priority: int) -> None:
        if not self._locked:
            self._locked = True
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiters, (priority, next(self._sequence), future))
        try:
            await future
        except BaseException:
            if future.done() and not future.cancelled():
                self._grant_next()
            raise

    def release(self) -> None:
        self._grant_next()

    def _grant_next(self) -> None:
        while self._waiters:
            _, _, future = heapq.heappop(self._waiters)
            if future.cancelled():
                continue
            if not future.done():
                future.set_result(None)
                return
        self._locked = False


def _error_code(reply: Mapping[str, Any]) -> object:
    error = reply.get("error")
    if isinstance(error, Mapping):
        return error.get("code")
    return None


def _parse_app_reply(reply: Mapping[str, Any], app_id: str) -> AppInfo | None:
    result = reply.get("result")
    if isinstance(result, Mapping):
        return AppInfo.from_raw(result, app_id=app_id)
    if str(_error_code(reply)) == "404":
        return None
    raise MobileBFFError(f"ms.application.get({app_id}) failed: {reply.get('error') or reply!r}")


def _response_bool(raw: Any, *fields: str) -> bool | None:
    """Read a state field. A successful request alone says nothing about state."""
    if isinstance(raw, Mapping):
        raw = next((raw[key] for key in (*fields, "value", "result") if key in raw), None)
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        match raw.strip().lower():
            case "true" | "yes" | "y" | "1" | "on" | "enable" | "enabled":
                return True
            case "false" | "no" | "n" | "0" | "off" | "disable" | "disabled":
                return False
    return None


class MobileBFF:
    """Persistent, multiplexed MobileBFF channel."""

    def __init__(
        self,
        host: str,
        *,
        name: str = "aiosamsungtv",
        port: int = 8002,
        alternate_ports: Iterable[int] | None = None,
        on_port: Callable[[int], None] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        if alternate_ports is None:
            alternate_ports = (8001,) if port == 8002 else ()
        self.ports = tuple(dict.fromkeys((port, *alternate_ports)))
        self.on_port = on_port
        self.timeout = timeout
        self.name = name
        self._ws: ClientConnection | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)
        self._generation = 0
        self._active_seq: str | None = None
        self._vconf_key: str | None = None
        self._connect_lock = asyncio.Lock()
        self._bff_gate = _PriorityLock()
        self._inflight_reads: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._closing = False
        self._event_listeners: list[EventCallback] = []
        self._typed_event_listeners: list[TypedEventCallback] = []
        self._event_tasks = ListenerTasks()
        self.service_status: str | None = None
        self.settings_snapshot: SettingsSnapshot | None = None
        self._has_full_settings = False
        self.last_setting_update: SettingUpdate | None = None
        self.vconf_values: dict[str, object] = {}

    def add_event_listener(self, callback: EventCallback) -> None:
        """Register a callback for unsolicited channel messages."""

        if callback not in self._event_listeners:
            self._event_listeners.append(callback)

    def remove_event_listener(self, callback: EventCallback) -> None:
        """Remove a callback registered with :meth:`add_event_listener`."""

        with contextlib.suppress(ValueError):
            self._event_listeners.remove(callback)

    def add_typed_event_listener(self, callback: TypedEventCallback) -> None:
        """Register a listener for typed MobileBFF broadcast models."""

        if callback not in self._typed_event_listeners:
            self._typed_event_listeners.append(callback)

    def remove_typed_event_listener(self, callback: TypedEventCallback) -> None:
        with contextlib.suppress(ValueError):
            self._typed_event_listeners.remove(callback)

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._reader_task is not None and not self._reader_task.done()

    async def __aenter__(self) -> MobileBFF:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open the channel unless a concurrent close invalidates this attempt."""
        generation = self._generation
        async with self._connect_lock:
            if generation != self._generation:
                raise TVConnectionError("Channel closed while waiting to connect")
            if self.connected:
                return
            ws, port = await open_channel(
                self.host,
                BFF_CHANNEL,
                self.name,
                self.port,
                self.ports,
                self.timeout,
                secure_custom_port=True,
                accept_ready=False,
            )
            try:
                if generation != self._generation:
                    raise TVConnectionError("Channel closed during handshake")
                if port != self.port and self.on_port is not None:
                    self.on_port(port)
            except BaseException:
                await close_socket(ws)
                raise
            self.port = port
            self._closing = False
            self.service_status = None
            self._ws = ws
            self._reader_task = asyncio.create_task(self._reader(ws), name=f"aiosamsungtv-{BFF_CHANNEL}")

    async def _reader(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    LOGGER.debug("ignoring non-JSON MobileBFF frame: %r", raw)
                    continue
                if isinstance(message, dict):
                    self._dispatch(message)
        except ConnectionClosed:
            pass
        except Exception:
            LOGGER.debug("MobileBFF reader stopped unexpectedly", exc_info=True)
        finally:
            if self._ws is ws:
                self._ws = None
                if not self._closing:
                    self._fail_pending(TVConnectionError("MobileBFF connection closed", ambiguous=True))
                self._clear_state()
                await close_socket(ws)

    def _clear_state(self) -> None:
        self.service_status = None
        self.settings_snapshot = None
        self._has_full_settings = False
        self.last_setting_update = None
        self.vconf_values.clear()

    def _dispatch(self, message: dict[str, Any]) -> None:
        if message.get("event") != BFF_EVENT:
            self._resolve(message.get("id"), message)
            return
        data = message.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return
        if not isinstance(data, dict) or not isinstance(handler := data.get("id"), str):
            return

        # Notifications identify their topic, independently of request sequence.
        if handler in {"notify.service.status", "notify.update", "event.setting.update"}:
            self._notify_unsolicited(handler, data)
            if handler == "notify.service.status":
                self._resolve("ask.service.status", data)
            return

        seq = data.get("seqId")
        response = data.get("response")
        if handler.startswith("request.vconf.info.") and isinstance(response, Mapping):
            if seq in (None, 0, "0"):
                self._notify_unsolicited(handler, data)
                if self._vconf_key is not None and response.get("key") == self._vconf_key:
                    self._resolve(handler, data)
                return
            if "key" in response and response["key"] != self._vconf_key:
                return

        if handler not in self._pending:
            if seq in (None, 0, "0"):
                self._notify_unsolicited(handler, data)
            return
        if seq is not None and str(seq) != self._active_seq:
            return
        if handler == "get.settings.data" and data.get("statusCode") in _SUCCESS_CODES:
            try:
                self._save_settings(response)
            except ProtocolError as exc:
                future = self._pending.pop(handler)
                if not future.done():
                    future.set_exception(exc)
                return
        self._resolve(handler, data)

    def _emit_typed_event(self, event: MobileBFFEvent) -> None:
        self._event_tasks.emit(self._typed_event_listeners, event)

    def _notify_unsolicited(self, event_id: str | None, data: dict[str, Any]) -> None:
        response = data.get("response")
        if event_id == "notify.service.status":
            status_value = response.get("status") if isinstance(response, Mapping) else None
            status = str(status_value) if status_value is not None else None
            self.service_status = status
            self._emit_typed_event(ServiceStatusChanged(status=status))
        elif event_id == "notify.update":
            if isinstance(response, Mapping) and response.get("reqMessage") is not None:
                target = str(response["reqMessage"])
                if target == "get.settings.data":
                    self._has_full_settings = False
                self._emit_typed_event(NotifyUpdate(req_message=target))
        elif event_id == "event.setting.update":
            raw_layers = response.get("updateElement") if isinstance(response, Mapping) else None
            if isinstance(raw_layers, Mapping):
                raw_layers = [raw_layers]
            if isinstance(raw_layers, list):
                layers = tuple(
                    SettingLayer.from_raw(item) for item in raw_layers if isinstance(item, Mapping)
                )
                event = SettingUpdate(layers=layers)
                self.last_setting_update = event
                if self.settings_snapshot is None:
                    self.settings_snapshot = SettingsSnapshot(layers)
                else:
                    self.settings_snapshot = self.settings_snapshot.merge(layers)
                self._emit_typed_event(event)
        elif event_id == "get.settings.data":
            with contextlib.suppress(ProtocolError):
                self._save_settings(response)
        elif (
            event_id
            in {
                "request.vconf.info.bool",
                "request.vconf.info.int",
                "request.vconf.info.string",
            }
            and isinstance(response, Mapping)
            and response.get("key") is not None
        ):
            key = str(response["key"])
            value = response.get("value")
            kind = event_id.rsplit(".", 1)[-1]
            self.vconf_values[key] = value
            self._emit_typed_event(VconfUpdate(key=key, value=value, kind=kind))
        self._event_tasks.emit(self._event_listeners, event_id or "", data)

    def _resolve(self, request_id: object, value: Any) -> None:
        if request_id is None:
            return
        future = self._pending.pop(str(request_id), None)
        if future is not None and not future.done():
            future.set_result(value)

    def _fail_pending(self, error: Exception) -> None:
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(error)

    def _new_id(self) -> str:
        return f"stl-{next(self._ids)}"

    async def _send(self, message: Mapping[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise TVConnectionError("MobileBFF is not connected")
        try:
            await ws.send(json.dumps(message))
        except (ConnectionClosed, OSError) as exc:
            raise TVConnectionError("MobileBFF connection lost while sending", ambiguous=True) from exc

    def _read_key(self, event_id: str, params: Mapping[str, Any]) -> tuple[str, str] | None:
        if event_id not in _BFF_READ_HANDLERS:
            return None
        try:
            encoded = json.dumps(dict(params), sort_keys=True, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return None
        return event_id, encoded

    def _discard_read(self, key: tuple[str, str], task: asyncio.Task[Any]) -> None:
        if self._inflight_reads.get(key) is task:
            del self._inflight_reads[key]
        if not task.cancelled():
            task.exception()

    async def _request_bff(
        self,
        event_id: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        request_params = dict(params or {})
        key = self._read_key(event_id, request_params)
        if key is not None:
            task = self._inflight_reads.get(key)
            if task is None or task.done():
                task = asyncio.create_task(self._request_bff_once(event_id, request_params, timeout=timeout))
                self._inflight_reads[key] = task
                task.add_done_callback(lambda done, read_key=key: self._discard_read(read_key, done))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                if task.cancelled() and not asyncio.current_task().cancelling():
                    raise TVConnectionError("MobileBFF read interrupted by close") from None
                raise
        return await self._request_bff_once(event_id, request_params, timeout=timeout)

    async def _request_bff_once(
        self,
        event_id: str,
        params: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> Any:
        # MobileBFF dispatches by the JSON ``id`` field (Ninject named binding),
        # so the id must be the handler name and concurrent BFF calls must be
        # serialized. Control writes take priority over polling reads.
        priority = 0 if _is_control_write(event_id) else 1
        generation = self._generation
        await self._bff_gate.acquire(priority)
        try:
            if generation != self._generation:
                raise TVConnectionError("MobileBFF closed while request was queued")
            await self.connect()
            future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            seq = str(next(self._seq))
            payload = json.dumps(
                {
                    "version": "0.2",
                    "id": event_id,
                    "seqId": seq,
                    "params": params,
                }
            )
            message = {
                "method": "ms.channel.emit",
                "params": {"event": BFF_EVENT, "to": "host", "data": payload},
            }
            self._pending[event_id] = future
            self._active_seq = seq
            if event_id.startswith("request.vconf.info."):
                self._vconf_key = params.get("key")
            try:
                await self._send(message)
                data = await asyncio.wait_for(future, self.timeout if timeout is None else timeout)
            except TimeoutError as exc:
                raise MobileBFFError(
                    f"{event_id} timed out after {timeout or self.timeout}s", ambiguous=True
                ) from exc
            finally:
                self._pending.pop(event_id, None)
                if future.done() and not future.cancelled():
                    future.exception()
                self._active_seq = None
                self._vconf_key = None
        finally:
            self._bff_gate.release()
        if not isinstance(data, dict):
            raise ProtocolError(f"{event_id} returned an unexpected payload")
        status = data.get("statusCode")
        # MobileBFF.Gateway sets StatusCode = "100" on every successful handler
        # response; unsolicited notify.service.status uses null.
        if status not in _SUCCESS_CODES:
            raise MobileBFFError(f"{event_id} returned status {status!r}")
        return data.get("response")

    async def _request_method(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        await self.connect()
        request_id = self._new_id()
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        message = {"method": method, "id": request_id, "params": dict(params or {})}
        try:
            await self._send(message)
            reply = await asyncio.wait_for(future, self.timeout if timeout is None else timeout)
        except TimeoutError as exc:
            raise MobileBFFError(
                f"{method} timed out after {timeout or self.timeout}s", ambiguous=True
            ) from exc
        finally:
            self._pending.pop(request_id, None)
            if future.done() and not future.cancelled():
                future.exception()
        if not isinstance(reply, dict):
            raise ProtocolError(f"{method} returned an unexpected reply")
        return reply

    async def call(self, handler: str, *, timeout: float | None = None, **params: Any) -> Any:
        """Call any registered MobileBFF handler with raw params (escape hatch)."""

        return await self._request_bff(handler, params, timeout=timeout)

    async def tiles(self, *, timeout: float | None = None) -> list[Tile]:
        """Return the home-screen tiles (``get.apptiles``)."""

        raw = await self._request_bff("get.apptiles", {}, timeout=timeout)
        if not isinstance(raw, list):
            return []
        return [Tile.from_raw(item) for item in raw if isinstance(item, Mapping)]

    async def sources(self, *, timeout: float | None = None) -> list[Source]:
        """Return source tiles (``get.extsources``)."""

        # Concurrent clients can catch the TV rebuilding its shared tile list.
        # A foreground app clears currentSource, but still returns the tiles.
        deadline = asyncio.get_running_loop().time() + (self.timeout if timeout is None else timeout)
        for _ in range(2):
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            raw = await self._request_bff("get.extsources", {}, timeout=remaining)
            if not isinstance(raw, list):
                raise ProtocolError("get.extsources did not return a list")
            rows = [
                Source.from_raw(item) for item in raw if isinstance(item, Mapping) and item.get("sourceId")
            ]
            if rows:
                return rows
        raise MobileBFFError("get.extsources returned no source tiles twice")

    async def current_source(self, *, timeout: float | None = None) -> Source | None:
        """Return the source tile marked ``currentSource == "True"``.

        Returns ``None`` while an app is in the foreground or when the TV
        reports no current source.
        """

        for source in await self.sources(timeout=timeout):
            if source.current:
                return source
        return None

    async def recent_tiles(self, *, timeout: float | None = None) -> list[Tile]:
        """Return recent app tiles (``get.recent.apptiles``)."""

        return await self._tiles("get.recent.apptiles", timeout=timeout)

    async def recommended_tiles(self, *, timeout: float | None = None) -> list[Tile]:
        """Return recommended app tiles (``get.recommended.apptiles``)."""

        return await self._tiles("get.recommended.apptiles", timeout=timeout)

    async def _tiles(self, handler: str, *, timeout: float | None = None) -> list[Tile]:
        raw = await self._request_bff(handler, {}, timeout=timeout)
        if not isinstance(raw, list):
            return []
        return [Tile.from_raw(item) for item in raw if isinstance(item, Mapping)]

    async def app_tile_functions(
        self, request_id: str, *, timeout: float | None = None
    ) -> list[dict[str, Any]]:
        """Return function sections for an app tile (``get.apptile.functions``)."""

        raw = await self._request_bff("get.apptile.functions", {"requestId": request_id}, timeout=timeout)
        if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
            raise ProtocolError("get.apptile.functions did not return a list of objects")
        return [dict(item) for item in raw]

    async def app_tile_previews(
        self, request_id: str, *, timeout: float | None = None
    ) -> list[dict[str, Any]]:
        """Return preview sections for an app tile (``get.apptile.previews``)."""

        raw = await self._request_bff("get.apptile.previews", {"requestId": request_id}, timeout=timeout)
        if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
            raise ProtocolError("get.apptile.previews did not return a list of objects")
        return [dict(item) for item in raw]

    async def function_sections(
        self, request_id: str, *, timeout: float | None = None
    ) -> list[FunctionSection]:
        """Read typed app function sections and preserve their wire metadata."""
        return [
            FunctionSection.from_raw(item)
            for item in await self.app_tile_functions(request_id, timeout=timeout)
        ]

    async def preview_sections(
        self, request_id: str, *, timeout: float | None = None
    ) -> list[PreviewSection]:
        """Read typed app preview sections and preserve their wire metadata."""
        return [
            PreviewSection.from_raw(item)
            for item in await self.app_tile_previews(request_id, timeout=timeout)
        ]

    async def icon(self, path: str, *, timeout: float | None = None) -> Icon | None:
        """Fetch an icon resource as base64 (``get.icon``)."""

        raw = await self._request_bff("get.icon", {"requestId": path}, timeout=timeout)
        if not isinstance(raw, Mapping):
            return None
        return Icon(
            request_id=str(raw.get("requestId") or path),
            base64=str(raw.get("base64") or ""),
        )

    async def _launch_tile(self, handler: str, request_id: str, timeout: float | None) -> bool:
        raw = await self._request_bff(handler, {"requestId": request_id}, timeout=timeout)
        return isinstance(raw, Mapping) and raw.get("status") == "ok"

    async def launch_app_tile(self, request_id: str, *, timeout: float | None = None) -> bool:
        """Launch an app tile by full tile id (``launch.app``), e.g. ``d/webapp@3201907018807``."""

        return await self._launch_tile("launch.app", request_id, timeout)

    async def launch_ext_source(self, request_id: str, *, timeout: float | None = None) -> bool:
        """Switch to a source tile by full tile id (``launch.extsource``).

        Example: ``s/source.layer.hdmi@HDMI1``.
        """

        return await self._launch_tile("launch.extsource", request_id, timeout)

    async def launch_preview(self, request_id: str | PreviewTile, *, timeout: float | None = None) -> bool:
        """Launch a preview tile by id (``launch.preview``)."""

        target = request_id.id if isinstance(request_id, PreviewTile) else request_id
        if not target:
            raise ValueError("Preview tile has no ID")
        return await self._launch_tile("launch.preview", target, timeout)

    async def launch_function(self, request_id: str | FunctionTile, *, timeout: float | None = None) -> bool:
        """Launch a function tile by id (``launch.function``)."""

        target = request_id.id if isinstance(request_id, FunctionTile) else request_id
        if not target:
            raise ValueError("Function tile has no ID")
        return await self._launch_tile("launch.function", target, timeout)

    async def request_files(
        self,
        content_info: str,
        file_list: list[dict[str, Any]] | str,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Run the MobileBFF ``request.files`` handler.

        ``content_info`` is passed through; ``file_list`` is JSON-encoded unless
        it is already a string. The response is the parsed JSON returned by the
        handler (shape is firmware-defined).
        """

        encoded = file_list if isinstance(file_list, str) else json.dumps(file_list)
        raw = await self._request_bff(
            "request.files", {"content_info": content_info, "fileList": encoded}, timeout=timeout
        )
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except ValueError:
                return raw
        return raw

    async def _system_info(self, handler: str, key: str, timeout: float | None) -> Any:
        raw = await self._request_bff(handler, {"key": key}, timeout=timeout)
        return raw.get("value") if isinstance(raw, Mapping) else None

    async def system_info_bool(self, key: str, *, timeout: float | None = None) -> bool | None:
        """Read a boolean system-info key (``get.system.info.bool``)."""

        value = await self._system_info("get.system.info.bool", key, timeout)
        return _response_bool(value)

    async def system_info_int(self, key: str, *, timeout: float | None = None) -> int | None:
        """Read an integer system-info key (``get.system.info.int``)."""

        value = await self._system_info("get.system.info.int", key, timeout)
        return None if value is None else int(value)

    async def system_info_string(self, key: str, *, timeout: float | None = None) -> str | None:
        """Read a string system-info key (``get.system.info.string``)."""

        value = await self._system_info("get.system.info.string", key, timeout)
        return None if value is None else str(value)

    async def set_lux_value(self, value: Any, *, timeout: float | None = None) -> bool:
        """Send ``set.lux.value`` (ambient-light related; returns ``status == "ok"``)."""

        raw = await self._request_bff("set.lux.value", {"value": value}, timeout=timeout)
        return isinstance(raw, Mapping) and raw.get("status") == "ok"

    async def ask_service_status(self, *, timeout: float | None = None) -> Any:
        """Ask MobileBFF to broadcast ``notify.service.status``."""

        return await self._request_bff("ask.service.status", {}, timeout=timeout)

    async def rotator_supported(self, *, timeout: float | None = None) -> bool | None:
        raw = await self._request_bff("get.RotatorSupport", timeout=timeout)
        return _response_bool(raw, "supported")

    async def aitech_enabled(self, *, timeout: float | None = None) -> bool | None:
        raw = await self._request_bff("get.aitech.enable", timeout=timeout)
        return _response_bool(raw, "enabled", "enable")

    async def aitech_supported(self, *, timeout: float | None = None) -> bool | None:
        raw = await self._request_bff("get.aitech.support", timeout=timeout)
        return _response_bool(raw, "supported", "enabled")

    async def gamepad_supported(self, *, timeout: float | None = None) -> bool | None:
        raw = await self._request_bff("get.gamepad.support", timeout=timeout)
        return _response_bool(raw, "supported")

    async def is_app_installed(self, request_id: str, *, timeout: float | None = None) -> bool | None:
        raw = await self._request_bff("request.isAppInstalled", {"requestId": request_id}, timeout=timeout)
        return _response_bool(raw, "installed")

    async def multiview_saved_modes(self, *, timeout: float | None = None) -> tuple[MultiviewTile, ...]:
        raw = await self._request_bff("get.multiview.saved.tiles", timeout=timeout)
        if isinstance(raw, Mapping):
            raw = raw.get("tiles") or raw.get("modes")
        if not isinstance(raw, list):
            return ()
        return tuple(MultiviewTile.from_raw(item) for item in raw if isinstance(item, Mapping))

    async def set_aitech_enabled(self, enabled: bool, *, timeout: float | None = None) -> bool:
        raw = await self._request_bff("set.aitech.enable", {"value": enabled}, timeout=timeout)
        return isinstance(raw, Mapping) and raw.get("status") == "ok"

    async def data_for_ambient(self, target_pkg_id: str, *, timeout: float | None = None) -> Any:
        return await self._request_bff("get.dataForAmbient", {"targetPkgId": target_pkg_id}, timeout=timeout)

    async def data_for_ambient_apps(
        self,
        entry_count: int,
        key_names: Any,
        *,
        timeout: float | None = None,
    ) -> Any:
        return await self._request_bff(
            "get.dataForAmbient.Apps",
            {"entry_count": entry_count, "key_names": key_names},
            timeout=timeout,
        )

    def _save_settings(self, raw: Any) -> None:
        self.settings_snapshot = SettingsSnapshot.from_raw(raw)
        self._has_full_settings = True

    async def get_settings(self, *, refresh: bool = False, timeout: float | None = None) -> SettingsSnapshot:
        """Return parsed quick-setting layers, caching the last full read."""

        if self._has_full_settings and self.settings_snapshot is not None and not refresh:
            return self.settings_snapshot
        # Only the reader updates the snapshot. A newer delta may already have arrived.
        await self._request_bff("get.settings.data", timeout=timeout)
        if self.settings_snapshot is None:
            raise TVConnectionError("Settings channel closed before the reply could be read")
        return self.settings_snapshot

    async def apply_setting(
        self, setting_id: str, title: str, sub_title: str = "", *, timeout: float | None = None
    ) -> bool:
        self._has_full_settings = False
        raw = await self._request_bff(
            "set.settings.data",
            {"id": setting_id, "title": title, "subTitle": sub_title},
            timeout=timeout,
        )

        return isinstance(raw, Mapping) and raw.get("status") == "ok"

    async def launch_app_for_ambient(
        self, target_app_id: str, action_play_url: str = "", *, timeout: float | None = None
    ) -> Any:
        return await self._request_bff(
            "launch.appForAmbient",
            {"targetAppId": target_app_id, "action_play_url": action_play_url},
            timeout=timeout,
        )

    async def launch_multiview_tile(self, request_id: str, *, timeout: float | None = None) -> bool:
        return await self._launch_tile("launch.multiview.tile", request_id, timeout)

    async def request_launch_gamepad_support(
        self, action: str, aeskey: str, *, timeout: float | None = None
    ) -> Any:
        return await self._request_bff(
            "req_launch.gamepad.support",
            {"action": action, "aeskey": aeskey},
            timeout=timeout,
        )

    async def system_info_values(
        self, entry_count: int, key_names: Any, *, timeout: float | None = None
    ) -> Any:
        return await self._request_bff(
            "get.system.info.values",
            {"entry_count": entry_count, "key_names": key_names},
            timeout=timeout,
        )

    async def system_info_numbered_bool(self, key: str, *, timeout: float | None = None) -> bool | None:
        value = await self._system_info("get.systemInfo.getValue.bool", key, timeout)
        return _response_bool(value)

    async def system_info_numbered_int(self, key: str, *, timeout: float | None = None) -> int | None:
        value = await self._system_info("get.systemInfo.getValue.int", key, timeout)
        return None if value is None else int(value)

    async def system_info_numbered_string(self, key: str, *, timeout: float | None = None) -> str | None:
        value = await self._system_info("get.systemInfo.getValue.string", key, timeout)
        return None if value is None else str(value)

    async def _vconf_info(self, kind: str, key: str, *, timeout: float | None = None) -> Any:
        raw = await self._request_bff(f"request.vconf.info.{kind}", {"key": key}, timeout=timeout)
        value = raw.get("value") if isinstance(raw, Mapping) and "value" in raw else raw
        self.vconf_values[key] = value
        return value

    async def vconf_bool(self, key: str, *, timeout: float | None = None) -> bool | None:
        value = await self._vconf_info("bool", key, timeout=timeout)
        return _response_bool(value)

    async def vconf_int(self, key: str, *, timeout: float | None = None) -> int | None:
        value = await self._vconf_info("int", key, timeout=timeout)
        return None if value is None else int(value)

    async def vconf_string(self, key: str, *, timeout: float | None = None) -> str | None:
        value = await self._vconf_info("string", key, timeout=timeout)
        return None if value is None else str(value)

    async def power_consumption(self, *, timeout: float | None = None) -> PowerConsumption | None:
        """Read local vconf power/display model inputs (APL, TEMP, LUXL)."""

        raw = await self.vconf_string("memory/ave/powerconsumption", timeout=timeout)
        return PowerConsumption.from_raw(raw) if raw is not None else None

    async def app_get(self, app_id: str, *, timeout: float | None = None) -> AppInfo | None:
        """Return status for one app, or ``None`` if the TV returns 404."""

        reply = await self._request_method("ms.application.get", {"id": app_id}, timeout=timeout)
        return _parse_app_reply(reply, app_id)

    async def app_get_many(
        self,
        app_ids: Iterable[str],
        *,
        timeout: float = 5.0,
    ) -> dict[str, AppInfo | None]:
        """Query many app IDs in one pipelined burst.

        Returns a mapping for every ID that answered: installed apps map to
        :class:`AppInfo`, unknown IDs map to ``None``. IDs that did not answer
        before ``timeout`` are omitted.
        """

        ids = list(dict.fromkeys(app_ids))
        if not ids:
            return {}
        await self.connect()
        loop = asyncio.get_running_loop()
        futures: dict[str, tuple[str, asyncio.Future[Any]]] = {}
        try:
            for app_id in ids:
                request_id = self._new_id()
                future: asyncio.Future[Any] = loop.create_future()
                self._pending[request_id] = future
                futures[app_id] = (request_id, future)
                await self._send({"method": "ms.application.get", "id": request_id, "params": {"id": app_id}})
            done, _ = await asyncio.wait([future for _, future in futures.values()], timeout=timeout)
        finally:
            for request_id, future in futures.values():
                self._pending.pop(request_id, None)
                if not future.done():
                    future.cancel()
                elif not future.cancelled():
                    future.exception()  # Consume errors even if sending the batch failed.
        results: dict[str, AppInfo | None] = {}
        for app_id, (_, future) in futures.items():
            if future not in done or future.cancelled():
                continue
            exc = future.exception()
            if exc is not None:
                LOGGER.debug("ms.application.get(%s) failed: %s", app_id, exc)
                continue
            reply = future.result()
            if not isinstance(reply, Mapping):
                continue
            try:
                results[app_id] = _parse_app_reply(reply, app_id)
            except MobileBFFError as error:
                LOGGER.debug("ms.application.get(%s) error: %s", app_id, error)
        if not results:
            raise MobileBFFError("No app status replies received")
        return results

    async def app_start(self, app_id: str, *, timeout: float | None = None) -> None:
        """Launch an app (``ms.application.start``)."""

        reply = await self._request_method("ms.application.start", {"id": app_id}, timeout=timeout)
        if reply.get("error") is not None or reply.get("result") is not True:
            raise MobileBFFError(f"ms.application.start({app_id}) failed: {reply.get('error') or reply!r}")

    async def app_stop(self, app_id: str, *, timeout: float | None = None) -> None:
        """Stop an app (``ms.application.stop``)."""

        reply = await self._request_method("ms.application.stop", {"id": app_id}, timeout=timeout)
        if reply.get("error") is not None or reply.get("result") is not True:
            raise MobileBFFError(f"ms.application.stop({app_id}) failed: {reply.get('error') or reply!r}")

    async def close(self) -> None:
        """Close the websocket and fail any in-flight request."""

        self._generation += 1
        self._closing = True
        task, ws = self._reader_task, self._ws
        self._reader_task = None
        self._ws = None
        if ws is not None:
            await close_socket(ws)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._fail_pending(TVConnectionError("MobileBFF connection closed", ambiguous=True))
        reads = tuple(self._inflight_reads.values())
        self._inflight_reads.clear()
        for read in reads:
            if not read.done():
                read.cancel()
        if reads:
            await asyncio.gather(*reads, return_exceptions=True)
        self._clear_state()
        await self._event_tasks.close()
