"""Shared context scheduling, request aging and real benchmark profiles."""
import asyncio
from types import SimpleNamespace
import time

import pytest

from conftest import FAKE_ENGINE
from llmserver import backends
from llmserver.admission import AGING_SECONDS, Ticket
from llmserver.scheduler import Scheduler
from tools.load_peak import engine_options


def test_prompt_batches_follow_automatic_context_reductions(monkeypatch):
    calls = []

    def load(exe, model, ctx, layers, extra, *args, **kwargs):
        calls.append((ctx, extra))
        if len(calls) == 1:
            raise RuntimeError("out of memory")
        return SimpleNamespace()

    monkeypatch.setattr(backends, "LlamaServerBackend", load)
    monkeypatch.setattr(backends, "gpu_sample", lambda: None)
    config = SimpleNamespace(llama_server="engine", model="main", gpu_layers=-1, auto_ctx=True,
                             ctx=8192, batch_size=8192, ubatch_size=4096, llama_args="--jinja",
                             log_dir=None, mmproj=None, prompt_cache_mb=0, kv_cache="f16")
    engine = backends.load_backend(config)
    assert calls == [(8192, "--jinja --batch-size 8192 --ubatch-size 4096"),
                     (4096, "--jinja --batch-size 4096 --ubatch-size 4096")]
    assert engine.batch_size == engine.ubatch_size == 4096
    assert config.batch_size == 8192 and config.llama_args == "--jinja"


def test_three_slots_and_batch_options(make_server):
    args = SimpleNamespace(parallel=3, ctx=16384, queue=64, batch_size=512, ubatch_size=128)
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", *engine_options(args))
    assert server.health["parallel"] == server.health["effective_parallel"] == 3
    assert server.health["ctx"] == 16384
    assert (server.health["batch_size"], server.health["ubatch_size"]) == (512, 128)
    assert "-np 3 --kv-unified" in server.log()
    assert "--batch-size 512 --ubatch-size 128" in server.log()
    for args.batch_size, args.ubatch_size in [(128, 256), (1, None), (None, 1), (-1, -2), (16385, 1)]:
        with pytest.raises(ValueError):
            engine_options(args)


def test_bypass_once_then_drain_for_original_winner():
    async def run():
        s = Scheduler(SimpleNamespace(ctx=16384), max_queue=8, parallel=3)
        seen = []

        async def take(name, cost, workload="interactive"):
            async with s.slot(ticket=Ticket(name, workload, cost)):
                assert s.reserved <= s.capacity and s.occupied <= s.limit
                seen.append(name)

        async with s.slot(ticket=Ticket("first", tokens=10000)):
            head = asyncio.create_task(take("long", 10000))
            await asyncio.sleep(0)
            small = asyncio.create_task(take("small", 500))
            await asyncio.wait_for(small, 2)
            assert seen == ["small"]
            later = [asyncio.create_task(take(str(i), 200, "summary")) for i in range(4)]
            await asyncio.sleep(0)
            assert s.waiting == 5 and seen == ["small"] and s.context_bypasses == 1
        await asyncio.wait_for(asyncio.gather(head, *later), 2)
        assert seen[:2] == ["small", "long"]
        assert not s.waiting and not s.occupied and not s.reserved and s._protected is None

    asyncio.run(run())


def test_cancel_protected_request_releases_waiters():
    async def run():
        s = Scheduler(SimpleNamespace(ctx=16384), max_queue=4, parallel=2)

        async def take(n):
            async with s.slot(ticket=Ticket(tokens=n)):
                return s.reserved

        async with s.slot(ticket=Ticket(tokens=10000)):
            head = asyncio.create_task(take(10000))
            await asyncio.sleep(0)
            assert await asyncio.wait_for(take(500), 2) == 10500
            waiting = asyncio.create_task(take(100))
            await asyncio.sleep(0)
            assert not waiting.done()
            head.cancel()
            with pytest.raises(asyncio.CancelledError):
                await head
            assert await asyncio.wait_for(waiting, 2) == 10100
            assert s._protected is None and not s.waiting
        assert not s.reserved

    asyncio.run(run())


def test_capacity_age_and_workflow_limits():
    s = Scheduler(SimpleNamespace(ctx=16384), max_queue=8, parallel=3)
    s.active, s.reserved = 1, 10000
    large = Ticket(tokens=10000)
    short = Ticket(tokens=500)
    assert s._winner([large, Ticket(tokens=2049), Ticket(prepare=True)]) is None
    assert s._winner([large, short]) is short
    s.set_limit(1)
    assert s._winner([large, short]) is None
    s.set_limit(3)
    large.since = time.monotonic() - AGING_SECONDS
    assert s._winner([large, short]) is None
    s.reserved = 0
    assert s._winner([large, short]) is large
