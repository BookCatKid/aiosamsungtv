import inspect
import json
from typing import Any

import pytest

from aiosamsungtv.art import ART_CHANNEL, ART_REQUEST_EVENT, ART_REQUESTS, ART_RESPONSE_EVENT, Art
from aiosamsungtv.art_models import ArtContent, ArtDeviceInfo, ArtSetting
from aiosamsungtv.exceptions import ArtError, ProtocolError, UnsupportedFeatureError


class FakeChannel:
    timeout = 1.0

    def __init__(self) -> None:
        self.listeners: list[Any] = []
        self.sent: list[dict[str, Any]] = []
        self.responses: dict[str, dict[str, Any]] = {
            "set_brightness": {"value": 25},
            "set_art_picture_mode": {"value": 4},
            "set_color_temperature": {"value": 2},
            "set_motion_sensitivity": {"value": "2"},
            "set_motion_timer": {"value": "60"},
            "set_brightness_sensor_setting": {"value": "on"},
            "reset_brightness": {"brightness_value": 25},
            "set_photo_filter": {"content_id": "c1"},
            "change_favorite": {"content_id": "c1", "status": "on"},
            "change_matte": {"content_id": "c1", "matte_id": "modern"},
            "select_image": {"content_id": "c1"},
            "delete_image_list": {"content_id_list": ["c1"]},
            "start_preview": {},
            "stop_preview": {},
            "get_photo_filter_thumbnail_list": {"conn_info": "conn"},
            "preview_image": {"event": "ready_to_use"},
            "send_image_list": {"conn_info": "conn"},
            "cancel_image_list": {"event": "cancel_image_list"},
            "set_bl_adjustment": {"stat": "ok"},
            "bl_auto_wall_pattern": {"stat": "ok", "key": "k"},
            "bl_image": {"stat": "ok"},
            "bl_marker": {"stat": "ok", "key": "k"},
            "buy_content": {},
            "enabled_routine": {"stat": "ok"},
            "update_routine": {"stat": "ok"},
            "update_ambient_frame": {"stat": "ok"},
            "update_ambient_setting": {"stat": "ok"},
            "update_ambient_wallpaper": {"stat": "ok"},
        }
        self.status = "off"

    def add_disconnect_listener(self, callback: Any) -> None:
        self.disconnect = callback

    def add_event_listener(self, callback: Any) -> None:
        self.listeners.append(callback)

    async def close(self) -> None:
        return None

    async def emit(self, event: str, data: Any = None, *, to: str | None = "host") -> None:
        self.sent.append({"event": event, "data": data, "to": to})
        payload = json.loads(data)
        name = payload["request"]
        if name == "set_artmode_status" and payload.get("value") == self.status:
            return
        if name == "get_artmode_status":
            body = {"event": "artmode_status", "value": self.status, "request_id": payload["request_id"]}
        elif name == "set_artmode_status":
            self.status = payload["value"]
            body = {"event": "art_mode_changed", "status": self.status, "request_id": payload["request_id"]}
        elif name == "get_artmode_settings":
            body = {
                "event": "get_artmode_settings",
                "request_id": payload["request_id"],
                "data": json.dumps(
                    [
                        {"item": "brightness", "value": "25", "min": "0", "max": "50"},
                        {
                            "item": "motion_timer",
                            "value": "60",
                            "valid_values": json.dumps(["off", "60"]),
                        },
                    ]
                ),
            }
        elif name == "get_device_info":
            body = {
                "event": "get_device_info",
                "request_id": payload["request_id"],
                "current_rotation_status": "1",
                "support_brightness_sensor": "true",
                "support_motion_sensor": "false",
                "resolution_type": "4K",
                "support_color_tone": "yes",
                "support_myshelf": "N",
                "support_subscription_hub": "Y",
            }
        elif name == "get_content_list":
            body = {
                "event": "get_content_list",
                "request_id": payload["request_id"],
                "content_list": json.dumps([{"content_id": "c1", "category_id": "MY-C0002"}]),
            }
        elif name == "get_matte_list":
            body = {
                "event": "get_matte_list",
                "request_id": payload["request_id"],
                "matte_type_list": json.dumps([{"matte_type_id": "modern"}]),
            }
        elif name not in self.responses:
            raise AssertionError(f"No Art response fixture for {name}")
        if name in self.responses:
            body = {**self.responses[name], "request_id": payload["request_id"]}
        for callback in list(self.listeners):
            result = callback(ART_RESPONSE_EVENT, {"event": ART_RESPONSE_EVENT, "data": json.dumps(body)})
            if inspect.isawaitable(result):
                await result


async def test_art_request_envelope_and_convenience_methods() -> None:
    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]

    assert await art.get_artmode_status() == "off"
    assert await art.set_artmode_status("off") is None
    response = await art.set_artmode_status("on")
    assert response is not None and response["status"] == "on"
    assert await art.get_artmode_status() == "on"
    assert await art.set_artmode_status("on") is None

    settings = await art.get_artmode_settings()
    assert settings == [
        ArtSetting("brightness", "25", "0", "50", ()),
        ArtSetting("motion_timer", "60", None, None, ("off", "60")),
    ]
    info = await art.get_device_info()
    assert info == ArtDeviceInfo(
        current_rotation_status=1,
        support_brightness_sensor=True,
        support_motion_sensor=False,
        resolution_type="4K",
        support_color_tone=True,
        support_myshelf=False,
        support_subscription_hub=True,
    )
    content = await art.get_content_list("MY-C0002")
    assert content == [ArtContent("c1", "MY-C0002")]

    first = json.loads(channel.sent[0]["data"])
    assert channel.sent[0]["event"] == ART_REQUEST_EVENT
    assert first["request"] == "get_artmode_status"
    assert first["request_id"] and first["id"]

    await art.request("set_brightness", value=25)
    payload = json.loads(channel.sent[-1]["data"])
    assert payload["request"] == "set_brightness" and payload["value"] == 25

    with pytest.raises(UnsupportedFeatureError, match="not in the Art app request map"):
        await art.request("get_brightness")
    await art.close()


async def test_art_error_routing_broadcast_and_cancel_request_id() -> None:
    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    seen: list[tuple[str, dict[str, Any]]] = []

    def listener(event: str, data: Any) -> None:
        seen.append((event, dict(data)))

    art.add_broadcast_listener(listener)
    channel.responses["get_current_artwork"] = {
        "event": "error",
        "request_id": "1",
        "error_code": "-7",
        "request_data": "{}",
    }
    with pytest.raises(ArtError) as error:
        await art.request("get_current_artwork")
    assert error.value.code == -7
    assert error.value.name == "INVALID_PARAMETER"

    # A broadcast without pending request reaches listeners, including rotation changes.
    for callback in channel.listeners:
        callback(
            ART_RESPONSE_EVENT,
            {
                "event": ART_RESPONSE_EVENT,
                "data": json.dumps({"event": "rotation_changed", "current_rotation_status": 2}),
            },
        )
    assert seen == [("rotation_changed", {"event": "rotation_changed", "current_rotation_status": 2})]

    # cancel_image_list can target a previous request_id.
    await art.request("cancel_image_list", request_id="old-request")
    payload = json.loads(channel.sent[-1]["data"])
    assert payload["request"] == "cancel_image_list"
    assert payload["request_id"] == "old-request"
    art.remove_broadcast_listener(listener)
    await art.close()


def test_art_requests_match_firmware_tables() -> None:
    # QN55LS03FAFXZA/WEBSOCKET_DECOMPILED.md, Art and COSS tables at 576e7f06.
    assert sorted(ART_REQUESTS) == [
        "api_version",
        "bl_auto_wall_pattern",
        "bl_image",
        "bl_marker",
        "buy_content",
        "cancel_image_list",
        "change_favorite",
        "change_matte",
        "current_app",
        "delete_image_list",
        "enabled_routine",
        "get_art_picture_mode",
        "get_artmode_settings",
        "get_artmode_status",
        "get_content_list",
        "get_content_matte_list",
        "get_current_artwork",
        "get_current_rotation",
        "get_device_info",
        "get_matte_list",
        "get_photo_filter_list",
        "get_photo_filter_thumbnail_list",
        "get_slideshow_status",
        "get_sso_login_status",
        "get_subscription_list",
        "get_subscription_user_list",
        "get_thumbnail_list",
        "preview_image",
        "reset_brightness",
        "routine_available_app_list",
        "select_image",
        "send_image",
        "send_image_list",
        "send_image_list_with_launch",
        "set_art_picture_mode",
        "set_artmode_status",
        "set_bl_adjustment",
        "set_brightness",
        "set_brightness_sensor_setting",
        "set_color_temperature",
        "set_motion_sensitivity",
        "set_motion_timer",
        "set_photo_filter",
        "set_slideshow_status",
        "start_preview",
        "stop_preview",
        "subscribe",
        "tv_information",
        "unsubscribe",
        "update_ambient_frame",
        "update_ambient_setting",
        "update_ambient_wallpaper",
        "update_routine",
        "update_template_config",
    ]
    assert ART_CHANNEL == "com.samsung.art-app"


async def test_art_typed_broadcast_models_and_raw_listener() -> None:
    from aiosamsungtv.art_events import (
        ArtFavoriteChanged,
        ArtImageAdded,
        ArtImageListAdded,
        ArtImageSelected,
        ArtModeChanged,
        ArtRotationChanged,
        ArtSlideshowChanged,
    )

    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    typed: list[object] = []
    raw: list[str] = []
    art.add_event_listener(typed.append)
    art.add_broadcast_listener(lambda event, data: raw.append(event))

    async def push(body: dict[str, Any]) -> None:
        for callback in channel.listeners:
            result = callback(ART_RESPONSE_EVENT, {"event": ART_RESPONSE_EVENT, "data": json.dumps(body)})
            if inspect.isawaitable(result):
                await result

    await push({"event": "art_mode_changed", "status": "on"})
    await push(
        {
            "event": "image_added",
            "content_id": "c1",
            "category_id": "MY-C0002",
            "matte_id": "shadowbox_polar",
            "portrait_matte_id": "flexible_polar",
            "width": "3840",
            "height": "2160",
        }
    )
    await push(
        {
            "event": "image_selected",
            "content_id": "c1",
            "matte_id": "modern",
            "portrait_matte_id": "",
            "is_shown": "Yes",
        }
    )
    await push({"event": "favorite_changed", "content_id": "c1", "status": "on"})
    await push(
        {
            "event": "slideshow_changed",
            "value": "60",
            "category_id": "MY-C0002",
            "sub_category_id": "",
            "type": "slideshow",
        }
    )
    await push({"event": "rotation_changed", "current_rotation_status": "2"})
    await push({"event": "image_list_added", "content_list": json.dumps([{"content_id": "c2"}])})
    await art.close()

    assert typed == [
        ArtModeChanged(name="art_mode_changed", status="on"),
        ArtImageAdded(
            name="image_added",
            content_id="c1",
            category_id="MY-C0002",
            matte_id="shadowbox_polar",
            portrait_matte_id="flexible_polar",
            width=3840,
            height=2160,
        ),
        ArtImageSelected(
            name="image_selected",
            content_id="c1",
            matte_id="modern",
            portrait_matte_id="",
            is_shown="Yes",
        ),
        ArtFavoriteChanged(name="favorite_changed", content_id="c1", status="on"),
        ArtSlideshowChanged(
            name="slideshow_changed",
            value="60",
            category_id="MY-C0002",
            sub_category_id="",
            slideshow_type="slideshow",
        ),
        ArtRotationChanged(name="rotation_changed", current_rotation_status=2),
        ArtImageListAdded(name="image_list_added", content_list=({"content_id": "c2"},)),
    ]
    assert raw == [
        "art_mode_changed",
        "image_added",
        "image_selected",
        "favorite_changed",
        "slideshow_changed",
        "rotation_changed",
        "image_list_added",
    ]


async def test_art_typed_responses_and_coss_helpers() -> None:
    channel = FakeChannel()
    channel.responses.update(
        {
            "get_current_artwork": {
                "event": "get_current_artwork",
                "content_id": "c1",
                "matte_id": "modern",
                "portrait_matte_id": "flexible",
                "category_id": "MY-C0002",
                "content_type": "myphoto",
            },
            "get_current_rotation": {"event": "get_current_rotation", "current_rotation_status": "2"},
            "get_art_picture_mode": {"event": "get_art_picture_mode", "art_picture_mode": 3},
            "get_matte_list": {
                "event": "get_matte_list",
                "matte_type_list": json.dumps([{"matte_type_id": "modern"}]),
                "matte_color_list": json.dumps([{"color": "polar", "R": 1, "G": 2, "B": 3}]),
            },
            "get_content_matte_list": {
                "event": "get_content_matte_list",
                "content_matte_list": json.dumps(
                    [{"content_id": "c1", "matte_id": "modern", "portrait_matte_id": "flexible"}]
                ),
            },
            "get_photo_filter_list": {
                "event": "get_photo_filter_list",
                "filter_list": json.dumps([{"filter_id": "f1"}]),
            },
            "get_slideshow_status": {
                "event": "get_slideshow_status",
                "value": "60",
                "category_id": "MY-C0002",
                "sub_category_id": "",
                "current_content_id": "c1",
                "type": "slideshow",
                "content_list": json.dumps([{"content_id": "c1", "category_id": "MY-C0002"}]),
            },
            "get_sso_login_status": {"event": "get_sso_login_status", "is_logged_in": "Yes"},
            "current_app": {
                "event": "current_app",
                "stat": "ok",
                "current_app_id": "ambient",
                "ambient_mode": "on",
            },
            "tv_information": {
                "event": "tv_information",
                "stat": "ok",
                "lang": "en",
                "countrycode": "US",
                "modelid": "25_PTM_FTV",
                "firmcode": "F",
                "resolution": "3840x2160",
                "smartTVclient": "x",
                "DUID": "duid",
                "color_sensor": "1",
                "lifeStyleType": "Frame",
                "serif": "N",
            },
            "get_thumbnail_list": {
                "event": "get_thumbnail_list",
                "content_id": "c1",
                "file_type": "png",
                "content_list": [],
                "conn_info": {"connection_id": "abc", "d2d_mode": 1},
            },
            "send_image": {
                "event": "ready_to_use",
                "stat": "ok",
                "conn_info": {"connection_id": "abc", "d2d_mode": 1},
            },
            "send_image_list_with_launch": {
                "event": "ready_to_use",
                "stat": "ok",
                "conn_info": "conn",
            },
        }
    )
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]

    artwork = await art.get_current_artwork()
    assert artwork.content_id == "c1" and artwork.content_type == "myphoto"
    assert await art.get_current_rotation() == 2
    assert await art.get_art_picture_mode() == 3
    assert (await art.set_art_picture_mode(4))["value"] == 4
    mattes = await art.get_matte_list()
    assert len(mattes.matte_types) == 1
    assert mattes.matte_colors[0].color == "polar"
    assert (mattes.matte_colors[0].red, mattes.matte_colors[0].green, mattes.matte_colors[0].blue) == (
        1,
        2,
        3,
    )
    assert (await art.get_content_matte_list("MY-C0002"))[0].content_id == "c1"
    assert (await art.get_photo_filter_list())[0].filter_id == "f1"
    slideshow = await art.get_slideshow_status()
    assert slideshow.value == "60" and slideshow.content_list[0].content_id == "c1"
    assert await art.get_sso_login_status() is True
    app = await art.get_current_app()
    assert app.stat == "ok" and app.current_app_id == "ambient" and app.ambient_mode == "on"
    info = await art.get_tv_information()
    assert info.model_id == "25_PTM_FTV" and info.country_code == "US" and info.serif == "N"
    await art.set_brightness(25)
    await art.set_color_temperature(2)
    await art.set_motion_sensitivity("2")
    await art.set_motion_timer("60")
    await art.set_brightness_sensor_setting(True)
    await art.reset_brightness()
    await art.set_photo_filter("c1", "f1")
    await art.change_favorite("c1", "on")
    with pytest.raises(ValueError, match="on or off"):
        await art.change_favorite("c1", "yes")
    await art.select_image("c1", "MY-C0002", sub_category_id="s", show=True)
    await art.delete_image_list(["c1"])
    await art.start_preview("c1", "MY-C0002", matte_id="modern")
    await art.stop_preview()

    thumb = await art.get_thumbnail_list(["c1"], {"connection_id": "abc", "d2d_mode": 1})
    assert thumb.event == "get_thumbnail_list"
    assert thumb.conn_info == {"connection_id": "abc", "d2d_mode": 1}
    await art.get_photo_filter_thumbnail_list(["f1"], "conn")
    ready = await art.send_image(
        file_size=100,
        file_type="jpg",
        matte_id="modern",
        portrait_matte_id="",
        conn_info={"connection_id": "abc"},
        image_date="2026-01-01",
    )
    assert ready.event == "ready_to_use" and ready.conn_info == {"connection_id": "abc", "d2d_mode": 1}
    await art.preview_image(file_size=100, matte_id="modern", conn_info="conn")
    launched = await art.send_image_list(
        file_size=100, content_list=[{"file_name": "a.jpg"}], conn_info="conn", launch=True
    )
    assert launched.conn_info == "conn"
    await art.send_image_list(file_size=100, content_list=[{"file_name": "a.jpg"}], conn_info="conn")
    cancelled = await art.cancel_image_list("target-1")
    assert cancelled.event == "cancel_image_list"

    payloads = [json.loads(entry["data"]) for entry in channel.sent]
    by_name = {payload["request"]: payload for payload in payloads}
    assert by_name["set_brightness_sensor_setting"]["value"] == "on"
    assert by_name["set_photo_filter"] == {
        "request": "set_photo_filter",
        "content_id": "c1",
        "filter_id": "f1",
        "id": by_name["set_photo_filter"]["id"],
        "request_id": by_name["set_photo_filter"]["request_id"],
    }
    assert by_name["send_image"]["file_size"] == 100
    assert by_name["send_image"]["image_date"] == "2026-01-01"
    assert by_name["send_image_list_with_launch"]["content_list"] == [{"file_name": "a.jpg"}]
    assert by_name["cancel_image_list"]["request_id"] == "target-1"
    await art.close()


def test_art_categories_mattes_labels_and_defaults() -> None:
    from aiosamsungtv.art import ART_DISCLAIMER_GATED
    from aiosamsungtv.art_models import (
        DEFAULT_LANDSCAPE_MATTE,
        DEFAULT_PORTRAIT_MATTE,
        MATTE_COLOR_LABELS,
        MATTE_TYPE_LABELS,
        SLIDESHOW_SEEDED_CATEGORIES,
        ArtCategory,
        MatteColor,
        MatteType,
        format_matte_id,
        matte_label,
    )

    assert ArtCategory.PURCHASED == "MY-C0001"
    assert ArtCategory.MY_PHOTOS == "MY-C0002"
    assert ArtCategory.FAVORITES == "MY-C0004"
    assert ArtCategory.RECENT == "MY-C0008"
    assert ArtCategory.HISTORY == "MY-C0009"
    assert ArtCategory.PURCHASED not in SLIDESHOW_SEEDED_CATEGORIES
    assert ArtCategory.RECENT not in SLIDESHOW_SEEDED_CATEGORIES
    assert ArtCategory.MY_PHOTOS in SLIDESHOW_SEEDED_CATEGORIES
    assert len(MatteType) == 10 and len(MATTE_TYPE_LABELS) == 10
    assert len(MatteColor) == 16 and len(MATTE_COLOR_LABELS) == 16
    assert MATTE_COLOR_LABELS[MatteColor.BURGANDY] == "Burgundy"
    assert MATTE_COLOR_LABELS[MatteColor.SEAFOAM] == "Slate"
    assert MATTE_COLOR_LABELS[MatteColor.REDORANGE] == "Orange"
    assert DEFAULT_LANDSCAPE_MATTE == "shadowbox_polar"
    assert DEFAULT_PORTRAIT_MATTE == "flexible_polar"
    assert format_matte_id(MatteType.SHADOWBOX, MatteColor.POLAR) == "shadowbox_polar"
    assert format_matte_id(MatteType.NONE, MatteColor.POLAR) == "none"
    assert matte_label("shadowbox_polar") == "Shadowbox Mat - Polar"
    assert matte_label("unknown") == "unknown"
    assert len(ART_DISCLAIMER_GATED) == 11
    art = Art("127.0.0.1", channel=FakeChannel())  # type: ignore[arg-type]
    assert art.is_disclaimer_gated("select_image")
    assert not art.is_disclaimer_gated("get_current_artwork")


async def test_art_error_codes_and_disclaimer_gated_failure_surface() -> None:
    from aiosamsungtv.exceptions import ArtError, ArtErrorCode

    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    for code in ArtErrorCode:
        channel.responses["select_image"] = {
            "event": "error",
            "error_code": str(int(code)),
            "request_data": "{}",
        }
        with pytest.raises(ArtError) as caught:
            await art.request("select_image", content_id="c1", category_id="MY-C0002", show=True)
        assert caught.value.code == int(code)
        assert caught.value.name == code.name
    # A NO_PERMISSION refusal on a disclaimer-gated request is surfaced, not retried.
    assert (
        len([entry for entry in channel.sent if json.loads(entry["data"])["request"] == "select_image"]) == 15
    )
    await art.close()


async def test_art_additional_typed_broadcast_models() -> None:
    from aiosamsungtv.art_events import (
        ArtBuyCheckoutFinished,
        ArtGoToStandby,
        ArtPreviewStarted,
        ArtPreviewStopped,
        ArtPurchasedInformationUpdated,
        ArtRecentlySetUpdated,
        ArtResetMyPhoto,
        ArtSubscriptionChanged,
        ArtSubscriptionCheckoutFinished,
        ArtWakeup,
    )

    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    seen: list[object] = []
    art.add_event_listener(seen.append)

    async def push(body: dict[str, Any]) -> None:
        for callback in channel.listeners:
            result = callback(ART_RESPONSE_EVENT, {"event": ART_RESPONSE_EVENT, "data": json.dumps(body)})
            if inspect.isawaitable(result):
                await result

    for body in (
        {"event": "notify.reset_my_photo", "stat": "ok"},
        {"event": "buy_checkout_finished", "content_id": "c1", "status": "ok"},
        {"event": "subscription_checkout_finished", "subscription_id": "s1", "status": "ok"},
        {"event": "subscription_changed", "is_subscribed": "Yes"},
        {"event": "recently_set_updated", "recently_set_list": '[{"content_id":"c1"}]'},
        {"event": "preview_started"},
        {"event": "preview_stopped"},
        {"event": "go_to_standby"},
        {"event": "wakeup"},
        {"event": "purchased_information_updated"},
    ):
        await push(body)
    await art.close()
    assert seen == [
        ArtResetMyPhoto(name="notify.reset_my_photo", stat="ok"),
        ArtBuyCheckoutFinished(name="buy_checkout_finished", content_id="c1", status="ok"),
        ArtSubscriptionCheckoutFinished(
            name="subscription_checkout_finished", subscription_id="s1", status="ok"
        ),
        ArtSubscriptionChanged(name="subscription_changed", is_subscribed="Yes"),
        ArtRecentlySetUpdated(name="recently_set_updated", recently_set_list=[{"content_id": "c1"}]),
        ArtPreviewStarted(name="preview_started"),
        ArtPreviewStopped(name="preview_stopped"),
        ArtGoToStandby(name="go_to_standby"),
        ArtWakeup(name="wakeup"),
        ArtPurchasedInformationUpdated(name="purchased_information_updated"),
    ]


def test_art_slideshow_interval_and_response_models() -> None:
    from aiosamsungtv.art import ART_REQUESTS
    from aiosamsungtv.art_models import (
        ArtDeleteResult,
        ArtMatteChangeResult,
        ArtSelectionResult,
        ArtSlideshowStatus,
        ArtStatResponse,
        ArtSubscriptionResponse,
        is_documented_slideshow_interval,
        slideshow_interval_seconds,
    )

    assert slideshow_interval_seconds("15") == 900
    assert slideshow_interval_seconds("bad") is None
    assert is_documented_slideshow_interval("off") is True
    assert is_documented_slideshow_interval("15") is True
    assert is_documented_slideshow_interval("3", flash_size_gb=16) is True
    assert is_documented_slideshow_interval("3", flash_size_gb=8) is False
    assert is_documented_slideshow_interval("10") is False
    assert "update_ambient_setting" in ART_REQUESTS
    stat = ArtStatResponse.from_raw({"stat": "ok", "key": "k", "previous_app_id": "a"})
    assert stat == ArtStatResponse(
        stat="ok", key="k", previous_app_id="a", raw={"stat": "ok", "key": "k", "previous_app_id": "a"}
    )
    assert ArtSubscriptionResponse(rsp={"x": 1}).rsp == {"x": 1}
    assert ArtMatteChangeResult(content_id="c", matte_id="m").matte_id == "m"
    assert ArtDeleteResult(content_ids=("c",)).content_ids == ("c",)
    assert ArtSelectionResult(content_id="c", category_id="MY-C0002").category_id == "MY-C0002"
    assert ArtSlideshowStatus(value="off").value == "off"


async def test_art_remaining_typed_request_wrappers() -> None:
    channel = FakeChannel()
    channel.responses.update(
        {
            "select_image": {
                "event": "select_image",
                "content_id": "c1",
                "category_id": "MY-C0002",
                "sub_category_id": "",
                "matte_id": "modern",
                "portrait_matte_id": "",
                "is_shown": "Yes",
            },
            "delete_image_list": {"event": "delete_image_list", "content_id_list": ["c1"]},
            "set_slideshow_status": {
                "event": "set_slideshow_status",
                "value": "15",
                "category_id": "MY-C0002",
                "sub_category_id": "",
                "current_content_id": "c1",
                "type": "slideshow",
                "content_list": [],
            },
            "update_template_config": {
                "event": "update_template_config",
                "stat": "ok",
                "previous_app_id": "a",
                "current_app_id": "b",
            },
            "routine_available_app_list": {"event": "routine_available_app_list", "routine_app": '["a","b"]'},
            "get_subscription_list": {"event": "get_subscription_list", "rsp": {"items": []}},
        }
    )
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    selected = await art.select_image("c1", "MY-C0002")
    assert selected.matte_id == "modern" and selected.is_shown == "Yes"
    deleted = await art.delete_image_list(["c1"])
    assert deleted.content_ids == ("c1",)
    slideshow = await art.set_slideshow_status("15", "MY-C0002")
    assert slideshow.value == "15" and slideshow.slideshow_type == "slideshow"
    with pytest.raises(ValueError, match="slideshow_type"):
        await art.set_slideshow_status("15", "MY-C0002", slideshow_type="bad")
    template = await art.update_template_config("app", "cfg", content_info={"id": "x"})
    assert template.previous_app_id == "a" and template.current_app_id == "b"
    assert await art.routine_available_app_list() == ("a", "b")
    assert (await art.get_subscription_list()).rsp == {"items": []}
    await art.set_bl_adjustment("brightness", 3)
    with pytest.raises(ValueError, match="brightness or colortone"):
        await art.set_bl_adjustment("bad", 1)
    await art.bl_auto_wall_pattern("k")
    await art.bl_image(key="k", fileid="f")
    await art.bl_marker("k")
    await art.buy_content("c1")
    matte = await art.change_matte("c1", "modern")
    assert matte.matte_id == "modern"
    await art.enabled_routine(["r1", {"routine_id": "r2"}])
    await art.update_routine("r1")
    await art.update_ambient_frame("type", "wall")
    await art.update_ambient_setting(brightness=5, saturation=2)
    with pytest.raises(ValueError, match="at least one"):
        await art.update_ambient_setting()
    await art.update_ambient_wallpaper("type", "wall", duration=10)
    await art.close()


async def test_art_write_results_only_report_confirmed_changes():
    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    channel.responses["delete_image_list"] = {}
    with pytest.raises(ProtocolError, match="deletion"):
        await art.delete_image_list(["a", "b"])
    channel.responses["delete_image_list"] = {"content_id_list": ["b"]}
    assert (await art.delete_image_list(["a", "b"])).content_ids == ("b",)
    channel.responses["change_matte"] = {"content_id": "a"}
    assert (await art.change_matte("a", "modern")).matte_id is None
    await art.close()


async def test_art_status_cannot_be_inferred_from_missing_fields():
    channel = FakeChannel()
    art = Art("127.0.0.1", channel=channel)  # type: ignore[arg-type]
    channel.responses["set_artmode_status"] = {"status": "off"}
    with pytest.raises(ProtocolError, match="did not confirm"):
        await art.set_artmode_status("on")
    channel.responses["get_slideshow_status"] = {}
    with pytest.raises(ProtocolError, match="interval"):
        await art.get_slideshow_status()
    channel.responses["get_sso_login_status"] = {}
    with pytest.raises(ProtocolError, match="SSO"):
        await art.get_sso_login_status()
    with pytest.raises(ValueError, match="sensor"):
        await art.set_brightness_sensor_setting("yes")
    await art.close()
