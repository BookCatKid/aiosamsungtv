from types import SimpleNamespace
from typing import Any

import pytest

from aiosamsungtv.exceptions import UpnpError
from aiosamsungtv.upnp import Upnp


class FakeArg:
    def __init__(self, name: str, direction: str) -> None:
        self.name = name
        self.direction = direction


class FakeAction:
    def __init__(self, *args: tuple[str, str]) -> None:
        self.arguments = [FakeArg(name, direction) for name, direction in args]
        self.calls: list[dict[str, Any]] = []

    async def async_call(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"called": self.arguments[0].name if self.arguments else ""}


class FakeService:
    def __init__(
        self,
        service_id: str,
        service_type: str,
        actions: dict[str, FakeAction],
    ) -> None:
        self.service_id = service_id
        self.service_type = service_type
        self.actions = actions


def _connected_upnp(*services: FakeService) -> Upnp:
    upnp = Upnp("127.0.0.1")
    upnp._dmr = SimpleNamespace(device=SimpleNamespace(all_services=list(services)))  # type: ignore[assignment]
    return upnp


def _services() -> FakeService:
    return FakeService(
        "urn:upnp-org:serviceId:AVTransport",
        "urn:schemas-upnp-org:service:AVTransport:1",
        {
            "Play": FakeAction(("InstanceID", "in"), ("Speed", "in")),
            "GetMute": FakeAction(("InstanceID", "in"), ("Channel", "in")),
            "SelectPreset": FakeAction(("InstanceID", "in"), ("PresetName", "in")),
        },
    )


async def test_invoke_autofills_instance_channel_speed_and_returns_result() -> None:
    svc = _services()
    upnp = _connected_upnp(svc)
    assert await upnp.invoke("AVTransport", "Play") == {"called": "InstanceID"}
    assert await upnp.invoke("AVTransport", "Play", Speed="2") == {"called": "InstanceID"}
    assert await upnp.invoke("AVTransport", "GetMute") == {"called": "InstanceID"}
    assert await upnp.invoke("AVTransport", "SelectPreset", PresetName="FactoryDefaults") == {
        "called": "InstanceID"
    }
    assert svc.actions["Play"].calls == [
        {"InstanceID": 0, "Speed": "1"},
        {"Speed": "2", "InstanceID": 0},
    ]
    assert svc.actions["GetMute"].calls == [{"InstanceID": 0, "Channel": "Master"}]


async def test_invoke_validates_arguments_before_calling() -> None:
    svc = _services()
    upnp = _connected_upnp(svc)
    with pytest.raises(ValueError, match="unknown arguments"):
        await upnp.invoke("AVTransport", "Play", Bogus=1)
    with pytest.raises(ValueError, match="missing arguments"):
        await upnp.invoke("AVTransport", "SelectPreset")
    with pytest.raises(UpnpError, match="action"):
        await upnp.invoke("AVTransport", "NoSuchAction")
    with pytest.raises(UpnpError, match="service"):
        await upnp.invoke("NoSuchService", "Play")
    assert svc.actions["Play"].calls == []
    assert svc.actions["SelectPreset"].calls == []


async def test_invoke_requires_connection() -> None:
    upnp = Upnp("127.0.0.1")
    with pytest.raises(UpnpError, match="not connected"):
        await upnp.invoke("AVTransport", "Play")


class RecordingUpnp(Upnp):
    def __init__(self, replies: dict[tuple[str, str], dict[str, Any]] | None = None) -> None:
        super().__init__("127.0.0.1")
        self.replies = replies or {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def invoke(self, service: str, action: str, **arguments: Any) -> dict[str, Any]:
        self.calls.append((service, action, arguments))
        return self.replies.get((service, action), {})


async def test_typed_dmr_action_wrappers() -> None:
    upnp = RecordingUpnp(
        {
            ("RenderingControl", "ListPresets"): {"CurrentPresetNameList": "FactoryDefaults, Music"},
            ("ConnectionManager", "GetCurrentConnectionIDs"): {"ConnectionIDs": "0, 2"},
            ("AVTransport", "GetCurrentTransportActions"): {"Actions": "Play, Pause, Stop"},
            ("RenderingControl", "X_GetAspectRatio"): {"AspectRatio": "16:9"},
            ("RenderingControl", "X_GetTVSlideShow"): {"CurrentShowState": False},
        }
    )
    assert await upnp.list_presets() == ["FactoryDefaults", "Music"]
    assert await upnp.get_current_connection_ids() == [0, 2]
    assert await upnp.get_current_transport_actions() == ["Play", "Pause", "Stop"]
    assert await upnp.get_aspect_ratio() == "16:9"
    assert await upnp.get_tv_slideshow() == {"CurrentShowState": False}

    await upnp.select_preset("FactoryDefaults")
    await upnp.next()
    await upnp.previous()
    await upnp.set_play_mode("NORMAL")
    await upnp.get_current_connection_info(2)
    await upnp.connection_complete(0)
    await upnp.set_aspect_ratio("16:9")
    await upnp.set_tv_slideshow("true", 1)
    await upnp.set_zoom(1, 2, 3, 4)
    await upnp.move_360_view(1.5, -2.5)
    await upnp.origin_360_view()
    await upnp.zoom_360_view(0.5)
    await upnp.control_caption("add", name="en", language="eng")
    await upnp.player_app_hint("object.item.videoItem", "hint")
    await upnp.prepare_for_connection("http-get:*:*:*", "", -1, "Input")

    assert upnp.calls[5:] == [
        ("RenderingControl", "SelectPreset", {"PresetName": "FactoryDefaults"}),
        ("AVTransport", "Next", {}),
        ("AVTransport", "Previous", {}),
        ("AVTransport", "SetPlayMode", {"NewPlayMode": "NORMAL"}),
        ("ConnectionManager", "GetCurrentConnectionInfo", {"ConnectionID": 2}),
        ("ConnectionManager", "ConnectionComplete", {"ConnectionID": 0}),
        ("RenderingControl", "X_SetAspectRatio", {"AspectRatio": "16:9"}),
        ("RenderingControl", "X_SetTVSlideShow", {"CurrentShowState": "true", "CurrentShowTheme": 1}),
        ("RenderingControl", "X_SetZoom", {"x": 1, "y": 2, "w": 3, "h": 4}),
        ("RenderingControl", "X_Move360View", {"LatitudeOffset": 1.5, "LongitudeOffset": -2.5}),
        ("RenderingControl", "X_Origin360View", {}),
        ("RenderingControl", "X_Zoom360View", {"ScaleFactorOffset": 0.5}),
        (
            "RenderingControl",
            "X_ControlCaption",
            {
                "Operation": "add",
                "Name": "en",
                "ResourceURI": "",
                "CaptionURI": "",
                "CaptionType": "",
                "Language": "eng",
                "Encoding": "",
            },
        ),
        ("AVTransport", "X_PlayerAppHint", {"UpnpClass": "object.item.videoItem", "PlayerHint": "hint"}),
        (
            "ConnectionManager",
            "PrepareForConnection",
            {
                "RemoteProtocolInfo": "http-get:*:*:*",
                "PeerConnectionManager": "",
                "PeerConnectionID": -1,
                "Direction": "Input",
            },
        ),
    ]


async def test_transport_commands_reach_renderer_and_propagate_rejections():
    service = _services()
    for name in ("Pause", "Stop"):
        service.actions[name] = FakeAction(("InstanceID", "in"))
    service.actions["Seek"] = FakeAction(("InstanceID", "in"), ("Unit", "in"), ("Target", "in"))
    upnp = _connected_upnp(service)
    await upnp.play()
    await upnp.pause()
    await upnp.seek(3702.125)
    await upnp.stop()
    assert service.actions["Seek"].calls == [{"InstanceID": 0, "Unit": "ABS_TIME", "Target": "01:01:42.125"}]
    for name in ("Play", "Pause", "Stop"):
        assert len(service.actions[name].calls) == 1

    async def reject(**kwargs):
        raise OSError("Transition not available")

    service.actions["Seek"].async_call = reject
    with pytest.raises(UpnpError, match="Transition not available"):
        await upnp.seek(8)


async def test_upnp_transport_timeout_is_marked_ambiguous() -> None:
    service = _services()
    action = service.actions["Play"]

    async def timeout(**kwargs: Any) -> dict[str, Any]:
        raise TimeoutError("slow action")

    action.async_call = timeout
    upnp = _connected_upnp(service)
    with pytest.raises(UpnpError, match="slow action") as error:
        await upnp.invoke("AVTransport", "Play")
    assert error.value.ambiguous is True


async def test_renewal_failure_invalidates_snapshot_and_reconnects(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    import aiosamsungtv.upnp as upnp_module
    from aiosamsungtv.upnp import UpnpSnapshot

    old = Mock()
    old.async_unsubscribe_services = AsyncMock()
    old_server = Mock(async_stop_server=AsyncMock())
    old_session = Mock(close=AsyncMock())
    notify = Mock(async_start_server=AsyncMock(), async_stop_server=AsyncMock())
    new_session = Mock(close=AsyncMock())
    new = Mock(
        async_subscribe_services=AsyncMock(), async_update=AsyncMock(), async_unsubscribe_services=AsyncMock()
    )
    monkeypatch.setattr(upnp_module.aiohttp, "ClientSession", lambda: new_session)
    monkeypatch.setattr(upnp_module, "AiohttpSessionRequester", Mock())
    monkeypatch.setattr(upnp_module, "AiohttpNotifyServer", lambda *args: notify)
    monkeypatch.setattr(upnp_module, "UpnpFactory", Mock(return_value=Mock(async_create_device=AsyncMock())))
    monkeypatch.setattr(upnp_module, "DmrDevice", lambda *args: new)

    changed = Mock()
    upnp = Upnp("127.0.0.1", callback_host="127.0.0.1", on_update=changed)
    upnp._dmr = old
    upnp._notify_server = old_server
    upnp._session = old_session
    upnp._snapshot = UpnpSnapshot(volume=15, muted=True)
    assert upnp.connected

    upnp._handle_event(None, [])
    assert not upnp.connected
    assert upnp.snapshot == UpnpSnapshot()
    changed.assert_called_once()
    # Late notifications from remaining subscriptions cannot resurrect old state.
    upnp._handle_event(None, [object()])
    assert upnp.snapshot == UpnpSnapshot()

    monkeypatch.setattr(upnp, "_read", lambda dmr: UpnpSnapshot(volume=20))
    await upnp.connect()
    old.async_unsubscribe_services.assert_awaited_once()
    old_server.async_stop_server.assert_awaited_once()
    old_session.close.assert_awaited_once()
    new.async_subscribe_services.assert_awaited_once_with(auto_resubscribe=True)
    assert upnp.connected and upnp.volume == 20
    await upnp.close()
    new_session.close.assert_awaited_once()
