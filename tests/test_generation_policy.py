"""Scheduling, context selection and isolation across the public adapters."""
import asyncio
from collections import Counter
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import saved_summary, set_password
from llmserver import workers
from llmserver.admission import AGING_SECONDS, Rotation, Ticket, WORKLOADS, estimate_tokens
from llmserver.chat_context import budget_history, OversizedTurn, select_notes
from llmserver.conversations import transcript
from llmserver.scheduler import QueueFull, Scheduler
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import ToolContext


def test_rotation_and_age_override():
    r = Rotation()
    candidates = [Ticket(str(i), w) for i, w in enumerate(WORKLOADS)]
    now = time.monotonic()
    counts = Counter()
    for _ in range(100):
        winner = min(candidates, key=lambda t: r.rank(t, now))
        counts[winner.workload] += 1
        r.grant(winner)
    assert counts == dict(interactive=40, continuation=30, background=20, summary=10)
    older = Ticket("slow", "summary", since=now - AGING_SECONDS)
    assert min([*candidates, older], key=lambda t: r.rank(t, now)) is older


def test_user_fairness_and_shared_context():
    async def run():
        scheduler = Scheduler(SimpleNamespace(ctx=100), max_queue=4, parallel=2)
        order = []

        async def take(user, n, cost):
            async with scheduler.slot(ticket=Ticket(user, tokens=cost)):
                assert scheduler.reserved <= 100
                order.append(n)
                await asyncio.sleep(0)

        async with scheduler.slot(ticket=Ticket("a", tokens=90)):
            tasks = [asyncio.create_task(take(*args)) for args in
                     [("a", 1, 80), ("a", 2, 80), ("b", 3, 110), ("c", 4, 5)]]
            await asyncio.sleep(0)
            assert scheduler.waiting == 4 and not order
            tasks[-1].cancel()
            with pytest.raises(asyncio.CancelledError):
                await tasks[-1]
        await asyncio.wait_for(asyncio.gather(*tasks[:-1]), 2)
        assert order == [3, 1, 2]
        assert scheduler.reserved == scheduler.occupied == 0
        scheduler.max_queue = 0
        async with scheduler.slot(ticket=Ticket(tokens=70)):
            with pytest.raises(QueueFull):
                async with scheduler.slot(ticket=Ticket(tokens=31)):
                    pytest.fail("insufficient context")
            async with scheduler.slot(ticket=Ticket(tokens=30)):
                assert scheduler.reserved == 100
        assert not scheduler.reserved
    asyncio.run(run())


def prompt(memory, messages):
    """What the model gets of a saved chat."""
    chat = {"messages": messages, "memory": memory, "revision": "r1"}
    req = SimpleNamespace(conversation_id="c", revision="r1", continuation=False, system="Custom prompt", use_previews=False,
                          max_tokens=64, max_completion_tokens=None)
    return transcript(SimpleNamespace(get_chat=lambda owner, cid: chat), "u", req,
                      SimpleNamespace(ctx=4096, name="Local-9B", vision=False), 64)


def test_saved_chat_continues_from_its_notes():
    messages = [dict(role="user", text="Port: 7211"), dict(role="assistant", answer="Noted", reasoning="PRIVATE_THINK"),
                dict(role="user", text="Next"), dict(role="assistant", answer="Okay", reasoning="PRIVATE_THINK"),
                dict(role="user", text="Which port?")]
    records = [dict(kind="correction", key="port", text="Port = 9327"), dict(kind="goal", key="", text="Goal: keep data")]
    system, first, *rest = prompt(dict(version=2, upto=2, records=records, overview="File tests."), messages)
    assert system == dict(role="system", content="Custom prompt")
    assert first["role"] == "user" and first["content"].startswith("Earlier chat notes") and first["content"].endswith("Next")
    assert all(note in first["content"] for note in ("Port = 9327", "keep data", "File tests."))
    assert rest == [dict(role="assistant", content="Okay"), dict(role="user", content="Which port?")]
    older = prompt(dict(upto=2, text="Legacy topic"), messages)      # notes of an older version
    assert "Legacy topic" in older[1]["content"] and "7211" not in str(older)
    assert "Earlier chat notes" not in str(prompt(None, messages))


def test_notes_that_fit_the_question():
    fields = [dict(kind="technical", key="tệp cấu hình", text="Tệp cấu hình: /opt/test.cfg"),
              dict(kind="correction", key="port", text="Port: 4111")]

    def notes(question, records=fields, limit=300, model="Tiny-0.5B.gguf"):
        return select_notes(dict(version=2, records=records), question, model, limit)
    # A small model that is asked for one value gets only that one.
    assert notes("Tệp cấu hình là gì? Chỉ ghi giá trị.") == "Tệp cấu hình: /opt/test.cfg"
    for text in (notes("Port and tệp cấu hình? Return only the value."), notes("Explain port changes"),
                 notes("What is the port? Just the number.", [*fields, dict(kind="goal", key="", text="Stay offline")])):
        assert "4111" in text and "/opt/test.cfg" in text
    many = [dict(kind="goal", key="goal", text="Goal: protect data")] + [
        dict(kind="fact", key=f"server{i}", text=f"Server{i}: {i}") for i in range(20)] + [
        dict(kind="fact", key="compiler", text="Compiler: zephyr")]
    assert notes("Which compiler?", many, 35, "Local-9B") == "Facts · Compiler: zephyr"


def test_context_compaction_preserves_system_latest_pair_and_images():
    records = [dict(kind="fact", key="port", text="Port = 9327"),
               dict(kind="fact", key="mode", text="Mode = offline")]
    notes = select_notes(dict(version=2, records=records), "Which port? Just the number.", "model-3B", 300)
    assert notes == "Port = 9327"
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "a" * 50000}}
    system = dict(role="system", content="custom")
    latest = dict(role="user", content=[dict(type="text", text="current"), image])
    partial = dict(role="assistant", content="partial")
    messages = [system, dict(role="user", content="previous"), dict(role="assistant", content="x" * 20000 + " END"),
                latest, partial]
    result, limit = budget_history(messages, notes, 4096, 1024)
    assert result == [system, latest, partial] and limit == 1024
    text = latest["content"][0]["text"]
    assert "9327" in text and "END" in text and text.endswith("current")
    assert estimate_tokens(result, {"max_tokens": limit}) <= 4096
    assert latest["content"][1] is image
    with pytest.raises(OversizedTurn):
        budget_history(result, notes, 2048, 1024)
    _, limit = budget_history([dict(role="user", content="hi")], "", 1024, 4096)
    assert 0 < limit < 1024


def test_first_visible_answer_excludes_split_reasoning_tags():
    class Backend:
        def stream(self, messages, cancel):
            yield "<thi"
            yield "nk>secret"
            yield "</think>"
            yield "visible"

    async def run():
        scheduler = Scheduler(Backend(), 0)
        samples = scheduler.metrics.samples
        async for piece in scheduler.stream([]):
            assert samples["ttft_seconds"]
            assert bool(samples["first_answer_seconds"]) == (piece == "visible")
        assert samples["interactive_first_answer_seconds"] == samples["first_answer_seconds"]
    asyncio.run(run())


def test_route_permissions_workloads_and_ollama_target(make_server):
    s = make_server("--model", "echo", "--api-key", "testing")
    set_password(s, "admin-pass-1")
    s.post("/app/v1/users", json={"username": "member", "password": "member-pass-1"}).raise_for_status()
    member = s.login("member", "member-pass-1")
    for path in ("monitor", "settings", "users"):
        assert member.get("/app/v1/" + path).status_code == 403
        assert s.get("/app/v1/" + path, headers={"X-API-Key": "testing"}).status_code == 403
    assert member.post("/app/v1/kb/collections", json={"name": "secret"}).status_code == 403
    assert member.get("/app/v1/models").is_success
    key = s.post("/api/keys", json={"name": "upload", "scopes": ["files:write"]}).json()["key"]
    headers = {"X-API-Key": key}
    assert s.get("/app/v1/files", headers=headers).status_code == 403
    result = s.post("/app/v1/files/extract", headers=headers, files={"file": ("note.txt", b"test")})
    assert result.json()["text"] == "test"
    body = {"messages": [{"role": "user", "content": "hi"}], "model": "remote/missing"}
    for path in ("/api/chat", "/v1/chat/completions", "/app/v1/chat/completions"):
        assert s.post(path, json=body).status_code == 404
    assert s.post("/api/generate", json={"model": "remote/missing", "prompt": "hi"}).status_code == 404
    body.pop("model")
    assert s.post("/api/chat", json=body).is_success
    summary_path, summary = saved_summary(s.client)
    assert s.post(summary_path, json=summary).is_success
    rid = s.post("/app/v1/runs", json=body).json()["run_id"]
    assert s.get(f"/app/v1/runs/{rid}/events").is_success
    m = s.get("/app/v1/monitor").json()
    for workload in ("interactive", "summary", "background"):
        assert m["samples"][workload + "_first_answer_seconds"]["p50"] is not None
    assert m["workers"]["document"]["completed"] == 1
    assert m["counts"]["completed"] == 3
    assert m["context_reserved"] == 0
    assert "llm_server_worker_document_completed_total 1" in s.get("/metrics").text


def test_worker_discovery_calls_crash_and_cancellation(tmp_path):
    marker = tmp_path / "flag"
    plugin = tmp_path / "worker.py"
    plugin.write_text(f'''import os, time
NAME = "isolated"
DESCRIPTION = "report pid"
def run(args, ctx):
    if args.get("crash"):
        os._exit(9)
    if args.get("pause"):
        open({str(marker)!r}, "w").close()
        time.sleep(1)
        open({str(marker)!r}, "w").write("late")
    return [os.getpid(), ctx.user]
''')
    registry = ToolRegistry(str(tmp_path), None)
    tool = registry.tools["isolated"]
    ctx = ToolContext(dict(username="ana"))
    pid, user = json.loads(registry.run(tool, {}, ctx))
    assert pid != os.getpid() and user == "ana"
    with pytest.raises(RuntimeError, match="exited"):
        registry.run(tool, {"crash": True}, ctx)
    cancel = threading.Event()

    def signal():
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        cancel.set()

    thread = threading.Thread(target=signal)
    thread.start()
    with pytest.raises(workers.Cancelled):
        registry.run(tool, {"pause": True}, ctx, cancel)
    thread.join()
    assert marker.exists()
    assert json.loads(registry.run(tool, {}, ctx))[1] == "ana"
    plugin.write_text(plugin.read_text() + "\n# changed")
    with pytest.raises(ValueError, match="Reload"):
        registry.run(tool, {}, ctx)
    time.sleep(1)
    assert not marker.read_text()
    assert workers.snapshot()["plugin"]["active"] == 0


def test_worker_limits_independent_and_released():
    with workers.capacity("document"), workers.capacity("document"):
        with pytest.raises(workers.WorkerBusy):
            workers.document("a.txt", b"a")
        with workers.capacity("plugin"):
            assert workers.snapshot()["plugin"]["active"] == 1
    assert workers.document("b.txt", b"b") == "b"


def test_disconnect_stops_admission_work():
    from fastapi import HTTPException
    from llmserver.api_generation import prepare_input
    entered, stopped = threading.Event(), threading.Event()

    def parse(cancel):
        entered.set()
        if cancel.wait(2):
            stopped.set()

    async def run():
        async def receive():
            assert await asyncio.to_thread(entered.wait, 1)
            return {"type": "http.disconnect"}

        with pytest.raises(HTTPException) as exc:
            await prepare_input(SimpleNamespace(receive=receive), parse)
        assert exc.value.status_code == 499
        assert await asyncio.to_thread(stopped.wait, 1)

    asyncio.run(run())


def test_plugin_stages_download_for_calling_account(tmp_path, monkeypatch):
    from llmserver import state
    from llmserver.tool_files import FileStore
    files = FileStore(str(tmp_path / "files"))
    monkeypatch.setattr(state, "FILES", files)
    (tmp_path / "report.py").write_text('''NAME = "export_file"
DESCRIPTION = "test attachment export"
def run(args, ctx):
    return ctx.save_file("copy.txt", ctx.files[0].read(), "text/plain")
''')
    initial = files.save("ana", "input.txt", b"original", kind="upload")
    ctx = ToolContext(dict(id="ana"), files=[initial])
    registry = ToolRegistry(str(tmp_path), None)
    result = json.loads(registry.run(registry.tools["export_file"], {}, ctx))
    [made] = ctx.take_made()
    assert made["url"] == result["url"]
    assert files.get("other", made["id"]) is None
    assert files.get("ana", made["id"])["size"] == len(b"original")
