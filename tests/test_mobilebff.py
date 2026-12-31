import asyncio
import json

import pytest

from aiosamsungtv.exceptions import MobileBFFError, ProtocolError
from aiosamsungtv.mobilebff import BFF_EVENT, MobileBFF
from aiosamsungtv.models import AppInfo, Icon, Tile


class FakeMobileBFF(MobileBFF):
    """Drive the MobileBFF wire format without opening a socket."""

    def __init__(self) -> None:
        super().__init__("127.0.0.1")
        self.sent: list[dict] = []
        self.bff_replies: dict[str, dict] = {}
        self.method_replies: dict[str, list[dict]] = {}
        self.respond_bff = True
        self.reply_status = "100"

    async def connect(self) -> None:
        return None

    async def _send(self, message: dict) -> None:
        self.sent.append(message)
        loop = asyncio.get_running_loop()
        if message.get("method") == "ms.channel.emit":
            envelope = json.loads(message["params"]["data"])
            if not self.respond_bff:
                return
            request_id = envelope["id"]
            if request_id not in self.bff_replies:
                return
            reply = {
                "event": BFF_EVENT,
                "data": json.dumps(
                    {
                        "version": "0.2",
                        "id": request_id,
                        "seqId": envelope["seqId"],
                        "statusCode": self.reply_status,
                        "response": self.bff_replies[request_id],
                    }
                ),
            }
            loop.call_soon(self._dispatch, reply)
        else:
            queue = self.method_replies.get(message["id"])
            if queue is None:
                # Method replies are keyed by the request id's method above only
                # for simple tests; drop unknown calls to exercise timeouts.
                return
            loop.call_soon(self._dispatch, queue.pop(0))


async def test_dispatch_resolves_bff_event_and_ignores_status_notice() -> None:
    bff = MobileBFF("127.0.0.1")
    future = asyncio.get_running_loop().create_future()
    bff._pending["get.extsources"] = future
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps({"id": "get.extsources", "response": []}),
        }
    )
    assert future.result()["response"] == []
    bff._dispatch({"event": BFF_EVENT, "data": json.dumps({"id": "notify.service.status"})})
    assert bff._pending == {}


async def test_bff_requests_use_handler_name_as_id() -> None:
    bff = FakeMobileBFF()
    bff.bff_replies["get.apptiles"] = [
        {"appId": "d/webapp@3201907018807", "title": "Netflix"},
        {"appId": "s/livetv@TVPLUS", "title": "Samsung TV Plus"},
    ]
    bff.bff_replies["get.extsources"] = [
        {"sourceId": "s/source.layer.hdmi@HDMI1", "title": "Tivo", "currentSource": "True"},
        {"sourceId": "s/source.layer.hdmi@HDMI2", "title": "Unknown", "currentSource": "False"},
    ]

    tiles = await bff.tiles()
    assert tiles == [
        Tile(id="d/webapp@3201907018807", title="Netflix", app_id="3201907018807"),
        Tile(id="s/livetv@TVPLUS", title="Samsung TV Plus", app_id=None),
    ]
    source = await bff.current_source()
    assert source is not None
    assert source.title == "Tivo"
    assert source.input == "HDMI1"

    envelopes = [json.loads(m["params"]["data"]) for m in bff.sent]
    assert [e["id"] for e in envelopes] == ["get.apptiles", "get.extsources"]
    assert envelopes[0]["version"] == "0.2"


async def test_bff_bad_status_raises() -> None:
    bff = FakeMobileBFF()
    bff.bff_replies["get.apptiles"] = []
    bff.reply_status = "500"
    with pytest.raises(MobileBFFError, match="status '500'"):
        await bff.tiles()


async def test_bff_timeout() -> None:
    bff = FakeMobileBFF()
    bff.respond_bff = False
    with pytest.raises(MobileBFFError, match="timed out") as timeout:
        await bff.tiles(timeout=0.05)
    assert timeout.value.ambiguous is True


def _method_bff(method_replies: dict[str, list[dict]]) -> FakeMobileBFF:
    bff = FakeMobileBFF()

    async def send(message: dict) -> None:
        bff.sent.append(message)
        if message.get("method") == "ms.channel.emit":
            return
        replies = method_replies.get(message["method"])
        if replies:
            reply = {**replies.pop(0), "id": message["id"]}
            asyncio.get_running_loop().call_soon(bff._dispatch, reply)

    bff._send = send  # type: ignore[method-assign]
    return bff


async def test_app_get_result_and_404() -> None:
    bff = _method_bff(
        {
            "ms.application.get": [
                {
                    "result": {
                        "id": "3201907018807",
                        "name": "Netflix",
                        "running": True,
                        "visible": False,
                        "version": "1.0",
                    }
                },
                {"error": {"code": 404, "message": "not found"}},
                {"error": {"code": 500, "message": "boom"}},
            ]
        }
    )
    info = await bff.app_get("3201907018807")
    assert info == AppInfo(id="3201907018807", name="Netflix", version="1.0", running=True, visible=False)
    assert await bff.app_get("nope") is None
    with pytest.raises(MobileBFFError, match="failed"):
        await bff.app_get("bad")


async def test_app_get_many_collects_answers_and_skips_timeouts() -> None:
    bff = MobileBFF("127.0.0.1")
    sent: list[dict] = []

    async def fake_connect() -> None:
        return None

    async def fake_send(message: dict) -> None:
        sent.append(message)
        loop = asyncio.get_running_loop()
        app_id = message["params"]["id"]
        request_id = message["id"]
        if app_id == "one":
            loop.call_soon(
                bff._dispatch,
                {
                    "id": request_id,
                    "result": {"id": "one", "name": "One", "visible": True},
                },
            )
        elif app_id == "missing":
            loop.call_soon(bff._dispatch, {"id": request_id, "error": {"code": 404, "message": "no"}})
        # app_id == "timeout" gets no reply

    bff.connect = fake_connect  # type: ignore[method-assign]
    bff._send = fake_send  # type: ignore[method-assign]
    result = await bff.app_get_many(["one", "missing", "timeout"], timeout=0.05)
    assert result == {
        "one": AppInfo(id="one", name="One", visible=True),
        "missing": None,
    }
    assert bff._pending == {}
    assert [m["params"]["id"] for m in sent] == ["one", "missing", "timeout"]


async def test_extra_bff_handlers() -> None:
    bff = FakeMobileBFF()
    bff.bff_replies.update(
        {
            "get.recent.apptiles": [
                {
                    "appId": "d/webapp@3201907018807",
                    "title": "Netflix",
                    "iconType": "png",
                    "iconPath": "/icons/netflix.png",
                }
            ],
            "get.recommended.apptiles": [{"appId": "d/webapp@3201910019365", "title": "Prime Video"}],
            "get.icon": {"requestId": "/icons/netflix.png", "base64": "aGk="},
            "get.apptile.functions": [
                {
                    "appId": "d/webapp@3201907018807",
                    "sectionId": "s1",
                    "functionTiles": [{"functionId": "netflix.func", "title": "F"}],
                }
            ],
            "get.apptile.previews": [
                {
                    "appId": "d/webapp@3201907018807",
                    "previewTiles": [{"previewId": "p1", "title": "P"}],
                }
            ],
            "launch.app": {"status": "ok"},
            "launch.extsource": {"status": "ok"},
            "launch.preview": {"status": "fail"},
            "launch.function": {"status": "ok"},
            "request.files": {"path": "/files/x", "url": "http://example/x"},
            "get.system.info.bool": {"value": True},
            "get.system.info.int": {"value": 42},
            "get.system.info.string": {"value": "hello"},
            "set.lux.value": {"status": "ok"},
            "get.RotatorSupport": {"supported": True},
            "get.aitech.enable": {"value": True},
            "set.aitech.enable": {"status": "ok"},
            "get.aitech.support": {"supported": False},
            "get.dataForAmbient": {"items": []},
            "get.dataForAmbient.Apps": {"items": []},
            "get.gamepad.support": {"supported": True},
            "get.multiview.saved.tiles": [{"id": "mv1"}],
            "get.settings.data": [{"id": "picture"}],
            "set.settings.data": {"status": "ok"},
            "launch.appForAmbient": {"status": "ok"},
            "launch.multiview.tile": {"status": "ok"},
            "req_launch.gamepad.support": {"status": "ok"},
            "request.isAppInstalled": {"installed": True},
            "get.system.info.values": {"values": {"key": 1}},
            "get.systemInfo.getValue.bool": {"value": True},
            "get.systemInfo.getValue.int": {"value": 56},
            "get.systemInfo.getValue.string": {"value": "text"},
            "request.vconf.info.bool": {"key": "flag", "value": True},
            "request.vconf.info.int": {"key": "count", "value": 42},
            "request.vconf.info.string": {"key": "name", "value": "hello"},
        }
    )
    recent = await bff.recent_tiles()
    assert recent == [
        Tile(
            id="d/webapp@3201907018807",
            title="Netflix",
            app_id="3201907018807",
            icon_type="png",
            icon_path="/icons/netflix.png",
        )
    ]
    assert (await bff.recommended_tiles())[0].title == "Prime Video"
    assert await bff.icon("/icons/netflix.png") == Icon(request_id="/icons/netflix.png", base64="aGk=")
    assert (await bff.app_tile_functions("d/webapp@3201907018807"))[0]["sectionId"] == "s1"
    assert (await bff.app_tile_previews("d/webapp@3201907018807"))[0]["previewTiles"][0]["previewId"] == "p1"
    assert await bff.launch_app_tile("d/webapp@3201907018807") is True
    assert await bff.launch_ext_source("s/source.layer.hdmi@HDMI1") is True
    assert await bff.launch_preview("p1") is False
    assert await bff.launch_function("netflix.func") is True
    assert await bff.request_files("content-info", [{"path": "/a", "size": 1}]) == {
        "path": "/files/x",
        "url": "http://example/x",
    }
    assert await bff.system_info_bool("flag") is True
    assert await bff.system_info_int("count") == 42
    assert await bff.system_info_string("name") == "hello"
    assert await bff.set_lux_value("12") is True
    assert await bff.rotator_supported() is True
    assert await bff.aitech_enabled() is True
    assert await bff.set_aitech_enabled(True) is True
    assert await bff.aitech_supported() is False
    assert await bff.data_for_ambient("pkg") == {"items": []}
    assert await bff.data_for_ambient_apps(1, ["key"]) == {"items": []}
    assert await bff.gamepad_supported() is True
    assert (await bff.multiview_saved_modes())[0].id == "mv1"
    assert (await bff.get_settings()).get("picture") is not None
    assert await bff.apply_setting("picture", "Picture") is True
    assert await bff.launch_app_for_ambient("pkg", "http://example") == {"status": "ok"}
    assert await bff.launch_multiview_tile("mv1") is True
    assert await bff.request_launch_gamepad_support("start", "key") == {"status": "ok"}
    assert await bff.is_app_installed("app") is True
    assert await bff.system_info_values(1, ["key"]) == {"values": {"key": 1}}
    assert await bff.system_info_numbered_bool("56") is True
    assert await bff.system_info_numbered_int("56") == 56
    assert await bff.system_info_numbered_string("56") == "text"
    assert await bff.vconf_bool("flag") is True
    assert await bff.vconf_int("count") == 42
    assert await bff.vconf_string("name") == "hello"

    envelopes = [json.loads(m["params"]["data"]) for m in bff.sent]
    by_id = {envelope["id"]: envelope for envelope in envelopes}
    assert by_id["get.icon"]["params"] == {"requestId": "/icons/netflix.png"}
    assert by_id["get.apptile.functions"]["params"] == {"requestId": "d/webapp@3201907018807"}
    assert by_id["launch.extsource"]["params"] == {"requestId": "s/source.layer.hdmi@HDMI1"}
    assert json.loads(by_id["request.files"]["params"]["fileList"]) == [{"path": "/a", "size": 1}]
    assert by_id["get.system.info.string"]["params"] == {"key": "name"}
    assert by_id["set.lux.value"]["params"] == {"value": "12"}
    assert by_id["get.dataForAmbient"]["params"] == {"targetPkgId": "pkg"}
    assert by_id["get.dataForAmbient.Apps"]["params"] == {"entry_count": 1, "key_names": ["key"]}
    assert by_id["launch.appForAmbient"]["params"] == {
        "targetAppId": "pkg",
        "action_play_url": "http://example",
    }
    assert by_id["set.settings.data"]["params"] == {
        "id": "picture",
        "title": "Picture",
        "subTitle": "",
    }
    assert by_id["req_launch.gamepad.support"]["params"] == {"action": "start", "aeskey": "key"}
    assert by_id["request.isAppInstalled"]["params"] == {"requestId": "app"}
    assert by_id["get.system.info.values"]["params"] == {"entry_count": 1, "key_names": ["key"]}
    assert by_id["get.systemInfo.getValue.int"]["params"] == {"key": "56"}
    assert by_id["request.vconf.info.string"]["params"] == {"key": "name"}


async def test_app_start_and_stop() -> None:
    bff = _method_bff(
        {
            "ms.application.start": [{"result": True}, {"result": False}],
            "ms.application.stop": [
                {"result": True},
                {"error": {"code": 500, "message": "nope"}},
            ],
        }
    )
    await bff.app_start("3201907018807")
    with pytest.raises(MobileBFFError, match=r"ms\.application\.start"):
        await bff.app_start("bad")
    await bff.app_stop("3201907018807")
    with pytest.raises(MobileBFFError, match=r"ms\.application\.stop"):
        await bff.app_stop("bad")


async def test_batch_timeout_does_not_masquerade_as_empty_inventory():
    bff = FakeMobileBFF()

    async def ignore(message):
        pass

    bff._send = ignore
    with pytest.raises(MobileBFFError, match="No app status"):
        await bff.app_get_many(["123"], timeout=0.01)
    assert not bff._pending


async def test_late_tile_reply_does_not_complete_next_request():
    bff = FakeMobileBFF()
    bff.respond_bff = False
    with pytest.raises(MobileBFFError):
        await bff.tiles(timeout=0.01)
    request = asyncio.create_task(bff.tiles(timeout=1))
    for _ in range(50):
        await asyncio.sleep(0)
        if len(bff.sent) >= 2:
            break
    for index in (0, 1):
        sent = json.loads(bff.sent[index]["params"]["data"])
        bff._dispatch({"event": BFF_EVENT, "data": {**sent, "response": [{"appId": str(index + 1)}]}})
    assert (await request)[0].app_id == "2"


async def test_concurrent_tv_refresh_retries_empty_source_list():
    from unittest.mock import AsyncMock

    bff = FakeMobileBFF()
    bff._request_bff = AsyncMock(side_effect=[[], [{"sourceId": "hdmi@HDMI3", "currentSource": "True"}]])
    assert (await bff.current_source()).input == "HDMI3"
    assert bff._request_bff.await_count == 2


async def test_empty_inventory_is_not_an_app_transition():
    bff = FakeMobileBFF()
    bff.bff_replies["get.extsources"] = []
    with pytest.raises(MobileBFFError, match="no source tiles"):
        await bff.current_source()
    assert len(bff.sent) == 2
    bff.bff_replies["get.extsources"] = [{"sourceId": "hdmi@HDMI1", "currentSource": "False"}]
    assert await bff.current_source() is None
    assert len(bff.sent) == 3


async def test_unsolicited_status_is_routed_to_listeners() -> None:
    bff = MobileBFF("127.0.0.1")
    seen: list[tuple[str, str]] = []

    async def listener(event_id, data):
        seen.append((event_id, data["response"]["status"]))

    bff.add_event_listener(listener)
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps(
                {
                    "version": "0.1",
                    "id": "notify.service.status",
                    "seqId": None,
                    "statusCode": None,
                    "response": {"status": "ready"},
                }
            ),
        }
    )
    assert bff.service_status == "ready"
    await asyncio.sleep(0)
    assert seen == [("notify.service.status", "ready")]
    bff.remove_event_listener(listener)
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": json.dumps({"id": "notify.service.status", "response": {"status": "abnormal"}}),
        }
    )
    assert bff.service_status == "abnormal"
    assert len(seen) == 1


async def _wait_for(predicate, limit: int = 100) -> None:
    for _ in range(limit):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


async def test_shared_read_is_deduplicated_and_survives_caller_cancellation() -> None:
    bff = FakeMobileBFF()
    bff.respond_bff = False
    first = asyncio.create_task(bff.tiles())
    second = asyncio.create_task(bff.tiles())
    await _wait_for(lambda: len(bff.sent) == 1)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    sent = json.loads(bff.sent[0]["params"]["data"])
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": {**sent, "statusCode": "100", "response": [{"appId": "d/webapp@1"}]},
        }
    )
    assert (await second)[0].app_id == "1"
    assert len(bff.sent) == 1


async def test_control_write_preempts_queued_polling_read() -> None:
    bff = FakeMobileBFF()
    bff.respond_bff = False
    first = asyncio.create_task(bff.sources())
    await _wait_for(lambda: len(bff.sent) == 1)

    polling = asyncio.create_task(bff.tiles())
    write = asyncio.create_task(bff.launch_app_tile("d/webapp@1"))
    await asyncio.sleep(0.01)
    assert len(bff.sent) == 1

    first_envelope = json.loads(bff.sent[0]["params"]["data"])
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": {
                **first_envelope,
                "statusCode": "100",
                "response": [{"sourceId": "s/source.layer.hdmi@HDMI1", "currentSource": "True"}],
            },
        }
    )
    await _wait_for(lambda: len(bff.sent) >= 2)
    assert json.loads(bff.sent[1]["params"]["data"])["id"] == "launch.app"
    write_envelope = json.loads(bff.sent[1]["params"]["data"])
    bff._dispatch(
        {"event": BFF_EVENT, "data": {**write_envelope, "statusCode": "100", "response": {"status": "ok"}}}
    )
    await _wait_for(lambda: len(bff.sent) >= 3)
    assert json.loads(bff.sent[2]["params"]["data"])["id"] == "get.apptiles"
    polling_envelope = json.loads(bff.sent[2]["params"]["data"])
    bff._dispatch(
        {
            "event": BFF_EVENT,
            "data": {**polling_envelope, "statusCode": "100", "response": [{"appId": "d/webapp@2"}]},
        }
    )
    assert (await first)[0].input == "HDMI1"
    assert await write is True
    assert (await polling)[0].app_id == "2"


async def test_mobilebff_reconnects_after_service_restart_without_duplicate_listeners(monkeypatch) -> None:
    from websockets.exceptions import ConnectionClosed

    class FakeSocket:
        def __init__(self) -> None:
            self.messages: asyncio.Queue[object] = asyncio.Queue()
            self.sent: list[str] = []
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
            self.sent.append(message)

        async def close(self) -> None:
            self.closed = True

    sockets: list[FakeSocket] = []

    async def fake_connect(url: str, **kwargs: object) -> FakeSocket:
        ws = FakeSocket()
        await ws.messages.put(json.dumps({"event": "ms.channel.connect"}))
        sockets.append(ws)
        return ws

    monkeypatch.setattr("aiosamsungtv._channel.connect", fake_connect)
    bff = MobileBFF("127.0.0.1", timeout=0.5)
    seen: list[str] = []

    def listener(event_id: str, data: dict) -> None:
        seen.append(data["response"]["status"])

    bff.add_event_listener(listener)
    await bff.connect()
    assert len(sockets) == 1
    first = sockets[0]
    pending = asyncio.get_running_loop().create_future()
    bff._pending["pending"] = pending
    bff.service_status = "ready"
    await first.messages.put(ConnectionClosed(None, None))
    await bff._reader_task
    assert bff.connected is False
    assert bff.service_status is None
    assert isinstance(pending.exception(), Exception)
    assert pending.exception().ambiguous is True
    assert bff._event_listeners == [listener]

    await bff.connect()
    assert len(sockets) == 2
    assert bff.connected is True
    assert bff._event_listeners == [listener]
    second = sockets[1]
    await second.messages.put(
        json.dumps(
            {
                "event": BFF_EVENT,
                "data": json.dumps({"id": "notify.service.status", "response": {"status": "ready"}}),
            }
        )
    )
    for _ in range(20):
        await asyncio.sleep(0)
        if seen:
            break
    assert seen == ["ready"]
    assert len(bff._event_listeners) == 1
    await bff.close()
    assert first.closed and second.closed


async def test_mobilebff_routes_notify_and_vconf_broadcasts_to_listeners() -> None:
    bff = MobileBFF("127.0.0.1")
    seen: list[tuple[str, dict]] = []

    def listener(event_id, data):
        seen.append((event_id, dict(data)))

    bff.add_event_listener(listener)
    for inner in [
        {"id": "notify.update", "seqId": None, "response": {"reqMessage": "get.settings.data"}},
        {"id": "event.setting.update", "seqId": None, "response": {"updateElement": {"id": "x"}}},
        {"id": "request.vconf.info.int", "seqId": None, "response": {"key": "k", "value": 1}},
    ]:
        bff._dispatch({"event": BFF_EVENT, "data": json.dumps(inner)})
    assert [event_id for event_id, _ in seen] == [
        "notify.update",
        "event.setting.update",
        "request.vconf.info.int",
    ]
    assert seen[2][1]["response"]["value"] == 1


async def test_extsources_standby_fixture_keeps_inventory_and_no_current_source() -> None:
    bff = FakeMobileBFF()
    bff.bff_replies["get.extsources"] = [
        {"sourceId": "s/source.layer.tv@TV", "title": "TV", "currentSource": "False", "powerState": 2},
        {
            "sourceId": "s/source.layer.hdmi@HDMI4",
            "title": "HDMI4",
            "currentSource": "False",
            "powerState": 2,
        },
        {"sourceId": "s/source.layer.dlna@DLNA", "title": "DLNA", "currentSource": "False", "powerState": 2},
    ]
    sources = await bff.sources()
    assert [source.title for source in sources] == ["TV", "HDMI4", "DLNA"]
    assert all(source.power_state == 2 for source in sources)
    assert await bff.current_source() is None


async def test_acknowledgement_is_not_an_installed_app():
    bff = FakeMobileBFF()
    bff.bff_replies["request.isAppInstalled"] = {"status": "ok"}
    assert await bff.is_app_installed("app") is None
    bff.bff_replies["request.isAppInstalled"] = {"installed": False, "status": "ok"}
    assert await bff.is_app_installed("app") is False


async def test_settings_notification_invalidates_snapshot():
    bff = FakeMobileBFF()
    bff.bff_replies["get.settings.data"] = [{"id": "audio"}]
    assert (await bff.get_settings()).get("audio")
    bff._dispatch(
        {
            "event": "/sec/tv/appdata/mobilebff",
            "data": {"id": "notify.update", "response": {"reqMessage": "get.settings.data"}},
        }
    )
    bff.bff_replies["get.settings.data"] = [{"id": "picture"}]
    assert (await bff.get_settings()).get("picture")


async def test_file_transfers_are_distinct_even_for_identical_arguments():
    bff = FakeMobileBFF()
    bff.bff_replies["request.files"] = {}
    await asyncio.gather(bff.request_files("info", []), bff.request_files("info", []))
    assert len(bff.sent) == 2


async def test_setting_broadcast_with_sequence_is_still_an_update():
    bff = FakeMobileBFF()
    bff.bff_replies["get.settings.data"] = [{"id": "picture", "current_element_index": 0}]
    await bff.get_settings()
    bff._dispatch(
        {
            "event": "/sec/tv/appdata/mobilebff",
            "data": {
                "id": "event.setting.update",
                "seqId": "52",
                "response": {"updateElement": {"id": "picture", "current_element_index": 1}},
            },
        }
    )
    assert (await bff.get_settings()).get("picture").current_element_index == 1
    assert len(bff.sent) == 1


async def test_bad_settings_reply_is_not_cached_as_empty():
    bff = FakeMobileBFF()
    bff.bff_replies["get.settings.data"] = "not-json"
    with pytest.raises(ProtocolError):
        await bff.get_settings()
    bff.bff_replies["get.settings.data"] = [{"id": "audio"}]
    assert (await bff.get_settings()).get("audio")


async def test_typed_preview_and_function_sections_preserve_metadata():
    from aiosamsungtv.models import FunctionTile, PreviewTile

    bff = FakeMobileBFF()
    app = "d/webapp@3201907018807"
    bff.bff_replies.update(
        {
            "get.apptile.previews": [
                {
                    "appId": app,
                    "sectionTitle": "",
                    "previewTiles": [
                        {"previewId": "p1", "title": "Preview", "unknown": 0},
                        {"title": "Heading", "unknown": False},
                    ],
                }
            ],
            "get.apptile.functions": [
                {
                    "sectionId": "settings",
                    "functionTiles": [
                        {"functionId": "f1", "title": "Function", "detail": {"enabled": False}}
                    ],
                }
            ],
            "launch.preview": {"status": "ok"},
            "launch.function": {"status": "ok"},
        }
    )
    previews = await bff.preview_sections(app)
    functions = await bff.function_sections(app)
    assert previews[0].app_id == app and previews[0].title == "" and previews[0].id is None
    assert previews[0].tiles == (PreviewTile("p1", "Preview"), PreviewTile(None, "Heading"))
    assert previews[0].tiles[0].raw["unknown"] == 0
    assert previews[0].tiles[1].raw["unknown"] is False
    assert functions[0].id == "settings" and functions[0].app_id is None
    assert functions[0].tiles == (FunctionTile("f1", "Function"),)
    assert functions[0].tiles[0].raw["detail"]["enabled"] is False

    assert await bff.launch_preview(previews[0].tiles[0])
    assert await bff.launch_function(functions[0].tiles[0])
    with pytest.raises(ValueError, match="no ID"):
        await bff.launch_preview(previews[0].tiles[1])
    requests = [json.loads(message["params"]["data"]) for message in bff.sent]
    assert [(request["id"], request["params"]) for request in requests] == [
        ("get.apptile.previews", {"requestId": app}),
        ("get.apptile.functions", {"requestId": app}),
        ("launch.preview", {"requestId": "p1"}),
        ("launch.function", {"requestId": "f1"}),
    ]


async def test_preview_sections_distinguish_empty_invalid_reply():
    bff = FakeMobileBFF()
    bff.bff_replies["get.apptile.previews"] = []
    assert await bff.preview_sections("app") == []
    bff.bff_replies["get.apptile.previews"] = ["not an object"]
    with pytest.raises(ProtocolError, match="list of objects"):
        await bff.preview_sections("app")
    bff.bff_replies["get.apptile.previews"] = [{"previewTiles": "not a list"}]
    with pytest.raises(ProtocolError, match="previewTiles"):
        await bff.preview_sections("app")
