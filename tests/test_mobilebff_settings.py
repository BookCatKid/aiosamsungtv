import asyncio
import json

import pytest

from aiosamsungtv.events import NotifyUpdate, ServiceStatusChanged, SettingUpdate, VconfUpdate
from aiosamsungtv.exceptions import ProtocolError
from aiosamsungtv.mobilebff import BFF_EVENT, MobileBFF
from aiosamsungtv.models import SettingElement, SettingLayer, SettingsSnapshot


def _element(layer_id, suffix, label, *, dim="false", **extra):
    element_id = f"{layer_id}@{suffix}" if suffix else layer_id
    return {"id": element_id, "title": "Title", "subTitle": label, "dim": dim, **extra}


def _layer(layer_id, options, current, **kw):
    return {
        "id": layer_id,
        "current_element_index": str(current),
        "elements": [_element(layer_id, s, label, **kw) for s, label in options],
    }


def test_settings_snapshot_parses_layers_elements_disabled_and_nested_children() -> None:
    layer = _layer(
        "s/setting.layer.colortone",
        [("Cool", "Froide"), ("Standard", "Standard"), ("Warm1", "Chaude 1")],
        1,
    )
    ai = {
        "id": "s/setting.layer.aitech",
        "current_element_index": "1",
        "elements": [
            {"id": "s/setting.layer.aitech", "title": "AI Mode", "subTitle": "Off", "dim": "true"},
            {"id": "s/setting.layer.aitech", "title": "AI Mode", "subTitle": "On", "dim": "true"},
        ],
    }
    nested = {
        "id": "s/setting.layer.picturemode",
        "current_element_index": "0",
        "elements": [
            {
                "id": "s/setting.layer.picturemode",
                "title": "Picture Mode",
                "subTitle": "Standard",
                "actionType": "list",
                "type": "SettingPreview",
            }
        ],
        "child": [
            {
                "id": "s/setting.layer.picturemodelayer",
                "current_element_index": "0",
                "elements": [
                    {"id": "s/setting.layer.picturemodelayer", "title": "Commonlayer", "type": "Layer"}
                ],
                "child": [
                    {
                        "id": "s/setting.layer.picturemodetile@0",
                        "elements": [
                            {
                                "title": "Dynamic",
                                "is_selected": "false",
                                "dim": "false",
                                "type": "SecondDepthOption",
                            }
                        ],
                    },
                    {
                        "id": "s/setting.layer.picturemodetile@1",
                        "elements": [
                            {
                                "title": "Standard",
                                "is_selected": "true",
                                "dim": "false",
                                "type": "SecondDepthOption",
                            }
                        ],
                    },
                ],
            }
        ],
    }
    snapshot = SettingsSnapshot.from_raw([layer, ai, nested])
    color = snapshot.get("s/setting.layer.colortone")
    assert color is not None
    assert isinstance(color, SettingLayer)
    assert color.current_element_index == 1
    assert color.current_element is not None and color.current_element.label == "Standard"
    assert color.current_element.selected is False
    assert [element.label for element in color.elements] == ["Froide", "Standard", "Chaude 1"]
    assert color.disabled is False
    assert snapshot.get("s/setting.layer.aitech") is not None
    assert snapshot.get("s/setting.layer.aitech").disabled is True
    assert (
        snapshot.get("s/setting.layer.aitech").elements[0].id
        == snapshot.get("s/setting.layer.aitech").elements[1].id
    )
    assert snapshot.get("s/setting.layer.picturemode").current_element.label == "Standard"
    leaves = snapshot.get("s/setting.layer.picturemode").elements_recursive
    assert [element.title for element in leaves][-2:] == ["Dynamic", "Standard"]
    assert leaves[-1].selected is True and leaves[-1].kind == "SecondDepthOption"
    assert snapshot.from_raw(json.dumps([layer])).get("s/setting.layer.colortone") is not None
    with pytest.raises(ProtocolError):
        snapshot.from_raw("bad")


def test_settings_snapshot_merge_replaces_only_changed_layers() -> None:
    color1 = SettingLayer("colortone", (SettingElement(id="cool", subtitle="Cool"),))
    sound = SettingLayer("soundmode", (SettingElement(id="std", subtitle="Standard"),))
    color2 = SettingLayer("colortone", (SettingElement(id="warm", subtitle="Warm"),))
    snapshot = SettingsSnapshot((color1, sound))
    merged = snapshot.merge((color2,))
    assert merged.get("soundmode") == sound
    assert merged.get("colortone") == color2
    added = SettingLayer("new", ())
    assert snapshot.merge((color2, added)).get("new") == added


async def test_mobilebff_typed_settings_vconf_and_notification_events() -> None:
    bff = MobileBFF("127.0.0.1")
    typed = []

    def typed_listener(event):
        typed.append(event)

    raw = []
    bff.add_typed_event_listener(typed_listener)
    bff.add_event_listener(lambda event_id, data: raw.append((event_id, data)))

    layer = _layer(
        "s/setting.layer.colortone",
        [("Cool", "Cool"), ("Standard", "Standard"), ("Warm1", "Warm1")],
        1,
    )
    other = _layer("s/setting.layer.soundmode", [("Standard", "Standard")], 0)
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps({"id": "get.settings.data", "seqId": None, "response": [layer, other]}),
        }
    )
    assert bff.settings_snapshot is not None
    assert len(bff.settings_snapshot.layers) == 2
    assert bff.settings_snapshot.get("s/setting.layer.colortone").current_element.label == "Standard"

    changed = _layer(
        "s/setting.layer.colortone",
        [("Cool", "Cool"), ("Standard", "Standard"), ("Warm1", "Warm1")],
        2,
    )
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps(
                {
                    "id": "event.setting.update",
                    "seqId": "0",
                    "response": {"updateElement": [changed]},
                }
            ),
        }
    )
    assert bff.settings_snapshot.get("s/setting.layer.colortone").current_element.label == "Warm1"
    assert bff.settings_snapshot.get("s/setting.layer.soundmode").current_element.label == "Standard"
    assert isinstance(bff.last_setting_update, SettingUpdate)
    assert bff.last_setting_update.layers[0].current_element.label == "Warm1"

    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps(
                {"id": "notify.update", "seqId": "0", "response": {"reqMessage": "get.settings.data"}}
            ),
        }
    )
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps(
                {"id": "notify.service.status", "seqId": "0", "response": {"status": "ready"}}
            ),
        }
    )
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps(
                {
                    "id": "request.vconf.info.int",
                    "seqId": "0",
                    "response": {"key": "db/example", "value": 7},
                }
            ),
        }
    )
    await asyncio.sleep(0)
    assert bff.vconf_values["db/example"] == 7
    assert sum(isinstance(event, NotifyUpdate) for event in typed) == 1
    assert sum(isinstance(event, ServiceStatusChanged) for event in typed) == 1
    assert sum(isinstance(event, SettingUpdate) for event in typed) == 1
    vconf_events = [event for event in typed if isinstance(event, VconfUpdate)]
    assert vconf_events == [VconfUpdate(key="db/example", value=7, kind="int")]
    assert bff.service_status == "ready"
    assert len(raw) == 5

    bff.remove_typed_event_listener(typed_listener)
    bff.remove_event_listener(lambda event_id, data: None)


async def test_mobilebff_get_settings_and_vconf_cache() -> None:
    from unittest.mock import AsyncMock

    bff = MobileBFF("127.0.0.1")
    layer = _layer("s/setting.layer.picturemode", [("Standard", "Standard")], 0)
    bff.connect = AsyncMock()

    async def reply(frame):
        request = json.loads(frame["params"]["data"])
        assert request["id"] == "get.settings.data"
        bff._dispatch(
            {
                "event": BFF_EVENT,
                "data": {"id": "get.settings.data", "seqId": request["seqId"], "response": [layer]},
            }
        )

    bff._send = AsyncMock(side_effect=reply)
    snapshot = await bff.get_settings()
    assert snapshot.get("s/setting.layer.picturemode").current_element.label == "Standard"
    await bff.get_settings()
    assert bff._send.await_count == 1
    await bff.get_settings(refresh=True)
    assert bff._send.await_count == 2

    bff._request_bff = AsyncMock(return_value={"key": "flag", "value": True})  # type: ignore[method-assign]
    assert await bff.vconf_bool("flag") is True
    assert bff.vconf_values["flag"] is True


async def test_mobilebff_power_consumption_vconf_model() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.models import PowerConsumption

    bff = MobileBFF("127.0.0.1")
    bff._request_bff = AsyncMock(  # type: ignore[method-assign]
        return_value={"key": "memory/ave/powerconsumption", "value": '{"APL": 12.5, "TEMP": 68, "LUXL": 300}'}
    )
    consumption = await bff.power_consumption()
    assert consumption == PowerConsumption(
        apl=12.5,
        temperature_c=68.0,
        luxl=300.0,
        raw={"APL": 12.5, "TEMP": 68, "LUXL": 300},
    )
    assert PowerConsumption.from_raw("bad") is None
    assert PowerConsumption.from_raw([1, 2]) is None
    assert PowerConsumption.from_raw('{"APL": "bad"}').apl is None


async def test_mobilebff_typed_newer_response_models() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.models import MultiviewTile

    bff = MobileBFF("127.0.0.1")
    bff._request_bff = AsyncMock(side_effect=[{"supported": True}, {"value": False}, {"enabled": "on"}])  # type: ignore[method-assign]
    assert await bff.rotator_supported() is True
    assert await bff.aitech_enabled() is False
    assert await bff.aitech_supported() is True

    bff._request_bff = AsyncMock(return_value={"installed": True})  # type: ignore[method-assign]
    assert await bff.is_app_installed("app") is True

    bff._request_bff = AsyncMock(return_value=[{"tileId": "mv1", "title": "Multi View 1"}, {"id": "mv2"}])  # type: ignore[method-assign]
    assert await bff.multiview_saved_modes() == (
        MultiviewTile(id="mv1", title="Multi View 1", raw={"tileId": "mv1", "title": "Multi View 1"}),
        MultiviewTile(id="mv2", title="", raw={"id": "mv2"}),
    )
    bff._request_bff = AsyncMock(return_value={"modes": [{"id": "mv3"}]})  # type: ignore[method-assign]
    assert (await bff.multiview_saved_modes())[0].id == "mv3"
    bff._request_bff = AsyncMock(return_value={})  # type: ignore[method-assign]
    assert await bff.multiview_saved_modes() == ()


async def test_mobilebff_set_aitech_and_apply_setting() -> None:
    from unittest.mock import AsyncMock

    bff = MobileBFF("127.0.0.1")
    bff._request_bff = AsyncMock(return_value={"status": "ok"})  # type: ignore[method-assign]
    assert await bff.set_aitech_enabled(True) is True
    assert await bff.apply_setting("picture", "Picture") is True
    bff._request_bff = AsyncMock(return_value={"status": "fail"})  # type: ignore[method-assign]
    assert await bff.apply_setting("picture", "Picture") is False


def test_nested_setting_update_replaces_child_in_place():
    snapshot = SettingsSnapshot.from_raw(
        [{"id": "picture", "child": [{"id": "tone", "current_element_index": 0}, {"id": "size"}]}]
    )
    changed = SettingLayer.from_raw({"id": "tone", "current_element_index": 1})
    merged = snapshot.merge([changed])
    assert merged.get("tone") == changed
    assert merged.get("size") is not None
    assert len(merged.layers) == 1
    assert snapshot.get("tone").current_element_index == 0
