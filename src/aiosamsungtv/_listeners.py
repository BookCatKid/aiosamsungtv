"""Dispatch callbacks outside protocol readers and own their lifetime."""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, ParamSpec

_P = ParamSpec("_P")
_LOG = logging.getLogger(__name__)


class ListenerTasks:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Future[Any]] = set()

    def emit(
        self, listeners: Iterable[Callable[_P, Awaitable[None] | None]], *args: _P.args, **kwargs: _P.kwargs
    ) -> None:
        for callback in tuple(listeners):
            try:
                result = callback(*args, **kwargs)
                if inspect.isawaitable(result):
                    task = asyncio.ensure_future(result)
                    self._tasks.add(task)
                    task.add_done_callback(self._done)
            except Exception:
                _LOG.exception("TV event listener failed")

    def _done(self, task: asyncio.Future[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOG.error("Async TV event listener failed", exc_info=error)

    async def close(self) -> None:
        tasks = self._tasks.difference({asyncio.current_task()})
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
