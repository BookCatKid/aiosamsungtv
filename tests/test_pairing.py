"""Pairing persistence across separate TV clients."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from aiosamsungtv import SamsungTV
from aiosamsungtv.exceptions import TVConnectionError
from aiosamsungtv.models import DeviceInfo, PowerState
from aiosamsungtv.tokens import FileTokenStore

MAC = "02:11:22:33:44:55"


@pytest.mark.parametrize("service", ["remote", "ip_control"])
async def test_pair_then_wake_from_disk(tmp_path, monkeypatch, service):
    path = tmp_path / "tv.json"
    async with SamsungTV("192.0.2.1", token_store=FileTokenStore(path)) as tv:
        tv.rest.device_info = AsyncMock(return_value=DeviceInfo(wifi_mac=MAC))
        if service == "remote":

            async def connect():
                tv.remote._client = SimpleNamespace(token="approved", close=AsyncMock())

            tv.remote.connect = connect
            assert await tv.pair_remote() == "approved"
        else:
            tv.ip_control.request = AsyncMock(return_value={"AccessToken": "approved"})
            assert await tv.pair_ip_control() == "approved"
        tv.rest.device_info.assert_awaited_once()

    send = Mock()
    monkeypatch.setattr("aiosamsungtv.tv.wake_on_lan", send)
    store = FileTokenStore(path)
    assert store.get(service) == "approved"
    async with SamsungTV("192.0.2.1", token_store=store) as fresh:
        fresh.rest.device_info = AsyncMock(side_effect=AssertionError("offline"))
        fresh.power_state = AsyncMock(return_value=PowerState.ON)
        assert await fresh.power_on(method="wol")
        send.assert_any_call(MAC, broadcast="255.255.255.255")


async def test_existing_pairing_learns_mac_without_new_approval(tmp_path):
    store = FileTokenStore(tmp_path / "tv.json")
    store.set("remote", "existing")
    tv = SamsungTV("192.0.2.1", token_store=store)
    tv.rest.device_info = AsyncMock(return_value=DeviceInfo(wifi_mac=MAC))
    await tv.device_info()
    assert store.get("mac") == MAC
    assert store.get("remote") == "existing"


@pytest.mark.parametrize("value", [None, "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "invalid", "offline"])
async def test_unavailable_mac_does_not_break_pairing(tmp_path, value):
    store = FileTokenStore(tmp_path / "tv.json")
    tv = SamsungTV("192.0.2.1", token_store=store)
    tv.rest.device_info = AsyncMock(return_value=DeviceInfo(wifi_mac=value))
    if value == "offline":
        tv.rest.device_info.side_effect = TVConnectionError("offline")
    tv.ip_control.request = AsyncMock(return_value={"AccessToken": "approved"})
    assert await tv.pair_ip_control() == "approved"
    assert store.get("ip_control") == "approved"
    assert store.get("mac") is None


async def test_pair_with_wired_override(tmp_path):
    store = FileTokenStore(tmp_path / "tv.json")
    store.set("mac", "02:00:00:00:00:01")
    tv = SamsungTV("192.0.2.1", token_store=store, mac=MAC)
    tv.rest.device_info = AsyncMock(side_effect=AssertionError("unexpected lookup"))
    tv.ip_control.request = AsyncMock(return_value={"AccessToken": "approved"})
    await tv.pair_ip_control()
    assert SamsungTV("192.0.2.1", token_store=store).mac == MAC


async def test_failed_pairing_does_not_save_metadata(tmp_path):
    store = FileTokenStore(tmp_path / "tv.json")
    tv = SamsungTV("192.0.2.1", token_store=store)
    tv.rest.device_info = AsyncMock()
    tv.remote.pair = AsyncMock(side_effect=TVConnectionError("offline"))
    with pytest.raises(TVConnectionError):
        await tv.pair_remote()
    tv.rest.device_info.assert_not_awaited()
    assert not store.path.exists()
