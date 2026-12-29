"""HTTP controls for the one-slot burst and disconnect scenarios."""
import asyncio
import json
import time

import httpx
import pytest

from conftest import FAKE_ENGINE
from tools.paced_client import PacedClient


def body(text, **kwargs):
    return dict(messages=[dict(role="user", content=text)], max_tokens=64, **kwargs)


@pytest.mark.parametrize(("options", "capacity", "refused"), [
    ((), 96, 0),
    (("--max-queue", 64), 64, 12),
], ids=["default", "previous-limit"])
def test_uncapped_burst_and_another_user_gets_a_turn(make_server, options, capacity, refused):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, *options)
    assert s.health["max_queue"] == capacity
    member = s.post("/api/users", json={"username": "reader", "password": "reader-test-123"}).json()
    key = s.post("/api/keys", json={"name": "second", "user": member["id"]}).json()["key"]
    path = "/v1/chat/completions"

    async def run():
        async with httpx.AsyncClient(base_url=s.url, timeout=30) as client:
            async def send(i, **headers):
                response = await client.post(path, json=body(f"repeat:id{i}", seed=i), headers=headers)
                if response.status_code == 503:
                    assert response.json()["error"]["code"] == "queue_full"
                    assert int(response.headers["Retry-After"]) >= 1
                else:
                    reply = response.raise_for_status().json()["choices"][0]
                    assert reply["message"]["content"].strip() == f"id{i}" and reply["finish_reason"] == "stop"
                return response.headers["X-Request-ID"], response.status_code

            async def queued(count):
                deadline = time.monotonic() + 10
                while (await client.get("/health")).json()["waiting"] != count:
                    assert time.monotonic() < deadline
                    await asyncio.sleep(.02)

            # Hold the slot until the whole burst has arrived. Explicitly
            # cancel the blocker so this control needs no wall-clock pause.
            async with client.stream("POST", path, json=body("stall after token", stream=True)) as active:
                lines = active.aiter_lines()
                async for line in lines:
                    if "started" in line:
                        break
                jobs = [asyncio.create_task(send(i)) for i in range(45)]
                await queued(len(jobs) - refused)
                deadline = time.monotonic() + 10
                while sum(job.done() for job in jobs) < refused:
                    assert time.monotonic() < deadline
                    await asyncio.sleep(.02)
                other = asyncio.create_task(send(999, **{"X-API-Key": key}))
                await queued(len(jobs) - refused + 1)
                monitor = (await client.get("/api/monitor")).json()
                assert monitor["max_queue"] == capacity and monitor["queue_waiting_bytes"] > 0
                assert not monitor["queue_reserved_places"] and not monitor["restart_waiting_bytes"]
            results = await asyncio.gather(*jobs, other)
            assert len(set(rid for rid, _ in results)) == 46
            assert sum(status == 503 for _, status in results) == refused and results[-1][1] == 200
            assert not (await client.get("/health")).json()["waiting"]

    asyncio.run(run())
    starts = s.engine_requests()
    assert len(starts) == 47 - refused and starts[1]["extras"]["seed"] == 999
    monitor = s.get("/api/monitor").json()
    assert monitor["queue_refusals"] == ({"owner": refused} if refused else {})
    assert not monitor["queue_waiting_bytes"]
    assert "llm_server_queue_waiting_bytes 0\n" in s.get("/metrics").text


def test_reconnect_to_delayed_work_executes_one_write(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1)

    async def run():
        async with httpx.AsyncClient(base_url=s.url, timeout=30) as http:
            sender = PacedClient(http)
            path = "/app/v1/runs"
            arguments = json.dumps(dict(format="docx", title="Memo", content="A single file"))
            # The scripted engine can write the file but has no deep-review response.
            job = body(f"tool:make_file {arguments}", server_tools=["make_file"], planning_mode="standard")

            async def submit():
                async with sender.stream(job, path=path, headers={"Idempotency-Key": "memo"}) as response:
                    await response.aread()
                    assert response.status_code == 202, response.text
                    return response.json()["run_id"]

            async with sender.stream(body("stall after token", stream=True)) as active:
                lines = active.aiter_lines()
                async for line in lines:
                    if "started" in line:
                        break
                first, again = await asyncio.gather(submit(), submit())
                assert first == again
                events = f"{path}/{first}/events"
                async with http.stream("GET", events) as reader:
                    async for line in reader.aiter_lines():
                        if line.startswith("id: "):
                            cursor = line[4:]
                            break
            reply = await http.get(events, headers={"Last-Event-ID": cursor})
            assert reply.text.strip().endswith("data: [DONE]")
            frames = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: {")]
            assert frames[0]["sequence"] == int(cursor) + 1
            assert frames[-1]["type"] == "run.completed"
            assert sum(frame["type"] == "tool.completed" for frame in frames) == 1
            assert await submit() == first
            assert [f["name"] for f in (await http.get("/api/files")).json()["files"]] == ["Memo.docx"]

    asyncio.run(run())
