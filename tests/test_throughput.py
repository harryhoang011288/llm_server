"""Concurrent API work, cache settings and embedding request isolation."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from conftest import FAKE_ENGINE
from llmserver.accounts import Accounts, Auth
from llmserver.api import build_app
from llmserver.backends import EchoBackend, EmbeddingInputError, LlamaServerBackend
from llmserver.embeddings import EmbeddingBatcher, EmbedHolder
from llmserver.stats import Stats


def until(check, seconds=15):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.05)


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
        assert sorted(fake.calls) == sorted([data[0] + data[1], *data[2:]])  # two calls run at once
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


def sized(*texts):
    return list(texts), sum(len(t.encode()) for t in texts)


@pytest.mark.parametrize("texts, pieces", [
    ([], []),
    (["a"] * 16, [sized(*["a"] * 16)]),
    (["a"] * 33, [sized(*["a"] * 16), sized(*["a"] * 16), sized("a")]),
    (["a" * 4096] * 3, [sized("a" * 4096, "a" * 4096), sized("a" * 4096)]),     # 8 KB exactly
    (["\u6f22" * 1366] * 2, [sized("\u6f22" * 1366)] * 2),                      # bytes count, not characters
    (["a", "b" * 9000, "c"], [sized("a"), sized("b" * 9000), sized("c")]),      # too long for a piece: alone
], ids=["none", "16", "33", "8 KB", "bytes", "long text"])
def test_pieces_of_a_big_request(texts, pieces):
    assert list(EmbeddingBatcher.pieces(texts)) == pieces


@pytest.mark.parametrize("window", [0, 4])
def test_a_big_request_lets_others_in_between(window):
    async def run():
        fake, done, started = Embedder(), [], threading.Event()

        def slow(texts):
            started.set()
            time.sleep(0.01)
            return Embedder.embed(fake, texts)

        async def ask(name, texts):
            vectors = await batch.embed(texts)
            done.append(name)
            return vectors

        batch = EmbeddingBatcher(SimpleNamespace(embed=slow), window)
        big = asyncio.create_task(ask("big", ["a" * n for n in range(1, 201)]))
        assert await asyncio.to_thread(started.wait, 2)
        for _ in range(3):
            assert await ask("short", ["hi"]) == [[2]]
        assert done == ["short"] * 3
        assert await big == [[n] for n in range(1, 201)]    # complete and in order
        assert max(len(texts) for texts in fake.calls) == 16
        await batch.close()

    asyncio.run(run())


@pytest.mark.parametrize("window", [0, 4])
def test_two_engine_calls_at_once(window):
    """However many apps ask. A long queue has no time limit while it moves: a slow machine needs longer."""
    async def run():
        busy, most, lock = 0, 0, threading.Lock()

        def embed(texts):
            nonlocal busy, most
            with lock:
                busy += 1
                most = max(most, busy)
            time.sleep(0.05)
            with lock:
                busy -= 1
            return [[len(t)] for t in texts]

        batch = EmbeddingBatcher(SimpleNamespace(embed=embed), window)
        batch.timeout = 0.5
        start = time.monotonic()
        assert await asyncio.gather(*(batch.embed(["a" * 2000]) for _ in range(30))) == [[[2000]]] * 30
        assert time.monotonic() - start > batch.timeout and most == 2
        await batch.close()

    asyncio.run(run())


@pytest.mark.parametrize("window", [0, 4])
def test_an_engine_call_that_hangs(window):
    """The others go on. With both places taken by such calls, waiting requests get an error instead of hanging."""
    async def run():
        fake = Embedder()
        started, release = threading.Event(), threading.Event()

        def embed(texts):
            fake.calls.append(texts)
            if texts[0].startswith("hang"):
                started.set()
                assert release.wait(20)
            return [[len(t)] for t in texts]

        batch = EmbeddingBatcher(SimpleNamespace(embed=embed), window)
        first = asyncio.create_task(batch.embed(["hang1"]))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert await asyncio.wait_for(batch.embed(["fast"]), 5) == [[4]]
            batch.timeout = 0.4
            for texts in (["hang2"], ["queued"]):
                with pytest.raises(RuntimeError, match="not finished anything"):
                    await batch.embed(texts)
            assert not batch.pending and len(batch.running) == 2    # the engine still works on both
        finally:
            release.set()
        assert await first == [[5]]     # its 30 seconds weren't over
        await batch.close()
        assert fake.calls == [["hang1"], ["fast"], ["hang2"]]

    asyncio.run(run())


def test_a_computer_without_a_gpu_gets_more_time():
    seconds = {layers: EmbeddingBatcher(EmbedHolder(SimpleNamespace(embed_model="echo", gpu_layers=layers)), 4).timeout
               for layers in (0, -1, 20)}
    assert seconds == {0: 120, -1: 30, 20: 30}


def test_a_full_queue_refuses_only_new_requests():
    async def run():
        fake = Embedder()
        gate = threading.Semaphore(0)

        def embed(texts):
            assert gate.acquire(timeout=5)
            return Embedder.embed(fake, texts)

        batch = EmbeddingBatcher(SimpleNamespace(embed=embed), 0)
        batch.MAX_PENDING = 2
        big = [asyncio.create_task(batch.embed(["a"] * 40)) for _ in range(2)]      # three pieces each
        await asyncio.sleep(0.02)
        waiting = [asyncio.create_task(batch.embed(["bb"])) for _ in range(2)]
        await asyncio.sleep(0.02)
        with pytest.raises(RuntimeError, match="queue full"):
            await batch.embed(["one too many"])
        for _ in range(8):
            gate.release()
        assert await asyncio.gather(*big, *waiting) == [[[1]] * 40] * 2 + [[[2]]] * 2
        assert len(fake.calls) == 8
        await batch.close()

    asyncio.run(run())


def test_a_refused_text_ends_its_big_request():
    async def run():
        fake = Embedder()
        batch = EmbeddingBatcher(fake, 0)
        with pytest.raises(EmbeddingInputError, match="bad input"):
            await batch.embed(["a"] * 20 + ["reject"] + ["b"] * 40)
        assert [len(texts) for texts in fake.calls] == [16, 16]
        assert await batch.embed(["ok"]) == [[2]]
        await batch.close()

    asyncio.run(run())


def test_big_requests_through_the_apis(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    texts = [f"text {i}" for i in range(2048)]
    single = [s.post("/api/embed", json={"input": texts[i]}).json()["embeddings"][0] for i in (0, 16, 2047)]
    openai = s.post("/v1/embeddings", json={"input": texts})
    ollama = s.post("/api/embed", json={"input": texts})
    assert openai.status_code == ollama.status_code == 200
    rows = openai.json()["data"]
    assert [row["index"] for row in rows] == list(range(2048))
    assert [row["embedding"] for row in rows] == ollama.json()["embeddings"]
    assert [rows[i]["embedding"] for i in (0, 16, 2047)] == single
    for path in ("/v1/embeddings", "/api/embed"):
        r = s.post(path, json={"input": [*texts, "one more"]})
        assert r.status_code == 400 and "2,048 texts" in r.json()["detail"]


def test_an_app_that_hangs_up_ends_its_big_request(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "echo", "--embed-model", "e.gguf")
    until(lambda: s.get("/health").json()["embeddings"] == "ok")

    def calls():
        log = (s.dir / "logs" / "llama-server-embeddings.log").read_text()
        return [json.loads(line)["count"] for line in log.splitlines() if line.startswith('{"event": "embed"')]

    with pytest.raises(httpx.ReadTimeout):      # each piece takes half a second, all seven would take 3.5
        s.post("/v1/embeddings", json={"input": ["slow embedding input"] * 100}, timeout=0.7)
    assert s.post("/v1/embeddings", json={"input": "next"}).status_code == 200
    until(lambda: s.get("/api/stats").json()["total"]["requests"] == 2)
    seen = calls()
    time.sleep(0.7)
    assert calls() == seen and max(seen) == 16 and sum(seen) < 60    # not all 100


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
    until(lambda: s.get("/health").json()["embeddings"] == "ok")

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
    until(lambda: s.get("/health").json()["embeddings"] == "ok")
    for path in ("/v1/embeddings", "/api/embed"):
        for value in (3, None, [], [12, 34], {"text": "abc"}, ["text", None]):
            assert s.post(path, json={"input": value}).status_code == 400
        assert s.post(path, json={"input": "reject embedding input"}).status_code == 400
        assert s.post(path, json={"input": ["ok"]}).status_code == 200
    assert s.post("/api/embeddings", json={"prompt": 123}).status_code == 400
    assert s.get("/api/stats").json()["total"]["requests"] == 4
