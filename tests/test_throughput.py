"""Concurrent API work, cache settings and embedding request isolation."""
import asyncio
import json
import threading
import time

import httpx
import pytest

from conftest import FAKE_ENGINE
from llmserver.accounts import Accounts, Auth
from llmserver.api import build_app
from llmserver.backends import EchoBackend, EmbeddingInputError, LlamaServerBackend
from llmserver.embeddings import EmbeddingBatcher
from llmserver.stats import Stats


class Embedder:
    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(texts)
        if "reject" in texts:
            raise EmbeddingInputError("bad input")
        return [[len(t)] for t in texts]


def test_batch_limits_and_cancelled_waiter():
    async def run():
        fake = Embedder()
        batch = EmbeddingBatcher(fake, 5)
        cancelled = asyncio.create_task(batch.embed(["cancelled"]))
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        data = [["a"] * 15, ["bb"], ["ccc"], ["漢" * 600], ["hello"]]
        results = await asyncio.gather(*(batch.embed(x) for x in data))
        assert results == [[[len(t)] for t in x] for x in data]
        assert sorted(fake.calls) == sorted([data[0] + data[1], *data[2:]])
        await batch.close()
        with pytest.raises(RuntimeError, match="stopping"):
            await batch.embed(["x"])

    asyncio.run(run())


def test_inflight_cancellation_and_queue_capacity():
    async def run():
        fake = Embedder()
        started, release = threading.Event(), threading.Event()

        def slow(texts):
            started.set()
            assert release.wait(5)
            return [[len(t)] for t in texts]

        fake.embed = slow
        batch = EmbeddingBatcher(fake, 5)
        batch.MAX_PENDING = 2
        a = asyncio.create_task(batch.embed(["x"]))
        b = asyncio.create_task(batch.embed(["second"]))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            a.cancel()
            with pytest.raises(asyncio.CancelledError):
                await a
            waiting = [asyncio.create_task(batch.embed(["q"])) for _ in range(2)]
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match="queue full"):
                await batch.embed(["overflow"])
        finally:
            release.set()
        assert await b == [[6]]
        assert await asyncio.gather(*waiting) == [[[1]], [[1]]]
        await batch.close()

    asyncio.run(run())


def test_batch_error_isolation_and_recovery():
    async def run():
        fake = Embedder()
        batch = EmbeddingBatcher(fake, 3)
        results = await asyncio.gather(batch.embed(["ok"]), batch.embed(["reject"]), return_exceptions=True)
        assert results[0] == [[2]] and isinstance(results[1], RuntimeError)
        assert fake.calls == [["ok", "reject"], ["ok"], ["reject"]]
        fake.embed = lambda _: []
        with pytest.raises(RuntimeError, match="count mismatch"):
            await batch.embed(["test"])
        await batch.close()

    asyncio.run(run())


def test_disabled_batching_preserves_requests():
    async def run():
        fake = Embedder()
        batch = EmbeddingBatcher(fake, 0)
        assert await asyncio.gather(batch.embed(["a"]), batch.embed(["bb"])) == [[[1]], [[2]]]
        assert sorted(fake.calls) == [["a"], ["bb"]]
        await batch.close()

    asyncio.run(run())


@pytest.mark.parametrize("window", [0, 4])
def test_embedding_stall_isolation_and_deadline(window):
    async def run():
        fake = Embedder()
        started, release = threading.Event(), threading.Event()

        def slow(texts):
            fake.calls.append(texts)
            if texts[0].startswith("hold"):
                started.set()
                assert release.wait(5)
            return [[len(t)] for t in texts]

        fake.embed = slow
        batch = EmbeddingBatcher(fake, window)
        first = asyncio.create_task(batch.embed(["hold1"]))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert await asyncio.wait_for(batch.embed(["fast"]), 1) == [[4]]
            batch.TIMEOUT = 0.15
            with pytest.raises(RuntimeError, match="timed out"):
                await batch.embed(["hold2"])
            with pytest.raises(RuntimeError, match="timed out"):
                await batch.embed(["queued"])
            assert not batch.pending and len(batch.inflight) == 2
        finally:
            release.set()
        assert await first == [[5]]
        await batch.close()
        assert fake.calls == [["hold1"], ["fast"], ["hold2"]]

    asyncio.run(run())


def test_embedding_request_limits_and_unicode(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    for path in ("/api/embed", "/v1/embeddings"):
        for value in (["x"] * 17, ["漢" * 1366] * 2):
            assert s.post(path, json={"input": value}).status_code == 400
        assert s.post(path, json={"input": ["a" * 512] * 16}).is_success
    assert s.post("/api/embeddings", json={"prompt": "a" * 8193}).status_code == 400
    assert s.client.put("/api/chats/check", content=b'{"messages":[],"title":"\\ud800"}',
                        headers={"Content-Type": "application/json"}).status_code == 400
    assert s.post("/api/embed", content=b'{"input":"\\ud83c\\udf89"}').is_success


def test_bad_engine_indices_fail_closed():
    engine = object.__new__(LlamaServerBackend)
    engine.base = "http://localhost"
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
            "data": [{"index": 0, "embedding": [1]}, {"index": 0, "embedding": [2]}]}))) as client:
        engine.client = client
        with pytest.raises(RuntimeError, match="indices"):
            engine.embed(["a", "b"])


def test_cross_api_embedding_order_and_usage(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "echo", "--embed-model", "e.gguf",
                    "--embed-batch-ms", "100")
    deadline = time.monotonic() + 15
    while s.get("/health").json()["embeddings"] != "ok":
        assert time.monotonic() < deadline
        time.sleep(0.05)

    async def run():
        async with httpx.AsyncClient(base_url=s.url, trust_env=False) as c:
            a, b, d = await asyncio.gather(
                c.post("/v1/embeddings", json={"input": ["a", "bb"]}),
                c.post("/api/embed", json={"input": ["ccc", "dddd"]}),
                c.post("/api/embeddings", json={"prompt": "eeeee"}))
            assert [x["embedding"][0] for x in a.json()["data"]] == [1, 2]
            assert [v[0] for v in b.json()["embeddings"]] == [3, 4]
            assert d.json()["embedding"][0] == 5

    asyncio.run(run())
    log = (s.dir / "logs" / "llama-server-embeddings.log").read_text()
    assert '"count": 5' in log
    assert s.get("/api/me").json()["usage_today"]["tokens"] == 7


@pytest.mark.parametrize("budget", [0, 384])
def test_cache_budget_and_reuse(make_server, budget):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--prompt-cache-mb", budget)
    assert s.chat("reuse").status_code == 200
    args = json.loads(s.engine_log().splitlines()[0].split("args: ", 1)[1])
    assert args[args.index("--cache-ram") + 1] == str(budget)
    assert s.engine_requests()[-1]["cache_prompt"] == (budget > 0)


def test_api_database_work_runs_off_loop(tmp_path, monkeypatch):
    accounts = Accounts(str(tmp_path / "users.db"))
    auth = Auth(None, None, None, accounts)
    stats = Stats(str(tmp_path / "stats.db"))
    loop_thread = threading.get_ident()
    calls = []

    def track(obj, method):
        original = getattr(obj, method)

        def wrapped(*args, **kwargs):
            calls.append((method, threading.get_ident()))
            return original(*args, **kwargs)
        monkeypatch.setattr(obj, method, wrapped)

    track(accounts, "admin")
    track(stats, "record")
    app = build_app(EchoBackend(), None, 1, 4, auth=auth, stats=stats)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            r = await c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
            assert r.status_code == 200, r.text

    try:
        asyncio.run(run())
        assert {"admin", "record"} <= {name for name, _ in calls}
        assert all(thread != loop_thread for _, thread in calls)
        assert stats.today(accounts.admin()["id"])["messages"] == 1
    finally:
        stats.db.close()
        accounts.db.close()


def test_embedding_rejection_keeps_unaffected_requests_batched():
    async def run():
        fake = Embedder()
        batch = EmbeddingBatcher(fake, 10)
        inputs = [["a" * n] for n in range(1, 17)]
        inputs[9] = ["reject"]
        results = await asyncio.gather(*(batch.embed(x) for x in inputs), return_exceptions=True)
        await batch.close()
        assert isinstance(results[9], EmbeddingInputError)
        assert all(result == [[i + 1]] for i, result in enumerate(results) if i != 9)
        assert len(fake.calls) == 9  # original batch plus two calls at each of four levels

    asyncio.run(run())


@pytest.mark.parametrize("window", [0, 10])
def test_embedding_bad_input_is_not_a_transient_failure(make_server, window):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "echo", "--embed-model", "e.gguf",
                    "--embed-batch-ms", str(window))
    deadline = time.monotonic() + 15
    while s.get("/health").json()["embeddings"] != "ok":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    for path in ("/v1/embeddings", "/api/embed"):
        for value in (3, None, [], [12, 34], {"text": "abc"}, ["text", None]):
            assert s.post(path, json={"input": value}).status_code == 400
        assert s.post(path, json={"input": "reject embedding input"}).status_code == 400
        assert s.post(path, json={"input": ["ok"]}).status_code == 200
    assert s.post("/api/embeddings", json={"prompt": 123}).status_code == 400
    assert s.get("/api/stats").json()["total"]["requests"] == 4
