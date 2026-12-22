"""Model capacity belongs to a round, including under cancellation and shutdown."""
import asyncio
import threading

import pytest

from llmserver.backends import EchoBackend
from llmserver.scheduler import Scheduler, QueueFull


@pytest.mark.parametrize("cancel", [False, True])
def test_search_lends_permit_and_reacquires_before_next_round(monkeypatch, cancel):
    entered, release = threading.Event(), threading.Event()

    def search(queries):
        entered.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr("llmserver.tool_loop.web_search", search)

    async def run():
        sched = Scheduler(EchoBackend(), 1, 1)

        async def ask():
            return [v async for v in sched.stream([{"role": "user", "content": "search weather"}], web=True)]

        task = asyncio.create_task(ask())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            async def exercise():
                async with sched.slot():
                    assert (sched.active, sched.parked, sched.occupied) == (2, 1, 1)
                    with pytest.raises(QueueFull):
                        async with sched.slot():
                            pytest.fail("unbounded admission")
                    release.set()
                    while not sched._returning:
                        await asyncio.sleep(.01)
                    assert not task.done()
                    if cancel:
                        task.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await task
                if not cancel:
                    assert any(isinstance(v, str) for v in await task)
                assert sched.active == sched.parked == sched.waiting == sched.occupied == 0
                assert not sched._returning
            await asyncio.wait_for(exercise(), 3)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
