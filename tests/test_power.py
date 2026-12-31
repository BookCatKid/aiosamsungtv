"""Wake strategy and confirmation across standby states."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from aiosamsungtv import SamsungTV
from aiosamsungtv.exceptions import TVConnectionError
from aiosamsungtv.models import PowerState


@pytest.fixture
def tv():
    client = SamsungTV("192.0.2.1", ip_token="paired", ip_port=1515)
    client.ip_control.request = AsyncMock()
    client.wake = AsyncMock()
    client.power_state = AsyncMock(return_value=PowerState.ON)
    return client


async def test_direct_wake_observes_transition(tv):
    assert tv.ip_control.port == 1515
    tv.power_state.side_effect = [PowerState.STANDBY, PowerState.ON]
    assert await tv.power_on(method="ip", interval=0.001)
    tv.ip_control.request.assert_awaited_once_with("powerControl", power="powerOn")
    tv.wake.assert_not_awaited()


async def test_offline_ip_does_not_block_wol(tv):
    tv.ip_control.request.side_effect = TVConnectionError("offline")
    tv.power_state.side_effect = [PowerState.OFF, PowerState.ON]
    assert await tv.power_on(interval=0.001)
    tv.ip_control.request.assert_awaited_once()
    tv.wake.assert_awaited_once()
    tv.wake.reset_mock()
    with pytest.raises(TVConnectionError):
        await tv.power_on(method="ip")
    tv.wake.assert_not_awaited()


async def test_ack_is_insufficient(tv):
    tv.power_state.return_value = PowerState.STANDBY
    assert not await tv.power_on(method="ip", timeout=0.02)
    tv.wake.assert_not_awaited()
    assert not await tv.power_on(timeout=0.04)
    tv.wake.assert_awaited_once()


@pytest.mark.parametrize(("method", "token"), [("auto", None), ("wol", "paired")])
async def test_wol_without_ip_request(tv, method, token):
    tv.ip_control.token = token
    assert await tv.power_on(method=method)
    tv.ip_control.request.assert_not_awaited()
    tv.wake.assert_awaited_once()


async def test_wol_does_not_wait_for_ip_timeout(tv):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    async def confirm():
        await started.wait()
        tv.wake.assert_awaited_once()
        return PowerState.ON

    tv.ip_control.request.side_effect = pending
    tv.power_state.side_effect = confirm
    assert await tv.power_on(timeout=1)
    assert cancelled.is_set()


async def test_auto_with_no_mac_and_reachable_ip(tv):
    tv.wake.side_effect = TVConnectionError("no MAC")
    assert await tv.power_on()
    tv.ip_control.request.assert_awaited_once_with("powerControl", power="powerOn")


async def test_cancelling_wake_stops_ip_request(tv):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    tv.ip_control.request.side_effect = pending
    tv.power_state.return_value = PowerState.STANDBY
    task = asyncio.create_task(tv.power_on())
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


async def test_both_unavailable_reports_missing_mac(tv):
    tv.wake.side_effect = TVConnectionError("no MAC")
    tv.ip_control.request.side_effect = TVConnectionError("offline")
    with pytest.raises(TVConnectionError, match="no MAC"):
        await tv.power_on()
