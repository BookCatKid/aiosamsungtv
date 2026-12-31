"""Combine independent polls and renderer callbacks into one state stream."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING

from .events import TVEvent, diff_state
from .exceptions import SamsungTVError
from .models import PowerState

if TYPE_CHECKING:
    from .tv import SamsungTV

_LOGGER = logging.getLogger(__name__)


class StateMonitor:
    def __init__(self, tv: SamsungTV) -> None:
        self.tv = tv
        self.changed = asyncio.Event()
        self._running = False
        self._stop = False
        self._tasks: list[asyncio.Task[None]] = []

    async def stop(self) -> None:
        self._stop = True
        self.changed.set()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def events(self, app: float, source: float, power: float) -> AsyncIterator[TVEvent]:
        if self._running:
            raise RuntimeError("watch() is already running for this SamsungTV instance")
        self._running = True
        self._stop = False
        try:
            try:
                seen = await self.tv.state()
            except SamsungTVError:
                _LOGGER.debug("Initial state unavailable", exc_info=True)
                seen = self.tv.snapshot
            if self._stop:
                return
            self.changed.clear()
            for interval, poll in ((power, self._power), (source, self._source), (app, self._app)):
                task = asyncio.create_task(self._poll(interval, poll), name=f"samsung-tv{poll.__name__}")
                task.add_done_callback(self._wake_consumer)
                self._tasks.append(task)
            while not self._stop:
                await self.changed.wait()
                if self._stop:
                    break
                self.changed.clear()
                for task in self._tasks:
                    if task.done():
                        task.result()
                current = self.tv.snapshot
                for event in diff_state(seen, current):
                    yield event
                seen = current
        finally:
            await self.stop()
            self._running = False

    def _wake_consumer(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            self.changed.set()

    async def _poll(self, interval: float, poll: Callable[[], Awaitable[None]]) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await poll()
            except (SamsungTVError, OSError):
                _LOGGER.debug("%s refresh failed", poll.__name__, exc_info=True)

    async def _power(self) -> None:
        tv = self.tv
        power = await tv.power_state()
        changed = power != tv.snapshot.power
        if changed:
            tv._apply_state(power=power)
        if power is PowerState.ON:
            # A renderer can start later than the REST service, or lose a
            # subscription while the TV remains powered on.
            if not tv.upnp.connected:
                await tv._ensure_upnp()
        elif changed or tv.upnp.connected:
            tv._apps.invalidate()
            await tv.upnp.close()

    async def _source(self) -> None:
        tv = self.tv
        if tv.snapshot.power is PowerState.ON:
            source = await tv.current_source()
            if tv.snapshot.power is PowerState.ON:
                tv._apply_state(source=source)

    async def _app(self) -> None:
        tv = self.tv
        if tv.snapshot.power is PowerState.ON and tv.snapshot.source is None:
            app = await tv.foreground_app()
            # Power or source may change while a full app batch is in flight.
            if tv.snapshot.power is PowerState.ON and tv.snapshot.source is None:
                tv._apply_state(app=app)
