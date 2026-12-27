"""Synchronous callers must get a decision before their budget expires."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE
from llmserver.admission import Ticket
from llmserver.scheduler import Scheduler, QueueFull


def test_deadline_across_restart_and_main_queue():
    async def run():
        s = Scheduler(SimpleNamespace(ctx=4096), 64, 1)
        async with s.slot():
            s.pace_restart()
            s.restart.limit = 1
            assert await s.restart.enter(Ticket())
            t = Ticket(size=1024, expires=time.monotonic() + .25)
            async def submit():
                async with s.slot(ticket=t):
                    pytest.fail("expired work ran")
            with pytest.raises(QueueFull) as exc:
                await submit()
            assert exc.value.reason == "deadline" and not s.restart.size and not s.held
            s.restart.leave()
            t = Ticket(size=1024, expires=time.monotonic() + .25)
            with pytest.raises(QueueFull):
                await submit()
            assert not s.waiting and not s.restart.active and not s.waiting_bytes
            assert s.metrics.refusals["deadline"] == 2 and s.metrics.counts["cancelled"] == 0
        assert not s.active and not s.reserved
    asyncio.run(run())


def test_predicted_miss_is_observed_unless_enforced():
    async def run():
        s = Scheduler(SimpleNamespace(ctx=16384), 64, 1)
        s._holds.extend([96] * 8)
        async with s.slot():
            s._set_deadline(Ticket(expires=time.monotonic()+60))
            assert s.metrics.predicted_late == 1
            s.predict = True
            with pytest.raises(QueueFull) as exc:
                async with s.slot(ticket=Ticket(expires=time.monotonic()+60)):
                    pytest.fail("known miss admitted")
            assert exc.value.reason == "deadline" and not s.waiting
    asyncio.run(run())


def test_expired_http_calls_do_not_reach_the_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1)
    path = "/v1/chat/completions"
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", path, json=body) as r:
        lines = r.iter_lines()
        assert any("started" in line for line in lines)
        headers = {"X-Request-Timeout-Ms": "400"}
        body = {"messages": [{"role": "user", "content": "repeat:expired"}]}
        r = s.post(path, headers=headers, json=body, timeout=2)
        assert r.status_code == 503 and r.json()["error"]["code"] == "queue_timeout"
        assert r.headers["x-should-retry"] == "false" and "retry-after" not in r.headers
        r = s.post(path, headers=headers, json={**body, "stream": True, "queue_updates": True}, timeout=2)
        assert r.status_code == 200 and "queue_timeout" in r.text and "[DONE]" in r.text
        assert "shutting down" not in r.text
        assert len(s.engine_requests()) == 1
        assert s.get("/health").json()["waiting"] == 0
        assert s.get("/api/monitor").json()["queue_refusals"]["deadline"] == 2
        assert s.post(path, headers={"X-Request-Timeout-Ms": "NaN"}, json=body).status_code == 400


def test_foreground_retry_only_after_pre_generation_refusal(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, "--max-queue", 0)
    path = "/app/v1/chat/completions"
    body = {"messages": [{"role": "user", "content": "repeat:only-once"}]}
    headers = {"X-Submission-ID": "one"}
    busy = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=busy) as r:
        lines = r.iter_lines()
        assert any("started" in line for line in lines)
        assert s.post(path, headers=headers, json=body).status_code == 503
    end = time.monotonic() + 5
    while s.get("/health").json()["active"]:
        assert time.monotonic() < end
        time.sleep(.05)
    assert s.post(path, headers=headers, json=body).status_code == 200
    assert s.post(path, headers=headers, json=body).status_code == 409
    assert len(s.engine_requests()) == 2
