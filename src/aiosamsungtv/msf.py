"""Generic MSF WebSocket channel client for documented app channels."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from ._channel import close_socket, open_channel
from ._listeners import ListenerTasks
from .events import (
    MsfChannelLifecycle,
    MsfEdenUpdate,
    MsfEvent,
    MsfRemoteIme,
    MsfRemoteOverlay,
    MsfRemoteTouch,
    MsfVoiceEvent,
)
from .exceptions import AuthenticationError, ProtocolError, TVConnectionError
from .models import AppInfo, ImeState

LOGGER = logging.getLogger(__name__)

MSF_CHANNELS = (
    "samsung.remote.control",
    "samsung.gamepad.control",
    "samsung.default.media.player",
    "com.samsung.wallservice",
    "com.samsung.tv.ambient",
    "com.samsung.tv.ambient.contentapp",
    "com.samsung.tv.mobilebff",
    "com.samsung.edgeblending-service",
    "com.samsung.virtualmicservice",
    "com.samsung.art-app",
)
LIFECYCLE_EVENTS = frozenset(
    {
        "ms.channel.connect",
        "ms.channel.ready",
        "ms.channel.clientConnect",
        "ms.channel.clientDisconnect",
        "ms.channel.disconnect",
        "ms.channel.timeOut",
        "ms.channel.unauthorized",
        "ms.error",
    }
)
EventCallback = Callable[[str, Mapping[str, Any]], Awaitable[None] | None]
TypedMsfCallback = Callable[[MsfEvent], Awaitable[None] | None]


def _payload(response: Mapping[str, Any]) -> Mapping[str, Any]:
    payload: Any = response.get("data", response)
    for _ in range(3):
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                return {"value": payload}
        elif isinstance(payload, Mapping) and "data" in payload:
            payload = payload["data"]
        else:
            break
    return payload if isinstance(payload, Mapping) else {}


def _typed_msf_event(event: str, message: Mapping[str, Any]) -> MsfEvent:
    payload = _payload(message)
    data = message.get("data")
    if event in LIFECYCLE_EVENTS:
        attributes = payload.get("attributes")
        client_id = payload.get("id")
        return MsfChannelLifecycle(
            name=event,
            raw=message,
            client_id=str(client_id)
            if client_id is not None
            else (
                str(attributes.get("id"))
                if isinstance(attributes, Mapping) and attributes.get("id")
                else None
            ),
        )
    if event == "ms.remote.touchEnable":
        return MsfRemoteTouch(name=event, raw=message, available=True)
    if event == "ms.remote.touchDisable":
        return MsfRemoteTouch(name=event, raw=message, available=False)
    if event in {"ms.remote.imeStart", "ms.remote.imeUpdate", "ms.remote.imeDone", "ms.remote.imeEnd"}:
        input_type = payload.get("imeStatus")
        limit = payload.get("entrylimit")
        state = ImeState(
            active=event in {"ms.remote.imeStart", "ms.remote.imeUpdate"},
            input_type=str(input_type) if input_type else None,
            text=str(payload.get("imeText") or ""),
            entry_limit=int(limit)
            if isinstance(limit, (int, float, str)) and str(limit).lstrip("-").isdigit()
            else None,
        )
        done = None
        if event == "ms.remote.imeDone":
            value = payload.get("value", payload.get("data"))
            if isinstance(value, bool):
                done = value
            elif isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"enable", "enabled", "true", "on"}:
                    done = True
                elif lowered in {"disable", "disabled", "false", "off"}:
                    done = False
        return MsfRemoteIme(name=event, raw=message, state=state, done_enabled=done)
    if event in {"ms.remote.mbrlayout", "ms.remote.numberpad"}:
        return MsfRemoteOverlay(name=event, raw=message, data=data)
    if event.startswith("ms.voiceApp."):
        return MsfVoiceEvent(name=event, raw=message, state=event.rsplit(".", 1)[-1])
    if event == "ed.edenTV.update":
        return MsfEdenUpdate(name=event, raw=message, data=data)
    return MsfEvent(name=event, raw=message)


class MsfChannel:
    """One MSF WebSocket channel without automatic token authentication."""

    def __init__(
        self,
        host: str,
        channel: str,
        *,
        port: int = 8002,
        alternate_ports: Iterable[int] = (8001,),
        name: str | None = None,
        timeout: float = 10.0,
        on_port: Callable[[int], None] | None = None,
    ) -> None:
        self.host = host
        self.channel = channel
        self.port = port
        self.ports = tuple(dict.fromkeys((port, *alternate_ports)))
        self.name = name
        self.timeout = timeout
        self.on_port = on_port
        self._ws: ClientConnection | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._generation = 0
        self._connect_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._ids = itertools.count(1)
        self._listeners: list[EventCallback] = []
        self._typed_listeners: list[TypedMsfCallback] = []
        self._event_tasks = ListenerTasks()
        self._closing = False
        self._disconnect_listeners: list[Callable[[], None]] = []

    def add_disconnect_listener(self, callback: Callable[[], None]) -> None:
        if callback not in self._disconnect_listeners:
            self._disconnect_listeners.append(callback)

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._reader_task is not None and not self._reader_task.done()

    def add_event_listener(self, callback: EventCallback) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_event_listener(self, callback: EventCallback) -> None:
        with contextlib.suppress(ValueError):
            self._listeners.remove(callback)

    def add_typed_event_listener(self, callback: TypedMsfCallback) -> None:
        if callback not in self._typed_listeners:
            self._typed_listeners.append(callback)

    def remove_typed_event_listener(self, callback: TypedMsfCallback) -> None:
        with contextlib.suppress(ValueError):
            self._typed_listeners.remove(callback)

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
                self.channel,
                self.name,
                self.port,
                self.ports,
                self.timeout,
                secure_custom_port=False,
                accept_ready=True,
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
            self._ws = ws
            self._reader_task = asyncio.create_task(self._reader(ws), name=f"aiosamsungtv-{self.channel}")

    async def _reader(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(message, dict):
                    continue
                await self._dispatch(message)
        except ConnectionClosed:
            pass
        except Exception:
            LOGGER.debug("MSF channel reader stopped", exc_info=True)
        finally:
            if self._ws is ws:
                self._ws = None
                if not self._closing:
                    self._fail_pending(
                        TVConnectionError(f"MSF channel {self.channel} closed", ambiguous=True)
                    )
                await close_socket(ws)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if request_id is not None and str(request_id) in self._pending:
            future = self._pending.pop(str(request_id))
            if not future.done():
                future.set_result(message)
            return
        event = message.get("event")
        if not isinstance(event, str):
            return
        typed_event = _typed_msf_event(event, message)
        self._event_tasks.emit(self._typed_listeners, typed_event)
        self._event_tasks.emit(self._listeners, event, message)

    def _fail_pending(self, error: Exception) -> None:
        self._event_tasks.emit(self._disconnect_listeners)
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(error)

    async def _send_raw(self, message: Mapping[str, Any]) -> None:
        await self.connect()
        ws = self._ws
        if ws is None:
            raise TVConnectionError("MSF channel closed before send")
        try:
            await ws.send(json.dumps(message))
        except (ConnectionClosed, OSError) as exc:
            # A key, launch or other side effect might already have happened.
            await close_socket(ws)
            raise TVConnectionError(
                f"MSF channel {self.channel} connection lost while sending", ambiguous=True
            ) from exc

    async def emit(self, event: str, data: Any = None, *, to: str | None = "host") -> None:
        """Send one generic ``ms.channel.emit`` event."""

        if not isinstance(event, str) or not event:
            raise ValueError("event must be a non-empty string")
        if event.startswith("ms."):
            raise ValueError("custom events beginning with ms. are rejected by the TV")
        params: dict[str, Any] = {"event": event}
        if to is not None:
            params["to"] = to
        if data is not None:
            params["data"] = data
        await self._send_raw({"method": "ms.channel.emit", "params": params})

    async def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a raw MSF method and wait for a matching reply id."""

        request_id = f"stl-{next(self._ids)}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[request_id] = future
        message = {"method": method, "id": request_id, "params": dict(params or {})}
        try:
            await self._send_raw(message)
            reply = await asyncio.wait_for(future, timeout=self.timeout if timeout is None else timeout)
        except TimeoutError as exc:
            raise TVConnectionError(f"{method} timed out", ambiguous=True) from exc
        finally:
            self._pending.pop(request_id, None)
            if future.done() and not future.cancelled():
                future.exception()
        if reply.get("event") in {"ms.channel.unauthorized", "ms.channel.timeOut"}:
            raise AuthenticationError(f"{method} rejected: {reply.get('event')}")
        error = reply.get("error")
        if method == "ms.application.get" and isinstance(error, Mapping) and str(error.get("code")) == "404":
            return reply
        if error is not None or reply.get("event") == "ms.error":
            raise ProtocolError(f"{method} failed: {error or reply.get('data')}")
        return reply

    async def _notify(self, method: str, params: Mapping[str, Any]) -> None:
        await self._send_raw({"method": method, "params": dict(params)})

    async def remote_control(self, type_of_remote: str, **fields: Any) -> None:
        """Send one ``ms.remote.control`` payload without waiting for a reply."""

        params = {"TypeOfRemote": type_of_remote, **fields}
        await self._notify("ms.remote.control", params)

    async def send_remote_key(self, key: str, *, cmd: str = "Click", option: str = "false") -> None:
        if cmd not in {"Click", "Press", "Release"}:
            raise ValueError("cmd must be Click, Press or Release")
        await self.remote_control("SendRemoteKey", Cmd=cmd, DataOfCmd=key, Option=option)

    async def send_input_string(self, text: str, *, end: bool = True) -> None:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        await self.remote_control("SendInputString", Cmd=encoded, DataOfCmd="base64")
        if end:
            await self.remote_control("SendInputEnd")

    async def send_input_end(self) -> None:
        await self.remote_control("SendInputEnd")

    async def mouse_move(self, x: int, y: int, *, time: str | int = "0") -> None:
        await self.remote_control(
            "ProcessMouseDevice",
            Cmd="Move",
            Position={"x": x, "y": y, "Time": time},
        )

    async def mouse_click(self, button: str = "left") -> None:
        commands = {
            "left": "LeftClick",
            "right": "RightClick",
            "left_press": "LeftPress",
            "left_release": "LeftRelease",
        }
        if button not in commands:
            raise ValueError("button must be left, right, left_press or left_release")
        await self.remote_control("ProcessMouseDevice", Cmd=commands[button])

    async def create_touch_device(self, **fields: Any) -> None:
        await self.remote_control("CreateTouchDevice", **fields)

    async def destroy_touch_device(self, **fields: Any) -> None:
        await self.remote_control("DestroyTouchDevice", **fields)

    async def process_touch_device(self, **fields: Any) -> None:
        await self.remote_control("ProcessTouchDevice", **fields)

    async def send_gamepad_key(self, **fields: Any) -> None:
        await self.remote_control("SendGamepadKey", **fields)

    async def send_gamepad_move(self, **fields: Any) -> None:
        await self.remote_control("SendGamepadMove", **fields)

    async def voice_control(self, payload: Mapping[str, Any]) -> None:
        await self._notify("ms.voice.control", payload)

    async def gamepad_control(self, payload: Mapping[str, Any]) -> None:
        await self._notify("ms.gamepad.control", payload)

    async def ocf_data(self, payload: Mapping[str, Any]) -> None:
        await self._notify("ms.ocf.data", payload)

    async def application_get(self, app_id: str) -> AppInfo | None:
        reply = await self.request("ms.application.get", {"id": app_id})
        result = reply.get("result")
        if isinstance(result, Mapping):
            return AppInfo.from_raw(result, app_id=app_id)
        error = reply.get("error")
        code = error.get("code") if isinstance(error, Mapping) else None
        if str(code) == "404":
            return None
        raise ProtocolError(f"ms.application.get({app_id}) failed: {error or reply!r}")

    async def application_start(self, app_id: str, *, params: Mapping[str, Any] | None = None) -> None:
        payload = {"id": app_id, **dict(params or {})}
        reply = await self.request("ms.application.start", payload)
        if reply.get("error") is not None or reply.get("result") is not True:
            raise ProtocolError(f"ms.application.start({app_id}) failed: {reply.get('error') or reply!r}")

    async def application_stop(self, app_id: str) -> None:
        reply = await self.request("ms.application.stop", {"id": app_id})
        if reply.get("error") is not None or reply.get("result") is not True:
            raise ProtocolError(f"ms.application.stop({app_id}) failed: {reply.get('error') or reply!r}")

    async def application_install(
        self, app_id: str, *, metadata: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self.request("ms.application.install", {"id": app_id, **dict(metadata or {})})

    async def webapplication_get(self, app_id: str) -> dict[str, Any]:
        return await self.request("ms.webapplication.get", {"id": app_id})

    async def webapplication_start(
        self, app_id: str, *, params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self.request("ms.webapplication.start", {"id": app_id, **dict(params or {})})

    async def webapplication_stop(self, app_id: str) -> dict[str, Any]:
        return await self.request("ms.webapplication.stop", {"id": app_id})

    async def ping(self) -> dict[str, Any]:
        return await self.request("channel.ping", {})

    async def close(self) -> None:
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
        await self._event_tasks.close()
        self._fail_pending(TVConnectionError(f"MSF channel {self.channel} closed", ambiguous=True))
