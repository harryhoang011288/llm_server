"""OpenAI Responses uses named events and one terminal response per stream."""
import json
import time

import pytest

from conftest import FAKE_ENGINE


PATH = "/v1/responses"


def events(response):
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    assert response.text.endswith("\n\n")
    result = []
    for block in response.text.rstrip().split("\n\n"):
        name, data = block.splitlines()
        assert data.startswith("data: ")
        event = json.loads(data[6:])
        assert name == "event: " + event["type"]
        assert event["sequence_number"] == len(result)
        result.append(event)
    return result


def test_response_text_events_and_single_quota_charge(make_server):
    s = make_server("--model", "echo")
    body = {"model": "echo", "input": "hi", "stream": True}
    key = s.post("/api/keys", json={"name": "app", "scopes": ["generation:create"],
                                    "limits": {"tokens_per_day": 4}}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as app:
        frames = events(app.post(PATH, json=body))
        blocked = app.post(PATH, json=body)
        assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "insufficient_quota"
    assert [e["type"] for e in frames[:4]] == [
        "response.created", "response.in_progress", "response.output_item.added", "response.content_part.added"]
    assert [e["type"] for e in frames[-4:]] == [
        "response.output_text.done", "response.content_part.done", "response.output_item.done", "response.completed"]
    final = frames[-1]["response"]
    for start in frames[:2]:
        assert start["response"]["id"] == final["id"] and start["response"]["output"] == []
    item, = final["output"]
    part, = item["content"]
    assert frames[2]["item"]["id"] == item["id"] and frames[2]["item"]["content"] == []
    assert frames[3]["part"]["text"] == ""
    for e in frames[3:-2]:
        assert e["item_id"] == item["id"] and e["content_index"] == e["output_index"] == 0
    deltas = frames[4:-4]
    assert all(e["type"] == "response.output_text.delta" for e in deltas)
    assert "".join(e["delta"] for e in deltas) == frames[-4]["text"] == part["text"] == "You said: hi"
    assert frames[-3]["part"] == part and frames[-2]["item"] == item
    assert final["status"] == "completed" and final["usage"]["total_tokens"] == 4
    assert s.get("/api/keys").json()["keys"][0]["usage_today"] == {"requests": 1, "tokens": 4}


def test_response_sdk_stream(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    with openai.OpenAI(base_url=s.url + "/v1", api_key="unused") as client:
        if not hasattr(getattr(client, "responses", None), "stream"):
            pytest.skip("This OpenAI SDK predates Responses streaming")
        with client.responses.stream(model="echo", input="Hello café", store=False) as stream:
            text = ""
            for event in stream:
                if event.type == "response.output_text.delta":
                    text += event.delta
                    assert event.snapshot == text
            result = stream.get_final_response()
        assert result.output_text == text == "You said: Hello café"
        assert result.usage.input_tokens == 2 and result.usage.output_tokens == 4


def test_response_incomplete_and_failed_are_terminal(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    body = {"model": "m.gguf", "stream": True}
    short = events(s.post(PATH, json={**body, "input": "hi", "max_output_tokens": 2}))
    assert short[-1]["type"] == "response.incomplete"
    result = short[-1]["response"]
    assert result["status"] == "incomplete" and result["incomplete_details"]["reason"] == "max_output_tokens"
    item = result["output"][0]
    assert item["status"] == "incomplete"
    text = "".join(e["delta"] for e in short if e["type"] == "response.output_text.delta")
    assert text == item["content"][0]["text"] == "Hello from "
    failed = events(s.post(PATH, json={**body, "input": "early end"}))
    assert any("partial" in e.get("delta", "") for e in failed)
    assert failed[-1]["type"] == "response.failed"
    result = failed[-1]["response"]
    assert result["status"] == "failed" and "ended before completion" in result["error"]["message"]
    assert not any(e["type"] == "response.completed" for e in short + failed)
    assert s.get("/api/stats").json()["total"]["errors"] == 1
    long = events(s.post(PATH, json={**body, "input": "word " * 20000}))[-1]
    assert long["type"] == "response.failed" and long["response"]["error"]["code"] == "context_length_exceeded"
    assert long["response"]["error"]["message"].startswith("This is too long for the model: 25,000 tokens")


def test_response_overload_before_stream_and_disconnect(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, "--max-queue", 0)
    body = {"model": "m.gguf", "input": "stall after token", "stream": True}
    with s.client.stream("POST", PATH, json=body, timeout=5) as response:
        lines = response.iter_lines()  # keep the connection open: a dropped iterator closes it, which frees the slot
        assert any(line == "event: response.output_text.delta" for line in lines)
        busy = s.post(PATH, json=body, timeout=3)
        assert busy.status_code == 503 and busy.headers["retry-after"] == "1"
        assert busy.json()["error"]["code"] == "queue_full"
    deadline = time.monotonic() + 5
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert s.chat().is_success
