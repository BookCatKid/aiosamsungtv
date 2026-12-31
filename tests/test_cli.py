import asyncio
import json
from pathlib import Path
from typing import Any, ClassVar

import click
import pytest
from click.testing import CliRunner

from aiosamsungtv._cli import common
from aiosamsungtv.art_models import ArtContent, ArtDeviceInfo, ArtSetting
from aiosamsungtv.cli import cli
from aiosamsungtv.events import AppChanged
from aiosamsungtv.exceptions import SamsungTVError, UpnpError
from aiosamsungtv.models import (
    AppInfo,
    DeviceInfo,
    DialAction,
    DialApp,
    DialArgument,
    DialDescription,
    PlaybackState,
    PowerState,
    Source,
    Tile,
    TransportState,
    TVState,
)


class FakeMobileBFF:
    async def tiles(self) -> list[Tile]:
        return [Tile(id="d/webapp@3201907018807", title="Netflix", app_id="3201907018807")]

    async def recent_tiles(self) -> list[Tile]:
        return [Tile(id="s/apps.layer.recent@1", title="RecentApp", app_id="1")]

    async def recommended_tiles(self) -> list[Tile]:
        return [Tile(id="s/apps.layer.recommend@2", title="RecommendedApp", app_id="2")]

    async def app_tile_previews(self, request_id: str) -> list[dict[str, Any]]:
        return [
            {
                "sectionTitle": "Section",
                "sectionId": "s1",
                "previewTiles": [{"previewId": "p1", "title": "Preview"}],
            }
        ]

    async def app_tile_functions(self, request_id: str) -> list[dict[str, Any]]:
        return []

    async def call(self, handler: str, **params: Any) -> Any:
        return {"handler": handler, "params": params}


class FakeArt:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.status = "off"

    async def get_artmode_status(self) -> str:
        self.calls.append(("get_artmode_status", None))
        return self.status

    async def set_artmode_status(self, value: str) -> dict[str, Any] | None:
        self.calls.append(("set_artmode_status", value))
        if value == self.status:
            return None
        self.status = value
        return {"status": value}

    async def get_artmode_settings(self) -> list[ArtSetting]:
        return [ArtSetting("brightness", "25", "0", "50", ("0", "50"))]

    async def get_device_info(self) -> ArtDeviceInfo:
        return ArtDeviceInfo(
            current_rotation_status=1,
            support_brightness_sensor=True,
            support_motion_sensor=False,
            support_color_tone=True,
        )

    async def get_content_list(self, category_id: str = "") -> list[ArtContent]:
        return [ArtContent("c1", category_id or "MY-C0002")]

    async def request(self, name: str, **params: Any) -> dict[str, Any]:
        self.calls.append((name, params))
        return {"event": name, "stat": "ok"}


class FakeUpnp:
    connected = True
    volume = 12
    muted = True
    playback = PlaybackState(
        transport_state=TransportState.STOPPED,
        title="Clip",
        duration=10,
        position=1,
        uri="http://example/clip.mp4",
    )

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def connect(self) -> None:
        return None

    async def invoke(self, service: str, action: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((service, action, kwargs))
        if action == "GetVolume":
            return {"CurrentVolume": 12}
        if action == "GetMute":
            return {"CurrentMute": True}
        return {"ok": True}


class FakeIpControl:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get_tv_states(self) -> dict[str, Any]:
        return {"inputSource": "HDMI1", "volume": 0}

    async def get_video_states(self) -> dict[str, Any]:
        return {"brightness": 10}

    async def request(self, method: str, **params: Any) -> Any:
        self.calls.append((method, params))
        return {"method": method, "params": params}

    async def call(self, command: str, **params: Any) -> Any:
        self.calls.append((command, params))
        return params if params else {"command": command}

    async def first_screen_apps(self) -> list[str]:
        return ["Netflix", "Hulu"]

    async def launch_app_by_name(self, name: str) -> None:
        self.calls.append(("firstScreenAppControl", {"applicationName": name}))

    async def send_key(self, remote_key: str) -> None:
        self.calls.append(("remoteKeyControl", {"remoteKey": remote_key}))


class FakeDial:
    async def app_state(self, app_name: str) -> DialApp | None:
        return DialApp(name=app_name, state="stopped", version="1.0", allow_stop=True)

    async def launch(self, app_name: str) -> str:
        return f"http://tv:8080/ws/apps/{app_name}/run"

    async def description(self) -> DialDescription:
        return DialDescription(
            friendly_name="[TV] Fake",
            model_name="TestTV",
            model_description="DIAL receiver",
            application_url="http://tv:8080/ws/app/",
            service_type="urn:dial-multiscreen-org:service:dial:1",
            control_url="/RCR/control/dial",
            event_sub_url="/RCR/event/dial",
            scpd_url="dial.xml",
        )

    async def actions(self) -> list[DialAction]:
        return [
            DialAction(
                name="SendKeyCode",
                arguments=(DialArgument("KeyCode", "in", "A_ARG_TYPE_KeyCode"),),
            )
        ]


class FakeTV:
    instances: ClassVar[list["FakeTV"]] = []

    def __init__(self, host: str, *, token_store: Any = None, **kwargs: Any) -> None:
        self.host = host
        self.token_store = token_store
        self.name = kwargs.get("name")
        self.mac = kwargs.get("mac")
        self.app_scan = kwargs.get("app_scan")
        self.ports = {
            key: kwargs.get(key) for key in ("ip_port", "rest_port", "remote_port", "mobilebff_port")
        }
        self.mobilebff = FakeMobileBFF()
        self.art = FakeArt()
        self.upnp = FakeUpnp()
        self.ip_control = FakeIpControl()
        self.dial = FakeDial()
        self.calls: list[tuple[str, Any]] = []
        self.launched = False
        self.foreground: AppInfo | None = None
        self.visible = True
        self.app_scan_missing: tuple[str, ...] = ()
        self.app_list_kwargs: dict[str, Any] = {}
        FakeTV.instances.append(self)

    async def close(self) -> None:
        return None

    @property
    def volume(self) -> int | None:
        return self.upnp.volume

    @property
    def muted(self) -> bool | None:
        return self.upnp.muted

    @property
    def playback(self) -> PlaybackState:
        return self.upnp.playback

    async def device_info(self, *, refresh: bool = False) -> DeviceInfo:
        return DeviceInfo(
            name="[TV] Fake",
            model="TEST",
            model_name="TestModel",
            os="Tizen",
            firmware_version="1.2",
            power_state=PowerState.ON,
            wifi_mac="00:11:22:33:44:55",
            network_type="wireless",
            token_auth_support=True,
            frame_tv_support=False,
        )

    async def power_state(self) -> PowerState:
        return PowerState.ON

    async def state(self) -> TVState:
        return TVState(
            power=PowerState.ON,
            source=Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True),
            app=None,
            volume=0,
            muted=False,
            playback=PlaybackState(transport_state=TransportState.STOPPED),
        )

    async def installed_apps(self, *, refresh: bool = False, allow_partial: bool = False) -> list[AppInfo]:
        self.app_list_kwargs = {"refresh": refresh, "allow_partial": allow_partial}
        return [
            AppInfo(id="3201907018807", name="Netflix", version="1.0", running=False, visible=False),
            AppInfo(id="3201807016597", name="Apple TV", version="2.0", running=False, visible=True),
        ]

    async def app_status(self, app_id: str) -> AppInfo | None:
        if app_id == "3201907018807":
            return AppInfo(
                id=app_id,
                name="Netflix",
                version="1.0",
                running=self.launched,
                visible=self.launched and self.visible,
            )
        return None

    async def resolve_app_id(self, target: str) -> str:
        from aiosamsungtv.apps import match_app

        return target if target.isdigit() else match_app(await self.installed_apps(), target)

    async def launch_app(self, app_id: str, *, wait: float = 0) -> AppInfo | None:
        self.calls.append(("launch_app", app_id))
        self.launched = True
        if wait and not self.visible:
            raise TimeoutError
        return await self.app_status(app_id) if wait else None

    async def stop_app(self, app_id: str) -> None:
        self.calls.append(("stop_app", app_id))
        self.launched = False

    async def foreground_app(self) -> AppInfo | None:
        return self.foreground

    async def sources(self) -> list[Source]:
        return [
            Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True),
            Source(id="s/source.layer.hdmi@HDMI2", title="Unknown", current=False),
        ]

    async def current_source(self) -> Source | None:
        return Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True)

    async def set_source(self, source: str | Source, *, wait: float = 0) -> None:
        name = source.input if isinstance(source, Source) else source
        self.calls.append(("set_source", name))

    async def send_key(self, key: str, *, cmd: str = "Click") -> None:
        self.calls.append(("send_key", key))

    async def hold_key(self, key: str, seconds: float) -> None:
        self.calls.append(("hold_key", (key, seconds)))

    async def send_text(self, text: str, *, end: bool = True) -> None:
        self.calls.append(("send_text", (text, end)))

    async def set_volume(self, volume: int) -> None:
        self.calls.append(("set_volume", volume))

    async def set_muted(self, muted: bool) -> None:
        self.calls.append(("set_muted", muted))

    async def play_url(self, url: str, title: str | None = None, **kwargs: Any) -> None:
        self.calls.append(("play_url", (url, title, kwargs)))

    async def pause_playback(self) -> None:
        self.calls.append(("pause", None))

    async def resume_playback(self) -> None:
        self.calls.append(("resume", None))

    async def stop_playback(self) -> None:
        self.calls.append(("stop_playback", None))

    async def seek_playback(self, seconds: float) -> None:
        self.calls.append(("seek", seconds))

    async def pair_remote(self, *, timeout: float = 45.0) -> str:
        self.calls.append(("pair_remote", timeout))
        return "token"

    async def pair_ip_control(self, *, timeout: float = 45.0) -> str:
        self.calls.append(("pair_ip_control", timeout))
        return "token"

    async def power_on(self, *, timeout: float, method: str) -> bool:
        self.calls.append(("power_on", (timeout, method, self.mac)))
        return True

    async def power_off(self, **kwargs: Any) -> bool | None:
        self.calls.append(("power_off", kwargs))
        return True

    def watch(self, **kwargs: Any) -> Any:
        async def generator() -> Any:
            yield AppChanged(app=AppInfo(id="1", name="Netflix", visible=True), previous=None)
            await asyncio.sleep(3600)

        return generator()


@pytest.fixture()
def fake_tv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> type[FakeTV]:
    monkeypatch.setattr(common, "SamsungTV", FakeTV)
    monkeypatch.setenv("AIOSAMSUNGTV_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("AIOSAMSUNGTV_STORE", str(tmp_path / "tokens.json"))
    monkeypatch.delenv("AIOSAMSUNGTV_HOST", raising=False)
    monkeypatch.delenv("AIOSAMSUNGTV_NAME", raising=False)
    FakeTV.instances.clear()
    return FakeTV


def invoke(args: list[str], **kwargs: Any) -> Any:
    return CliRunner().invoke(cli, args, catch_exceptions=False, **kwargs)


def _all_calls(fake_tv: type[FakeTV]) -> list[tuple[str, Any]]:
    return [call for tv in fake_tv.instances for call in tv.calls]


def test_help_lists_commands(fake_tv: type[FakeTV]) -> None:
    result = invoke(["--help"])
    assert result.exit_code == 0
    for command in ("state", "watch", "apps", "sources", "key", "volume", "ip", "pair", "dial"):
        assert command in result.output


def test_missing_host_is_a_clean_usage_error(fake_tv: type[FakeTV], tmp_path: Path) -> None:
    result = CliRunner().invoke(cli, ["state"])
    assert result.exit_code == 2
    assert "No TV host configured" in result.output
    assert "Traceback" not in result.output


def test_config_set_host_and_show(fake_tv: type[FakeTV], tmp_path: Path) -> None:
    result = invoke(["config", "set-host", "192.0.2.55"])
    assert result.exit_code == 0
    assert "Saved host 192.0.2.55" in result.output
    assert json.loads((tmp_path / "config.json").read_text()) == {"host": "192.0.2.55"}
    shown = invoke(["--json", "config", "show"])
    payload = json.loads(shown.output)
    assert payload["host"] == "192.0.2.55"
    assert payload["config_path"].endswith("config.json")


def test_name_option_and_config_host_fallback(fake_tv: type[FakeTV]) -> None:
    invoke(["config", "set-host", "192.0.2.77"])
    result = invoke(["--name", "MyClient", "state"])
    assert result.exit_code == 0
    tv = fake_tv.instances[-1]
    assert tv.host == "192.0.2.77"
    assert tv.name == "MyClient"


def test_info_state_text_and_json(fake_tv: type[FakeTV]) -> None:
    result = invoke(["--host", "192.0.2.1", "state"])
    assert result.exit_code == 0
    assert "Power: on" in result.output
    assert "Source: Tivo (HDMI1)" in result.output
    assert "Volume: 0  Muted: no" in result.output
    js = invoke(["--host", "192.0.2.1", "--json", "state"])
    payload = json.loads(js.output)
    assert payload["power"] == "on"
    assert payload["source"]["title"] == "Tivo"
    info = invoke(["--host", "192.0.2.1", "info"])
    assert "Model: TestModel" in info.output
    assert "MAC: 00:11:22:33:44:55" in info.output


def test_apps_list_current_launch_stop_and_tiles(fake_tv: type[FakeTV]) -> None:
    listed = invoke(["--host", "192.0.2.1", "apps", "list"])
    assert listed.exit_code == 0
    assert "Netflix" in listed.output and "3201907018807" in listed.output
    current = invoke(["--host", "192.0.2.1", "apps", "current"])
    assert "No foreground app" in current.output

    launched = invoke(["--host", "192.0.2.1", "apps", "launch", "Netflix", "--wait", "1"])
    assert launched.exit_code == 0
    assert "Launched Netflix (3201907018807)" in launched.output
    assert ("launch_app", "3201907018807") in _all_calls(fake_tv)

    status = invoke(["--host", "192.0.2.1", "--json", "apps", "status", "Netflix"])
    payload = json.loads(status.output)
    # A fresh CLI process does not retain the previous launch state.
    assert payload["id"] == "3201907018807"

    stopped = invoke(["--host", "192.0.2.1", "apps", "stop", "Netflix"])
    assert stopped.exit_code == 0
    assert "Stopped Netflix" in stopped.output
    assert ("stop_app", "3201907018807") in _all_calls(fake_tv)

    recent = invoke(["--host", "192.0.2.1", "apps", "recent"])
    assert "RecentApp" in recent.output
    recommended = invoke(["--host", "192.0.2.1", "apps", "recommended"])
    assert "RecommendedApp" in recommended.output
    previews = invoke(["--host", "192.0.2.1", "apps", "previews", "d/webapp@3201907018807"])
    assert "Section" in previews.output and "Preview" in previews.output
    functions = invoke(["--host", "192.0.2.1", "apps", "functions", "d/webapp@3201907018807"])
    assert "(no function sections)" in functions.output


def test_apps_list_saved_partial_and_refresh_flags(fake_tv: type[FakeTV]) -> None:
    original = fake_tv.__init__

    def init(self: FakeTV, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.app_scan_missing = ("3202403034698",)

    fake_tv.__init__ = init  # type: ignore[method-assign]
    try:
        result = invoke(["--host", "192.0.2.1", "apps", "list", "--refresh", "--allow-partial"])
        assert result.exit_code == 0
        assert "Netflix" in result.output
        assert "1 app IDs did not reply: 3202403034698" in result.output
        assert fake_tv.instances[-1].app_list_kwargs == {
            "refresh": True,
            "allow_partial": True,
        }
    finally:
        fake_tv.__init__ = original  # type: ignore[method-assign]


def test_apps_current_with_foreground(fake_tv: type[FakeTV]) -> None:
    original = fake_tv.__init__

    def init(self: FakeTV, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.foreground = AppInfo(id="3201907018807", name="Netflix", visible=True)

    fake_tv.__init__ = init  # type: ignore[method-assign]
    try:
        result = invoke(["--host", "192.0.2.1", "apps", "current"])
        assert "Netflix (3201907018807)" in result.output
    finally:
        fake_tv.__init__ = original  # type: ignore[method-assign]


def test_app_scan_option_reaches_client(fake_tv: type[FakeTV]) -> None:
    result = invoke(["--host", "192.0.2.1", "--app-scan", "extensive", "apps", "list"])
    assert result.exit_code == 0
    assert fake_tv.instances[-1].app_scan == "extensive"
    default = invoke(["--host", "192.0.2.1", "apps", "list"])
    assert default.exit_code == 0
    assert fake_tv.instances[-1].app_scan == "standard"


def test_sources_and_source_switch(fake_tv: type[FakeTV]) -> None:
    listed = invoke(["--host", "192.0.2.1", "sources"])
    assert "* HDMI1" in listed.output
    current = invoke(["--host", "192.0.2.1", "source"])
    assert "Current source: HDMI1 - Tivo" in current.output
    switched = invoke(["--host", "192.0.2.1", "source", "HDMI2"])
    assert "Source set to HDMI2" in switched.output
    assert ("set_source", "HDMI2") in fake_tv.instances[-1].calls


def test_keys_text_volume_and_mute(fake_tv: type[FakeTV]) -> None:
    keys = invoke(["--host", "192.0.2.1", "key", "home", "up", "--repeat", "2", "--delay", "0"])
    assert keys.exit_code == 0
    calls = fake_tv.instances[-1].calls
    assert [value for name, value in calls if name == "send_key"] == [
        "KEY_HOME",
        "KEY_HOME",
        "KEY_UP",
        "KEY_UP",
    ]
    invoke(["--host", "192.0.2.1", "key", "menu", "--hold", "1.5"])
    assert ("hold_key", ("KEY_MENU", 1.5)) in _all_calls(fake_tv)
    text = invoke(["--host", "192.0.2.1", "text", "hello there"])
    assert "Sent text (11 chars)" in text.output
    assert ("send_text", ("hello there", True)) in fake_tv.instances[-1].calls

    volume = invoke(["--host", "192.0.2.1", "volume"])
    assert "Volume: 12 (muted)" in volume.output
    setv = invoke(["--host", "192.0.2.1", "volume", "20"])
    assert "Volume: 12" in setv.output
    assert ("set_volume", 20) in fake_tv.instances[-1].calls
    mute = invoke(["--host", "192.0.2.1", "mute", "on"])
    assert ("set_muted", True) in fake_tv.instances[-1].calls
    assert "muted" in mute.output
    invalid = invoke(["--host", "192.0.2.1", "volume", "101"])
    assert invalid.exit_code != 0


def test_volume_readback_uses_fallback_and_unknown_mute_is_not_unmuted(fake_tv, monkeypatch):
    monkeypatch.setattr(FakeUpnp, "connected", False)

    async def unavailable(self):
        raise UpnpError("no renderer")

    monkeypatch.setattr(FakeUpnp, "connect", unavailable)

    result = invoke(["--host", "192.0.2.1", "volume", "20"])
    assert result.exit_code == 0
    assert ("set_volume", 20) in fake_tv.instances[-1].calls
    assert "Volume: 0 (unmuted)" in result.output

    async def unknown(self):
        return TVState(power=PowerState.ON)

    monkeypatch.setattr(fake_tv, "state", unknown)
    result = invoke(["--host", "192.0.2.1", "mute"])
    assert "Volume: unknown (unknown)" in result.output
    result = invoke(["--host", "192.0.2.1", "mute", "toggle"])
    assert result.exit_code != 0 and "Mute state is unknown" in result.output
    assert not any(name == "set_muted" for name, value in fake_tv.instances[-1].calls)


def test_playback_and_upnp_call(fake_tv: type[FakeTV]) -> None:
    status = invoke(["--host", "192.0.2.1", "playback", "status"])
    assert "STOPPED" in status.output and "Clip" in status.output
    play = invoke(["--host", "192.0.2.1", "playback", "play", "http://example/clip.mp4", "--title", "T"])
    assert "Playing http://example/clip.mp4" in play.output
    assert (
        "play_url",
        ("http://example/clip.mp4", "T", {"mime_type": None, "upnp_class": None}),
    ) in fake_tv.instances[-1].calls
    invoke(["--host", "192.0.2.1", "playback", "pause"])
    invoke(["--host", "192.0.2.1", "playback", "resume"])
    invoke(["--host", "192.0.2.1", "playback", "stop"])
    invoke(["--host", "192.0.2.1", "playback", "seek", "5"])
    calls = _all_calls(fake_tv)
    assert ("pause", None) in calls and ("resume", None) in calls
    assert ("stop_playback", None) in calls and ("seek", 5.0) in calls

    upnp = invoke(["--host", "192.0.2.1", "upnp", "call", "AVTransport", "Play", "Speed=2", "InstanceID=0"])
    assert upnp.exit_code == 0
    expected_call = ("AVTransport", "Play", {"Speed": 2, "InstanceID": 0})
    assert expected_call in fake_tv.instances[-1].upnp.calls


def test_bff_raw_call(fake_tv: type[FakeTV]) -> None:
    result = invoke(["--host", "192.0.2.1", "--json", "bff", "call", "get.extsources", "foo=1"])
    payload = json.loads(result.output)
    assert payload == {"handler": "get.extsources", "params": {"foo": 1}}


def test_ip_control_commands(fake_tv: type[FakeTV]) -> None:
    states = invoke(["--host", "192.0.2.1", "ip", "states"])
    assert "inputSource: HDMI1" in states.output
    video = invoke(["--host", "192.0.2.1", "ip", "video"])
    assert "brightness: 10" in video.output
    listed = invoke(["--host", "192.0.2.1", "ip", "list"])
    lines = listed.output.splitlines()
    assert "unconfirmed" in next(line for line in lines if line.startswith("getBasicInfo "))
    assert "unconfirmed" not in next(line for line in lines if line.startswith("getTVStates "))
    assert "USBSourceControl" in listed.output and "getTVStates" in listed.output
    got = invoke(["--host", "192.0.2.1", "--json", "ip", "get", "digitalCleanViewControl"])
    json.loads(got.output)
    set_single = invoke(["--host", "192.0.2.1", "ip", "set", "brightnessControl", "20"])
    assert "brightness: 20" in set_single.output
    set_multi = invoke(["--host", "192.0.2.1", "ip", "set", "inputSourceControl", "inputSource=HDMI2"])
    assert "inputSource: HDMI2" in set_multi.output
    raw = invoke(["--host", "192.0.2.1", "--json", "ip", "call", "getTVStates"])
    assert json.loads(raw.output)["method"] == "getTVStates"
    apps = invoke(["--host", "192.0.2.1", "ip", "apps"])
    assert "Netflix" in apps.output
    invoke(["--host", "192.0.2.1", "ip", "launch", "Netflix"])
    invoke(["--host", "192.0.2.1", "ip", "key", "firstScreen"])
    calls = [call for tv in fake_tv.instances for call in tv.ip_control.calls]
    assert ("firstScreenAppControl", {"applicationName": "Netflix"}) in calls
    assert ("remoteKeyControl", {"remoteKey": "firstScreen"}) in calls
    bad = invoke(["--host", "192.0.2.1", "ip", "set", "getTVStates", "x"])
    assert bad.exit_code != 0


def test_art_commands(fake_tv: type[FakeTV]) -> None:
    status = invoke(["--host", "192.0.2.1", "art", "status"])
    assert "Art Mode: off" in status.output
    mode = invoke(["--host", "192.0.2.1", "art", "mode", "on"])
    assert "Art Mode: on" in mode.output
    settings = invoke(["--host", "192.0.2.1", "art", "settings"])
    assert "brightness: 25 (0..50) valid=0,50" in settings.output
    info = invoke(["--host", "192.0.2.1", "art", "info"])
    assert "Brightness sensor: True" in info.output
    content = invoke(["--host", "192.0.2.1", "art", "content", "MY-C0002"])
    assert "c1 [MY-C0002]" in content.output
    raw = invoke(["--host", "192.0.2.1", "--json", "art", "request", "set_brightness", "value=25"])
    assert json.loads(raw.output) == {"event": "set_brightness", "stat": "ok"}
    assert ("set_brightness", {"value": 25}) in fake_tv.instances[-1].art.calls


def test_power_pairing_dial_and_watch(fake_tv: type[FakeTV]) -> None:
    status = invoke(["--host", "192.0.2.1", "power", "status"])
    assert "on" in status.output
    off = invoke(["--host", "192.0.2.1", "power", "off"])
    assert "TV is off" in off.output
    on = invoke(["--host", "192.0.2.1", "power", "on", "--timeout", "1"])
    assert "TV is on" in on.output
    assert fake_tv.instances[-1].calls == [("power_on", (1.0, "auto", None))]
    mac = "02:00:00:00:00:01"
    invoke(["--host", "192.0.2.1", "power", "on", "--method", "wol", "--mac", mac])
    assert fake_tv.instances[-1].calls == [("power_on", (30.0, "wol", mac))]
    paired = invoke(["--host", "192.0.2.1", "pair", "remote"])
    assert "Remote paired" in paired.output
    paired_ip = invoke(["--host", "192.0.2.1", "pair", "ip"])
    assert "IP Control paired" in paired_ip.output

    dial_state = invoke(["--host", "192.0.2.1", "dial", "state", "Netflix"])
    assert "Netflix: stopped" in dial_state.output
    dial_launch = invoke(["--host", "192.0.2.1", "dial", "launch", "Netflix"])
    assert "Launched Netflix" in dial_launch.output
    dial_info = invoke(["--host", "192.0.2.1", "dial", "info"])
    assert "SendKeyCode" in dial_info.output

    watched = invoke(["--host", "192.0.2.1", "--json", "watch", "--count", "1"])
    lines = [line for line in watched.output.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["event"] == "AppChanged"
    assert payload["app"]["name"] == "Netflix"


def test_errors_are_reported_cleanly(fake_tv: type[FakeTV]) -> None:
    class BrokenTV(FakeTV):
        async def state(self) -> TVState:
            raise SamsungTVError("TV unreachable")

    common.SamsungTV = BrokenTV  # type: ignore[assignment]
    result = CliRunner().invoke(cli, ["--host", "192.0.2.1", "state"])
    assert result.exit_code == 1
    assert "Error: TV unreachable" in result.output
    assert "Traceback" not in result.output


def test_parse_helpers_and_key_aliases() -> None:
    assert common._parse_params(("a=1", "b=true", "c=hello", "d=[1,2]")) == {
        "a": 1,
        "b": True,
        "c": "hello",
        "d": [1, 2],
    }
    with pytest.raises(click.BadParameter):
        common._parse_params(("novalue",))
    assert common._normalize_key("Home") == "KEY_HOME"
    assert common._normalize_key("KEY_ENTER") == "KEY_ENTER"
    assert common._normalize_key("unknown") == "unknown"


def test_cli_partial_capabilities(fake_tv, monkeypatch):
    from aiosamsungtv.capabilities import Capabilities

    async def report(self):
        return Capabilities({"FrameTVSupport": False}, {"AVTransport": ("Play",)}, None, {"dial": "timeout"})

    monkeypatch.setattr(fake_tv, "capabilities", report, raising=False)
    result = invoke(["--host", "192.0.2.1", "--json", "capabilities"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["flags"]["FrameTVSupport"] is False
    assert data["upnp"] == {"AVTransport": ["Play"]}
    assert data["dial"] is None and data["errors"] == {"dial": "timeout"}


def test_power_off_passes_method_and_timeout(fake_tv: type[FakeTV]) -> None:
    result = invoke(["--host", "192.0.2.1", "power", "off", "--method", "ip", "--timeout", "5"])
    assert result.exit_code == 0
    assert "TV is off" in result.output
    assert ("power_off", {"method": "ip", "timeout": 5.0}) in _all_calls(fake_tv)


def test_cli_port_overrides_reach_client(fake_tv: type[FakeTV]) -> None:
    result = invoke(
        [
            "--host",
            "192.0.2.1",
            "--ip-port",
            "1515",
            "--rest-port",
            "8002",
            "--remote-port",
            "8001",
            "--mobilebff-port",
            "8001",
            "apps",
            "status",
            "Netflix",
        ]
    )
    assert result.exit_code == 0
    assert fake_tv.instances[-1].ports == {
        "ip_port": 1515,
        "rest_port": 8002,
        "remote_port": 8001,
        "mobilebff_port": 8001,
    }


def test_configured_pairing_name(fake_tv, tmp_path, monkeypatch):
    def name(*args):
        return json.loads(invoke([*args, "--json", "config", "show"]).output)["name"]

    assert name() == "aiosamsungtv"
    (tmp_path / "config.json").write_text('{"name":"Living room"}')
    assert name() == "Living room"
    monkeypatch.setenv("AIOSAMSUNGTV_NAME", "Laptop")
    assert name() == "Laptop"
    assert name("--name", "Office") == "Office"
