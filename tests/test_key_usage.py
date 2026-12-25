"""The admin sees each key's recorded activity, even when client labels collide."""
import time

from llmserver.stats import Stats


def test_key_activity_ignores_reused_names_and_builtin_clients(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    assert s.chat().is_success  # logged as "this PC", without a key
    key = s.post("/api/keys", json={"name": "this PC", "limits": {"tokens_per_day": 7}}).json()["key"]

    def listed():
        response = s.get("/api/keys").raise_for_status()
        assert key not in response.text
        entry, = response.json()["keys"]
        assert "hash" not in entry
        return entry

    unused = {"tokens": 0, "requests": 0}
    first = listed()
    assert first["last_used"] is None and first["usage_today"] == unused
    with s.remote(headers={"X-API-Key": key}) as app:
        assert app.get("/api/keys").status_code == 403
        assert s.chat(client=app).json()["usage"]["total_tokens"] == 4
        assert app.post("/api/embed", json={"input": "12345678"}).json()["prompt_eval_count"] == 3
        assert s.chat(client=app).status_code == 429
    used = listed()
    assert used["last_used"] >= first["created"]
    assert used["usage_today"] == {"requests": 2, "tokens": 7}

    s.client.delete("/api/keys/" + first["id"]).raise_for_status()
    key = s.post("/api/keys", json={"name": "this PC"}).json()["key"]
    replacement = listed()
    assert replacement["id"] != first["id"]
    assert replacement["last_used"] is None and replacement["usage_today"] == unused


def test_key_usage_follows_quota_day_and_includes_recovered_charges(tmp_path, monkeypatch):
    stats = Stats(str(tmp_path / "stats.db"))
    try:
        day = "2030-01-01"
        monkeypatch.setattr(time, "strftime", lambda fmt: day)
        stats.record("client", "m", "chat", 1, 2, key_id="a")
        stats.record("client", "m", "chat", 10, 20)  # no key ID on older rows
        stats.reserve("op", day, "owner", "b", "chat", 9)
        keys = ["a", "b"]
        before = stats.key_usage(keys)
        assert before["a"]["usage_today"] == {"requests": 1, "tokens": 3}
        assert before["b"] == {"last_used": None, "usage_today": {"requests": 0, "tokens": 0}}
        stats.recover()
        assert stats.key_usage(keys)["b"]["usage_today"] == {"requests": 1, "tokens": 9}
        day = "2030-01-02"
        stats.record("client", "m", "embeddings", 5, key_id="b")
        after = stats.key_usage(keys)
        assert after["a"]["last_used"] == before["a"]["last_used"]
        assert after["a"]["usage_today"] == {"requests": 0, "tokens": 0}
        assert after["b"]["usage_today"] == {"requests": 1, "tokens": stats.tokens("key", "b", day)}
    finally:
        stats.db.close()
