"""A polling loop that can be woken up early."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable


class Poller:
    """Calls ``poll`` every ``interval`` seconds, or straight away when woken.

    A failing poll is handed to ``on_error`` and the loop carries on.
    """

    def __init__(
        self,
        poll: Callable[[], Awaitable[None]],
        interval: float,
        on_error: Callable[[Exception], None],
    ) -> None:
        self._poll = poll
        self._interval = interval
        self._on_error = on_error
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()

    def start(self) -> None:
        """Start the loop, unless it is running already."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    def wake(self) -> None:
        """Poll now instead of at the end of the interval."""
        self._wake.set()

    async def stop(self) -> None:
        """Cancel the loop and wait until it has stopped."""
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._poll()
            except Exception as err:  # noqa: BLE001 - keep polling
                self._on_error(err)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._interval)
