import json
import re

import aiohttp
from aiohttp import web
from samsungtvws.exceptions import ConnectionFailure

from aiosamsungtv import SamsungTV
from aiosamsungtv.ipcontrol import IpControl
from aiosamsungtv.mobilebff import MobileBFF
from aiosamsungtv.remote import Remote
from aiosamsungtv.rest import Rest
from aiosamsungtv.tokens import MemoryTokenStore


def test_port_resolution_and_explicit_overrides() -> None:
    store = MemoryTokenStore(
        {
            "rest_port": "8002",
            "remote_port": "8001",
            "mobilebff_port": "8001",
            "ip_control_port": "1515",
        }
    )
    tv = SamsungTV("192.0.2.1", token_store=store)
    assert tv.rest.port == 8002 and tv.rest.ports == (8002, 8001)
    assert tv.remote.port == 8001 and tv.remote.ports == (8001, 8002)
    assert tv.mobilebff.port == 8001 and tv.mobilebff.ports == (8001, 8002)
    assert tv.art.channel.ports == (8002, 8001)
    assert tv.ip_control.port == 1515 and tv.ip_control.ports == (1515, 1516)

    fixed = SamsungTV(
        "192.0.2.1",
        token_store=store,
        rest_port=8001,
        remote_port=8002,
        mobilebff_port=8002,
        art_port=8001,
        ip_port=1516,
    )
    assert fixed.rest.ports == (8001,)
    assert fixed.remote.ports == (8002,)
    assert fixed.mobilebff.ports == (8002,)
    assert fixed.art.channel.ports == (8001,)
    assert fixed.ip_control.ports == (1516,)


async def test_rest_falls_back_to_alternate_port_and_remembers() -> None:
    async def respond(request):
        return web.json_response(
            {
                "device": {
                    "name": "TV",
                    "model": "M",
                    "modelName": "Model",
                    "PowerState": "on",
                    "TokenAuthSupport": "true",
                    "FrameTVSupport": "false",
                }
            }
        )

    server = web.Application()
    server.router.add_get("/api/v2/", respond)
    runner = web.AppRunner(server)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        seen: list[int] = []
        rest = Rest("127.0.0.1", port=9, alternate_ports=(port,), on_port=seen.append, timeout=1)
        info = await rest.device_info()
        assert info.name == "TV"
        assert rest.port == port
        assert seen == [port]
        await rest.close()
    finally:
        await runner.cleanup()


async def test_ipcontrol_falls_back_to_alternate_port_and_remembers() -> None:
    class Response:
        status = 200

        async def text(self):
            return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"inputSource": "HDMI1"}})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class Session:
        def post(self, url, **kwargs):
            if ":1516/" in url:
                raise aiohttp.ClientConnectionError("refused")
            return Response()

    seen: list[int] = []
    ipc = IpControl("127.0.0.1", port=1516, alternate_ports=(1515,), on_port=seen.append)
    ipc._get_session = lambda: Session()  # type: ignore[method-assign]
    assert await ipc.request("getTVStates") == {"inputSource": "HDMI1"}
    assert ipc.port == 1515
    assert seen == [1515]


async def test_mobilebff_falls_back_to_alternate_port_and_remembers(monkeypatch) -> None:
    class FakeWS:
        def __init__(self, port: int) -> None:
            self.port = port

        async def recv(self):
            return json.dumps({"event": "ms.channel.connect"})

        def __aiter__(self):
            async def empty():
                if False:
                    yield None

            return empty()

        async def send(self, message):
            return None

        async def close(self):
            return None

    async def fake_connect(url, **kwargs):
        match = re.search(r":(\d+)/", url)
        assert match is not None
        port = int(match.group(1))
        if port == 8002:
            assert url.startswith("wss://") and kwargs["ssl"] is not None
            raise OSError("refused")
        assert url.startswith("ws://") and kwargs["ssl"] is None
        return FakeWS(port)

    monkeypatch.setattr("aiosamsungtv._channel.connect", fake_connect)
    seen: list[int] = []
    bff = MobileBFF("127.0.0.1", port=8002, alternate_ports=(8001,), on_port=seen.append, timeout=0.5)
    await bff.connect()
    assert bff.port == 8001
    assert seen == [8001]
    await bff.close()


async def test_remote_falls_back_to_alternate_port_and_remembers() -> None:
    class FakeClient:
        connection = object()

        def __init__(self, port: int) -> None:
            self.port = port
            self.token = None

        async def start_listening(self, callback) -> None:
            if self.port == 8002:
                raise ConnectionFailure("refused")

        async def close(self) -> None:
            return None

    seen: list[int] = []
    remote = Remote("127.0.0.1", port=8002, alternate_ports=(8001,), on_port=seen.append)
    remote._build = lambda: FakeClient(remote.port)  # type: ignore[method-assign]
    await remote.connect()
    assert remote.port == 8001
    assert seen == [8001]
    await remote.close()
