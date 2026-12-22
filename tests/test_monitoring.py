"""Live telemetry, adaptive admission, queue fairness and shutdown."""
import asyncio
import signal
import time

from conftest import FAKE_ENGINE, IS_WIN, set_password
from llmserver.monitoring import Measurements, ResourceMonitor, gpu_sample, prometheus
from llmserver.scheduler import Scheduler


def test_metrics_access_and_content(make_server):
    s = make_server("--model", "echo", "--api-key", "testing")
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1"})
    member = s.login("maria", "maria-pass-1")
    for path in ("/api/monitor", "/metrics"):
        assert member.get(path).status_code == 403
        assert s.remote().get(path).status_code == 401
        assert s.get(path, headers={"Authorization": "Bearer testing"}).status_code == 403
    assert s.chat("private-content").status_code == 200
    assert s.post("/api/generate", json={"prompt": "private-content"}).status_code == 200
    m = s.get("/api/monitor").json()
    assert m["counts"]["completed"] == 2 and m["gpu"] is None
    assert 0 < m["samples"]["first_output_seconds"]["p50"] <= m["samples"]["generation_seconds"]["p99"]
    assert m["samples"]["tokens_per_second"]["p50"] > 0
    r = s.get("/metrics")
    assert m["database"]["usage_flush"]["calls_total"] >= 2
    assert "llm_server_db_usage_flush_lock_wait_ms_p95 " in r.text
    assert "llm_server_run_followers 0" in r.text
    assert "llm_server_generations_completed_total 2\n" in r.text
    assert "private-content" not in r.text and "maria" not in r.text
    assert "text/plain" in r.headers["content-type"] and r.headers["cache-control"] == "no-store"


def test_counters_and_bounded_timings():
    class Backend:
        def stream(self, messages, cancel):
            if messages:
                raise messages[0]
            yield "x"

    async def run():
        s = Scheduler(Backend(), 0)
        for error in (TimeoutError(), RuntimeError()):
            try:
                await anext(s.stream([error]))
            except type(error):
                pass
        stream = s.stream([])
        await anext(stream)
        await stream.aclose()
        assert s.metrics.counts == dict(completed=0, failed=1, timed_out=1, cancelled=1, rejected=0)

    asyncio.run(run())
    m = Measurements()
    for i in range(1024):
        m.output({"tokens_per_second": i})
    m.output({"usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 25}}})
    s = Scheduler(None, 1)
    snapshot = m.snapshot(s, ResourceMonitor(s, False), None, None)
    assert snapshot["samples"]["tokens_per_second"]["p50"] == 767
    assert "llm_server_cache_ratio 0.25" in prometheus(snapshot)


def test_gpu_probe_and_missing_values(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(stdout="980, 1000, 58\n"))
    assert gpu_sample() == {"used_mib": 980, "total_mib": 1000, "busy_percent": 58}
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(stdout="N/A, N/A, N/A"))
    assert gpu_sample() is None


def test_adaptive_limit_respects_active_work_and_fifo():
    high = {"used_mib": 96, "total_mib": 100}
    low = {"used_mib": 80, "total_mib": 100}

    async def run():
        s = Scheduler(None, 3, 2)
        m = ResourceMonitor(s, True)
        order = []
        release = asyncio.Event()

        async def wait(i):
            async with s.slot():
                order.append(i)
                await release.wait()

        async with s.slot():
            async with s.slot():
                m.update(high)
                assert s.limit == 2
                m.update(high)
                assert s.limit == 1 and s.active == 2
                queued = [asyncio.create_task(wait(i)) for i in range(2)]
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not order and s.waiting == 2
        await asyncio.sleep(0)
        assert order == [0]
        m.update(low)
        m.update(low)
        assert s.limit == 1
        m.update(low)
        await asyncio.sleep(0)
        assert s.limit == 2 and order == [0, 1]
        release.set()
        await asyncio.gather(*queued)
        for _ in range(6):
            m.update(high)
        assert s.limit == 1
        for _ in range(3):
            m.update(None)
        assert s.limit == 2
        fixed = ResourceMonitor(s, False)
        for _ in range(4):
            fixed.update(high)
        assert s.limit == 2

    asyncio.run(run())


def test_graceful_shutdown_finishes_active_stream(make_server):
    s = make_server("--model", "echo", "--shutdown-grace", "4")
    body = {"messages": [{"role": "user", "content": "word " * 12}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as r:
        lines = r.iter_lines()
        assert any("You" in line for line in lines)
        s.proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WIN else signal.SIGTERM)
        assert "data: [DONE]" in list(lines)
    s.proc.wait(timeout=8)


def test_graceful_shutdown_bounds_stalled_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--shutdown-grace", "1")
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as r:
        lines = r.iter_lines()
        assert any("started" in line for line in lines)
        start = time.monotonic()
        s.proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WIN else signal.SIGTERM)
        tail = list(lines)
        assert any("Server shutting down" in line for line in tail)
        assert "data: [DONE]" in tail
        s.proc.wait(timeout=8)
        assert time.monotonic() - start >= 0.8


def test_shutdown_releases_queued_requests():
    from llmserver.scheduler import QueueFull

    async def run():
        s = Scheduler(None, 4)

        async def wait():
            try:
                async with s.slot():
                    raise AssertionError("queued work started after the deadline")
            except QueueFull:
                return

        async with s.slot():
            waiting = [asyncio.create_task(wait()) for _ in range(4)]
            await asyncio.sleep(0)
            assert s.waiting == 4
            s.expire()
            await asyncio.wait_for(asyncio.gather(*waiting), timeout=2)
            assert s.waiting == 0 and s.metrics.counts["cancelled"] == 4

    asyncio.run(run())
