"""Queue capacity, slow consumers and backup retention."""
import asyncio
import threading

import pytest

from llmserver import scheduler as scheduling
from llmserver.backups import Backups
from llmserver.scheduler import QueueFull, Scheduler


def test_zero_queue_allows_idle_slots_only():
    class Backend:
        def stream(self, messages, cancel):
            yield "ok"

    async def run():
        scheduler = Scheduler(Backend(), max_queue=0, parallel=2)
        a, b = scheduler.stream([]), scheduler.stream([])
        assert await anext(a) == await anext(b) == "ok"
        with pytest.raises(QueueFull):
            await anext(scheduler.stream([]))
        await a.aclose()
        assert [x async for x in scheduler.stream([])] == ["ok"]
        await b.aclose()
        assert scheduler.active == scheduler.waiting == 0

    asyncio.run(run())


def test_slow_consumer_limits_production_and_close_unblocks_worker(monkeypatch):
    size = 64
    monkeypatch.setattr(scheduling, "_BUFFER_SIZE", size)
    full = threading.Event()
    finished = threading.Event()

    class Backend:
        def stream(self, messages, cancel):
            try:
                for i in range(size * 3):
                    if i == size + 1:
                        full.set()
                    yield i
            finally:
                finished.set()

    async def run():
        scheduler = Scheduler(Backend(), max_queue=1)
        stream = scheduler.stream([])
        assert await anext(stream) == 0
        assert await asyncio.to_thread(full.wait, 3)
        assert not finished.is_set()
        await asyncio.wait_for(stream.aclose(), timeout=3)
        assert finished.is_set()
        assert scheduler.active == 0
        assert [x async for x in scheduler.stream([])] == list(range(size * 3))

    asyncio.run(run())


def test_prune_counts_only_successes(tmp_path, monkeypatch):
    backups = Backups(str(tmp_path), None, None, None, keep=1, log_dir=str(tmp_path))
    for i in range(3):
        (tmp_path / f"llm-backup-{i}.zip").touch()
    import os
    remove = os.remove

    def fail_one(path):
        if path.endswith("-0.zip"):
            raise PermissionError("busy")
        remove(path)

    monkeypatch.setattr(os, "remove", fail_one)
    assert backups.prune() == 1
    assert len(backups.list()) == 2
    assert "llm-backup-0.zip: busy" in (tmp_path / "backup.log").read_text()
