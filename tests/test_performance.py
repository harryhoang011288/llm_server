"""CI performance checks on the deterministic test engine, independent of GPU speed."""

import asyncio
import time

from conftest import FAKE_ENGINE
from tools.benchmark import check_budget, measure


def test_budget_rejects_regressions_and_missing_samples():
    run = {"completed": 10, "requests": 10, "errors": {}, "latency": {"p95_ms": 100}, "requests_per_second": 5}
    assert not check_budget(run, 5, 100)
    assert len(check_budget(run, 6, 99)) == 2
    assert check_budget({**run, "completed": 0, "latency": {}}, max_p95_ms=100)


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

    embedded = asyncio.run(measure("embeddings", server.port, 8, 32))
    assert not check_budget(embedded, max_p95_ms=2000), embedded
    log = (server.dir / "logs" / "llama-server-embeddings.log").read_text()
    # Catch a return to one engine round trip per input under concurrent load.
    assert 0 < log.count('"event": "embed"') <= 16, log
