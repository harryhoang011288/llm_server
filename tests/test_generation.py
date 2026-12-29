"""Regression tests for inference deadlines, cancellation and admission."""
import asyncio
import json
import time

import httpx
import pytest

from conftest import FAKE_ENGINE, saved_summary
from llmserver.scheduler import QueueFull, Scheduler


def test_atomic_admission_and_cancelled_waiter():
    async def run():
        sched = Scheduler(None, max_queue=1, parallel=1)

        async def wait():
            async with sched.slot():
                pytest.fail("waiter should not have obtained a slot")

        async with sched.slot():
            queued = asyncio.create_task(wait())
            await asyncio.sleep(0)
            assert (sched.active, sched.waiting) == (1, 1)
            with pytest.raises(QueueFull):
                async with sched.slot():
                    pytest.fail("over capacity")
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert sched.waiting == 0
        async with sched.slot():
            assert sched.active == 1

    asyncio.run(run())


def test_stalled_engine_deadlines_and_recovery(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1",
                    "--max-queue", "0", "--first-token-timeout", "1.5", "--idle-timeout", "0.8")
    for prompt, phase in (("stall before headers", "first"), ("stall before token", "first"),
                          ("stall after token", "next")):
        r = s.chat(prompt)
        assert r.status_code == 504 and phase + " token" in r.text
    r = s.chat("stall after token", stream=True)
    assert "started" in r.text and "next token" in r.text and "[DONE]" in r.text
    r = s.post("/api/generate", json={"prompt": "stall after token", "stream": False})
    assert r.status_code == 504 and "next token" in r.text
    assert s.chat().status_code == 200


def test_overload_before_headers_and_disconnect_releases_slot(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1", "--max-queue", "0")
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}
    with s.client.stream("POST", "/v1/chat/completions", json=body) as response:
        assert response.status_code == 200
        lines = response.iter_lines()  # keep the connection open during the burst
        assert any("started" in line for line in lines)
        for path in ("/v1/chat/completions", "/api/chat"):
            for stream in (True, False):
                r = s.post(path, json={**body, "stream": stream}, timeout=3)
                assert r.status_code == 503, r.text
                assert r.headers["retry-after"] == "1" and r.headers["x-request-id"] != response.headers["x-request-id"]
                failure = r.json()
                if path.startswith("/v1/"):
                    assert failure["error"]["type"] == "server_error"
                    assert failure["error"]["code"] == "queue_full"
                    assert failure["error"]["message"] == failure["detail"]
                else:
                    assert failure["error"] == failure["detail"]
    deadline = time.monotonic() + 3
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert s.chat().status_code == 200


def test_nonstream_disconnect_while_waiting_for_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1")
    with pytest.raises(httpx.ReadTimeout):
        s.post("/api/generate", json={"prompt": "stall before headers", "stream": False}, timeout=1)
    deadline = time.monotonic() + 3
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert s.chat().status_code == 200


def test_opt_in_queue_updates_and_cancellation(make_server):
    s = make_server("--model", "echo", "--parallel", 1, "--max-queue", 2)
    body = {"messages": [{"role": "user", "content": "slow " * 60}], "stream": True, "queue_updates": True}
    url = "/v1/chat/completions"
    with s.client.stream("POST", url, json=body) as active:
        first = active.iter_lines()
        assert '"assistant"' in next(first)
        with s.client.stream("POST", url, json=body) as queued:
            one = queued.iter_lines()
            assert '"queue_position":1' in next(one)
            with s.client.stream("POST", url, json=body) as second:
                two = second.iter_lines()
                assert '"queue_position":2' in next(two)
                assert s.post(url, json=body).status_code == 503
                queued.close()
                assert any('"queue_position":1' in line for line in two)
                active.close()
                assert any('"assistant"' in line for line in two)
    deadline = time.monotonic() + 5
    while s.get("/health").json()["active"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert "queue_position" not in s.chat("normal", stream=True).text


def test_incomplete_engine_reply_never_reports_success(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1)
    for path in ("/v1/chat/completions", "/api/chat", "/api/generate"):
        for stream in (False, True):
            body = ({"prompt": "early end"} if path == "/api/generate" else
                    {"messages": [{"role": "user", "content": "early end"}]})
            r = s.post(path, json={**body, "stream": stream})
            assert r.status_code == (200 if stream else 502)
            assert '"error"' in r.text and "ended before completion" in r.text
            assert '"stop"' not in r.text
            if stream:
                assert "partial" in r.text
                if path.startswith("/v1"):
                    assert r.text.endswith("data: [DONE]\n\n")
    r = s.chat("early tool end", server_tools=["calculator"])
    assert r.status_code == 502 and "ended before completion" in r.text
    assert len(s.engine_requests()) == 7  # no second model round after the unfinished call
    assert s.get("/api/stats").json()["total"]["errors"] == 7
    # Either terminal signal suffices, even without a final usage frame.
    for prompt, reason in (("finish only", "length"), ("done only", "stop")):
        choice = s.chat(prompt).raise_for_status().json()["choices"][0]
        assert choice["message"]["content"] == "complete" and choice["finish_reason"] == reason


def test_reply_with_rare_line_breaks(make_server):
    """httpx and splitlines() end a line at U+2028, U+2029 and U+0085 too. The engine sends them as they are, inside
    one line. Here they go out escaped, so a client that reads this server the same way isn't stopped either."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    text = "one\u2028two\u2029three\x85four, Ti\u1ebfng Vi\u1ec7t \U0001f600"
    assert s.chat("repeat:" + text).json()["choices"][0]["message"]["content"].strip() == text
    assert s.stream("repeat:" + text)[0].strip() == text
    body = {"messages": [{"role": "user", "content": "repeat:" + text}]}
    lines = s.post("/api/chat", json=body).text.splitlines()
    assert "".join(json.loads(line)["message"]["content"] for line in lines).strip() == text
    run = s.post("/app/v1/runs", json=body).json()["run_id"]
    lines = [line for line in s.get(f"/app/v1/runs/{run}/events").text.splitlines() if line.startswith("data: {")]
    assert "".join(json.loads(line[6:]).get("text", "") for line in lines).strip() == text


def test_member_quota_spans_streams_queues_and_both_apis(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, "--max-queue", 1)
    user = s.post("/api/users", json={"username": "reader", "password": "reader-test-123",
                                      "limits": {"messages_per_day": 1}}).raise_for_status().json()
    key = s.post("/api/keys", json={"name": "reader", "user": user["id"]}).json()["key"]
    path = "/v1/chat/completions"
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}

    def wait_idle():
        deadline = time.monotonic() + 5
        while (health := s.get("/health").json())["waiting"] or health["active"]:
            assert time.monotonic() < deadline
            time.sleep(0.05)

    with s.remote(headers={"X-API-Key": key}) as member:
        with s.client.stream("POST", path, json=body) as active:
            lines = active.iter_lines()
            assert any("started" in line for line in lines)
            with s.client.stream("POST", path, json={**body, "queue_updates": True}) as queued:
                positions = queued.iter_lines()
                assert "queue_position" in next(positions)
                assert s.chat(client=member).status_code == 503
        wait_idle()
        with s.client.stream("POST", path, json=body) as active:
            lines = active.iter_lines()
            assert any("started" in line for line in lines)
            with member.stream("POST", path, json={**body, "queue_updates": True}) as queued:
                positions = queued.iter_lines()
                assert "queue_position" in next(positions)
                assert member.post("/api/generate", json={"prompt": "second"}).status_code == 429
            deadline = time.monotonic() + 5
            while s.get("/health").json()["waiting"]:
                assert time.monotonic() < deadline
                time.sleep(0.05)
        wait_idle()
        assert member.get("/api/me").json()["usage_today"]["messages"] == 0
        with member.stream("POST", "/api/chat", json=body) as active:
            lines = active.iter_lines()
            assert '"done": false' in next(lines)
            assert s.chat(client=member).status_code == 429
        wait_idle()
        assert member.get("/api/me").json()["usage_today"]["messages"] == 1


def test_simultaneous_member_requests_share_the_last_message(make_server):
    s = make_server("--model", "echo", "--parallel", 1)
    user = s.post("/api/users", json={"username": "writer", "password": "writer-test-123",
                                      "limits": {"messages_per_day": 1}}).raise_for_status().json()
    key = s.post("/api/keys", json={"name": "writer", "user": user["id"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as member:
        summary_path, summary_body = saved_summary(member)

    async def run():
        async with httpx.AsyncClient(base_url=s.url, headers={"X-API-Key": key}) as client:
            body = {"messages": [{"role": "user", "content": "one two three four five"}], "stream": False}
            path = "/v1/chat/completions"
            assert (await client.post(path, json={**body, "tool_choice": "invalid"})).status_code == 400
            # Only two free summaries before the first message, even with a queued request.
            summaries = await asyncio.gather(*(client.post(summary_path, json=summary_body)
                                               for _ in range(3)))
            assert sorted(r.status_code for r in summaries) == [200, 200, 429]
            results = await asyncio.gather(client.post(path, json=body), client.post("/api/chat", json=body))
            assert sorted(r.status_code for r in results) == [200, 429]
            usage = (await client.get("/api/me")).json()["usage_today"]
            assert (usage["messages"], usage["extras"]) == (1, 2)

    asyncio.run(run())
