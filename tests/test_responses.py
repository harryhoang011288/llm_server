"""Stateless OpenAI Responses requests share the chat engine and its access policy."""
import pytest

from conftest import FAKE_ENGINE


PATH = "/v1/responses"


def test_sdk_response_and_replayed_output(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    with openai.OpenAI(api_key="unused", base_url=s.url + "/v1") as client:
        if not hasattr(client, "responses"):
            pytest.skip("This OpenAI SDK predates Responses")
        first = client.responses.create(model="local", input="hi", store=False)
        assert first.id.startswith("resp_") and first.status == "completed" and first.model == "echo"
        assert first.output_text == "You said: hi" and not first.store
        assert first.usage.input_tokens == 1 and first.usage.output_tokens == 3 and first.usage.total_tokens == 4
        history = [{"role": "user", "content": "hi"}, *first.output, {"role": "user", "content": "hello"}]
        second = client.responses.create(model="local", input=history, max_output_tokens=2)
        assert second.id != first.id and second.output_text == "You said:"
        assert second.status == "incomplete" and second.incomplete_details.reason == "max_output_tokens"
        assert second.usage.input_tokens == 5 and second.usage.output_tokens == 2
    assert s.get(PATH + "/" + first.id).status_code == 404


def test_structured_text_and_instructions_reach_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    spec = {"name": "answer", "strict": True, "schema": {"type": "object", "properties": {}}}
    history = [{"role": "developer", "content": "Be concise."},
               {"role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
    for fmt, expected in (({"type": "json_schema", **spec}, {"type": "json_schema", "json_schema": spec}),
                          ({"type": "json_object"}, {"type": "json_object"})):
        body = {"model": "alias", "instructions": "Reply in JSON.", "input": history, "temperature": 0,
                "max_output_tokens": 72, "text": {"format": fmt}, "metadata": {"tag": "test"}}
        res = s.post(PATH, json=body).raise_for_status()
        data = res.json()
        assert data["object"] == "response" and data["text"] == body["text"] and data["metadata"] == body["metadata"]
        assert data["output"][0]["content"][0]["text"] == "Hello from the engine."
        req = s.engine_requests()[-1]
        assert req["roles"] == ["system", "developer", "user"] and req["system"] == body["instructions"]
        assert req["sampling"]["temperature"] == 0 and req["max_tokens"] == 72
        assert req["extras"]["response_format"] == expected and data["usage"]["total_tokens"] == 128


def test_sdk_parse_structured_output(make_server):
    openai = pytest.importorskip("openai")
    from pydantic import BaseModel

    class City(BaseModel):
        city: str

    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    with openai.OpenAI(api_key="unused", base_url=s.url + "/v1") as client:
        if not hasattr(getattr(client, "responses", None), "parse"):
            pytest.skip("This OpenAI SDK predates Responses parsing")
        response = client.responses.parse(model="m.gguf", input="structured city", text_format=City)
        assert response.output_parsed == City(city="Rome")
        fmt = s.engine_requests()[-1]["extras"]["response_format"]["json_schema"]
        assert fmt["name"] == "City" and fmt["strict"] and fmt["schema"]["required"] == ["city"]
        if hasattr(client.responses, "stream"):
            with client.responses.stream(model="m.gguf", input="structured city", text_format=City,
                                         max_output_tokens=1) as stream:
                events = list(stream)
            assert events[-1].type == "response.incomplete"
            assert events[-1].response.incomplete_details.reason == "max_output_tokens"
            assert events[-1].response.output_text == '{"city":'
            assert not any(e.type == "response.output_text.done" for e in events)


def test_reject_unsupported_options_before_inference(make_server):
    s = make_server("--model", "echo")
    for bad in ({"input": []}, {"input": [{"role": "tool", "content": "hi"}]},
                {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "x"}]}]},
                {"max_output_tokens": 0}, {"temperature": True}, {"store": "true"}, {"background": True},
                {"previous_response_id": "resp_example"}, {"server_tools": True}, {"model": "remote/missing"},
                {"text": {"format": {"type": "json_schema", "name": "a"}}},
                {"text": {"format": {"type": "json_schema", "schema": {}, "name": []}}}):
        r = s.post(PATH, json={"input": "hidden prompt", **bad})
        assert r.status_code in (400, 404, 422) and r.json()["error"]["message"], r.text
        assert "hidden prompt" not in r.text and r.headers["x-request-id"]
    for body in (b'{"input":"\\ud800"}', b'{"input":"hi","\\ud800":true}', b'{"input":"hi","text":{"x":NaN}}'):
        r = s.post(PATH, content=body, headers={"Content-Type": "application/json"})
        assert r.status_code in (400, 422) and r.json()["error"]["message"]
    assert s.get("/health").json()["served"] == 0


def test_responses_share_scopes_and_member_limits_with_chat(make_server):
    s = make_server("--model", "echo")
    with s.remote() as guest:
        assert guest.post(PATH, json={"input": "hi"}).status_code == 401
    user = s.post("/api/users", json={"username": "reader", "password": "reader-test-123",
                                     "limits": {"messages_per_day": 1}}).raise_for_status().json()
    for scope in ("models:read", "generation:create"):
        key = s.post("/api/keys", json={"name": scope, "scopes": [scope], "user": user["id"]}).json()["key"]
        with s.remote(headers={"X-API-Key": key}) as app:
            res = app.post(PATH, json={"input": "hi"}, headers={"X-Purpose": "summary"})
            if scope == "models:read":
                assert res.status_code == 403
            else:
                assert res.is_success
                assert s.chat(client=app).status_code == 429
    assert s.get("/health").json()["served"] == 1


def test_responses_require_remote_grant_for_peer(make_server):
    peer = make_server("--model", "echo", "--api-key", "peer-secret")
    s = make_server("--model", "echo", env={
        "LLM_INFERENCE_URL": peer.url, "LLM_INFERENCE_MODEL": "echo", "LLM_INFERENCE_KEY": "peer-secret"})
    body = {"model": "remote/echo", "instructions": "Be brief",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "hello"}]}]}
    for remote in (False, True):
        scopes = ["generation:create"] + (["inference:remote"] if remote else [])
        key = s.post("/api/keys", json={"name": str(remote), "scopes": scopes}).json()["key"]
        with s.remote(headers={"X-API-Key": key}) as app:
            response = app.post(PATH, json=body)
            if remote:
                assert response.raise_for_status().json()["model"] == "remote/echo"
            else:
                assert response.status_code == 403 and peer.get("/health").json()["served"] == 0
    assert peer.get("/health").json()["served"] == 1
