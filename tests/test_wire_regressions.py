"""Protocol tests at the transport boundary, without replacing request dispatch.

Reference: QN55LS03FAFXZA/WEBSOCKET_DECOMPILED.md in TheFab21 notes at
576e7f06, MobileBFF Broadcasts and Art App Channel. Frames are synthetic.
"""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from websockets.asyncio.server import serve

from aiosamsungtv.art import Art
from aiosamsungtv.capabilities import RefusalCache
from aiosamsungtv.exceptions import IpControlError, ProtocolError, TVConnectionError
from aiosamsungtv.ipcontrol import IpControl
from aiosamsungtv.mobilebff import MobileBFF
from aiosamsungtv.msf import MsfChannel
from aiosamsungtv.rest import Rest


@pytest.mark.parametrize("transport", ["msf", "ip", "rest", "app"])
async def test_disconnect_after_write_never_replays(transport):
    lost = aiohttp.ServerDisconnectedError("reply lost")
    send = Mock(side_effect=lost)
    if transport == "ip":
        client = IpControl("tv", alternate_ports=(1515,))
        client._get_session = Mock(return_value=Mock(post=send))
        call = client.volume_up()
    elif transport == "msf":
        client = MsfChannel("tv", "samsung.remote.control")
        send = AsyncMock(side_effect=OSError("reply lost"))
        client._ws = AsyncMock(send=send)
        client.connect = AsyncMock()
        call = client.send_remote_key("KEY_POWER")
    else:
        client = Rest("tv", alternate_ports=(8002,))
        client._get_session = Mock(return_value=Mock(request=send))
        call = client.device_info_update({}) if transport == "rest" else client.app_run("1")
    with pytest.raises(TVConnectionError) as raised:
        await call
    assert raised.value.ambiguous
    assert send.call_count == 1


async def test_missing_app_through_real_dispatch():
    channel = MsfChannel("tv", "samsung.remote.control")
    channel.connect = AsyncMock()

    async def reply(raw):
        await channel._dispatch({"id": json.loads(raw)["id"], "error": {"code": 404}})

    channel._ws = AsyncMock(send=reply)
    assert await channel.application_get("absent") is None


def broadcast(bff, name, response):
    bff._dispatch(
        {
            "event": "/sec/tv/appdata/mobilebff",
            "data": json.dumps({"seqId": "0", "id": name, "response": response}),
        }
    )


async def test_status_is_a_broadcast_not_an_echo():
    bff = MobileBFF("tv", timeout=0.1)
    bff.connect = AsyncMock()

    async def reply(message):
        assert json.loads(message["params"]["data"])["id"] == "ask.service.status"
        broadcast(bff, "notify.service.status", {"status": "ready"})

    bff._send = reply
    assert await bff.ask_service_status() == {"status": "ready"}
    assert bff.service_status == "ready"


async def test_broadcasts_survive_concurrent_vconf_read():
    bff = MobileBFF("tv", timeout=0.1)
    bff.connect = AsyncMock()

    async def reply(message):
        name = "request.vconf.info.bool"
        broadcast(bff, name, {"key": "other", "value": True})
        broadcast(bff, name, {"key": "flag", "value": "false"})

    bff._send = reply
    assert await bff.vconf_bool("flag") is False
    assert bff.vconf_values["other"] is True


async def test_art_status_must_not_invent_off():
    art = Art("tv")

    async def reply(event, data, **kwargs):
        await art.channel._dispatch(
            {
                "event": "d2d_service_message",
                "data": json.dumps({"request_id": json.loads(data)["request_id"], "event": "unexpected"}),
            }
        )

    art.channel.emit = reply
    with pytest.raises(ProtocolError):
        await art.get_artmode_status()


def test_temporary_refusal_expires(monkeypatch):
    import time

    clock = Mock(return_value=10.0)
    monkeypatch.setattr(time, "monotonic", clock)
    cache = RefusalCache()
    cache.record("powerControl", {}, IpControlError("powerControl", -32002, "locked"))
    clock.return_value = 1000
    assert cache.lookup("powerControl") is None


async def test_art_channel_over_websocket():
    """Interleave a broadcast, observe a real reply and then lose the connection."""
    requests = []
    events = []

    async def tv(ws):
        await ws.send(json.dumps({"event": "ms.channel.connect", "data": {}}))
        async for message in ws:
            outer = json.loads(message)
            params = outer["params"]
            request = json.loads(params["data"])
            requests.append((outer["method"], params["event"], params["to"], request))
            if len(requests) == 1:
                await ws.send(
                    json.dumps(
                        {
                            "event": "d2d_service_message",
                            "data": json.dumps({"event": "rotation_changed", "current_rotation_status": 2}),
                        }
                    )
                )
                response = {"value": "off"}
            elif len(requests) == 2:
                response = {"status": "on"}
            elif len(requests) == 3:
                response = {"value": "on"}
            else:
                await ws.close()
                return
            response["request_id"] = request["request_id"]
            await ws.send(json.dumps({"event": "d2d_service_message", "data": json.dumps(response)}))

    async with serve(tv, "127.0.0.1", 0) as server:
        art = Art("127.0.0.1", port=server.sockets[0].getsockname()[1], alternate_ports=(), timeout=10)
        art.add_broadcast_listener(lambda name, data: events.append(name))
        try:
            async with asyncio.timeout(3):
                await asyncio.gather(art.set_artmode_status("on"), art.set_artmode_status("on"))
                with pytest.raises(TVConnectionError, match="closed"):
                    await art.api_version()
        finally:
            await art.close()

    assert events == ["rotation_changed"]
    assert [(method, event, to) for method, event, to, _ in requests] == [
        ("ms.channel.emit", "art_app_request", "host")
    ] * 4
    assert [body["request"] for *_, body in requests] == [
        "get_artmode_status",
        "set_artmode_status",
        "get_artmode_status",
        "api_version",
    ]
    assert requests[1][3]["value"] == "on"


@pytest.mark.parametrize("client", [MobileBFF, Art])
async def test_close_during_handshake_cannot_resurrect_channel(monkeypatch, client):
    waiting = asyncio.Event()
    resume = asyncio.Event()
    ws = AsyncMock()

    async def receive():
        waiting.set()
        await resume.wait()
        return '{"event":"ms.channel.connect"}'

    ws.recv.side_effect = receive
    connect = AsyncMock(return_value=ws)
    monkeypatch.setattr("aiosamsungtv._channel.connect", connect)
    device = client("tv", name="Living room")
    channel = device.channel if isinstance(device, Art) else device
    opening = asyncio.create_task(channel.connect())
    await asyncio.wait_for(waiting.wait(), timeout=1)
    await device.close()
    resume.set()
    with pytest.raises(TVConnectionError, match="closed"):
        await opening
    assert not channel.connected
    ws.close.assert_awaited_once()
    assert "token=" not in connect.call_args.args[0].lower()
