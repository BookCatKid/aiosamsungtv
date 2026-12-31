"""WebSocket setup shared by the Art, generic MSF and MobileBFF channels."""

import asyncio
import base64
import contextlib
import json
import ssl
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from .exceptions import AuthenticationError, TVConnectionError


async def close_socket(ws: ClientConnection) -> None:
    with contextlib.suppress(Exception):
        await ws.close()


async def open_channel(
    host: str,
    channel: str,
    name: str | None,
    port: int,
    ports: tuple[int, ...],
    timeout: float,
    *,
    secure_custom_port: bool,
    accept_ready: bool = False,
) -> tuple[ClientConnection, int]:
    """Try the preferred port first. Never attach a remote-control token."""
    query = ""
    if name:
        query = "?" + urlencode({"name": base64.b64encode(name.encode())})
    last_error: Exception | None = None
    for candidate in (port, *(p for p in ports if p != port)):
        tls = candidate == 8002 or (candidate != 8001 and secure_custom_port)
        context = None
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        url = f"{'wss' if tls else 'ws'}://{host}:{candidate}/api/v2/channels/{channel}{query}"
        ws = None
        try:
            ws = await connect(url, ssl=context, open_timeout=timeout, max_size=4 * 1024 * 1024)
            async with asyncio.timeout(timeout):
                while True:
                    message = json.loads(await ws.recv())
                    if not isinstance(message, dict):
                        continue
                    event = message.get("event")
                    if event in {"ms.channel.unauthorized", "ms.channel.timeOut"}:
                        raise AuthenticationError(f"channel {channel} rejected: {event}")
                    if event == "ms.channel.connect" or (accept_ready and event == "ms.channel.ready"):
                        return ws, candidate
        except (AuthenticationError, asyncio.CancelledError):
            if ws is not None:
                await close_socket(ws)
            raise
        except (OSError, WebSocketException, ValueError, TypeError) as exc:
            if ws is not None:
                await close_socket(ws)
            last_error = exc
    raise TVConnectionError(f"Cannot open {channel} on {host}: {last_error!r}") from last_error
