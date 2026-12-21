"""Regression tests for inference deadlines, cancellation and admission."""
import asyncio
import time

import httpx
import pytest

from conftest import FAKE_ENGINE
from llmserver.scheduler import QueueFull, Scheduler


def test_atomic_admission_and_cancelled_waiter():
    async def run():
        sched = Scheduler(None, max_queue=1, parallel=1)

        async def wait():
            async with sched.slot():
                pytest.fail("waiter should not have obtained a slot")

        async with sched.slot():
            queued = asyncio.create_task(wait())
            await asyncio.sleep(0)
            assert (sched.active, sched.waiting) == (1, 1)
            with pytest.raises(QueueFull):
                async with sched.slot():
                    pytest.fail("over capacity")
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert sched.waiting == 0
        async with sched.slot():
            assert sched.active == 1

    asyncio.run(run())


def test_stalled_engine_deadlines_and_recovery(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1",
                    "--max-queue", "0", "--first-token-timeout", "1.5", "--idle-timeout", "0.8")
    for prompt, phase in (("stall before headers", "first"), ("stall before token", "first"),
                          ("stall after token", "next")):
        r = s.chat(prompt)
        assert r.status_code == 504 and phase + " token" in r.text
    r = s.chat("stall after token", stream=True)
    assert "started" in r.text and "next token" in r.text and "[DONE]" in r.text
    r = s.post("/api/generate", json={"prompt": "stall after token", "stream": False})
    assert r.status_code == 504 and "next token" in r.text
    assert s.chat().status_code == 200


def test_overload_before_headers_and_disconnect_releases_slot(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1", "--max-queue", "0")
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as response:
        assert response.status_code == 200
        lines = response.iter_lines()  # keep the connection open during the burst
        assert any("started" in line for line in lines)
        for path in ("/v1/chat/completions", "/api/chat"):
            for stream in (True, False):
                r = s.post(path, json={**body, "stream": stream}, timeout=3)
                assert r.status_code == 503, r.text
    deadline = time.monotonic() + 3
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert s.chat().status_code == 200


def test_nonstream_disconnect_while_waiting_for_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1")
    with pytest.raises(httpx.ReadTimeout):
        s.post("/api/generate", json={"prompt": "stall before headers", "stream": False}, timeout=1)
    deadline = time.monotonic() + 3
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert s.chat().status_code == 200


def test_opt_in_queue_updates_and_cancellation(make_server):
    s = make_server("--model", "echo", "--parallel", 1, "--max-queue", 2)
    body = {"messages": [{"role": "user", "content": "slow " * 60}], "stream": True, "queue_updates": True}
    url = "/v1/chat/completions"
    with s.client.stream("POST", url, json=body) as active:
        first = active.iter_lines()
        assert '"assistant"' in next(first)
        with s.client.stream("POST", url, json=body) as queued:
            one = queued.iter_lines()
            assert '"queue_position":1' in next(one)
            with s.client.stream("POST", url, json=body) as second:
                two = second.iter_lines()
                assert '"queue_position":2' in next(two)
                assert s.post(url, json=body).status_code == 503
                queued.close()
                assert any('"queue_position":1' in line for line in two)
                active.close()
                assert any('"assistant"' in line for line in two)
    deadline = time.monotonic() + 5
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert "queue_position" not in s.chat("normal", stream=True).text
