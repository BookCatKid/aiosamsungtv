import base64
import json
from typing import Any

import pytest

from aiosamsungtv.remote import Remote, _key_command


def _encoded_text(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_key_command_shapes() -> None:
    click = _key_command("KEY_HOME", "Click").as_dict()
    assert click == {
        "method": "ms.remote.control",
        "params": {
            "Cmd": "Click",
            "DataOfCmd": "KEY_HOME",
            "Option": "false",
            "TypeOfRemote": "SendRemoteKey",
        },
    }
    assert _key_command("KEY_UP", "Press").params["Cmd"] == "Press"
    assert _key_command("KEY_UP", "Release").params["Cmd"] == "Release"
    with pytest.raises(ValueError, match="unsupported key command"):
        _key_command("KEY_UP", "Hold")


async def test_send_key_and_hold_use_send() -> None:
    remote = Remote("127.0.0.1")
    sent: list[Any] = []

    async def fake_send(command: Any) -> None:
        sent.append(command)

    remote._send = fake_send  # type: ignore[method-assign]
    await remote.send_key("KEY_HOME")
    assert len(sent) == 1
    assert sent[0].params["DataOfCmd"] == "KEY_HOME"
    await remote.press("KEY_UP")
    await remote.release("KEY_UP")
    assert [item.params["Cmd"] for item in sent[1:]] == ["Press", "Release"]
    await remote.hold("KEY_OK", 1.5)
    assert isinstance(sent[-1], list)
    assert [type(item).__name__ for item in sent[-1]] == [
        "SendRemoteKey",
        "SamsungTVSleepCommand",
        "SendRemoteKey",
    ]
    assert sent[-1][1].delay == 1.5


async def test_send_text_payloads() -> None:
    remote = Remote("127.0.0.1")
    sent: list[Any] = []

    async def fake_send(command: Any) -> None:
        sent.append(command)

    remote._send = fake_send  # type: ignore[method-assign]
    await remote.send_text("hi there")
    assert len(sent) == 1
    commands = sent[0]
    assert [type(item).__name__ for item in commands] == [
        "ChannelEmitCommand",
        "SendInputString",
        "SendInputEnd",
    ]
    assert commands[0].as_dict() == {
        "method": "ms.channel.emit",
        "params": {"event": "custom.remote.textReceived", "to": "broadcast"},
    }
    assert commands[1].as_dict() == {
        "method": "ms.remote.control",
        "params": {
            "Cmd": _encoded_text("hi there"),
            "DataOfCmd": "base64",
            "TypeOfRemote": "SendInputString",
        },
    }
    assert commands[2].as_dict() == {
        "method": "ms.remote.control",
        "params": {"TypeOfRemote": "SendInputEnd"},
    }

    await remote.send_text("no end", end=False)
    assert len(sent[1]) == 2
    assert type(sent[1][-1]).__name__ == "SendInputString"

    await remote.end_text()
    assert sent[2].as_dict() == {
        "method": "ms.remote.control",
        "params": {"TypeOfRemote": "SendInputEnd"},
    }
    with pytest.raises(ValueError, match="text must not be empty"):
        await remote.send_text("")


async def test_mouse_commands_and_duration() -> None:
    remote = Remote("127.0.0.1")
    sent: list[Any] = []

    async def fake_send(command: Any) -> None:
        sent.append(command)

    remote._send = fake_send  # type: ignore[method-assign]
    await remote.mouse_move(100, 50)
    assert sent[-1].as_dict() == {
        "method": "ms.remote.control",
        "params": {
            "TypeOfRemote": "ProcessMouseDevice",
            "Cmd": "Move",
            "Position": {"x": "100", "y": "50"},
        },
    }
    await remote.mouse_move(20, 10, duration=0.01)
    moves = [item.params["Position"] for item in sent[1:]]
    assert moves[-1] == {"x": "20", "y": "10"}
    assert moves[0] != moves[-1]
    await remote.mouse_click("right")
    assert sent[-1].params["Cmd"] == "RightClick"
    await remote.mouse_press()
    await remote.mouse_release()
    assert [item.params["Cmd"] for item in sent[-2:]] == ["Press", "Release"]
    with pytest.raises(ValueError, match="duration"):
        await remote.mouse_move(0, 0, duration=-1)
    with pytest.raises(ValueError, match="left or right"):
        await remote.mouse_click("middle")


async def test_ime_events_parse_password_and_touch_state() -> None:
    from aiosamsungtv.models import ImeState

    remote = Remote("127.0.0.1")
    await remote._handle_event(
        "ms.remote.imeStart",
        {
            "event": "ms.remote.imeStart",
            "data": json.dumps({"imeStatus": "password", "imeText": "", "entrylimit": 8}),
        },
    )
    assert remote.ime_state == ImeState(active=True, input_type="password", text="", entry_limit=8)
    assert remote.ime_state.password is True
    await remote._handle_event(
        "ms.remote.imeUpdate",
        {"event": "ms.remote.imeUpdate", "data": {"imeStatus": "password", "imeText": "sec"}},
    )
    assert remote.ime_state.text == "sec"
    assert remote.ime_state.entry_limit == 8
    await remote._handle_event("ms.remote.imeDone", {"event": "ms.remote.imeDone", "data": "disable"})
    assert remote.ime_state.done_enabled is False
    await remote._handle_event("ms.remote.imeEnd", {})
    assert remote.ime_state.active is False
    await remote._handle_event("ms.remote.touchEnable", {})
    assert remote.touch_available is True
    await remote._handle_event("ms.remote.touchDisable", {})
    assert remote.touch_available is False


async def test_send_password_uses_text_payload() -> None:
    remote = Remote("127.0.0.1")
    sent: list[Any] = []

    async def fake_send(command: Any) -> None:
        sent.append(command)

    remote._send = fake_send  # type: ignore[method-assign]
    await remote.send_password("secret")
    assert [type(item).__name__ for item in sent[0]] == [
        "ChannelEmitCommand",
        "SendInputString",
        "SendInputEnd",
    ]
    with pytest.raises(ValueError, match="must not be empty"):
        await remote.send_password("")
