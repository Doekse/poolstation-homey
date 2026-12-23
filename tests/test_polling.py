"""The poll loop: runs at once, survives errors, wakes early, stops."""

from __future__ import annotations

import asyncio

from app.lib.common.polling import Poller


def test_poll_runs_survives_errors_and_wakes():
    async def scenario():
        calls: list[int] = []
        errors: list[Exception] = []

        async def poll() -> None:
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("first poll fails")

        poller = Poller(poll, interval=3600, on_error=errors.append)
        poller.start()
        await asyncio.sleep(0)
        assert calls == [0]
        assert isinstance(errors[0], RuntimeError)

        poller.wake()
        await asyncio.sleep(0.01)
        assert calls == [0, 1]

        await poller.stop()
        poller.wake()
        await asyncio.sleep(0.01)
        assert calls == [0, 1]

    asyncio.run(scenario())
