"""CI performance checks on the deterministic test engine, independent of GPU speed."""

import asyncio
import time

import pytest

from conftest import FAKE_ENGINE
from tools.benchmark import check_budget, measure


def test_budget_rejects_regressions_and_missing_samples():
    run = {"completed": 10, "requests": 10, "errors": {}, "latency": {"p95_ms": 100}, "requests_per_second": 5}
    assert not check_budget(run, 5, 100)
    assert len(check_budget(run, 6, 99)) == 2
    assert check_budget({**run, "completed": 0, "latency": {}}, max_p95_ms=100)


def test_controlled_summaries_use_distinct_accounting(make_server):
    from tools.benchmark import compare_baseline
    import sqlite3

    server = make_server("--model", "m.gguf", "--llama-server", FAKE_ENGINE)
    runs = [asyncio.run(measure("chat", server.port, 1, 1, workload))
            for workload in ("summary-greedy", "memory")]
    assert all(not check_budget(run) for run in runs)
    with pytest.raises(ValueError, match="workload"):
        compare_baseline(*runs, 10)
    assert [r["sampling"]["temperature"] for r in server.engine_requests()] == [0, 0.1]
    assert not server.get("/app/v1/conversations").json()["chats"]
    db = sqlite3.connect(server.dir / "logs" / "stats.db")
    try:
        assert db.execute("SELECT endpoint FROM requests ORDER BY rowid").fetchall() == [("chat",), ("summary",)]
    finally:
        db.close()


def test_parallel_throughput_and_embedding_round_trips(make_server):
    server = make_server("--model", "m.gguf", "--llama-server", FAKE_ENGINE, "--parallel", "4",
                         "--embed-model", "e.gguf", "--embed-batch-ms", "50")
    deadline = time.monotonic() + 15
    while server.get("/health").json()["embeddings"] != "ok":
        assert time.monotonic() < deadline
        time.sleep(0.05)

    # Compare on the same runner. Leave room for unrelated CI load.
    serial = asyncio.run(measure("chat", server.port, 1, 4))
    parallel = asyncio.run(measure("chat", server.port, 4, 12))
    assert not check_budget(serial), serial
    assert not check_budget(parallel, min_rps=serial["requests_per_second"] * 1.5,
                            max_p95_ms=3000, max_ttft_ms=2500), (serial, parallel)
    assert parallel["first_content"]["p95_ms"] <= parallel["latency"]["p95_ms"]
    assert parallel["completion_tokens"] == 12 * 8  # usage from the fake engine
    assert parallel["completion_tokens_per_second"] == pytest.approx(parallel["requests_per_second"] * 8, abs=0.05)

    short = asyncio.run(measure("chat", server.port, 2, 2, "count"))
    assert short["workload"] == "count" and short["completion_tokens"] == 16
    assert server.engine_requests()[-1]["max_tokens"] == 24
    assert server.engine_requests()[-1]["sampling"]["temperature"] == 0

    embedded = asyncio.run(measure("embeddings", server.port, 8, 32))
    assert not check_budget(embedded, max_p95_ms=2000), embedded
    log = (server.dir / "logs" / "llama-server-embeddings.log").read_text()
    # Catch a return to one engine round trip per input under concurrent load.
    assert 0 < log.count('"event": "embed"') <= 16, log


def test_ollama_stream_keeps_bounded_memory_and_counts_output(tmp_path):
    """Consume the response incrementally so the client doesn't buffer the measurement."""
    import json
    import tracemalloc
    from types import SimpleNamespace

    from fastapi import FastAPI

    from llmserver import api_ollama

    if tracemalloc.is_tracing():
        pytest.skip("requires an isolated allocation trace")

    block = "x" * 1024
    size = 1024 * len(block)
    recorded = []

    async def generate(*args):
        yield "<think>checking</think>"
        for _ in range(1024):
            yield block

    async def member(*args):
        return {"id": "fake"}, {}

    async def record(stats, chars, ok):
        recorded.append((chars, ok))

    async def body():
        return b'{"prompt":"hello","stream":true}'

    app = FastAPI()
    from llmserver.chat_service import GenerationService
    from llmserver.routing import Router

    async def reserve(*args):
        pass

    async def ready(wait):
        pass

    backend = SimpleNamespace(name="fake")
    deps = SimpleNamespace(
        backend=backend, embedder=None, default_max_tokens=4096,
        check_member=member, require_model=ready, clean_client_tools=lambda x: x, do_embed=None,
        usage_recorder=lambda *args: record, usage_db=SimpleNamespace(path=str(tmp_path / "usage.db")),
        server_tools_for=lambda *_: [], allowed_collections=lambda *_: [], reserve=reserve,
        has_images=lambda _: False, user_text=lambda m: m[-1]["content"])
    deps.generation = GenerationService(Router(SimpleNamespace(cost=lambda *_: (0, float("inf")), generate=generate, backend=backend)), deps)
    api_ollama.register(app, deps)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/generate")

    async def consume():
        response = await endpoint(SimpleNamespace(body=body, headers={}, state=SimpleNamespace(scopes=None)))
        received = 0
        tracemalloc.start()
        try:
            async for line in response.body_iterator:
                event = json.loads(line)
                received += len(event["response"])
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert event["done"] and received == size and recorded == [(size, True)]
        assert peak < size // 2  # leave room for JSON encoding, but never retain the whole reply

    asyncio.run(consume())
