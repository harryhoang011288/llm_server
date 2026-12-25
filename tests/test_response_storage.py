"""Opt-in Responses storage is private to the requesting account and credential."""
import hashlib
import json
from contextlib import closing

import pytest

from conftest import FAKE_ENGINE


PATH = "/v1/responses"


def test_sdk_response_storage_does_not_spend_more_quota(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    key = s.post("/api/keys", json={"name": "app", "scopes": ["generation:create"],
                                    "limits": {"tokens_per_day": 4, "requests_per_minute": 1}}).json()["key"]
    with openai.OpenAI(base_url=s.url + "/v1", api_key=key, max_retries=0) as client:
        if not hasattr(getattr(client, "responses", None), "delete"):
            pytest.skip("This SDK predates Responses storage")
        created = client.responses.create(model="echo", input="hi", store=True, metadata={"tag": "test"})
        assert created.store and created.output_text == "You said: hi"
        saved = client.responses.retrieve(created.id)
        assert saved.id == created.id and saved.output_text == created.output_text
        assert saved.metadata == created.metadata and saved.usage.total_tokens == 4
        client.responses.delete(created.id)
        with pytest.raises(openai.NotFoundError):
            client.responses.retrieve(created.id)
    assert s.get("/api/keys").json()["keys"][0]["usage_today"] == {"requests": 1, "tokens": 4}


def test_storage_is_opt_in_and_isolated_by_credential(make_server):
    s = make_server("--model", "echo", "--api-key", "cli-secret")
    transient = s.post(PATH, json={"input": "hi"}).raise_for_status().json()
    assert transient["store"] is False
    absent = PATH + "/" + transient["id"]
    assert s.get(absent).status_code == s.client.delete(absent).status_code == 404

    def app(name, scope="generation:create"):
        key = s.post("/api/keys", json={"name": name, "scopes": [scope]}).raise_for_status().json()["key"]
        return s.remote(headers={"X-API-Key": key})

    def member(name):
        password = f"{name}-test-123"
        s.post("/api/users", json={"username": name, "password": password}).raise_for_status()
        return closing(s.login(name, password))

    with (app("first") as first, app("second") as second, app("read", "models:read") as restricted,
          s.remote(headers={"X-API-Key": "cli-secret"}) as cli, member("reader") as reader, member("writer") as writer):
        # Named keys, CLI key and local access all resolve to the same admin account.
        owners = [first, second, cli, s.client, reader, writer]
        for owner in owners:
            created = owner.post(PATH, json={"input": "private text", "store": True}).raise_for_status().json()
            path = PATH + "/" + created["id"]
            for other in owners:
                if other is not owner:
                    for denied in (other.get(path), other.delete(path)):
                        assert denied.status_code == 404 and denied.json()["error"]["type"] == "not_found_error"
                        assert "private text" not in denied.text
            assert restricted.get(path).status_code == restricted.delete(path).status_code == 403
            saved = owner.get(path).raise_for_status()
            assert saved.headers["cache-control"] == "no-store" and saved.json() == created
            owner.delete(path).raise_for_status()
            assert owner.get(path).status_code == owner.delete(path).status_code == 404


def test_manually_configured_keys_do_not_share_history(make_server):
    def key(name, **fields):
        return {"name": name, "hash": hashlib.sha256(name.encode()).hexdigest(), **fields}

    keys = [key("legacy"), key("first", id="same"), key("second", id="same")]
    s = make_server("--model", "echo", "--api-key", "global", config={"api_keys": keys})
    for first, second in (("legacy", "global"), ("first", "second")):
        with (s.remote(headers={"X-API-Key": first}) as original,
              s.remote(headers={"Authorization": "Bearer " + second}) as other):
            rid = original.post(PATH, json={"input": "private", "store": True}).raise_for_status().json()["id"]
            path = f"{PATH}/{rid}"
            assert other.get(path).status_code == other.get(path + "/input_items").status_code == 404
            assert other.post(PATH, json={"input": "continue", "previous_response_id": rid}).status_code == 404
            assert other.delete(path).status_code == 404
            assert original.get(path).status_code == 200


def test_stored_stream_visible_at_terminal_event(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    cases = [("hi", 32, True, "completed"), ("hi", 2, True, "incomplete"),
             ("early end", 32, True, "failed"), ("early end", 32, False, "failed")]
    for prompt, limit, store, expected in cases:
        body = {"model": "m.gguf", "input": prompt, "max_output_tokens": limit, "stream": True, "store": store}
        with s.client.stream("POST", PATH, json=body) as stream:
            stream.raise_for_status()
            assert stream.headers["cache-control"] == "no-store"
            frames = (json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: "))
            terminal = next(e for e in frames if e["type"] == "response." + expected)
            result = terminal["response"]
            # Retrieve immediately, before draining the stream.
            saved = s.get(PATH + "/" + result["id"])
            if expected == "failed":
                assert result["store"] is False and saved.status_code == 404
            else:
                assert result["store"] and saved.raise_for_status().json() == result
    assert s.get("/api/stats").json()["total"]["requests"] == len(cases)
