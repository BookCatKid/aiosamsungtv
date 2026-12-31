import json

import pytest
from aiohttp import web

from aiosamsungtv import SamsungTV
from aiosamsungtv.capabilities import support_flags

DEVICE = """<root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>TV</friendlyName><manufacturer>Samsung</manufacturer>
<modelName>TV</modelName><UDN>uuid:sample</UDN><serviceList><service>
<serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>
<serviceId>urn:upnp-org:serviceId:RenderingControl</serviceId>
<controlURL>/control</controlURL><eventSubURL>/events</eventSubURL>
<SCPDURL>/render.xml</SCPDURL></service></serviceList></device></root>"""
SCPD = """<scpd xmlns="urn:schemas-upnp-org:service-1-0"><actionList>
<action><name>GetVolume</name></action><action><name>SetMute</name></action>
</actionList><serviceStateTable/></scpd>"""


@pytest.mark.parametrize("broken", ["", "/nservice/", "/api/v2/", "/render.xml"])
async def test_http_discovery_is_read_only_and_partial(broken):
    requests = []

    async def respond(request):
        requests.append((request.method, request.path))
        if request.path == broken:
            return web.Response(text="unavailable", status=503)
        if request.path == "/api/v2/":
            return web.json_response(
                {
                    "device": {
                        "VoiceSupport": "true",
                        "FrameTVSupport": "false",
                        "isSupport": json.dumps({"EDEN_available": True}),
                    }
                }
            )
        return web.Response(
            text={
                "/dmr": DEVICE,
                "/render.xml": SCPD,
                "/nservice/": '<root><device><Capability name="samsung" location="/local"/></device></root>',
            }[request.path],
            content_type="text/xml",
        )

    server = web.Application()
    server.router.add_route("*", "/{path:.*}", respond)
    runner = web.AppRunner(server)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        async with SamsungTV("127.0.0.1") as tv:
            tv.rest.port = tv.dial.description_port = port
            tv.upnp.description_url = f"http://127.0.0.1:{port}/dmr"
            report = await tv.capabilities()
            assert not tv.mobilebff.connected and not tv.upnp.connected
        assert sorted(requests) == [
            ("GET", path) for path in ["/api/v2/", "/dmr", "/nservice/", "/render.xml"]
        ]
        assert len(report.errors) == bool(broken)
        assert report.supports("Unknown") is None
        if broken != "/api/v2/":
            assert report.supports("FrameTVSupport") is False
            assert report.supports("VoiceSupport") is True
            assert report.supports("EDEN_available") is True
        else:
            assert report.flags is None
        if broken != "/render.xml":
            assert report.has_action("RenderingControl", "GetVolume") is True
            assert report.has_action("RenderingControl", "SetVolume") is False
        else:
            assert report.has_action("RenderingControl", "SetVolume") is None
        assert report.dial == (None if broken == "/nservice/" else {"samsung": "/local"})
    finally:
        await runner.cleanup()


def test_invalid_flags_are_unknown():
    assert support_flags({"FrameTVSupport": "N/A", "VoiceSupport": "1", "isSupport": "bad json"}) == {
        "VoiceSupport": True
    }


async def test_model_flags_and_picture_setting_gates() -> None:
    from types import SimpleNamespace

    from aiosamsungtv.capabilities import discover_model_flags, picture_setting_gate

    values_bool = {
        "com.samsung/featureconf/ud_panel_supported": True,
        "com.samsung/featureconf/hdr_support": True,
        "com.samsung/featureconf/product.peak_brightness": False,
        "com.samsung/featureconf/hdr.auto_remastering_support": False,
        "com.samsung/featureconf/hdmi.quick_media_switching_support": True,
        "com.samsung/featureconf/product.motion_plus_supported": True,
        "com.samsung/featureconf/led_clear_motion_supported": True,
        "com.samsung/featureconf/setting.menuitem.judder_reduction_support": True,
        "com.samsung/featureconf/setting.menuitem.noise_reduction_support": False,
        "com.samsung/featureconf/color_space_supported": True,
        "com.samsung/featureconf/color_space_mode_supported": True,
        "com.samsung/featureconf/hdmi_black_level_auto_supported": True,
    }
    values_int = {
        "com.samsung/featureconf/product.tv_year": 24,
        "com.samsung/featureconf/micro_dimming_type": 5,
    }

    async def system_info_bool(key: str, *, timeout=None):
        return values_bool.get(key)

    async def system_info_int(key: str, *, timeout=None):
        return values_int.get(key)

    async def numbered_int(key: str, *, timeout=None):
        return 0 if key == "56" else None

    fake = SimpleNamespace(
        system_info_bool=system_info_bool,
        system_info_int=system_info_int,
        system_info_numbered_int=numbered_int,
    )
    flags = await discover_model_flags(fake)
    assert flags.tv_year == 24
    assert flags.uhd_panel_supported is True
    assert flags.local_dimming_key == 0
    assert flags.noise_reduction_support is False
    assert flags.quick_media_switching is True

    local = picture_setting_gate("localDimmingControl", flags)
    assert local.available is False and "local dimming" in (local.reason or "")
    peak = picture_setting_gate("peakBrightnessControl", flags)
    assert peak.available is False and "not_eye_saver" in peak.requires_state
    remaster = picture_setting_gate("autoHDRRemasteringControl", flags)
    assert remaster.available is False
    amp = picture_setting_gate("autoMotionPlusControl", flags)
    assert amp.available is None and "quick_media_switching_off" in amp.requires_state
    clean = picture_setting_gate("digitalCleanViewControl", flags)
    assert "auto_motion_plus_custom" in clean.requires_state
    film = picture_setting_gate("filmModeControl", flags)
    assert "interlaced_signal" in film.requires_state
    hdmi = picture_setting_gate("hdmiBlackLevelControl", flags)
    assert "hdmi_source" in hdmi.requires_state

    # A key returning 1 enables local dimming; unknown keys remain undecided.
    from dataclasses import replace

    assert picture_setting_gate("localDimmingControl", replace(flags, local_dimming_key=1)).available is True
    unknown = replace(flags, local_dimming_key=None, uhd_panel_supported=None)
    assert picture_setting_gate("localDimmingControl", unknown).available is None
    assert (
        picture_setting_gate("HDRToneMappingControl", replace(flags, uhd_panel_supported=False)).available
        is False
    )
    assert picture_setting_gate("unknownControl", flags).available is None


async def test_art_feature_flags_and_tv_cache() -> None:
    from types import SimpleNamespace

    from aiosamsungtv.capabilities import discover_art_feature_flags

    values = {
        "com.samsung/featureconf/frame_tv": True,
        "com.samsung/featureconf/ambient_screen_support": True,
        "com.samsung/featureconf/ambient.tlog_support": False,
    }
    calls: list[str] = []

    async def system_info_bool(key: str, *, timeout=None):
        calls.append(key)
        return values.get(key)

    flags = await discover_art_feature_flags(SimpleNamespace(system_info_bool=system_info_bool))
    assert flags.frame_tv is True
    assert flags.ambient_screen_support is True
    assert flags.ambient_tlog_support is False
    assert calls == [
        "com.samsung/featureconf/frame_tv",
        "com.samsung/featureconf/ambient_screen_support",
        "com.samsung/featureconf/ambient.tlog_support",
    ]

    tv = SamsungTV("127.0.0.1")
    tv.mobilebff.system_info_bool = system_info_bool  # type: ignore[method-assign]
    cached = await tv.art_feature_flags()
    assert cached.frame_tv is True
    await tv.art_feature_flags()
    assert len(calls) == 6
