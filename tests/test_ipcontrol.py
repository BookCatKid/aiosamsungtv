from typing import Any

import pytest

from aiosamsungtv.exceptions import ProtocolError
from aiosamsungtv.ipcontrol import (
    IP_COMMANDS,
    REMOTE_KEYS,
    IpControl,
    ip_command,
)


class FakeIpControl(IpControl):
    def __init__(self, replies: dict[str, Any] | None = None) -> None:
        super().__init__("127.0.0.1")
        self.replies = replies or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def request(self, method: str, *, timeout: float | None = None, **params: Any) -> Any:
        self.calls.append((method, params))
        return self.replies.get(method, {})


def test_command_registry_is_complete() -> None:
    q80t = [command for command in IP_COMMANDS.values() if command.property_type is not None]
    assert len(q80t) == 57
    assert [command.property_type for command in q80t] == list(range(57))
    # GQ55LS03HAUXZG/IPCONTROL_LIVE.md reports -32601 even though these
    # appear in T-PTMDDEUC strings. Neither list defines every TV's capabilities.
    for name in ("getAmbientMode", "getDeviceName", "getPanelResolution", "getBasicInfo"):
        assert IP_COMMANDS[name].unconfirmed
    assert not IP_COMMANDS["getDeviceInformation"].unconfirmed
    groups = [command.group for command in q80t]
    assert groups.count("open") == 11
    assert groups.count("none_ambient") == 14
    assert groups.count("expert_picture") == 28
    assert groups.count("wall") == 4
    assert IP_COMMANDS["displayRotatorControl"].group == "open"
    assert IP_COMMANDS["hdmiBlackLevelControl"].group == "expert_picture"
    assert IP_COMMANDS["volumeControl"].group == "av"
    assert IP_COMMANDS["forwardMessage"].group == "htv"
    assert ip_command("getTVStates").helper == "DeviceControlHelper"
    assert ip_command("remoteKeyControl").keys == ("remoteKey",)
    assert ip_command("firstScreenAppControl").keys == ("applicationName",)
    assert ip_command("directVolumeControl").range == (0, 100)
    assert ip_command("speakerSelectControl").choices == (
        "Internal",
        "External",
        "AudioOut/Optical",
    )
    assert ip_command("digitalCleanViewControl").key == "digitalCleanView"
    assert ip_command("colorSpace.ColorControl").key == "colorSpace.Color"
    assert ip_command("WB2PointControl").value_type == "json"
    assert "pictureCalibrationModeControl" in IP_COMMANDS
    assert "USBSourceControl" in IP_COMMANDS
    with pytest.raises(ValueError, match="unknown IP Control command"):
        ip_command("doesNotExistControl")


def test_remote_key_map_matches_registry() -> None:
    assert len(REMOTE_KEYS) == 37
    assert REMOTE_KEYS["power"] == "KEY_POWER"
    assert REMOTE_KEYS["firstScreen"] == "KEY_HOME"
    assert REMOTE_KEYS["volumeUp"] == "KEY_VOLUP"
    assert REMOTE_KEYS["volumeDn"] == "KEY_VOLDOWN"
    assert REMOTE_KEYS["multiview"] == "KEY_MULTI_VIEW"
    assert set(REMOTE_KEYS) == set(ip_command("remoteKeyControl").choices)


async def test_state_and_basic_control_methods() -> None:
    ipc = FakeIpControl(
        {
            "getTVStates": {"inputSource": "HDMI1", "volume": 0},
            "getVideoStates": {"brightness": 10},
            "soundModeControl": {"soundMode": "Standard"},
            "speakerSelectControl": {"speakerSelect": "Internal"},
            "pictureModeControl": {"pictureMode": "Natural"},
            "pictureSizeControl": {"pictureSize": "16:9"},
            "inputSourceControl": {"inputSource": "HDMI2"},
            "directAccessControl": {"applicationName": "netflix"},
            "firstScreenAppControl": [{"applicationName": "Netflix"}],
        }
    )
    assert await ipc.get_tv_states() == {"inputSource": "HDMI1", "volume": 0}
    assert await ipc.get_video_states() == {"brightness": 10}
    assert await ipc.get_sound_mode() == "Standard"
    assert await ipc.get_speaker() == "Internal"
    assert await ipc.get_picture_mode() == "Natural"
    assert await ipc.get_picture_size() == "16:9"
    assert await ipc.get_input_source() == "HDMI2"
    assert await ipc.get_direct_access_app() == "netflix"
    assert await ipc.first_screen_apps() == ["Netflix"]
    assert await ipc.set_input("HDMI2") == {"inputSource": "HDMI2"}
    await ipc.set_sound_mode("ExternalStandard")
    await ipc.set_picture_mode("Standard")
    await ipc.set_picture_size("16:9")
    await ipc.set_speaker("AudioOut/Optical")
    await ipc.launch_app_by_name("Netflix")
    await ipc.launch_direct_access("netflix")
    await ipc.set_volume(12)
    await ipc.set_muted(True)
    await ipc.volume_up()
    await ipc.volume_down()
    await ipc.channel_up()
    await ipc.channel_down()
    await ipc.set_art_mode("on")
    await ipc.set_multiview("mode")
    await ipc.set_usb_source("USB1", "id1")
    await ipc.direct_channel("dtv", "air", "7")
    await ipc.set_power("powerOn")
    await ipc.set_orientation("Portrait")
    await ipc.get_orientation()
    await ipc.get_direct_channel()
    await ipc.set_external_speaker("Optical", "device-1")
    await ipc.call("getPanelResolution")

    calls = ipc.calls
    assert ("directVolumeControl", {"volume": "12"}) in calls
    assert ("muteControl", {"mute": "muteOn"}) in calls
    assert ("volumeUpDnControl", {"control": "volumeUp"}) in calls
    assert ("volumeUpDnControl", {"control": "volumeDn"}) in calls
    assert ("channelUpDnControl", {"control": "channelUp"}) in calls
    assert ("channelUpDnControl", {"control": "channelDn"}) in calls
    assert ("speakerSelectControl", {"speakerSelect": "AudioOut/Optical"}) in calls
    assert ("firstScreenAppControl", {"applicationName": "Netflix"}) in calls
    assert ("directAccessControl", {"applicationName": "netflix"}) in calls
    assert ("artModeControl", {"artMode": "on"}) in calls
    assert ("multiviewControl", {"multiviewMode": "mode"}) in calls
    assert ("USBSourceControl", {"deviceName": "USB1", "deviceId": "id1"}) in calls
    assert (
        "directChannelControl",
        {"atvDtv": "dtv", "airCable": "air", "channelNum": "7"},
    ) in calls
    assert ("powerControl", {"power": "powerOn"}) in calls
    assert ("displayRotatorControl", {"orientation": "portrait"}) in calls
    assert ("displayRotatorControl", {}) in calls
    assert ("directChannelControl", {}) in calls
    assert ("externalSpeakerControl", {"deviceName": "Optical", "deviceId": "device-1"}) in calls
    assert ("getPanelResolution", {}) in calls

    with pytest.raises(ValueError, match="volume"):
        await ipc.set_volume(101)
    with pytest.raises(ValueError, match="speaker"):
        await ipc.set_speaker("loud")
    with pytest.raises(ValueError, match="power"):
        await ipc.set_power("explode")
    with pytest.raises(ValueError, match="device_name"):
        await ipc.set_usb_source("", "x")
    with pytest.raises(ValueError, match="required"):
        await ipc.direct_channel("DTV", "", "7")
    with pytest.raises(ValueError, match="orientation"):
        await ipc.set_orientation("sideways")
    with pytest.raises(ValueError, match="required"):
        await ipc.set_external_speaker("", "id")


async def test_picture_int_controls_and_ranges() -> None:
    ipc = FakeIpControl()
    await ipc.set_brightness(10)
    await ipc.set_contrast(50)
    await ipc.set_sharpness(9)
    await ipc.set_color(26)
    await ipc.set_tint(0)
    await ipc.set_backlight(40)
    assert ipc.calls == [
        ("brightnessControl", {"brightness": 10}),
        ("contrastControl", {"contrast": 50}),
        ("sharpnessControl", {"sharpness": 9}),
        ("colorControl", {"color": 26}),
        ("tintControl", {"tint": 0}),
        ("backlightControl", {"backlight": 40}),
    ]
    with pytest.raises(ValueError, match="brightness"):
        await ipc.set_brightness(999)


async def test_expert_picture_get_and_set() -> None:
    ipc = FakeIpControl({"digitalCleanViewControl": {"digitalCleanView": "Off"}})
    assert await ipc.get_expert_picture("digitalCleanViewControl") == {"digitalCleanView": "Off"}

    await ipc.set_expert_picture("digitalCleanViewControl", "Off")
    await ipc.set_expert_picture("backlightControl", 40)
    await ipc.set_expert_picture(
        "WB2PointControl",
        {"R-Gain": 0, "G-Gain": 0, "B-Gain": 0, "R-Offset": 0, "G-Offset": 0, "B-Offset": 0},
    )
    await ipc.set_expert_picture("backlightControl", backlight=35)
    assert ipc.calls[1:] == [
        ("digitalCleanViewControl", {"digitalCleanView": "Off"}),
        ("backlightControl", {"backlight": 40}),
        (
            "WB2PointControl",
            {"R-Gain": 0, "G-Gain": 0, "B-Gain": 0, "R-Offset": 0, "G-Offset": 0, "B-Offset": 0},
        ),
        ("backlightControl", {"backlight": 35}),
    ]
    with pytest.raises(ValueError, match="not an expert-picture"):
        await ipc.get_expert_picture("getTVStates")
    with pytest.raises(ValueError, match="not an expert-picture"):
        await ipc.set_expert_picture("getTVStates", "x")
    with pytest.raises(ValueError, match="needs at least one parameter"):
        await ipc.set_expert_picture("backlightControl")
    with pytest.raises(ValueError, match="either value or keyword"):
        await ipc.set_expert_picture("backlightControl", 10, backlight=10)
    with pytest.raises(ValueError, match="brightness"):
        await ipc.set_expert_picture("brightnessControl", 500)


async def test_keys_apps_wall_and_call_validation() -> None:
    ipc = FakeIpControl()
    await ipc.send_key("firstScreen")
    assert ipc.calls[-1] == ("remoteKeyControl", {"remoteKey": "firstScreen"})
    with pytest.raises(ValueError, match="unknown remote_key"):
        await ipc.send_key("KEY_HOME")
    with pytest.raises(ValueError, match="unknown remote_key"):
        await ipc.send_key("nope")

    await ipc.get_external_speakers()
    await ipc.get_usb_sources()
    await ipc.get_wall_ambient_id()
    await ipc.get_wall_box_states()
    await ipc.get_wall_cabinet_group_ids()
    await ipc.get_wall_cabinet_states("group1")
    await ipc.call("getTVStates")
    await ipc.call("inputSourceControl", inputSource="HDMI1")
    assert ipc.calls[1:] == [
        ("externalSpeakerControl", {}),
        ("USBSourceControl", {}),
        ("ambientControl", {}),
        ("getBoxStates", {}),
        ("getCabinetGroupIds", {}),
        ("getCabinetStates", {"groupId": "group1"}),
        ("getTVStates", {}),
        ("inputSourceControl", {"inputSource": "HDMI1"}),
    ]
    with pytest.raises(ValueError, match="unknown IP Control command"):
        await ipc.call("bogusControl")


async def test_device_information_gracefully_handles_method_not_found() -> None:
    from aiosamsungtv.exceptions import IpControlError

    class Unsupported(IpControl):
        async def request(self, method: str, *, timeout: float | None = None, **params: Any) -> Any:
            raise IpControlError(method, -32601, "Method not found")

    assert await Unsupported("127.0.0.1").get_device_information() is None


class _JsonResponse:
    def __init__(self, body: dict[str, Any], status: int = 200) -> None:
        self.body = body
        self.status = status

    async def text(self) -> str:
        import json

        return json.dumps(self.body)

    async def __aenter__(self) -> "_JsonResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _StaticSession:
    def __init__(self, response: Any) -> None:
        self.response = response

    def post(self, url: str, **kwargs: Any) -> Any:
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


async def test_ipcontrol_parses_top_level_error_and_unauthorized_codes() -> None:
    import aiohttp

    from aiosamsungtv.exceptions import (
        AuthenticationError,
        IpControlError,
        IpControlErrorKind,
        TVConnectionError,
    )

    ipc = IpControl("127.0.0.1", token="revoked")
    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"code": -32010, "message": "Unauthorized access", "data": "bad token"})
    )
    with pytest.raises(AuthenticationError, match="pair_ip_control") as auth:
        await ipc.request("getTVStates")
    assert auth.value.code == -32010
    assert auth.value.data == "bad token"

    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"code": -32700, "message": "Parse error"})
    )
    with pytest.raises(AuthenticationError, match="pair_ip_control") as stale:
        await ipc.request("getTVStates")
    assert stale.value.code == -32700

    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"code": -32601, "message": "Method not found"})
    )
    with pytest.raises(IpControlError) as unsupported:
        await ipc.request("getDeviceInformation")
    assert unsupported.value.code == -32601
    assert unsupported.value.kind is IpControlErrorKind.UNAVAILABLE

    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse(
            {
                "code": -32003,
                "message": "Server error",
                "data": "Invalid operation",
            }
        )
    )
    with pytest.raises(IpControlError, match=r"Invalid operation") as mode_locked:
        await ipc.request("directVolumeControl", volume="10")
    assert mode_locked.value.data == "Invalid operation"
    assert mode_locked.value.kind is IpControlErrorKind.MODE_LOCKED

    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"error": {"code": -32001, "message": "Server error", "data": "Not supported model"}})
    )
    with pytest.raises(IpControlError) as model:
        await ipc.request("localDimmingControl")
    assert model.value.kind is IpControlErrorKind.UNSUPPORTED
    assert model.value.data == "Not supported model"

    no_token = IpControl("127.0.0.1")
    no_token._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"code": -32700, "message": "Parse error"})
    )
    with pytest.raises(IpControlError) as parse:
        await no_token.request("getTVStates")
    assert parse.value.kind is IpControlErrorKind.PROTOCOL

    ipc._get_session = lambda: _StaticSession(  # type: ignore[method-assign]
        _JsonResponse({"result": {"inputSource": "HDMI1"}})
    )
    assert await ipc.request("getTVStates") == {"inputSource": "HDMI1"}

    ipc._get_session = lambda: _StaticSession(TimeoutError("slow"))  # type: ignore[method-assign]
    with pytest.raises(TVConnectionError) as timeout:
        await ipc.request("getTVStates")
    assert timeout.value.ambiguous is True

    class Refused(aiohttp.ClientConnectorError):
        def __init__(self) -> None:
            pass

    ipc._get_session = lambda: _StaticSession(Refused())  # type: ignore[method-assign]
    with pytest.raises(TVConnectionError) as refused:
        await ipc.request("getTVStates")
    assert refused.value.ambiguous is False


async def test_ipcontrol_pair_clears_old_token_and_restores_on_failure() -> None:
    from aiosamsungtv.exceptions import AuthenticationError

    class PairingIp(IpControl):
        def __init__(self, reply: Any = None, error: BaseException | None = None) -> None:
            self.saved: list[str] = []
            super().__init__("127.0.0.1", token="old", on_token=self.saved.append)
            self.reply = reply
            self.error = error
            self.seen_tokens: list[str | None] = []

        async def request(self, method: str, *, timeout: float | None = None, **params: Any) -> Any:
            assert method == "createAccessToken"
            self.seen_tokens.append(self.token)
            if self.error is not None:
                raise self.error
            return self.reply

    ipc = PairingIp({"AccessToken": "new"})
    assert await ipc.pair() == "new"
    assert ipc.seen_tokens == ["old"]
    assert ipc.token == "new"
    assert ipc.saved == ["new"]

    ipc = PairingIp(error=AuthenticationError("denied"))
    with pytest.raises(AuthenticationError, match="denied"):
        await ipc.pair()
    assert ipc.seen_tokens == ["old"]
    assert ipc.token == "old"
    assert ipc.saved == []

    ipc = PairingIp({})
    with pytest.raises(AuthenticationError, match="did not return"):
        await ipc.pair()
    assert ipc.token == "old"


async def test_ipcontrol_typed_response_models() -> None:
    from aiosamsungtv.models import (
        ChannelInfo,
        DeviceInformation,
        ExternalSpeaker,
        TvStateInfo,
        VideoStateInfo,
    )

    ipc = FakeIpControl(
        {
            "getDeviceInformation": {
                "modelID": "25_PTM_FTV",
                "FWVersion": "T-PTMFAKUC-0090-1296.8",
                "serialNumber": "SECRET",
            },
            "getTVStates": {
                "inputSource": "HDMI4",
                "mute": "muteOn",
                "pictureMode": "Ambient",
                "pictureSize": "16:9",
                "soundMode": "Standard",
                "speakerSelect": "internal",
                "volume": "14",
            },
            "getVideoStates": {
                "brightness": 0,
                "color": 15,
                "contrast": 50,
                "sharpness": 10,
                "tint": -2,
            },
            "directChannelControl": {
                "atvDtv": "tvplus",
                "airCable": "cable",
                "channelNum": "1001",
            },
            "externalSpeakerControl": [
                {"deviceName": "Soundbar", "deviceId": "RCV-1"},
                {"deviceName": "Wi-Fi", "deviceId": "NET-1"},
            ],
        }
    )
    info = await ipc.device_information()
    assert info == DeviceInformation(
        model_id="25_PTM_FTV",
        firmware_version="T-PTMFAKUC-0090-1296.8",
        serial_number="SECRET",
        raw=info.raw,
    )
    assert "SECRET" not in repr(info)
    state = await ipc.tv_state_info()
    assert state == TvStateInfo(
        input_source="HDMI4",
        mute="muteOn",
        muted=True,
        picture_mode="Ambient",
        picture_size="16:9",
        sound_mode="Standard",
        speaker_select="internal",
        volume=14,
        raw=state.raw,
    )
    video = await ipc.video_state_info()
    assert video == VideoStateInfo(brightness=0, color=15, contrast=50, sharpness=10, tint=-2, raw=video.raw)
    channel = await ipc.channel_info()
    assert channel == ChannelInfo(atv_dtv="tvplus", air_cable="cable", channel_num="1001", raw=channel.raw)
    speakers = await ipc.external_speakers()
    assert speakers == (
        ExternalSpeaker(
            device_name="Soundbar", device_id="RCV-1", raw={"deviceName": "Soundbar", "deviceId": "RCV-1"}
        ),
        ExternalSpeaker(
            device_name="Wi-Fi", device_id="NET-1", raw={"deviceName": "Wi-Fi", "deviceId": "NET-1"}
        ),
    )
    assert await FakeIpControl({"externalSpeakerControl": {}}).external_speakers() == ()


async def test_ipcontrol_refusal_cache_is_state_scoped() -> None:
    from aiosamsungtv.capabilities import RefusalCache
    from aiosamsungtv.exceptions import IpControlError, IpControlErrorKind

    class SequenceSession:
        def __init__(self) -> None:
            self.responses = [
                _JsonResponse({"code": -32003, "message": "Server error", "data": "Invalid operation"}),
                _JsonResponse({"result": {"ok": True}}),
                _JsonResponse({"code": -32601, "message": "Method not found"}),
                _JsonResponse({"code": -32601, "message": "Method not found"}),
                _JsonResponse({"code": -32001, "message": "Server error", "data": "Not supported model"}),
            ]
            self.calls = 0

        def post(self, url: str, **kwargs: Any) -> Any:
            self.calls += 1
            response = self.responses.pop(0)
            return response

    cache = RefusalCache()
    cache.set_context(model="26_PTM_FTV", firmware="T-PTMHDEUC-0100", state="on|HDMI4|None")
    session = SequenceSession()
    ipc = IpControl("127.0.0.1", token="token", refusal_cache=cache)
    ipc._get_session = lambda: session  # type: ignore[method-assign]

    with pytest.raises(IpControlError) as first:
        await ipc.request("peakBrightnessControl", peakBrightness="High")
    assert first.value.kind is IpControlErrorKind.MODE_LOCKED
    assert session.calls == 1
    assert cache.lookup("peakBrightnessControl", {"peakBrightness": "High"}) is not None
    with pytest.raises(IpControlError) as cached:
        await ipc.request("peakBrightnessControl", peakBrightness="High")
    assert cached.value is not first.value
    assert cached.value.code == first.value.code and cached.value.data == first.value.data
    assert session.calls == 1

    # Different value is a different cache key and sends a request.
    assert await ipc.request("peakBrightnessControl", peakBrightness="Medium") == {"ok": True}
    assert session.calls == 2
    assert cache.lookup("peakBrightnessControl", {"peakBrightness": "Medium"}) is None

    # -32601 is temporary/unlatched: both calls hit the TV.
    for _ in range(2):
        with pytest.raises(IpControlError) as unavailable:
            await ipc.request("displayRotatorControl")
        assert unavailable.value.kind is IpControlErrorKind.UNAVAILABLE
    assert session.calls == 4

    # -32001 latches for the same model/firmware/state but clears on a state change.
    with pytest.raises(IpControlError) as unsupported:
        await ipc.request("localDimmingControl")
    assert unsupported.value.kind is IpControlErrorKind.UNSUPPORTED
    with pytest.raises(IpControlError):
        await ipc.request("localDimmingControl")
    assert session.calls == 5
    cache.set_context(state="on|HDMI1|None")
    assert cache.lookup("localDimmingControl", {}) is None
    cache.set_context(model="another-model")
    assert cache.lookup("peakBrightnessControl", {"peakBrightness": "High"}) is None


@pytest.mark.parametrize(
    ("method", "key", "value"),
    [
        ("colorSpaceControl", "colorSpace", "Native"),
        ("contrastEnhancerControl", "contrastEnhancer", "High"),
        ("HDRToneMappingControl", "HDRToneMapping", "Static"),
        ("autoMotionPlusControl", "autoMotionPlus", "Custom"),
        ("digitalCleanViewControl", "digitalCleanView", "Standard"),
        ("AMP.blurReductionControl", "AMP.blurReduction", 3),
        ("AMP.judderReductionControl", "AMP.judderReduction", 3),
        ("AMP.LEDClearMotionControl", "AMP.LEDClearMotion", "On"),
    ],
)
async def test_frame_2024_picture_writes(method, key, value):
    """QE55LS03DAUXXN/IPCONTROL_LIVE.md, measured setter examples."""
    ipc = FakeIpControl()
    await ipc.set_expert_picture(method, value)
    assert ipc.calls == [(method, {key: value})]


async def test_newer_tuner_getter_and_complete_speaker_write():
    ipc = FakeIpControl(
        {"directChannelControl": {"atvDtv": "tvplus", "airCable": "cable", "channelNum": "1001"}}
    )
    assert (await ipc.call("directChannelControl"))["channelNum"] == "1001"
    with pytest.raises(ValueError, match="deviceId"):
        await ipc.call("externalSpeakerControl", deviceName="Receiver")
    with pytest.raises(ValueError, match="read-only"):
        await ipc.call("getTVStates", unexpected=True)


async def test_multiview_getter() -> None:
    ipc = FakeIpControl({"multiviewControl": [{"multiviewMode": "Off"}]})
    assert await ipc.get_multiview() == [{"multiviewMode": "Off"}]
    assert ipc.calls[-1] == ("multiviewControl", {})


async def test_ipcontrol_call_rejects_missing_required_parameters() -> None:
    ipc = FakeIpControl()
    with pytest.raises(ValueError, match="requires parameters: control"):
        await ipc.call("volumeUpDnControl")
    with pytest.raises(ValueError, match="atvDtv, airCable"):
        await ipc.call("directChannelControl", channelNum="1001")
    with pytest.raises(ValueError, match="remoteKey"):
        await ipc.call("remoteKeyControl")
    assert ipc.calls == []


async def test_power_getter_force_reboot_and_picture_getters() -> None:
    ipc = FakeIpControl(
        {
            "powerControl": {"power": "powerOff"},
            "brightnessControl": {"brightness": "2"},
            "contrastControl": {"contrast": 50},
            "sharpnessControl": {"sharpness": 9},
            "colorControl": {"color": 26},
            "tintControl": {"tint": 0},
            "backlightControl": {"backlight": 17},
            "artModeControl": {"artMode": "artModeOn"},
        }
    )
    assert await ipc.get_power() == "powerOff"
    await ipc.set_power("force-reboot")
    assert ipc.calls[-1] == ("powerControl", {"power": "force-reboot"})
    assert await ipc.get_brightness() == 2
    assert await ipc.get_contrast() == 50
    assert await ipc.get_sharpness() == 9
    assert await ipc.get_color() == 26
    assert await ipc.get_tint() == 0
    assert await ipc.get_backlight() == 17
    assert await ipc.get_art_mode() == "artModeOn"


async def test_ipcontrol_envelope_fixture_token_omission_and_string_response_id() -> None:
    bodies: list[dict[str, Any]] = []
    replies = iter(
        [
            {"jsonrpc": "2.0", "id": "1", "result": {"inputSource": "HDMI1"}},
            {"jsonrpc": "2.0", "id": "2", "result": {}},
            {"jsonrpc": "2.0", "id": "3", "result": {"AccessToken": "new-token"}},
        ]
    )

    class RecordingResponse(_JsonResponse):
        pass

    class Session:
        def post(self, url: str, **kwargs: Any) -> Any:
            bodies.append(kwargs["json"])
            return RecordingResponse(next(replies))

    ipc = IpControl("127.0.0.1", token="token")
    ipc._get_session = lambda: Session()  # type: ignore[method-assign]
    assert await ipc.request("getTVStates") == {"inputSource": "HDMI1"}
    await ipc.set_picture_mode("Standard")
    token = await ipc.pair(timeout=1)
    assert token == "new-token"
    assert bodies[0]["jsonrpc"] == "2.0"
    assert isinstance(bodies[0]["id"], int)
    assert bodies[0]["method"] == "getTVStates"
    assert bodies[0]["params"] == {"AccessToken": "token"}
    assert bodies[1]["params"] == {"AccessToken": "token", "pictureMode": "Standard"}
    assert bodies[2] == {"jsonrpc": "2.0", "id": 3, "method": "createAccessToken"}
    assert "params" not in bodies[2]


@pytest.mark.parametrize("response", [{"id": "999", "result": {}}, {"id": "1"}])
async def test_incomplete_or_unrelated_reply_cannot_confirm_write(response):
    ipc = IpControl("127.0.0.1", token="paired")
    ipc._get_session = lambda: _StaticSession(_JsonResponse(response))
    with pytest.raises(ProtocolError) as error:
        await ipc.set_picture_mode("Standard")
    assert error.value.ambiguous
