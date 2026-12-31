import json

import pytest
from aiohttp import web

from aiosamsungtv.exceptions import ProtocolError
from aiosamsungtv.rest import Rest


async def test_rest_documented_routes_and_errors() -> None:
    requests: list[tuple[str, str, object]] = []

    async def handler(request: web.Request) -> web.Response:
        body = None
        if request.can_read_body:
            text = await request.text()
            body = json.loads(text) if text else None
        requests.append((request.method, request.path, body))
        if request.path == "/api/v2/applications/":
            return web.Response(status=404, text="missing")
        if request.path == "/api/v2/webapplication/":
            return web.json_response({"appId": "web1", "title": "Browser"})
        if request.path == "/api/v2/webapplication/data":
            return web.json_response({"data": []})
        if request.path == "/ms/1.0/device/discovery":
            return web.json_response({"devices": []})
        if request.path == "/ms/1.0/device/info/update":
            return web.json_response({"result": True})
        if request.path == "/api/v2/applications/1":
            if request.method == "GET":
                return web.json_response({"id": "1", "name": "Netflix", "running": "true"})
            return web.json_response({"result": True})
        if request.path == "/api/v2/applications/2":
            return web.json_response({"result": "false"})
        if request.path == "/api/v2/error":
            return web.Response(status=500, text="boom")
        if request.path == "/api/v2/badjson":
            return web.Response(text="not-json")
        return web.Response(status=404, text="not found")

    server = web.Application()
    server.router.add_route("*", "/{path:.*}", handler)
    runner = web.AppRunner(server)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        rest = Rest("127.0.0.1", port=port, alternate_ports=(), timeout=1)
        try:
            assert await rest.webapplication() == {"appId": "web1", "title": "Browser"}
            assert await rest.webapplication_data() == {"data": []}
            assert await rest.applications() is None
            assert await rest.device_discovery() == {"devices": []}
            assert await rest.device_info_update({"wifiMac": "redacted"}) == {"result": True}
            assert await rest.app_status("1") == {
                "id": "1",
                "name": "Netflix",
                "running": "true",
            }
            assert await rest.app_run("1") is True
            assert await rest.app_close("1") is True
            assert await rest.app_status("missing") is None
            assert await rest.app_run("2") is False
            assert ("POST", "/api/v2/applications/1", None) in requests
            assert ("DELETE", "/api/v2/applications/1", None) in requests
            assert await rest.request_path("GET", "/api/v2/applications/1") == {
                "id": "1",
                "name": "Netflix",
                "running": "true",
            }
            with pytest.raises(ProtocolError, match="HTTP 500"):
                await rest.request_path("GET", "/api/v2/error")
            with pytest.raises(ProtocolError, match="invalid JSON"):
                await rest.request_path("GET", "/api/v2/badjson")
        finally:
            await rest.close()
        assert ("POST", "/ms/1.0/device/info/update", {"wifiMac": "redacted"}) in requests
        assert ("GET", "/api/v2/webapplication/data", None) in requests
    finally:
        await runner.cleanup()


async def test_rest_request_path_retries_stale_connection_and_restores_port(monkeypatch) -> None:
    import aiohttp

    from aiosamsungtv.exceptions import TVConnectionError

    class Response:
        status = 200

        async def text(self):
            return '{"ok": true}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    attempts: list[int] = []

    class Session:
        def __init__(self):
            self.calls = 0
            self.closed = False

        def request(self, *args, **kwargs):
            self.calls += 1
            attempts.append(self.calls)
            if len(attempts) == 1:
                raise aiohttp.ServerDisconnectedError("stale keepalive")
            return Response()

        async def close(self):
            self.closed = True

    rest = Rest("127.0.0.1", port=8001, alternate_ports=(8002,), timeout=1)
    session = Session()
    monkeypatch.setattr(rest, "_get_session", lambda: session)
    assert await rest.request_path("GET", "/api/v2/test") == {"ok": True}
    assert rest.port == 8001
    assert attempts == [1, 2]
    assert not session.closed

    rest2 = Rest("127.0.0.1", port=8001, alternate_ports=(8002,), timeout=1)

    class BadSession:
        async def close(self):
            return None

        def request(self, *args, **kwargs):
            raise aiohttp.ClientConnectorError(None, OSError("refused"))

    monkeypatch.setattr(rest2, "_get_session", BadSession)
    with pytest.raises(TVConnectionError):
        await rest2.request_path("GET", "/api/v2/test")
    assert rest2.port == 8001
