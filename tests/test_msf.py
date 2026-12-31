import asyncio
import json

import pytest

from aiosamsungtv.exceptions import AuthenticationError
from aiosamsungtv.msf import MsfChannel


async def test_msf_channel_emit_validation() -> None:
    channel = MsfChannel("127.0.0.1", "com.samsung.art-app")
    with pytest.raises(ValueError, match="non-empty"):
        await channel.emit("")
    with pytest.raises(ValueError, match=r"ms\."):
        await channel.emit("ms.remote.control")


async def test_msf_channel_connects_receives_events_and_requests(monkeypatch) -> None:
    class FakeSocket:
        def __init__(self) -> None:
            self.messages: asyncio.Queue[object] = asyncio.Queue()
            self.sent: list[dict] = []
            self.closed = False

        async def recv(self) -> str:
            item = await self.messages.get()
            if isinstance(item, BaseException):
                raise item
            return str(item)

        def __aiter__(self) -> "FakeSocket":
            return self

        async def __anext__(self) -> str:
            item = await self.messages.get()
            if isinstance(item, BaseException):
                raise item
            return str(item)

        async def send(self, message: str) -> None:
            payload = json.loads(message)
            self.sent.append(payload)
            if payload.get("id"):
                await self.messages.put(json.dumps({"id": payload["id"], "result": {"ok": True}}))

        async def close(self) -> None:
            self.closed = True

    sockets: list[FakeSocket] = []

    async def fake_connect(url: str, **kwargs: object) -> FakeSocket:
        if ":8002/" in url:
            raise OSError("refused")
        ws = FakeSocket()
        await ws.messages.put(json.dumps({"event": "ms.channel.connect"}))
        sockets.append(ws)
        return ws

    monkeypatch.setattr("aiosamsungtv._channel.connect", fake_connect)
    seen_ports: list[int] = []
    channel = MsfChannel(
        "127.0.0.1",
        "com.samsung.art-app",
        port=8002,
        alternate_ports=(8001,),
        name="test",
        timeout=0.5,
        on_port=seen_ports.append,
    )
    events: list[tuple[str, dict]] = []

    def listener(event: str, message: dict) -> None:
        events.append((event, message))

    channel.add_event_listener(listener)
    await channel.connect()
    assert channel.port == 8001 and seen_ports == [8001]
    assert channel.connected
    assert len(sockets) == 1
    await sockets[0].messages.put(json.dumps({"event": "ms.channel.ready"}))
    await asyncio.sleep(0)
    assert events and events[-1][0] == "ms.channel.ready"

    reply = await channel.request("ms.application.get", {"id": "app"})
    assert reply["result"] == {"ok": True}
    assert sockets[0].sent[-1]["method"] == "ms.application.get"

    await channel.emit("custom.event", {"x": 1})
    assert sockets[0].sent[-1]["params"] == {"event": "custom.event", "to": "host", "data": {"x": 1}}
    await channel.close()
    assert sockets[0].closed


async def test_msf_channel_unauthorized_raises_authentication_error(monkeypatch) -> None:
    class FakeSocket:
        async def recv(self) -> str:
            return json.dumps({"event": "ms.channel.unauthorized"})

        async def close(self) -> None:
            return None

    async def fake_connect(url: str, **kwargs: object) -> FakeSocket:
        return FakeSocket()

    monkeypatch.setattr("aiosamsungtv._channel.connect", fake_connect)
    channel = MsfChannel("127.0.0.1", "com.samsung.art-app", timeout=0.2)
    with pytest.raises(AuthenticationError, match="rejected"):
        await channel.connect()


async def test_msf_typed_event_parser_and_listeners() -> None:
    from aiosamsungtv.events import (
        MsfChannelLifecycle,
        MsfEdenUpdate,
        MsfRemoteIme,
        MsfRemoteTouch,
        MsfVoiceEvent,
    )

    channel = MsfChannel("127.0.0.1", "com.samsung.art-app")
    typed: list[object] = []
    raw: list[tuple[str, dict]] = []
    channel.add_typed_event_listener(typed.append)
    channel.add_event_listener(lambda event, message: raw.append((event, dict(message))))

    await channel._dispatch(
        {"event": "ms.channel.clientConnect", "data": {"id": "c1", "attributes": {"name": "x"}}}
    )
    await channel._dispatch({"event": "ms.remote.touchEnable"})
    await channel._dispatch({"event": "ms.remote.touchDisable"})
    await channel._dispatch(
        {
            "event": "ms.remote.imeStart",
            "data": json.dumps({"imeStatus": "password", "imeText": "ab", "entrylimit": 8}),
        }
    )
    await channel._dispatch({"event": "ms.remote.imeDone", "data": "disable"})
    await channel._dispatch({"event": "ms.voiceApp.recording"})
    await channel._dispatch({"event": "ed.edenTV.update", "data": {"update": "x"}})
    assert isinstance(typed[0], MsfChannelLifecycle) and typed[0].client_id == "c1"
    assert isinstance(typed[1], MsfRemoteTouch) and typed[1].available is True
    assert isinstance(typed[2], MsfRemoteTouch) and typed[2].available is False
    assert isinstance(typed[3], MsfRemoteIme)
    assert typed[3].state.input_type == "password" and typed[3].state.text == "ab"
    assert typed[3].state.entry_limit == 8
    assert isinstance(typed[4], MsfRemoteIme) and typed[4].done_enabled is False
    assert isinstance(typed[5], MsfVoiceEvent) and typed[5].state == "recording"
    assert isinstance(typed[6], MsfEdenUpdate)
    assert len(raw) == 7


class _RecordingMsf(MsfChannel):
    def __init__(self) -> None:
        super().__init__("127.0.0.1", "samsung.remote.control")
        self.sent: list[dict] = []
        self.replies: dict[str, dict] = {
            "ms.application.start": {"result": True},
            "ms.application.stop": {"result": True},
            "ms.application.install": {"result": True},
            "ms.webapplication.get": {"result": {"id": "w1"}},
            "ms.webapplication.start": {"result": True},
            "ms.webapplication.stop": {"result": True},
            "channel.ping": {"result": True},
        }

    async def _send_raw(self, message):
        payload = dict(message)
        request_id = payload.pop("id", None)
        self.sent.append(payload)
        if request_id is not None:
            await self._dispatch({"id": request_id, **self.replies[payload["method"]]})


async def test_msf_typed_remote_application_and_webapplication_methods() -> None:
    import base64

    from aiosamsungtv.exceptions import ProtocolError
    from aiosamsungtv.models import AppInfo

    channel = _RecordingMsf()
    await channel.send_remote_key("KEY_HOME", cmd="Press", option="true")
    await channel.send_input_string("hello")
    await channel.send_input_string("x", end=False)
    await channel.send_input_end()
    await channel.mouse_move(10, 20)
    await channel.mouse_click("left_press")
    await channel.voice_control({"state": "start"})
    await channel.gamepad_control({"gamepad_key": "A"})
    await channel.ocf_data({"resource": "/oic/d"})
    with pytest.raises(ValueError, match="cmd"):
        await channel.send_remote_key("KEY_HOME", cmd="Bad")
    with pytest.raises(ValueError, match="button"):
        await channel.mouse_click("middle")

    assert channel.sent[0] == {
        "method": "ms.remote.control",
        "params": {
            "TypeOfRemote": "SendRemoteKey",
            "Cmd": "Press",
            "DataOfCmd": "KEY_HOME",
            "Option": "true",
        },
    }
    assert channel.sent[1]["params"]["Cmd"] == base64.b64encode(b"hello").decode()
    assert channel.sent[2]["params"]["TypeOfRemote"] == "SendInputEnd"
    assert channel.sent[3]["params"] == {
        "TypeOfRemote": "SendInputString",
        "Cmd": "eA==",
        "DataOfCmd": "base64",
    }
    assert channel.sent[4]["params"] == {"TypeOfRemote": "SendInputEnd"}
    assert channel.sent[5]["params"] == {
        "TypeOfRemote": "ProcessMouseDevice",
        "Cmd": "Move",
        "Position": {"x": 10, "y": 20, "Time": "0"},
    }
    assert channel.sent[6]["params"]["Cmd"] == "LeftPress"
    assert channel.sent[7]["method"] == "ms.voice.control"
    assert channel.sent[8]["method"] == "ms.gamepad.control"
    assert channel.sent[9]["method"] == "ms.ocf.data"

    channel.replies["ms.application.get"] = {"result": {"id": "1", "name": "Netflix", "visible": True}}
    assert await channel.application_get("1") == AppInfo("1", "Netflix", visible=True)
    channel.replies["ms.application.get"] = {"error": {"code": 404, "message": "no"}}
    assert await channel.application_get("2") is None
    channel.replies["ms.application.get"] = {"error": {"code": 500, "message": "bad"}}
    with pytest.raises(ProtocolError, match=r"ms\.application\.get"):
        await channel.application_get("3")

    await channel.application_start("1", params={"metaTag": "x"})
    assert channel.sent[-1] == {"method": "ms.application.start", "params": {"id": "1", "metaTag": "x"}}
    channel.replies["ms.application.start"] = {"error": {"code": 500, "message": "no"}}
    with pytest.raises(ProtocolError, match=r"ms\.application\.start"):
        await channel.application_start("bad")
    await channel.application_stop("1")
    assert channel.sent[-1]["method"] == "ms.application.stop"
    channel.replies["ms.application.stop"] = {"result": False}
    with pytest.raises(ProtocolError, match=r"ms\.application\.stop"):
        await channel.application_stop("bad")
    await channel.application_install("1", metadata={"title": "App"})
    assert channel.sent[-1] == {"method": "ms.application.install", "params": {"id": "1", "title": "App"}}
    await channel.webapplication_get("w1")
    await channel.webapplication_start("w1", params={"url": "http://example"})
    await channel.webapplication_stop("w1")
    await channel.ping()
    assert [entry["method"] for entry in channel.sent[-4:]] == [
        "ms.webapplication.get",
        "ms.webapplication.start",
        "ms.webapplication.stop",
        "channel.ping",
    ]


async def test_msf_touch_and_gamepad_remote_control_wrappers() -> None:
    channel = _RecordingMsf()
    await channel.create_touch_device(x=1)
    await channel.destroy_touch_device()
    await channel.process_touch_device(x=2, y=3)
    await channel.send_gamepad_key(key="A")
    await channel.send_gamepad_move(x=1)
    assert [entry["params"]["TypeOfRemote"] for entry in channel.sent] == [
        "CreateTouchDevice",
        "DestroyTouchDevice",
        "ProcessTouchDevice",
        "SendGamepadKey",
        "SendGamepadMove",
    ]
    assert channel.sent[2]["params"] == {"TypeOfRemote": "ProcessTouchDevice", "x": 2, "y": 3}


async def test_msf_remote_overlay_events() -> None:
    from aiosamsungtv.events import MsfRemoteOverlay

    channel = MsfChannel("127.0.0.1", "samsung.remote.control")
    typed: list[object] = []
    channel.add_typed_event_listener(typed.append)
    await channel._dispatch({"event": "ms.remote.mbrlayout", "data": {"layout": "grid"}})
    await channel._dispatch({"event": "ms.remote.numberpad", "data": {"visible": True}})
    assert [event.name for event in typed] == ["ms.remote.mbrlayout", "ms.remote.numberpad"]
    assert all(isinstance(event, MsfRemoteOverlay) for event in typed)
    assert typed[0].data == {"layout": "grid"}


async def test_msf_error_event_is_not_a_success_reply():
    from aiosamsungtv.exceptions import ProtocolError

    channel = _RecordingMsf()
    channel.replies["ms.webapplication.start"] = {"event": "ms.error", "data": "rejected"}
    with pytest.raises(ProtocolError, match="rejected"):
        await channel.webapplication_start("w1")
