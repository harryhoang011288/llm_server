"""Public API contracts across validation, authorization and generation."""
import base64
import json
import sqlite3
import struct
from contextlib import closing

import httpx
import pytest

from conftest import FAKE_ENGINE


def test_chat_and_responses_plan_without_extensions(make_server):
    from test_response_stream import events

    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    prompt = "Reply with exactly the code Sky-123 and nothing else."
    # This answer is computed and checked by the server's local plan. The
    # scripted model would say "Hello from the engine." if called directly.
    answer = s.chat(prompt).raise_for_status().json()
    assert answer["choices"][0]["message"]["content"] == "Sky-123"
    assert answer["usage"]["total_tokens"] == 0 and "verification" not in answer
    text, chunks = s.stream(prompt, stream_options={"include_usage": False})
    assert text == "Sky-123" and all(c["choices"] for c in chunks)
    assert not any(set(c) & {"plan", "planning_mode", "stage", "draft", "verification", "assessment"} for c in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    stats = s.get("/api/monitor").json()["planning"]["on"]
    assert stats["checked"] == stats["complete"] == 1

    path = "/v1/responses"
    result = s.post(path, json={"input": prompt}).raise_for_status().json()
    assert result["output"][0]["content"][0]["text"] == "Sky-123" and result["usage"]["total_tokens"] == 0
    frames = events(s.post(path, json={"input": prompt, "stream": True}))
    assert frames[-1]["type"] == "response.completed"
    assert "".join(e["delta"] for e in frames if e["type"] == "response.output_text.delta") == "Sky-123"
    assert not s.engine_requests()


def test_openai_planner_accounts_for_model_work_and_preserves_limits(make_server):
    from test_response_stream import events

    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    prompt = "Compare the options."
    for stream in (False, True):
        for responses in (False, True):
            start = len(s.engine_requests())
            if responses:
                result = s.post("/v1/responses", json=dict(input=prompt, stream=stream, max_output_tokens=2))
                data = events(result)[-1]["response"] if stream else result.raise_for_status().json()
                assert data["status"] == "incomplete" and data["incomplete_details"]["reason"] == "max_output_tokens"
                assert data["output"][0]["content"][0]["text"] == "Hello from "
                usage = data["usage"]
            elif stream:
                text, chunks = s.stream(prompt, max_completion_tokens=2)
                assert text.endswith("Hello from ") and chunks[-2]["choices"][0]["finish_reason"] == "length"
                usage = chunks[-1]["usage"]
            else:
                data = s.chat(prompt, max_tokens=2).raise_for_status().json()
                assert data["choices"][0]["finish_reason"] == "length"
                assert data["choices"][0]["message"]["content"].endswith("Hello from ")
                usage = data["usage"]
            planner, writer = s.engine_requests()[start:]
            assert planner["system"].startswith("Create a public task plan.") and not planner["tools"]
            assert writer["max_tokens"] == 2
            assert usage["total_tokens"] == 55 + 128  # Counts reported by the planner and the writer.


def test_automatic_planning_respects_client_tools_and_output_format(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    tool = {"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}
    fmt = {"type": "json_object"}
    for options in ({"tools": [tool]}, {"response_format": fmt}):
        text, chunks = s.stream("Search the web and compare the options.", **options)
        assert text.endswith("Hello from the engine.")
        assert not any(set(c) & {"plan", "assessment", "search", "verification"} for c in chunks)
    # Local plans check both replies, leaving the writer's tool choice and schema intact.
    first, second = s.engine_requests()
    assert first["tools"] == ["web_search"] and second["extras"]["response_format"] == fmt
    assert s.get("/api/monitor").json()["planning"]["on"]["checked"] == 2

    text, chunks = s.stream("Calculate 6*7", server_tools=["calculator"], verify_answers=True)
    assert text == "42" and len(s.engine_requests()) == 2
    assert next(c["verification"] for c in chunks if "verification" in c) == ["Calculator result: 42"]
    assert not any("assessment" in c or "plan" in c for c in chunks)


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


def test_ollama_plans_without_options_and_ignores_opt_out(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    prompt = "Reply with exactly the code Sky-123 and nothing else."
    disabled = {"planning_mode": "off", "task_plan": False, "verify_answers": False}
    for path, body in (("/api/chat", {"messages": [{"role": "user", "content": prompt}]}),
                       ("/api/generate", {"prompt": prompt})):
        for extra in ({}, {"stream": False}, {**disabled, "options": disabled}):
            response = s.post(path, json={**body, **extra}).raise_for_status()
            if extra.get("stream", True):
                assert response.headers["content-type"].startswith("application/x-ndjson")
                chunks = [json.loads(line) for line in response.text.splitlines()]
            else:
                chunks = [response.json()]
            assert [c["done"] for c in chunks] == [False] * (len(chunks) - 1) + [True]
            assert not any(set(c) & {"plan", "planning_mode", "stage", "draft", "assessment", "verification"} for c in chunks)
            text = "".join(c["message"]["content"] if path == "/api/chat" else c["response"] for c in chunks)
            assert text == "Sky-123"
            assert chunks[-1]["done_reason"] == "stop"
            assert chunks[-1]["prompt_eval_count"] == chunks[-1]["eval_count"] == 0
    # The server's local plan can copy and check the code without asking the writer.
    assert not s.engine_requests()


def test_ollama_planner_usage_and_output_limits(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    prompt = "Compare the options."
    for path, body in (("/api/chat", {"messages": [{"role": "user", "content": prompt}]}),
                       ("/api/generate", {"prompt": prompt})):
        for stream in (True, False):
            start = len(s.engine_requests())
            r = s.post(path, json={**body, "stream": stream, "options": {"num_predict": 2}}).raise_for_status()
            chunks = [json.loads(line) for line in r.text.splitlines()] if stream else [r.json()]
            parts = [c["message"] for c in chunks] if path == "/api/chat" else chunks
            assert "".join(p.get("thinking", "") for p in parts) == "Let me think."
            assert "".join(p["content" if path == "/api/chat" else "response"] for p in parts) == "Hello from "
            planner, writer = s.engine_requests()[start:]
            assert planner["system"].startswith("Create a public task plan.") and not planner["tools"]
            assert writer["max_tokens"] == 2 and chunks[-1]["done_reason"] == "length"
            assert chunks[-1]["prompt_eval_count"] == 45 + 120
            assert chunks[-1]["eval_count"] == 10 + 8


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
