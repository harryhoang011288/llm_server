"""Public API contracts across validation, authorization and generation."""
import base64
import json
import sqlite3
import struct
from contextlib import closing

import httpx
import pytest

from conftest import FAKE_ENGINE


def test_bad_chat_shapes_stop_before_generation(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    for bad in (
        {"response_format": {"type": []}},
        {"response_format": {"type": "json_schema"}},
        {"response_format": {"type": "json_schema", "json_schema": {"schema": "bad"}}},
        {"content": None},
        {"content": [{"type": "image_url", "image_url": {}}]},
        {"messages": [{"role": "user", "content": "go"}, {"role": "assistant", "tool_calls": [None]}]},
        {"tools": [{"type": "function", "function": {"name": "f", "parameters": []}}]},
        {"tools": [{"type": "custom", "function": {"name": "f"}}]},
        {"tools": [{"type": "function", "function": {"name": " "}}]},
    ):
        r = s.chat(**bad)
        assert r.status_code == 400, (bad, r.text)
        assert r.json()["error"]["type"] == "invalid_request_error"
        assert r.json()["error"]["message"] == r.json()["detail"]
    r = s.post("/v1/chat/completions", headers={"Content-Type": "application/json"},
               content='{"messages":[{"role":"user","content":"go"}],"chat_template_kwargs":{"value":NaN}}')
    assert r.status_code == 400 and "non-finite" in r.json()["error"]["message"]
    assert not s.engine_requests()
    assert s.get("/health").json()["served"] == 0
    assert s.chat().is_success


def test_public_error_formats_and_web_isolation(make_server):
    s = make_server("--model", "echo")
    with s.remote() as other:
        r = other.get("/v1/models")
        assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error"
        r = other.get("/api/tags")
        assert r.status_code == 401 and r.json()["error"] == r.json()["detail"]
        for path in ("/api/me", "/app/v1/models"):
            r = other.get(path)
            assert r.status_code == 401 and set(r.json()) == {"detail"}
    key = s.post("/api/keys", json={"name": "read", "scopes": ["models:read"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as reader:
        r = s.chat(client=reader)
        assert r.status_code == 403 and r.json()["error"]["type"] == "permission_error"
    r = s.get("/v1/chat/completions")
    assert r.status_code == 405 and "POST" in r.headers["allow"]
    r = s.post("/api/chat", content="not JSON")
    assert r.status_code == 400 and r.json()["error"] == r.json()["detail"]
    r = s.post("/v1/chat/completions", json={"model": "private input"})
    assert r.status_code == 422 and "private input" not in r.text
    assert r.json()["error"]["param"] == "messages"
    assert r.json()["detail"][0]["loc"] == ["body", "messages"]
    assert s.chat(content=123).json()["error"]["param"] == "messages"
    r = s.chat(content=[{"type": "text", "text": 42}])
    assert r.status_code == 422 and r.json()["error"]["param"] == "messages"


def test_sdk_reports_invalid_parameter(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    with openai.OpenAI(base_url=s.url + "/v1", api_key="unused") as client:
        with pytest.raises(openai.UnprocessableEntityError) as caught:
            client.chat.completions.create(model="local", messages=[{"role": "user", "content": "hi"}],
                                           temperature=-1)
    assert caught.value.type == "invalid_request_error"
    assert caught.value.param == "temperature"
    assert caught.value.request_id


def test_sdk_does_not_retry_exhausted_quota(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    key = s.post("/api/keys", json={"name": "daily", "limits": {"tokens_per_day": 1}}).json()["key"]
    attempts = []
    transport = httpx.Client(event_hooks={"request": [attempts.append]})
    with openai.OpenAI(base_url=s.url + "/v1", api_key=key, http_client=transport) as client:
        with pytest.raises(openai.RateLimitError) as caught:
            client.chat.completions.create(model="local", messages=[{"role": "user", "content": "hi"}])
    assert caught.value.code == "insufficient_quota" and caught.value.request_id
    assert len(attempts) == 1


def test_request_ids_and_shared_rate_window(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    key = s.post("/api/keys", json={"name": "limited", "limits": {"requests_per_minute": 2}}).json()["key"]
    spoofed = "a" * 32
    with s.remote(headers={"X-API-Key": key, "X-Request-ID": spoofed, "Origin": "https://client.example"}) as client:
        first = s.chat(client=client, stream=True).raise_for_status()
        second = client.post("/api/embed", json={"input": "hello"}).raise_for_status()
        blocked = client.post("/api/generate", json={"prompt": "hello"})
        assert blocked.status_code == 429 and isinstance(blocked.json()["error"], str)
        assert 1 <= int(blocked.headers["retry-after"]) <= 60
        exposed = {h.strip() for h in blocked.headers["access-control-expose-headers"].lower().split(",")}
        assert {"x-request-id", "retry-after", "x-ratelimit-remaining-requests"} <= exposed
        for response, remaining in ((first, 1), (second, 0), (blocked, 0)):
            assert response.headers["x-ratelimit-limit-requests"] == "2"
            assert response.headers["x-ratelimit-remaining-requests"] == str(remaining)
    with s.remote() as other:
        denied = other.get("/v1/models")
    assert denied.status_code == 401
    plain = s.chat().raise_for_status()
    assert "x-ratelimit-limit-requests" not in plain.headers
    assert "x-request-id" not in s.get("/api/me").headers
    ids = [r.headers["x-request-id"] for r in (first, second, blocked, denied, plain)]
    assert len(set(ids)) == len(ids) and spoofed not in ids
    with closing(sqlite3.connect(s.dir / "logs" / "stats.db")) as db:
        assert {row[0] for row in db.execute("SELECT operation FROM requests")} == {ids[0], ids[1], ids[4]}
        assert not db.execute("SELECT * FROM quota_holds").fetchall()


def test_ollama_structured_output_reaches_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    wrapped = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    for path, prompt in (("/api/chat", {"messages": [{"role": "user", "content": "city?"}]}),
                         ("/api/generate", {"prompt": "city?"})):
        for bad in ("xml", 1, [], False):
            before = len(s.engine_requests())
            r = s.post(path, json={**prompt, "format": bad})
            assert r.status_code == 400 and "format" in r.json()["error"]
            assert len(s.engine_requests()) == before
        for value, expected in (("json", {"type": "json_object"}), (schema, wrapped), ("", None)):
            for stream in (True, False):
                body = {**prompt, "stream": stream, "format": value}
                r = s.post(path, content=json.dumps(body)).raise_for_status()
                assert json.loads(r.text.splitlines()[-1])["done"]
                assert s.engine_requests()[-1]["extras"].get("response_format") == expected
    assert s.chat(response_format=wrapped).is_success
    assert s.engine_requests()[-1]["extras"]["response_format"] == wrapped


def test_stream_usage_only_changes_the_client_frames(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    assert s.chat(stream=True, stream_options={"include_usage": "false"}).status_code == 422
    assert not s.engine_requests()
    for include in (False, True):
        r = s.chat(stream=True, stream_options={"include_usage": include}).raise_for_status()
        assert r.text.endswith("data: [DONE]\n\n")
        chunks = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: {")]
        if include:
            usage = chunks.pop()
            assert usage["choices"] == [] and usage["usage"]["total_tokens"] == 128
            assert all("usage" in c and c["usage"] is None for c in chunks)
        else:
            assert all("usage" not in c and "tokens_per_second" not in c for c in chunks)
        assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
        assert s.engine_requests()[-1]["stream_options"] == {"include_usage": True}
    totals = s.get("/api/stats").json()["total"]
    assert totals["prompt_tokens"] + totals["completion_tokens"] == 256
    # Web Chat always needs its own usage event, independent of OpenAI options.
    r = s.post("/app/v1/chat/completions", json={"messages": [{"role": "user", "content": "go"}],
               "stream": True, "stream_options": {"include_usage": False}})
    assert '"usage.updated"' in r.text


def test_model_lookup_uses_catalog_and_read_grant(make_server):
    s = make_server("--model", "echo", env={
        "LLM_INFERENCE_URL": "http://127.0.0.1:1", "LLM_INFERENCE_MODEL": "org/model",
        "LLM_INFERENCE_KEY": "unused"})
    key = s.post("/api/keys", json={"name": "models", "scopes": ["models:read"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as reader:
        models = reader.get("/v1/models").raise_for_status().json()["data"]
        assert [m["id"] for m in models] == ["echo", "remote/org/model"]
        for model in models:
            assert reader.get("/v1/models/" + model["id"]).json() == model
        r = reader.get("/v1/models/remote/missing")
        assert r.status_code == 404 and r.json()["error"]["type"] == "not_found_error"
        assert reader.post("/v1/models/echo").status_code == 403
        assert s.chat(client=reader, model="remote/org/model").status_code == 403
    key = s.post("/api/keys", json={"name": "chat", "scopes": ["generation:create"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as writer:
        assert writer.get("/v1/models/echo").status_code == 403
    assert s.get("/health").json()["served"] == 0


def test_embedding_encodings_and_sdk_round_trip(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    inputs = ["short", "longer sentence"]
    path = "/v1/embeddings"
    for bad in ("hex", [], False):
        r = s.post(path, json={"input": inputs, "encoding_format": bad})
        assert r.status_code == 400 and "encoding_format" in r.json()["error"]["message"]
    assert s.get("/api/stats").json()["total"]["requests"] == 0
    floats = s.post(path, json={"input": inputs}).raise_for_status().json()
    assert s.post(path, json={"input": inputs, "encoding_format": "float"}).json() == floats
    encoded = s.post(path, json={"input": inputs, "encoding_format": "base64"}).raise_for_status().json()
    assert encoded["usage"] == floats["usage"]
    assert [v["index"] for v in encoded["data"]] == [0, 1]
    for i, row in enumerate(encoded["data"]):
        raw = base64.b64decode(row["embedding"], validate=True)
        assert struct.unpack("<16f", raw) == pytest.approx(floats["data"][i]["embedding"])
    openai = pytest.importorskip("openai")
    with openai.OpenAI(base_url=s.url + "/v1", api_key="unused") as client:
        model = client.models.retrieve("echo")
        assert model.id == "echo" and model.created == 0 and model.owned_by == "local"
        result = client.embeddings.create(input=inputs, model="echo-embed")
        assert result.data[1].embedding == pytest.approx(floats["data"][1]["embedding"])
