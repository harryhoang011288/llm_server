"""Daily tokens are shared across adapters, ongoing runs and model rounds."""
from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from llmserver.backends import EchoBackend
from llmserver.quota import Budget, QuotaExceeded, Reservations
from llmserver.stats import Stats


def member(server, tokens, **limits):
    user = server.post("/api/users", json={"username": "reader", "password": "reader-test-123",
                       "limits": {"messages_per_day": 0, "tokens_per_day": tokens}}).raise_for_status().json()
    key = server.post("/api/keys", json={"name": "reader", "user": user["id"], "limits": limits}).json()["key"]
    return server.remote(headers={"X-API-Key": key})


def test_atomic_tokens_across_protocols(make_server):
    server = make_server("--model", "echo", "--parallel", 2)
    prompt = "one two three four five six seven eight nine ten"
    with member(server, 22) as client:
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(server.chat, prompt, client=client, max_tokens=12)
            second = pool.submit(client.post, "/api/generate", json={"prompt": prompt, "stream": False})
            assert sorted([first.result().status_code, second.result().status_code]) == [200, 429]
        assert client.get("/api/me").json()["usage_today"]["tokens"] == 22
        assert server.get("/health").json()["served"] == 1


def test_settle_unused_and_clip_output(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    with member(s, 10) as c:
        assert s.chat(client=c).raise_for_status().json()["usage"]["total_tokens"] == 4
        assert c.post("/v1/embeddings", json={"input": "12345678"}).is_success
        result = s.chat(client=c).raise_for_status().json()
        assert result["choices"][0]["finish_reason"] == "length"
        assert c.get("/api/me").json()["usage_today"]["tokens"] == 10
        assert c.post("/api/embed", json={"input": "x"}).status_code == 429


def test_key_limits_apply_to_admin_and_background(make_server):
    s = make_server("--model", "echo")
    for bad in [{"limits": {"concurrent": -1}}, {"expires_at": int(time.time())-1}]:
        assert s.post("/api/keys", json={"name": "invalid", **bad}).status_code == 400
    for name, limits in (("daily", {"tokens_per_day": 4}), ("rate", {"requests_per_minute": 1})):
        key = s.post("/api/keys", json={"name": name, "limits": limits}).json()["key"]
        with s.remote(headers={"X-API-Key": key}) as c:
            assert s.chat(client=c).is_success
            assert s.chat(client=c).status_code == 429
    with member(s, 10000, concurrent=1) as client:
        rid = client.post("/app/v1/runs", json={"messages": [{"role": "user", "content": "test " * 80}]}).json()["run_id"]
        assert s.chat(client=client).status_code == 429
        assert client.post("/app/v1/runs/" + rid + "/cancel").is_success
        assert s.chat(client=client).is_success


def test_rounds_share_budget(tmp_path):
    import asyncio
    stats = Stats(str(tmp_path / "stats.db"))

    async def run():
        book = Reservations(stats)
        budget = Budget(book, "me", 8, None, {}, asyncio.Lock())
        backend = EchoBackend()
        msgs = [{"role": "user", "content": "hi"}]

        def ask():
            return list(budget.stream(backend, msgs, asyncio.Event(), max_tokens=4))

        for _ in range(2):
            assert (await asyncio.to_thread(ask))[-1]["usage"]["total_tokens"] == 4
        with pytest.raises(QuotaExceeded):
            await asyncio.to_thread(ask)
        assert budget.prompt + budget.completion == 8
        book.release({"token_budget": budget})
        assert not book.pending
    try:
        asyncio.run(run())
    finally:
        stats.db.close()
