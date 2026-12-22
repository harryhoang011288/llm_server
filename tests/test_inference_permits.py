"""Per-call context accounting and workflow lifetime."""
import asyncio
import threading

import pytest

from llmserver.admission import Ticket, estimate_tokens
from llmserver.generation import Generation
from llmserver.scheduler import Scheduler
from llmserver.tool_registry import ToolRegistry


async def ignore(*args):
    pass


@pytest.mark.parametrize("tools", [False, True])
def test_usage_commit_never_holds_inference_slot(tools):
    class Backend:
        ctx = 16384
        name = "mock"

        def stream(self, messages, cancel, **opts):
            yield "ok"

    async def run():
        waiting, release = asyncio.Event(), asyncio.Event()

        async def record(*args):
            waiting.set()
            await release.wait()

        sched = Scheduler(Backend(), 2, 1)
        g = Generation(sched, [{"role": "user", "content": "hi"}], dict(web=tools), "a", "interactive", record)
        task = asyncio.create_task(g.collect())
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            assert sched.active == sched.parked == 1
            assert sched.occupied == sched.reserved == 0
            async with sched.slot():
                assert sched.occupied == 1
        finally:
            release.set()
            await task
        assert not sched.active and not sched.parked
    asyncio.run(run())


def test_shortlisted_calls_share_context():
    release = threading.Event()
    costs = []

    class Backend:
        ctx = 16384
        name = "mock"

        def stream(self, messages, cancel, **opts):
            assert len(opts["tools"]) == 1
            costs.append(estimate_tokens(messages, opts))
            assert release.wait(5)
            yield "ok"

    async def run():
        tools = ToolRegistry(None, None).for_user({"role": "admin"})
        sched = Scheduler(Backend(), 4, 2)
        messages = [{"role": "user", "content": "Describe the forest."},
                    {"role": "assistant", "content": "leaf " * 2400},
                    {"role": "user", "content": "What is 12 + 34?"}]
        opts = dict(server_tools=tools, max_tokens=4096)
        assert estimate_tokens(messages, opts) * 2 > sched.capacity
        tasks = [asyncio.create_task(Generation(sched, messages, opts, u, "interactive", ignore).collect())
                 for u in ("a", "b")]
        try:
            end = asyncio.get_running_loop().time() + 3
            while len(costs) < 2:
                assert asyncio.get_running_loop().time() < end
                await asyncio.sleep(.01)
            assert sched.occupied == 2 and sched.reserved == sum(costs) <= sched.capacity
        finally:
            release.set()
            await asyncio.gather(*tasks)
        assert not sched.active and not sched.reserved
    asyncio.run(run())


def test_office_only_operation_needs_no_model_slot():
    class Local:
        def stream(self, *args):
            yield "local"

    async def run():
        sched = Scheduler(None, 2, 1)
        async with sched.slot():
            gen = Generation(sched, [], dict(office=Local()), "user", "interactive", ignore)
            assert (await asyncio.wait_for(gen.collect(), 2)).text == "local"
            assert sched.active == sched.occupied == 1 and not sched.parked
        assert sched.rotation.turn == 1
    asyncio.run(run())


def test_slow_reader_releases_after_backend_finishes():
    class Backend:
        ctx = 4096

        def stream(self, messages, cancel):
            yield "first"
            yield "last"

    async def run():
        sched = Scheduler(Backend(), 1, 1)
        stream = sched.stream([])
        try:
            assert await anext(stream) == "first"
            async def second():
                async with sched.slot():
                    assert sched.parked == 1 and sched.occupied == 1
            await asyncio.wait_for(second(), 2)
            assert [x async for x in stream] == ["last"]
        finally:
            await stream.aclose()
        assert sched.occupied == sched.active == sched.reserved == 0
    asyncio.run(run())


def test_context_blocking_meter_stops_on_cancellation():
    class Backend:
        ctx = 100

    async def run():
        sched = Scheduler(Backend(), 2, 2)
        async def blocked():
            async with sched.slot(ticket=Ticket(tokens=80)):
                pytest.fail("context overbooked")

        async with sched.slot(ticket=Ticket(tokens=70)):
            task = asyncio.create_task(blocked())
            await asyncio.sleep(.02)
            assert sched.context_blocked_seconds > 0
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            elapsed = sched.context_blocked_seconds
            await asyncio.sleep(.01)
            assert sched.context_blocked_seconds == elapsed
    asyncio.run(run())
