"""A background submission owns a bounded place before the server acknowledges it."""
import asyncio
from types import SimpleNamespace
import time

from fastapi import HTTPException
import pytest

from conftest import FAKE_ENGINE
from llmserver.admission import Ticket
from llmserver.runs import Journal, Runs
from llmserver.scheduler import Scheduler, QueueFull

URL = "/app/v1/runs"
ASK = {"messages": [{"role": "user", "content": "repeat:queued"}]}
BUSY = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True}


def test_idempotent_at_limit_and_cancel_frees_reservation(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1,
                    env={"LLM_RUNS_PER_OWNER": "1"})
    with s.client.stream("POST", "/v1/chat/completions", json=BUSY) as r:
        lines = r.iter_lines()
        assert any("started" in line for line in lines)
        key = {"Idempotency-Key": "one"}
        created = s.post(URL, headers=key, json=ASK)
        assert created.status_code == 202
        run = created.json()
        rid = run["run_id"]
        assert run["queue_expires_at"] > time.time() and "dispatched_at" not in run
        assert s.post(URL, headers=key, json=ASK).json()["run_id"] == rid
        full = s.post(URL, headers={"Idempotency-Key": "two"}, json=ASK)
        assert full.status_code == 503 and int(full.headers["retry-after"]) >= 1
        assert len(s.get(URL + "?status=active").json()["runs"]) == 1
        assert s.post(URL + "/" + rid + "/cancel").json()["status"] == "cancelled"
        again = s.post(URL, headers={"Idempotency-Key": "two"}, json=ASK)
        assert again.status_code == 202
        assert s.get("/api/monitor").json()["storage"]["reserved_runs"] == 1
    result = s.get(URL + "/" + again.json()["run_id"] + "/events").text
    assert "run.completed" in result and "queued" in result
    assert len(s.engine_requests()) == 2


def test_full_scheduler_rejects_before_ack_and_expired_run_is_terminal(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, "--max-queue", 1,
                    env={"LLM_QUEUE_WAIT_SECONDS": "1"})
    with s.client.stream("POST", "/v1/chat/completions", json=BUSY) as r:
        lines = r.iter_lines()
        assert any("started" in line for line in lines)
        rid = s.post(URL, json=ASK).json()["run_id"]
        assert s.post(URL, json=ASK).status_code == 503
        result = s.get(URL + "/" + rid + "/events", timeout=5).text
        assert "queue_timeout" in result and "run.failed" in result
        assert s.get(URL + "/" + rid).json()["status"] == "failed"
        assert s.get("/health").json()["waiting"] == 0
        assert len(s.engine_requests()) == 1


def test_failed_commit_releases_place_and_bytes(tmp_path, monkeypatch):
    async def run():
        runs = Runs(tmp_path / "stats.db", lambda _: None, None)
        scheduler = Scheduler(SimpleNamespace(ctx=4096), 1)
        state = {"run_source": ASK}
        generation = SimpleNamespace(ticket=Ticket("a", "background"), scheduler=scheduler, messages=ASK["messages"])

        def fail(*args):
            with pytest.raises(QueueFull):
                scheduler.check_capacity(Ticket("b"))
            raise RuntimeError("commit failed")

        monkeypatch.setattr(runs.journal, "create", fail)
        try:
            with pytest.raises(RuntimeError, match="commit failed"):
                await runs._reserve("a", "key", "sig", state, generation, None)
            assert not runs.reservations and not scheduler._booked
            assert not runs.storage()["reserved_run_bytes"]
            scheduler.check_capacity(Ticket("b"))
            runs.max_bytes = 1
            with pytest.raises(HTTPException) as caught:
                await runs._reserve("a", "key", "sig", state, generation, None)
            assert caught.value.status_code == 413
        finally:
            await runs.close()
    asyncio.run(run())


def test_recovery_requires_proof_that_tool_execution_never_started(tmp_path):
    path = tmp_path / "runs.db"
    j = Journal(path)
    source = {**ASK, "server_tools": True}
    waiting, _ = j.create("a", "key1", "sig", source, expires=time.time()+60)
    started, _ = j.create("a", "key2", "sig", source, expires=time.time()+60)
    legacy, _ = j.create("a", "key3", "sig", source)
    assert j.dispatch(started)
    assert not j.dispatch(started)
    j.db.close()
    j = Journal(path)
    try:
        assert j.recovery("a", waiting, "resume") == source
        for rid in (started, legacy):
            with pytest.raises(HTTPException) as error:
                j.recovery("a", rid, "resume")
            assert error.value.status_code == 409
    finally:
        j.db.close()
