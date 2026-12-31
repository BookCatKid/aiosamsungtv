from aiosamsungtv.models import (
    AppInfo,
    DeviceInfo,
    DialApp,
    PlaybackState,
    PowerState,
    Source,
    Tile,
    TransportState,
)


def test_power_state_parse() -> None:
    assert PowerState.parse("on") is PowerState.ON
    assert PowerState.parse(" standby ") is PowerState.STANDBY
    assert PowerState.parse("something-else") is PowerState.UNKNOWN
    assert PowerState.parse(None) is PowerState.UNKNOWN


def test_source_from_raw() -> None:
    source = Source.from_raw(
        {
            "sourceId": "s/source.layer.hdmi@HDMI1",
            "title": "Tivo",
            "currentSource": "True",
            "powerState": "1",
            "icon": "/icon.svg",
        }
    )
    assert source.id == "s/source.layer.hdmi@HDMI1"
    assert source.title == "Tivo"
    assert source.current is True
    assert source.power_state == "1"
    assert source.icon == "/icon.svg"
    assert source.input == "HDMI1"


def test_source_input_without_at() -> None:
    source = Source.from_raw({"sourceId": "plain", "title": "TV", "currentSource": "False"})
    assert source.current is False
    assert source.input is None


def test_app_info_from_raw() -> None:
    info = AppInfo.from_raw(
        {"id": "3201907018807", "name": "Netflix", "running": False, "visible": True},
        app_id="ignored",
    )
    assert info.id == "3201907018807"
    assert info.name == "Netflix"
    assert info.running is False
    assert info.visible is True

    fallback = AppInfo.from_raw({"name": "X"}, app_id="42")
    assert fallback.id == "42"
    assert fallback.version is None


def test_tile_from_raw() -> None:
    assert Tile.from_raw({"appId": "d/webapp@3201907018807", "title": "Netflix"}) == Tile(
        id="d/webapp@3201907018807", title="Netflix", app_id="3201907018807"
    )
    assert Tile.from_raw({"appId": "s/livetv@TVPLUS", "title": "Samsung TV Plus"}) == Tile(
        id="s/livetv@TVPLUS", title="Samsung TV Plus", app_id=None
    )
    assert Tile.from_raw({"appId": "s/livetv@TVPLUS"}).is_app is False


def test_device_info_from_api() -> None:
    info = DeviceInfo.from_api(
        {
            "device": {
                "name": "[TV] Living Room",
                "model": "20_NIKEM_QTV",
                "modelName": "TestModel",
                "OS": "Tizen",
                "PowerState": "on",
                "wifiMac": "00:11:22:33:44:55",
                "TokenAuthSupport": "true",
                "FrameTVSupport": "false",
                "networkType": "wireless",
            }
        }
    )
    assert info.name == "[TV] Living Room"
    assert info.model_name == "TestModel"
    assert info.os == "Tizen"
    assert info.power_state is PowerState.ON
    assert info.wifi_mac == "00:11:22:33:44:55"
    assert info.token_auth_support is True
    assert info.frame_tv_support is False
    assert info.network_type == "wireless"
    assert info.raw["name"] == "[TV] Living Room"


def test_playback_state_and_transport_state() -> None:
    assert TransportState.parse("playing") is TransportState.PLAYING
    assert TransportState.parse("PAUSED_PLAYBACK") is TransportState.PAUSED_PLAYBACK
    assert TransportState.parse("nonsense") is TransportState.VENDOR_DEFINED
    assert TransportState.parse(None) is None
    assert PlaybackState(transport_state=TransportState.PLAYING).is_active
    assert PlaybackState(transport_state=TransportState.PAUSED_PLAYBACK).is_active
    assert not PlaybackState(transport_state=TransportState.STOPPED).is_active
    assert not PlaybackState().is_active


def test_dial_app() -> None:
    app = DialApp(name="Netflix", state="running", version="1.0")
    assert app.running
    assert not DialApp(name="Netflix", state="stopped").running
