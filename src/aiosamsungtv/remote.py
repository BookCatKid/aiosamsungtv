"""Remote-control key channel on port 8002 (token authenticated).

Thin wrapper around ``samsungtvws.SamsungTVWSAsyncRemote``: it adds token
capture, pairing, consistent exceptions and simple key helpers.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import replace
from typing import Any

from samsungtvws.async_remote import SamsungTVWSAsyncRemote
from samsungtvws.command import SamsungTVCommand
from samsungtvws.exceptions import ConnectionFailure, UnauthorizedError
from samsungtvws.remote import (
    ChannelEmitCommand,
    SendInputEnd,
    SendInputString,
    SendRemoteKey,
)
from websockets.exceptions import ConnectionClosed, WebSocketException

from .exceptions import AuthenticationError, TVConnectionError
from .models import ImeState

LOGGER = logging.getLogger(__name__)

TokenCallback = Callable[[str], None]
EventCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]
KeyCommand = SendRemoteKey


def _key_command(key: str, cmd: str) -> SendRemoteKey:
    if cmd == "Click":
        return SendRemoteKey.click(key)
    if cmd == "Press":
        return SendRemoteKey.press(key)
    if cmd == "Release":
        return SendRemoteKey.release(key)
    raise ValueError(f"unsupported key command {cmd!r}; use Click, Press or Release")


async def _safe_close(client: SamsungTVWSAsyncRemote | None) -> None:
    if client is None:
        return
    try:
        await client.close()
    except Exception:
        LOGGER.debug("error while closing remote client", exc_info=True)


def _int_or_none(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class Remote:
    """Send keys over ``wss://<host>:8002/api/v2/channels/samsung.remote.control``.

    ``samsungtvws`` handles the wire protocol. The TV asks for on-screen
    approval on the first connection and returns a token; pass it back via
    ``token=`` or persist it with a :class:`~aiosamsungtv.tokens.TokenStore`.
    """

    def __init__(
        self,
        host: str,
        *,
        token: str | None = None,
        name: str = "aiosamsungtv",
        port: int = 8002,
        alternate_ports: Iterable[int] | None = None,
        on_port: Callable[[int], None] | None = None,
        timeout: float = 10.0,
        key_press_delay: float = 0.0,
        on_token: TokenCallback | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self.host = host
        self.port = port
        if alternate_ports is None:
            alternate_ports = (8001,) if port == 8002 else ()
        self.ports = tuple(dict.fromkeys((port, *alternate_ports)))
        self.on_port = on_port
        self.timeout = timeout
        self.name = name
        self.key_press_delay = key_press_delay
        self.on_token = on_token
        self.on_event = on_event
        self._token = token
        self._client: SamsungTVWSAsyncRemote | None = None
        self._connected = False
        self.ime_state = ImeState()
        self.touch_available: bool | None = None
        self._mouse_position: tuple[int, int] | None = None

    @property
    def token(self) -> str | None:
        """The pairing token, if one is known."""

        return self._token

    @property
    def connected(self) -> bool:
        return self._connected and self._client is not None and self._client.connection is not None

    def _build(self) -> SamsungTVWSAsyncRemote:
        return SamsungTVWSAsyncRemote(
            self.host,
            token=self._token,
            port=self.port,
            timeout=self.timeout,
            key_press_delay=self.key_press_delay,
            name=self.name,
        )

    async def connect(self) -> None:
        """Open the remote channel and wait for ``ms.channel.connect``."""

        if self.connected:
            return
        ports = (self.port, *(port for port in self.ports if port != self.port))
        last_error: TVConnectionError | None = None
        for port in ports:
            self.port = port
            client = self._build()
            try:
                await asyncio.wait_for(client.start_listening(self._handle_event), timeout=self.timeout)
            except TimeoutError as exc:
                await _safe_close(client)
                raise AuthenticationError(
                    "the TV did not answer the remote connection request; approve the prompt on screen"
                ) from exc
            except UnauthorizedError as exc:
                await _safe_close(client)
                raise AuthenticationError(
                    "the TV rejected the remote token; call pair_remote() to pair again"
                ) from exc
            except (ConnectionFailure, WebSocketException, OSError) as exc:
                await _safe_close(client)
                last_error = TVConnectionError(f"cannot open remote channel on {self.host}:{port}: {exc}")
                last_error.__cause__ = exc
                continue
            if port != self.ports[0] and self.on_port is not None:
                self.on_port(port)
            self._client = client
            self._connected = True
            self._capture_token(client)
            return
        assert last_error is not None
        raise last_error

    def _capture_token(self, client: SamsungTVWSAsyncRemote) -> None:
        new_token = getattr(client, "token", None)
        if new_token and new_token != self._token:
            self._token = str(new_token)
            if self.on_token is not None:
                self.on_token(self._token)

    @staticmethod
    def _event_payload(response: Mapping[str, Any]) -> Mapping[str, Any]:
        payload: Any = response
        for _ in range(4):
            if isinstance(payload, Mapping):
                if not ("data" in payload or "event" in payload):
                    return payload
                payload = payload.get("data", payload)
            elif isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    return {"value": payload}
            else:
                break
        return payload if isinstance(payload, Mapping) else {}

    def _update_event_state(self, event: str, response: Mapping[str, Any]) -> None:
        payload = self._event_payload(response)
        if event == "ms.remote.imeStart":
            self.ime_state = ImeState(
                active=True,
                input_type=str(payload.get("imeStatus")) if payload.get("imeStatus") else None,
                text=str(payload.get("imeText") or ""),
                entry_limit=_int_or_none(payload.get("entrylimit")),
            )
        elif event == "ms.remote.imeUpdate":
            input_type = payload.get("imeStatus")
            limit = payload.get("entrylimit")
            self.ime_state = replace(
                self.ime_state,
                active=True,
                input_type=str(input_type) if input_type else self.ime_state.input_type,
                text=str(payload.get("imeText") or ""),
                entry_limit=_int_or_none(limit) if limit is not None else self.ime_state.entry_limit,
            )
        elif event in {"ms.remote.imeEnd", "ms.remote.imeDone"}:
            if event == "ms.remote.imeEnd":
                self.ime_state = replace(self.ime_state, active=False)
            else:
                value = payload.get("value") if "value" in payload else payload.get("data")
                done = None
                if isinstance(value, bool):
                    done = value
                elif isinstance(value, str):
                    lowered = value.strip().lower()
                    if lowered in {"enable", "enabled", "true", "on"}:
                        done = True
                    elif lowered in {"disable", "disabled", "false", "off"}:
                        done = False
                self.ime_state = replace(self.ime_state, done_enabled=done)
        elif event in {"ms.remote.touchEnable", "ms.remote.touchDisable"}:
            self.touch_available = event == "ms.remote.touchEnable"

    async def _handle_event(self, event: str, response: dict[str, Any]) -> None:
        self._update_event_state(event, response)
        if self.on_event is None:
            return
        result = self.on_event(event, response)
        if inspect.isawaitable(result):
            await result

    async def pair(self, timeout: float = 45.0) -> str:
        """Connect without a token and wait for the user to allow the TV prompt.

        Returns the new token. The TV must be on and the prompt accepted before
        ``timeout`` expires.
        """

        old_token = self._token
        await self.close()
        self._token = None
        old_timeout = self.timeout
        self.timeout = timeout
        try:
            await self.connect()
            if self._client is None or not self._client.token:
                raise AuthenticationError("the TV did not return a pairing token")
            self._capture_token(self._client)
        except BaseException:
            self._token = old_token
            raise
        finally:
            self.timeout = old_timeout
        assert self._token is not None
        return self._token

    async def _reset(self) -> None:
        client, self._client = self._client, None
        self._connected = False
        await _safe_close(client)

    async def _send(self, command: SamsungTVCommand | list[SamsungTVCommand]) -> None:
        await self.connect()
        assert self._client is not None
        try:
            if isinstance(command, list):
                await self._client.send_commands(command)
            else:
                await self._client.send_command(command)
        except ConnectionClosed:
            await self._reset()
            await self.connect()
            assert self._client is not None
            if isinstance(command, list):
                await self._client.send_commands(command)
            else:
                await self._client.send_command(command)

    async def send_key(self, key: str, *, cmd: str = "Click") -> None:
        """Send one remote key such as ``KEY_HOME``."""

        await self._send(_key_command(key, cmd))

    async def press(self, key: str) -> None:
        """Press (and hold) a key without releasing it."""

        await self.send_key(key, cmd="Press")

    async def release(self, key: str) -> None:
        """Release a key previously sent with :meth:`press`."""

        await self.send_key(key, cmd="Release")

    async def hold(self, key: str, seconds: float) -> None:
        """Press a key, wait ``seconds`` and release it."""

        await self._send(SendRemoteKey.hold(key, seconds))

    async def send_password(self, text: str, *, end: bool = True) -> None:
        """Send text to a focused password field; the TV reports it via ``ime_state.password``."""

        if not text:
            raise ValueError("password must not be empty")
        await self.send_text(text, end=end)

    async def _mouse(self, command: str, **params: Any) -> None:
        await self._send(
            SamsungTVCommand(
                "ms.remote.control",
                {"TypeOfRemote": "ProcessMouseDevice", "Cmd": command, **params},
            )
        )

    async def mouse_move(self, x: int, y: int, *, duration: float = 0.0) -> None:
        """Move the virtual cursor to ``(x, y)``.

        With a positive ``duration`` the move is interpolated in steps over
        that many seconds so the TV does not jump directly to the target.
        """

        if duration < 0:
            raise ValueError("duration must be non-negative")
        target = (int(x), int(y))
        if duration == 0 or self._mouse_position is None:
            await self._mouse("Move", Position={"x": str(target[0]), "y": str(target[1])})
            self._mouse_position = target
            return
        start_x, start_y = self._mouse_position
        steps = max(2, int(duration * 30) + 1)
        for step in range(1, steps + 1):
            ratio = step / steps
            px = round(start_x + (target[0] - start_x) * ratio)
            py = round(start_y + (target[1] - start_y) * ratio)
            await self._mouse("Move", Position={"x": str(px), "y": str(py)})
            if step < steps:
                await asyncio.sleep(duration / steps)
        self._mouse_position = target

    async def mouse_click(self, button: str = "left") -> None:
        """Click the virtual cursor button (``left`` or ``right``)."""

        commands = {"left": "LeftClick", "right": "RightClick"}
        if button not in commands:
            raise ValueError("button must be left or right")
        await self._mouse(commands[button])

    async def mouse_press(self) -> None:
        """Press and hold the virtual cursor button."""

        await self._mouse("Press")

    async def mouse_release(self) -> None:
        """Release the held virtual cursor button."""

        await self._mouse("Release")

    async def send_text(self, text: str, *, end: bool = True) -> None:
        """Send text to the TV's focused IME field over the remote channel.

        Sends the ``custom.remote.textReceived`` broadcast followed by
        ``SendInputString`` (and ``SendInputEnd`` when ``end`` is true). The TV
        only accepts it while a text field has input focus; if no field is
        focused the TV may ignore it.
        """

        if not text:
            raise ValueError("text must not be empty")
        commands: list[SamsungTVCommand] = [
            ChannelEmitCommand.text_received(),
            SendInputString.send(text),
        ]
        if end:
            commands.append(SendInputEnd())
        await self._send(commands)

    async def end_text(self) -> None:
        """End an in-progress text input session (``SendInputEnd``)."""

        await self._send(SendInputEnd())

    async def close(self) -> None:
        """Close the remote channel."""

        client, self._client = self._client, None
        self._connected = False
        await _safe_close(client)
