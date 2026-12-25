"""Phase 7: use synthetic telemetry and the test engine, never assume GPU availability."""
import asyncio
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE, write_gguf
from llmserver import backends, tuning
from llmserver.api import build_app
from llmserver.monitoring import Measurements, ResourceMonitor, prometheus
from llmserver.scheduler import Scheduler
from llmserver.tool_loop import _add_usage
from tools.benchmark import compare_baseline
from windows.supervise import server_command


def test_acceptance_window_and_recovery():
    window = tuning.DraftWindow(16)
    for invalid in (None, (0, 0), (100, None), (200, 201), (100, -1)):
        window.record(invalid)
    assert window.snapshot()["drafted"] == 0
    for _ in range(7):
        window.record((100, 25))
    assert window.snapshot()["next_depth"] == 16
    window.record((100, 25))
    assert window.snapshot()["next_depth"] == 8
    for _ in range(32):
        window.record((100, 1))
    assert window.snapshot()["next_depth"] == 0
    paused = tuning.DraftWindow(0)
    for _ in range(31):
        paused.record(None)
    assert paused.snapshot()["next_depth"] == 0
    paused.record(None)
    assert paused.snapshot()["next_depth"] == 4
    probe = tuning.DraftWindow(4)
    for _ in range(8):
        probe.record((64, 55))
    assert probe.snapshot()["next_depth"] == 8


def test_idle_tuning_reloads_only_when_idle_and_observes_cooldown(monkeypatch):
    monkeypatch.setattr(tuning, "IDLE_SECONDS", 0.02)
    args = SimpleNamespace(llama_server="fake", model="main", adaptive_draft=True, gpu_layers=0)
    window = tuning.DraftWindow(16)
    for _ in range(8):
        window.record((100, 25))
    changes = []

    def apply(candidate, commit, scheduler):
        changes.append(candidate.draft_depth)
        return True

    backend = SimpleNamespace(args=args, status="ok", configuring=False, reconfigure=apply,
                              backend=SimpleNamespace(draft_window=window))
    sched = build_app(backend, None, 1, 512).state.scheduler

    async def run():
        async with sched.slot():
            pass
        async with sched.slot():
            await asyncio.sleep(0.05)
            assert not changes
        await asyncio.sleep(0.06)
        assert changes == [8] and not hasattr(args, "draft_depth")
        sched.on_idle()
        assert changes == [8]
        sched.expire()
        assert sched._idle_timer.cancelled()

    asyncio.run(run())


def test_draft_depth_reaches_engine_and_pause_omits_draft(tmp_path, monkeypatch):
    main = write_gguf(tmp_path / "main.gguf", size=400000)
    small = write_gguf(tmp_path / "small.gguf", size=50000)
    args = SimpleNamespace(llama_server=str(FAKE_ENGINE), model=str(main), adaptive_draft=True, gpu_layers=0,
                           draft_model=str(small), draft_depth=8, ctx=8192, llama_args="", log_dir=str(tmp_path),
                           mmproj=None)
    monkeypatch.setenv("FAKE_LOAD_SECONDS", "0.01")
    for depth in (8, 0):
        args.draft_depth = depth
        engine = backends.load_backend(args)
        try:
            cmd = engine.proc.args
            if depth:
                assert cmd[cmd.index("--spec-draft-n-max") + 1] == "8"
            else:
                assert "-md" not in cmd and not engine.draft["use"]
            assert engine.draft_window.depth == depth
        finally:
            engine.close()


def test_preserve_context_before_shrinking(monkeypatch):
    attempts = []

    def load(exe, model, ctx, *args, **kw):
        attempts.append((ctx, kw["kv_cache"], kw["cache_ram_mb"]))
        if len(attempts) == 1:
            raise RuntimeError("failed to allocate")
        return SimpleNamespace()

    monkeypatch.setattr(backends, "gpu_sample", lambda: None)
    monkeypatch.setattr(backends.WindowsResources, "read", lambda self: dict(total_mib=8192, used_mib=7168))
    monkeypatch.setattr(backends, "LlamaServerBackend", load)
    args = SimpleNamespace(llama_server="engine", model="main", gpu_layers=-1, auto_ctx=True,
                           ctx=16384, llama_args="", log_dir=None, mmproj=None, kv_cache="q8_0")
    assert backends.load_backend(args).requested_kv_cache == "q8_0"
    assert attempts == [(16384, "q8_0", 256), (16384, "q4_0", 256)]


def test_memory_ceiling_and_bounded_retry(monkeypatch):
    assert tuning.fit_context(131072, None) == 131072
    sample = {"used_mib": 8000, "total_mib": 16384}
    assert tuning.fit_context(65536, sample) == 16384
    assert tuning.fit_context(4096, sample) == 4096
    monkeypatch.setattr(backends, "gpu_sample", lambda: sample)
    attempts = []

    def load(exe, model, ctx, *args, **kwargs):
        attempts.append(ctx)
        raise RuntimeError("out of memory")

    monkeypatch.setattr(backends, "LlamaServerBackend", load)
    args = SimpleNamespace(llama_server="engine", model="main", gpu_layers=-1, auto_ctx=True,
                           ctx=65536, llama_args="", log_dir=None, mmproj=None, prompt_cache_mb=0)
    with pytest.raises(RuntimeError, match="Insufficient memory"):
        backends.load_backend(args)
    assert attempts == [16384, 8192, 4096] and args.ctx == 65536
    for gpu, auto in [(0, True), (-1, False)]:
        attempts.clear()
        args.gpu_layers, args.auto_ctx = gpu, auto
        with pytest.raises(RuntimeError, match="Insufficient memory"):
            backends.load_backend(args)
        assert attempts == [65536]


def test_auto_context_fallback_and_supervisor(make_server):
    cmd = server_command({"model": "m.gguf", "auto_ctx": True, "adaptive_draft": False})
    assert "--auto-ctx" in cmd and "--no-adaptive-draft" in cmd
    assert "secret" not in " ".join(server_command({"model": "m.gguf", "api_key": "secret"}))   # others can see it there
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--ctx", 8192,
                         "--auto-ctx", env={"FAKE_OOM_CTX": "8192"})
    h = server.get("/health").json()
    assert h["requested_ctx"] == 8192 and h["ctx"] == 4096
    settings = server.get("/api/settings").json()
    assert settings["auto_ctx"] and settings["ctx"] == 8192 and settings["effective_ctx"] == 4096
    assert server.post("/api/settings", json={"adaptive_draft": "false"}).status_code == 400
    assert server.chat().status_code == 200


def test_ttft_includes_queue_wait():
    class Backend:
        def stream(self, messages, cancel):
            yield "token"

    async def run():
        sched = Scheduler(Backend(), 1)

        async def consume():
            return [piece async for piece in sched.stream([])]

        async with sched.slot():
            work = asyncio.create_task(consume())
            await asyncio.sleep(0.05)
            assert sched.waiting == 1
        assert await work == ["token"]
        samples = sched.metrics.samples
        assert samples["ttft_seconds"][0] - samples["first_output_seconds"][0] >= 0.04

    asyncio.run(run())


def test_cache_coverage_and_tool_rounds():
    def usage(n):
        return {"usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": n}}}

    totals = {}
    _add_usage(totals, usage(50))
    _add_usage(totals, usage(10))
    assert totals["prompt_tokens_details"]["cached_tokens"] == 60
    m = Measurements()
    m.output({"usage": totals.copy()})
    m.output(usage(0))
    m.output(usage(101))
    _add_usage(totals, {"usage": {"prompt_tokens": 10}})
    assert "prompt_tokens_details" not in totals
    m.output({"usage": totals})
    sched = Scheduler(None, 1)
    snapshot = m.snapshot(sched, ResourceMonitor(sched, False), None, None)
    assert snapshot["cache_ratio"] == 0.2
    assert snapshot["cache_hits"] == 1 and snapshot["measured_prompts"] == 2
    assert "llm_server_cached_tokens_total 60" in prometheus(snapshot)


def test_baselines_require_comparable_successful_runs():
    run = dict(mode="chat", clients=2, requests=10, completed=10, errors={}, requests_per_second=10,
               latency={"p95_ms": 100}, first_content={"p95_ms": 50})
    assert not compare_baseline(run, run, 10)
    slow = dict(run, requests_per_second=8, latency={"p95_ms": 120}, first_content={"p95_ms": 60})
    assert len(compare_baseline(slow, run, 10)) == 3
    for bad in ({"workload": "count"}, {"clients": 3}, {"warmup": 3}, {"errors": {"503": 1}}, {"first_content": {}}):
        with pytest.raises(ValueError):
            compare_baseline(run, dict(run, **bad), 10)


def test_settings_persist_and_monitor_draft(make_server, tmp_path):
    import json
    from conftest import wait_http

    main = write_gguf(tmp_path / "large.gguf", size=400000)
    small = write_gguf(tmp_path / "small.gguf", size=50000)
    server = make_server("--llama-server", FAKE_ENGINE, "--model", main, "--draft-model", small,
                         "--device", "cpu")
    assert server.post("/api/settings", json={"auto_ctx": True}).status_code == 400
    assert server.post("/api/settings", json={"adaptive_draft": True}).status_code == 200
    wait_http(server.url + "/health")
    assert json.loads(server.config.read_text())["adaptive_draft"] is True
    assert server.stream()[0]
    stats = server.get("/api/monitor").json()["draft"]
    assert stats["adaptive"] and stats["depth"] == stats["next_depth"] == 16
    assert stats["recent_acceptance"] == 0.7
    assert "llm_server_draft_recent_acceptance 0.7" in server.get("/metrics").text
