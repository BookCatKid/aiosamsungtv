import asyncio
import contextlib
import json
import time

import pytest

import aiosamsungtv.tv as tv_module
from aiosamsungtv import SamsungTV
from aiosamsungtv.events import (
    AppChanged,
    MuteChanged,
    PlaybackChanged,
    PowerChanged,
    SourceChanged,
    VolumeChanged,
)
from aiosamsungtv.models import (
    AppInfo,
    DeviceInfo,
    PlaybackState,
    PowerState,
    Source,
    TransportState,
    TVState,
)
from aiosamsungtv.upnp import UpnpSnapshot


class FakeRest:
    def __init__(self) -> None:
        self.power = PowerState.ON
        self.flags = {"DMP_available": True, "remote_available": True}

    async def device_info(self) -> DeviceInfo:
        flags = json.dumps({key: str(value).lower() for key, value in self.flags.items()})
        return DeviceInfo(raw={"isSupport": flags})

    async def power_state(self) -> PowerState:
        return self.power

    async def close(self) -> None:
        return None


class FakeMobileBFF:
    def __init__(self) -> None:
        self.source = Source(id="s/source.layer.hdmi@HDMI1", title="Tivo", current=True)
        self.apps = {"3201907018807": AppInfo(id="3201907018807", name="Netflix", visible=False)}

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def tiles(self) -> list:
        return []

    async def sources(self) -> list[Source]:
        return [self.source] if self.source is not None else []

    async def current_source(self) -> Source | None:
        if any(app.visible for app in self.apps.values()):
            return None
        return self.source

    async def app_get_many(self, ids, *, timeout: float = 5.0) -> dict[str, AppInfo | None]:
        return {app_id: self.apps.get(app_id) for app_id in ids}


class FakeUpnp:
    def __init__(self, tv: SamsungTV) -> None:
        self.tv = tv
        self.snapshot = UpnpSnapshot(volume=0, muted=False)
        self.connected = False

    async def connect(self) -> None:
        self.connected = True
        self.tv._handle_upnp_update()

    async def close(self) -> None:
        self.connected = False

    @property
    def volume(self) -> int | None:
        return self.snapshot.volume

    @property
    def muted(self) -> bool | None:
        return self.snapshot.muted

    @property
    def playback(self) -> PlaybackState:
        return self.snapshot.playback

    def push(self, snapshot: UpnpSnapshot) -> None:
        self.snapshot = snapshot
        self.tv._handle_upnp_update()


class FakeCloser:
    token = None

    async def close(self) -> None:
        return None


def make_tv() -> tuple[SamsungTV, FakeRest, FakeMobileBFF, FakeUpnp]:
    tv = SamsungTV("192.168.1.50", mac="00:11:22:33:44:55")
    rest = FakeRest()
    mobilebff = FakeMobileBFF()
    upnp = FakeUpnp(tv)
    tv.rest = rest  # type: ignore[assignment]
    tv.mobilebff = mobilebff  # type: ignore[assignment]
    tv.upnp = upnp  # type: ignore[assignment]
    tv.remote = FakeCloser()  # type: ignore[assignment]
    tv.ip_control = FakeCloser()  # type: ignore[assignment]
    tv.dial = FakeCloser()  # type: ignore[assignment]
    return tv, rest, mobilebff, upnp


async def test_state_snapshot_and_gena_state() -> None:
    tv, rest, mobilebff, upnp = make_tv()
    state = await tv.state()
    assert state == TVState(
        power=PowerState.ON,
        source=mobilebff.source,
        app=None,
        volume=0,
        muted=False,
        playback=PlaybackState(),
    )
    assert upnp.connected

    playback = PlaybackState(
        transport_state=TransportState.PLAYING, title="Clip", uri="http://example/clip.mp4"
    )
    upnp.push(UpnpSnapshot(volume=35, muted=True, playback=playback))
    state = await tv.state()
    assert state.volume == 35
    assert state.muted is True
    assert state.playback == playback
    assert tv.volume == 35
    assert tv.muted is True
    assert tv.playback == playback

    rest.power = PowerState.OFF
    state = await tv.state()
    assert state.power is PowerState.OFF
    assert state.source is None
    assert state.app is None


async def test_foreground_app_and_source() -> None:
    tv, _rest, mobilebff, _upnp = make_tv()
    apps = await tv.installed_apps()
    assert [app.id for app in apps] == ["3201907018807"]
    assert await tv.foreground_app() is None
    assert (await tv.current_source()).title == "Tivo"  # type: ignore[union-attr]

    mobilebff.apps["3201907018807"] = AppInfo(id="3201907018807", name="Netflix", visible=True)
    app = await tv.foreground_app()
    assert app is not None and app.name == "Netflix"
    assert await tv.current_source() is None


async def test_watch_emits_polled_and_gena_events() -> None:
    tv, rest, mobilebff, upnp = make_tv()
    async with contextlib.aclosing(
        tv.watch(app_interval=0.01, source_interval=0.01, power_interval=0.01)
    ) as events:
        # Starting the first __anext__ takes the baseline; nothing is emitted yet.
        pending = asyncio.create_task(anext(events))
        await asyncio.sleep(0.1)
        assert not pending.done()

        mobilebff.source = Source(id="s/source.layer.hdmi@HDMI2", title="Unknown", current=True)
        event = await asyncio.wait_for(pending, 1.0)
        assert isinstance(event, SourceChanged)
        assert event.source is not None and event.source.id.endswith("HDMI2")

        upnp.push(
            UpnpSnapshot(
                volume=10,
                muted=True,
                playback=PlaybackState(transport_state=TransportState.PLAYING, title="Song"),
            )
        )
        gena_events = [await asyncio.wait_for(anext(events), 1.0) for _ in range(3)]
        assert [type(event) for event in gena_events] == [
            VolumeChanged,
            MuteChanged,
            PlaybackChanged,
        ]
        assert gena_events[0].volume == 10
        assert gena_events[1].muted is True
        assert gena_events[2].playback.title == "Song"  # type: ignore[union-attr]

        mobilebff.apps["3201907018807"] = AppInfo(id="3201907018807", name="Netflix", visible=True)
        deadline = time.monotonic() + 1.0
        app_events = []
        while time.monotonic() < deadline:
            event = await asyncio.wait_for(anext(events), 1.0)
            app_events.append(event)
            if isinstance(event, AppChanged):
                break
        assert any(isinstance(event, AppChanged) for event in app_events)
        app_event = next(event for event in app_events if isinstance(event, AppChanged))
        assert app_event.app is not None and app_event.app.name == "Netflix"

        rest.power = PowerState.STANDBY
        deadline = time.monotonic() + 1.0
        power_events = []
        while time.monotonic() < deadline:
            event = await asyncio.wait_for(anext(events), 1.0)
            power_events.append(event)
            if isinstance(event, PowerChanged):
                break
        assert any(isinstance(event, PowerChanged) for event in power_events)


async def test_watch_rejects_second_watcher_and_bad_interval() -> None:
    tv, _rest, _mobilebff, _upnp = make_tv()
    with pytest.raises(ValueError):
        tv.watch(source_interval=0)
    events = tv.watch()
    pending = asyncio.create_task(anext(events))
    await asyncio.sleep(0.05)
    try:
        with pytest.raises(RuntimeError):
            await anext(tv.watch())
    finally:
        pending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pending
        await events.aclose()
    # Once closed, a new watcher can start.
    second = tv.watch()
    pending = asyncio.create_task(anext(second))
    await asyncio.sleep(0.05)
    assert not pending.done()
    pending.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pending
    await second.aclose()


async def test_wake_tries_limited_and_slash24_broadcast(monkeypatch) -> None:
    tv, _rest, _mobilebff, _upnp = make_tv()
    calls: list[tuple[str, str]] = []

    def fake_wake(mac: str, *, broadcast: str, port: int = 9) -> None:
        calls.append((mac, broadcast))

    monkeypatch.setattr(tv_module, "wake_on_lan", fake_wake)
    await tv.wake()
    assert calls == [
        ("00:11:22:33:44:55", "255.255.255.255"),
        ("00:11:22:33:44:55", "192.168.1.255"),
    ]

    calls.clear()
    await tv.wake(broadcast="10.0.0.255")
    assert calls == [("00:11:22:33:44:55", "10.0.0.255")]


async def test_hdmi_state_skips_inventory_and_standby_clears_renderer(monkeypatch):
    tv, rest, bff, _ = make_tv()

    async def unexpected():
        pytest.fail("HDMI should not require an app inventory")

    monkeypatch.setattr(bff, "tiles", unexpected)
    async with tv:
        assert (await tv.state()).source == bff.source
        rest.power = PowerState.STANDBY
        assert await tv.state() == TVState(power=PowerState.STANDBY)


async def test_watch_close_stops_waiting_consumer():
    tv, _, _, _ = make_tv()
    events = tv.watch()
    pending = asyncio.create_task(anext(events, None))
    async with asyncio.timeout(1):
        while tv.snapshot.power is None:
            await asyncio.sleep(0)
        await tv.close()
        assert await pending is None


async def test_source_switch_uses_reported_tile_without_ip_pairing():
    from unittest.mock import AsyncMock

    tv = SamsungTV("example.invalid")
    source = Source("s/source.layer.hdmi@HDMI3", "Blu-ray")
    tv.mobilebff.sources = AsyncMock(return_value=[source])
    tv.mobilebff.launch_ext_source = AsyncMock(return_value=True)
    for target in ("hdmi3", "Blu-Ray", source, source.id):
        await tv.set_source(target)
        tv.mobilebff.launch_ext_source.assert_awaited_with(source.id)
    tv.mobilebff.sources.return_value = [source, Source("another", "Blu-ray")]
    with pytest.raises(ValueError, match="ambiguous"):
        await tv.set_source("Blu-ray")
    assert tv.mobilebff.launch_ext_source.await_count == 4


async def test_app_inventory_and_launch_confirmation():
    from unittest.mock import AsyncMock

    tv = SamsungTV("example.invalid")
    app = AppInfo("3201907018807", "Netflix", visible=True)

    async def replies(ids, **kwargs):
        return {key: app if key == app.id else None for key in ids}

    tv.mobilebff.tiles = AsyncMock(return_value=[])
    tv.mobilebff.app_get_many = AsyncMock(side_effect=replies)
    tv.mobilebff.app_start = AsyncMock()
    tv.mobilebff.app_get = AsyncMock(return_value=app)
    assert await tv.foreground_app() == app
    assert tv.mobilebff.app_get_many.await_count == 1
    assert await tv.launch_app("netFLIX", wait=1) == app
    assert tv.snapshot.app == app
    tv.mobilebff.app_start.assert_awaited_once_with(app.id)
    tv.mobilebff.app_get.return_value = AppInfo(app.id, "Netflix", running=True)
    with pytest.raises(TimeoutError):
        await tv.launch_app(app, wait=0.025)
    with pytest.raises(ValueError, match="Unknown app"):
        await tv.launch_app("No such app")
    assert tv.mobilebff.app_start.await_count == 2


async def test_app_scan_modes_and_remember() -> None:
    tv, _rest, mobilebff, _upnp = make_tv()
    sizes: list[int] = []

    async def replies(ids, **kwargs):
        batch = list(ids)
        sizes.append(len(batch))
        return {key: AppInfo(key, "Netflix") if key == "3201907018807" else None for key in batch}

    mobilebff.app_get_many = replies
    apps = await tv.installed_apps()
    assert [app.id for app in apps] == ["3201907018807"]
    assert sizes[-1] == 153
    await tv.installed_apps()
    assert len(sizes) == 1
    await tv.installed_apps(scan="extensive")
    assert sizes[-1] >= 2300
    assert [app.id for app in await tv.installed_apps(scan="extensive")] == ["3201907018807"]
    assert len(sizes) == 2
    await tv.installed_apps()
    assert sizes[-1] == 153
    assert len(sizes) == 3

    long_tail = "3202403034698"
    tv._apps.remember(long_tail)
    assert long_tail in tv._apps._scan_ids

    extensive = SamsungTV("example.invalid", app_scan="extensive")
    assert extensive._apps.scan == "extensive"
    with pytest.raises(ValueError, match="scan must be"):
        SamsungTV("example.invalid", app_scan="bad")  # type: ignore[arg-type]


async def test_saved_app_inventory_skips_rescan_and_invalidates() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.tokens import APP_INVENTORY, MemoryTokenStore

    store = MemoryTokenStore()
    netflix = "3201907018807"
    calls: list[list[str]] = []

    async def replies(ids, **kwargs):
        batch = list(ids)
        calls.append(batch)
        return {key: AppInfo(key, "Netflix", version="1.2") if key == netflix else None for key in batch}

    tv = SamsungTV("example.invalid", token_store=store, name="first")
    tv.mobilebff.tiles = AsyncMock(return_value=[])
    tv.mobilebff.app_get_many = replies
    apps = await tv.installed_apps()
    assert apps == [AppInfo(netflix, "Netflix", version="1.2")]
    assert tv.app_scan_missing == ()
    assert store.get(APP_INVENTORY)

    fresh = SamsungTV("example.invalid", token_store=store, name="fresh")
    fresh.mobilebff.tiles = AsyncMock(return_value=[])
    fresh.mobilebff.app_get_many = AsyncMock(side_effect=AssertionError("saved inventory not loaded"))
    assert await fresh.installed_apps() == apps
    assert fresh.app_scan_missing == ()
    fresh.mobilebff.tiles.assert_not_awaited()

    fresh.app_installed("3202403034698", "New App")
    assert not store.get(APP_INVENTORY)
    refreshed_ids: list[str] = []

    async def refreshed(ids, **kwargs):
        batch = list(ids)
        refreshed_ids.extend(batch)
        return {
            key: AppInfo(key, "New App", version="2.0") if key == "3202403034698" else None for key in batch
        }

    fresh.mobilebff.app_get_many = refreshed
    assert [app.id for app in await fresh.installed_apps()] == ["3202403034698"]
    assert "3202403034698" in refreshed_ids
    assert store.get(APP_INVENTORY)

    fresh._apply_state(app=AppInfo("3202403034698", "New App"))
    fresh.app_removed("3202403034698")
    assert not store.get(APP_INVENTORY)
    assert fresh.app_scan_missing == ()
    assert fresh.snapshot.app is None

    fresh.invalidate_app_inventory()
    assert not store.get(APP_INVENTORY)


async def test_partial_app_scan_retries_and_reports_missing() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import MobileBFFError
    from aiosamsungtv.tokens import APP_INVENTORY, MemoryTokenStore

    netflix = "3201907018807"
    missing = "3201807016597"
    store = MemoryTokenStore()

    def reply_for(batch, *, omit_missing: bool):
        result = {
            key: AppInfo(key, "Netflix") if key == netflix else None
            for key in batch
            if not omit_missing or key != missing
        }
        if not result:
            raise MobileBFFError("No app status replies received")
        return result

    tv = SamsungTV("example.invalid", token_store=store)
    tv.mobilebff.tiles = AsyncMock(return_value=[])
    batch_sizes: list[int] = []

    async def retry_succeeds(ids, **kwargs):
        batch = list(ids)
        batch_sizes.append(len(batch))
        return reply_for(batch, omit_missing=len(batch_sizes) == 1)

    tv.mobilebff.app_get_many = retry_succeeds
    assert [app.id for app in await tv.installed_apps()] == [netflix]
    assert batch_sizes[:2] == [153, 1]
    assert tv.app_scan_missing == ()

    async def always_missing(ids, **kwargs):
        return reply_for(list(ids), omit_missing=True)

    store = MemoryTokenStore()
    tv = SamsungTV("example.invalid", token_store=store)
    tv.mobilebff.tiles = AsyncMock(return_value=[])
    tv.mobilebff.app_get_many = always_missing
    with pytest.raises(MobileBFFError, match="missed 1 of 153"):
        await tv.installed_apps(refresh=True)
    assert tv.app_scan_missing == (missing,)
    assert not store.get(APP_INVENTORY)

    apps = await tv.installed_apps(refresh=True, allow_partial=True)
    assert [app.id for app in apps] == [netflix]
    assert tv.app_scan_missing == (missing,)
    assert missing in (store.get(APP_INVENTORY) or "")

    restored = SamsungTV("example.invalid", token_store=store)
    restored.mobilebff.tiles = AsyncMock(return_value=[])
    restored.mobilebff.app_get_many = AsyncMock(side_effect=AssertionError("saved inventory not loaded"))
    assert [app.id for app in await restored.installed_apps(allow_partial=True)] == [netflix]
    assert restored.app_scan_missing == (missing,)

    # A partial result, whether in memory or loaded from disk, must not satisfy
    # a caller who has not requested partial results.
    fresh = SamsungTV("example.invalid", token_store=store)
    fresh.mobilebff.tiles = AsyncMock(return_value=[])
    for candidate in (tv, restored, fresh):
        candidate.mobilebff.app_get_many = always_missing
        with pytest.raises(MobileBFFError, match="missed 1 of 153"):
            await candidate.installed_apps()
    tv.mobilebff.app_get_many = retry_succeeds
    assert [app.id for app in await tv.installed_apps()] == [netflix]
    assert tv.app_scan_missing == ()
    assert [app.id for app in await restored.installed_apps()] == [netflix]


async def test_power_off_uses_discrete_ip_and_confirms():
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import TVConnectionError

    tv = SamsungTV("example.invalid")
    tv.rest.power_state = AsyncMock(return_value=PowerState.STANDBY)
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off() is True
    tv.remote.send_key.assert_not_awaited()

    tv = SamsungTV("example.invalid")
    tv.rest.power_state = AsyncMock(side_effect=[PowerState.ON, PowerState.ON, PowerState.STANDBY])
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_power = AsyncMock()
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off(timeout=1, interval=0.01) is True
    tv.ip_control.set_power.assert_awaited_once_with("powerOff")
    tv.remote.send_key.assert_not_awaited()
    assert tv.snapshot.power is PowerState.STANDBY

    tv = SamsungTV("example.invalid")
    tv.rest.power_state = AsyncMock(side_effect=TVConnectionError("down"))
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off() is None
    tv.remote.send_key.assert_not_awaited()


async def test_power_off_remote_only_after_confirming_on_and_unknown_after_send():
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import TVConnectionError

    tv = SamsungTV("example.invalid")
    tv.rest.power_state = AsyncMock(return_value=PowerState.ON)
    tv.rest.device_info = AsyncMock(return_value=DeviceInfo(raw={"remote_available": "true"}))
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off(timeout=0.02, interval=0.005) is False
    tv.remote.send_key.assert_awaited_once_with("KEY_POWER")

    tv = SamsungTV("example.invalid")
    state_calls = 0

    async def state():
        nonlocal state_calls
        state_calls += 1
        if state_calls == 1:
            return PowerState.ON
        raise TVConnectionError("down")

    tv.rest.power_state = state
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_power = AsyncMock(side_effect=TVConnectionError("ambiguous"))
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off(timeout=0.02, interval=0.005) is None
    tv.remote.send_key.assert_not_awaited()


async def test_wait_for_source_checks_selection_not_only_acknowledgement():
    from unittest.mock import AsyncMock

    tv = SamsungTV("example.invalid")
    target = Source("s/source.layer.hdmi@HDMI3", "Player", current=True)
    tv.mobilebff.launch_ext_source = AsyncMock(return_value=True)
    tv.mobilebff.current_source = AsyncMock(return_value=None)
    with pytest.raises(TimeoutError):
        await tv.set_source(target, wait=0.02)
    tv.mobilebff.current_source.return_value = target
    assert await tv.set_source(target, wait=1) == target
    assert tv.snapshot.source == target


async def test_delayed_app_response_cannot_replace_current_hdmi():
    from unittest.mock import AsyncMock

    tv = SamsungTV("example.invalid")
    tv._apply_state(power=PowerState.ON)
    response = asyncio.Event()

    async def delayed():
        await response.wait()
        return AppInfo("12", "Old app", visible=True)

    tv.foreground_app = delayed
    task = asyncio.create_task(tv._monitor._app())
    await asyncio.sleep(0)
    tv.mobilebff.current_source = AsyncMock(return_value=Source("s/source.layer.hdmi@HDMI3", "HDMI3", True))
    await tv._monitor._source()
    response.set()
    await task
    assert tv.snapshot.app is None
    assert tv.snapshot.source.input == "HDMI3"


async def test_capability_flags_choose_audio_path_and_skip_upnp() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import UpnpError

    tv, rest, _mobilebff, upnp = make_tv()
    rest.flags["DMP_available"] = False
    upnp.connected = False
    upnp.connect = AsyncMock()
    upnp.set_volume = AsyncMock()
    upnp.set_muted = AsyncMock()
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_volume = AsyncMock()
    tv.ip_control.set_muted = AsyncMock()

    await tv.set_volume(20)
    await tv.set_muted(True)
    upnp.connect.assert_not_awaited()
    upnp.set_volume.assert_not_awaited()
    upnp.set_muted.assert_not_awaited()
    tv.ip_control.set_volume.assert_awaited_once_with(20)
    tv.ip_control.set_muted.assert_awaited_once_with(True)

    unpaired, rest, _mobilebff, upnp = make_tv()
    rest.flags["DMP_available"] = False
    unpaired.ip_control.token = None
    upnp.connected = False
    upnp.connect = AsyncMock()
    with pytest.raises(UpnpError, match="DMP_available=false"):
        await unpaired.set_volume(10)
    upnp.connect.assert_not_awaited()


async def test_upnp_fallback_skips_ambiguous_failures() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import UpnpError

    tv, _rest, _mobilebff, upnp = make_tv()
    upnp.connected = True
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_volume = AsyncMock()
    upnp.set_volume = AsyncMock(side_effect=UpnpError("timeout", ambiguous=True))
    with pytest.raises(UpnpError, match="timeout"):
        await tv.set_volume(10)
    tv.ip_control.set_volume.assert_not_awaited()

    upnp.set_volume = AsyncMock(side_effect=UpnpError("unsupported"))
    await tv.set_volume(10)
    tv.ip_control.set_volume.assert_awaited_once_with(10)


async def test_power_off_uses_remote_flag_and_falls_back_only_on_definite_ip_rejection() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import IpControlError, UnsupportedFeatureError

    tv, rest, _mobilebff, _upnp = make_tv()
    rest.flags["remote_available"] = False
    tv.ip_control.token = None
    tv.remote.send_key = AsyncMock()
    with pytest.raises(UnsupportedFeatureError, match="remote_available=false"):
        await tv.power_off(timeout=0.05, interval=0.005)
    tv.remote.send_key.assert_not_awaited()

    tv, rest, _mobilebff, _upnp = make_tv()
    rest.flags["remote_available"] = False
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_power = AsyncMock(
        side_effect=IpControlError("powerControl", -32601, "Method not found")
    )
    tv.remote.send_key = AsyncMock()
    with pytest.raises(UnsupportedFeatureError, match="remote_available=false"):
        await tv.power_off(timeout=0.05, interval=0.005)
    tv.remote.send_key.assert_not_awaited()

    tv, rest, _mobilebff, _upnp = make_tv()
    rest.power_state = AsyncMock(side_effect=[PowerState.ON, PowerState.STANDBY])
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_power = AsyncMock(
        side_effect=IpControlError("powerControl", -32601, "Method not found")
    )
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off(timeout=0.05, interval=0.005) is True
    tv.remote.send_key.assert_awaited_once_with("KEY_POWER")

    tv, rest, _mobilebff, _upnp = make_tv()
    rest.power_state = AsyncMock(side_effect=[PowerState.ON, PowerState.STANDBY])
    rest.flags["remote_available"] = False
    tv.ip_control.token = None
    tv.remote.send_key = AsyncMock()
    assert await tv.power_off(method="remote", timeout=0.05, interval=0.005) is True
    tv.remote.send_key.assert_awaited_once_with("KEY_POWER")


async def test_app_writes_do_not_repeat_after_ambiguous_mobilebff_failure() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import MobileBFFError, TVConnectionError

    tv, rest, mobilebff, _upnp = make_tv()
    rest.app_run = AsyncMock(return_value=True)
    mobilebff.app_start = AsyncMock(side_effect=MobileBFFError("timed out", ambiguous=True))
    with pytest.raises(MobileBFFError, match="timed out"):
        await tv.launch_app("3201907018807")
    rest.app_run.assert_not_awaited()

    mobilebff.app_start = AsyncMock(side_effect=MobileBFFError("handler unsupported"))
    await tv.launch_app("3201907018807")
    rest.app_run.assert_awaited_once_with("3201907018807")

    rest.app_run = AsyncMock(side_effect=TVConnectionError("lost REST reply", ambiguous=True))
    with pytest.raises(TVConnectionError, match="lost REST reply") as lost:
        await tv.launch_app("3201907018807")
    assert lost.value.ambiguous

    rest.app_close = AsyncMock(return_value=True)
    mobilebff.app_stop = AsyncMock(side_effect=TVConnectionError("lost", ambiguous=True))
    with pytest.raises(TVConnectionError, match="lost"):
        await tv.stop_app("3201907018807")
    rest.app_close.assert_not_awaited()


async def test_set_source_falls_back_on_definite_ip_errors_only() -> None:
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import IpControlError, TVConnectionError

    tile = Source("s/source.layer.hdmi@HDMI2", "HDMI2")
    tv, _rest, mobilebff, _upnp = make_tv()
    mobilebff.sources = AsyncMock(return_value=[tile])
    mobilebff.launch_ext_source = AsyncMock(return_value=True)
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_input = AsyncMock(
        side_effect=IpControlError("inputSourceControl", -32601, "Method not found")
    )
    await tv.set_source("HDMI2")
    mobilebff.launch_ext_source.assert_awaited_once_with(tile.id)

    mobilebff.launch_ext_source = AsyncMock(return_value=True)
    tv.ip_control.set_input = AsyncMock(
        side_effect=IpControlError("inputSourceControl", -32002, "Server error")
    )
    await tv.set_source("HDMI2")
    mobilebff.launch_ext_source.assert_awaited_once_with(tile.id)

    mobilebff.launch_ext_source = AsyncMock(return_value=True)
    tv.ip_control.set_input = AsyncMock(side_effect=TVConnectionError("timed out", ambiguous=True))
    with pytest.raises(TVConnectionError, match="timed out"):
        await tv.set_source("HDMI2")
    mobilebff.launch_ext_source.assert_not_awaited()

    mobilebff.launch_ext_source = AsyncMock(return_value=True)
    tv.ip_control.set_input = AsyncMock(side_effect=TVConnectionError("connection refused", ambiguous=False))
    await tv.set_source("HDMI2")
    mobilebff.launch_ext_source.assert_awaited_once_with(tile.id)


async def test_rest_and_ip_fallbacks_when_mobilebff_and_upnp_unavailable():
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import TVConnectionError, UpnpError
    from aiosamsungtv.ipcontrol import IpControl

    tv, rest, mobilebff, upnp = make_tv()
    tv.ip_control = IpControl("127.0.0.1")
    mobilebff.app_get = AsyncMock(side_effect=TVConnectionError("no bff"))
    rest.app_status = AsyncMock(
        return_value={"id": "3201907018807", "name": "Netflix", "running": True, "visible": True}
    )
    app = await tv.app_status("3201907018807")
    assert app is not None and app.name == "Netflix" and app.visible
    rest.app_status.return_value = None
    assert await tv.app_status("1234") is None

    mobilebff.app_start = AsyncMock(side_effect=TVConnectionError("no bff"))
    rest.app_run = AsyncMock(return_value=True)
    assert await tv.launch_app("3201907018807") is None
    rest.app_run.assert_awaited_once_with("3201907018807")

    mobilebff.app_stop = AsyncMock(side_effect=TVConnectionError("no bff"))
    rest.app_close = AsyncMock(return_value=True)
    await tv.stop_app("3201907018807")
    rest.app_close.assert_awaited_once_with("3201907018807")

    upnp.connected = True
    upnp.set_volume = AsyncMock(side_effect=UpnpError("no upnp"))
    tv.ip_control.token = "ip-token"
    tv.ip_control.set_volume = AsyncMock()
    await tv.set_volume(12)
    tv.ip_control.set_volume.assert_awaited_once_with(12)

    upnp.set_muted = AsyncMock(side_effect=UpnpError("no upnp"))
    tv.ip_control.set_muted = AsyncMock()
    await tv.set_muted(True)
    tv.ip_control.set_muted.assert_awaited_once_with(True)

    rest.power_state = AsyncMock(return_value=PowerState.ON)
    mobilebff.connect = AsyncMock(side_effect=TVConnectionError("no bff"))
    upnp.connected = False
    upnp.connect = AsyncMock(side_effect=UpnpError("no upnp"))
    tv.ip_control.get_tv_states = AsyncMock(return_value={"volume": 7, "mute": "muteOn"})
    state = await tv.state()
    assert state.power is PowerState.ON
    assert state.volume == 7
    assert state.muted is True

    tv.ip_control.get_tv_states.return_value = {"volume": "0", "mute": "muteOff"}
    state = await tv.state()
    assert state.volume == 0
    assert state.muted is False

    tv.ip_control.get_tv_states.return_value = {}
    state = await tv.state()
    assert state.volume is None
    assert state.muted is None


async def test_tv_refusal_cache_context_tracks_state_and_model() -> None:
    from unittest.mock import AsyncMock

    tv, rest, _mobilebff, _upnp = make_tv()
    tv._apply_state(power=PowerState.ON, source=Source("s/source.layer.hdmi@HDMI1", "Tivo"))
    assert tv.refusal_cache.state == "on|s/source.layer.hdmi@HDMI1|None"
    tv._apply_state(source=None)
    tv._apply_state(app=AppInfo("12", "Netflix"))
    assert tv.refusal_cache.state == "on|None|12"
    rest.device_info = AsyncMock(
        return_value=DeviceInfo(model="26_PTM_FTV", firmware_version="T-PTMHDEUC-0100")
    )
    tv._device_info = None
    await tv.device_info()
    assert tv.refusal_cache.model == "26_PTM_FTV"
    assert tv.refusal_cache.firmware == "T-PTMHDEUC-0100"


async def test_inventory_invalidation_during_scan():
    from unittest.mock import AsyncMock

    from aiosamsungtv.tokens import APP_INVENTORY, MemoryTokenStore

    store = MemoryTokenStore()
    tv = SamsungTV("example.invalid", token_store=store)
    tv.mobilebff.tiles = AsyncMock(return_value=[])
    started = asyncio.Event()
    release = asyncio.Event()
    old = AppInfo("3201907018807", "Netflix")
    new = AppInfo("3202403034698", "New App")
    batches = []

    async def scan(ids, **kwargs):
        batches.append(tuple(ids))
        if len(batches) == 1:
            started.set()
            await release.wait()
            app = old
        else:
            app = new
        return {key: app if key == app.id else None for key in ids}

    tv.mobilebff.app_get_many = scan
    task = asyncio.create_task(tv.installed_apps())
    await asyncio.wait_for(started.wait(), 1)
    tv.app_removed(old.id)
    tv.app_installed(new.id, new.name)
    release.set()
    assert await asyncio.wait_for(task, 1) == [new]
    assert len(batches) == 2
    assert new.id not in batches[0] and new.id in batches[1]
    assert old.id not in (store.get(APP_INVENTORY) or "")
    assert await tv.installed_apps() == [new]


async def test_watch_recovers_upnp_without_power_transition(monkeypatch):
    from aiosamsungtv.exceptions import UpnpError

    tv, _, _, upnp = make_tv()
    opened = asyncio.Event()
    calls = 0
    connect = upnp.connect

    async def flaky_connect():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise UpnpError("renderer not ready")
        await connect()
        opened.set()

    monkeypatch.setattr(upnp, "connect", flaky_connect)
    async with contextlib.aclosing(tv.watch(power_interval=0.01)) as events:
        first = asyncio.create_task(anext(events))
        await asyncio.wait_for(opened.wait(), 1)
        assert tv.snapshot.power is PowerState.ON
        assert calls == 2
        event = await asyncio.wait_for(first, 1)
        assert isinstance(event, VolumeChanged) and event.volume == 0
        assert upnp.connected

        # A renewal failure also leaves REST power ON.
        upnp.connected = False
        opened.clear()
        upnp.snapshot = UpnpSnapshot(volume=17)
        await asyncio.wait_for(opened.wait(), 1)
        assert calls == 3
        assert tv.snapshot.volume == 17


async def test_explicit_state_closes_renderer_after_standby():
    tv, rest, _, upnp = make_tv()
    assert (await tv.state()).power is PowerState.ON
    assert upnp.connected
    rest.power = PowerState.STANDBY
    assert (await tv.state()).power is PowerState.STANDBY
    assert not upnp.connected


async def test_foreground_scan_distinguishes_missing_reply_from_app_exit():
    from unittest.mock import AsyncMock

    from aiosamsungtv.exceptions import MobileBFFError

    tv = SamsungTV("example.invalid")
    app = AppInfo("3201907018807", "Netflix", visible=True)
    tv.mobilebff.tiles = AsyncMock(return_value=[])
    tv.mobilebff.app_get_many = AsyncMock(
        side_effect=lambda ids, **kwargs: {key: app if key == app.id else None for key in ids}
    )
    assert await tv.foreground_app() == app

    tv.mobilebff.app_get_many.side_effect = None
    tv.mobilebff.app_get_many.return_value = {}
    with pytest.raises(MobileBFFError, match="Foreground scan missed 1 of 1"):
        await tv.foreground_app()

    tv.mobilebff.app_get_many.return_value = {app.id: None}
    assert await tv.foreground_app() is None
