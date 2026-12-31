"""Local Samsung REST API over HTTP (8001) or HTTPS (8002)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import quote

import aiohttp

from .exceptions import ProtocolError, TVConnectionError
from .models import DeviceInfo, PowerState


def _app_path(app_id: str) -> str:
    if not app_id or app_id in {".", ".."}:
        raise ValueError("Expected an app ID")
    return "/api/v2/applications/" + quote(app_id, safe="")


class Rest:
    """Session shared by device, application and discovery routes."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 8001,
        alternate_ports: Iterable[int] = (),
        on_port: Callable[[int], None] | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.ports = tuple(dict.fromkeys((port, *alternate_ports)))
        self.on_port = on_port
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def device_info(self) -> DeviceInfo:
        data = await self.request_path("GET", "/api/v2/")
        if not isinstance(data, dict):
            raise ProtocolError("Expected a device information object")
        return DeviceInfo.from_api(data)

    async def power_state(self) -> PowerState:
        return (await self.device_info()).power_state

    async def app_status(self, app_id: str) -> dict[str, Any] | None:
        """Return the application record, or None on a 404."""
        data = await self.request_path("GET", _app_path(app_id))
        if data is not None and not isinstance(data, dict):
            raise ProtocolError("Expected an application record")
        return data

    async def _app_action(self, method: str, app_id: str) -> bool:
        data = await self.request_path(method, _app_path(app_id))
        result = data.get("result") if isinstance(data, dict) else data
        return result is True or result == 1 or (isinstance(result, str) and result.lower() in {"true", "1"})

    async def app_run(self, app_id: str) -> bool:
        return await self._app_action("POST", app_id)

    async def app_close(self, app_id: str) -> bool:
        return await self._app_action("DELETE", app_id)

    async def request_path(
        self, method: str, path: str, *, json_body: Mapping[str, Any] | None = None
    ) -> Any:
        """Return JSON from a local route, or None for a missing resource."""
        target = path if path.startswith("/") else "/" + path
        method = method.upper()
        read = method in {"GET", "HEAD"}
        last_error = None
        ports = (self.port, *(p for p in self.ports if p != self.port))
        for port in ports:
            scheme = "https" if port == 8002 else "http"
            url = f"{scheme}://{self.host}:{port}{target}"
            for attempt in range(2 if read else 1):
                try:
                    async with self._get_session().request(
                        method,
                        url,
                        json=dict(json_body) if json_body is not None else None,
                        timeout=aiohttp.ClientTimeout(total=self.timeout),
                        ssl=False,
                        allow_redirects=False,
                    ) as response:
                        text = await response.text()
                        status = response.status
                except aiohttp.ClientConnectorError as exc:
                    last_error = exc
                    break
                except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                    if not read:
                        raise TVConnectionError(f"{method} {target} lost its reply", ambiguous=True) from exc
                    last_error = exc
                    if attempt == 0 and isinstance(exc, aiohttp.ServerDisconnectedError):
                        continue
                    break
                if status == 404:
                    return None
                if not 200 <= status < 300:
                    raise ProtocolError(f"{method} {target} returned HTTP {status}: {text[:160]}")
                try:
                    data = json.loads(text) if text else {}
                except ValueError as exc:
                    raise ProtocolError(
                        f"{method} {target} returned invalid JSON", ambiguous=not read
                    ) from exc
                if port != self.port:
                    self.port = port
                    if self.on_port is not None:
                        self.on_port(port)
                return data
        raise TVConnectionError(f"cannot reach {self.host} on ports {ports}") from last_error

    async def webapplication(self) -> Any:
        """Read ``/api/v2/webapplication/`` (current web application record)."""

        return await self.request_path("GET", "/api/v2/webapplication/")

    async def webapplication_data(self) -> Any:
        return await self.request_path("GET", "/api/v2/webapplication/data")

    async def applications(self) -> Any:
        """Probe the collection route; documented TVs answer 404."""

        return await self.request_path("GET", "/api/v2/applications/")

    async def device_discovery(self) -> Any:
        return await self.request_path("GET", "/ms/1.0/device/discovery")

    async def device_info_update(self, payload: Mapping[str, Any]) -> Any:
        """Call the local device-info refresh route used by remote-server."""

        return await self.request_path("POST", "/ms/1.0/device/info/update", json_body=payload)

    async def close(self) -> None:
        """Close the owned HTTP session."""

        if self._session is not None:
            await self._session.close()
            self._session = None
