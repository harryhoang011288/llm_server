"""Storage faults, process restarts and racing document replacements."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from llmserver.accounts import Accounts
from llmserver.knowledge import KnowledgeBase
from llmserver.runs import Runs
from llmserver.stats import AccountingUnavailable, Stats
from llmserver.workers import WorkerBusy


def indexed(kb, did, expected="ready"):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        doc = next(d for d in kb.docs() if d["id"] == did)
        if doc["status"] in ("error", "ready"):
            assert doc["status"] == expected, doc
            return
        time.sleep(.01)
    pytest.fail("Indexing stalled")


def test_replacement_only_publishes_after_success(tmp_path, monkeypatch):
    attempts = []
    def parse(name, data, index, **kw):
        if data == b"broken":
            raise ValueError("bad input")
        if data == b"updated" and not attempts:
            attempts.append(True)
            raise WorkerBusy()
        return [(1, "", data.decode())], [], ""

    monkeypatch.setattr("llmserver.knowledge.document", parse)
    monkeypatch.setattr("llmserver.knowledge.MAX_FILE_BYTES", 16)
    kb = KnowledgeBase(str(tmp_path), None)
    group = kb.create_collection("docs")
    old = kb.add_file(group, "test.txt", b"original")
    indexed(kb, old)
    original = Path(kb.doc_file(old)[0])
    with pytest.raises(ValueError, match="larger"):
        kb.add_file(group, "test.txt", b"x" * 17)
    failed = kb.add_file(group, "test.txt", b"broken")
    indexed(kb, failed, "error")
    assert original.read_bytes() == b"original"
    assert kb.search("original")[0]["name"] == "test.txt"
    # A mid-transaction failure must roll back old chunks and FTS triggers.
    with kb.lock, kb.db as db:
        db.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON chunks
                      BEGIN SELECT RAISE(ABORT, 'simulated full disk'); END""")
    failed = kb.add_file(group, "test.txt", b"invalid")
    indexed(kb, failed, "error")
    assert kb.search("original") and original.exists()
    with kb.lock, kb.db as db:
        db.execute("DROP TRIGGER fail_insert")
    new = kb.add_file(group, "test.txt", b"updated")
    indexed(kb, new)
    assert attempts and not original.exists()
    assert not kb.search("original") and kb.search("updated")
    assert Path(kb.doc_file(new)[0]).read_bytes() == b"updated"
    assert [r["id"] for r in kb.docs()] == [new]
    kb.db.close()


@pytest.mark.parametrize("delete", [True, False])
def test_late_indexer_cannot_resurrect_document(tmp_path, monkeypatch, delete):
    started, release = threading.Event(), threading.Event()

    def parse(name, data, index, **kw):
        if data == b"slow":
            started.set()
            assert release.wait(5)
        return [(1, "", data.decode())], [], ""

    monkeypatch.setattr("llmserver.knowledge.document", parse)
    kb = KnowledgeBase(str(tmp_path), None)
    group = kb.create_collection("docs")
    old = kb.add_file(group, "test.txt", b"alpha")
    indexed(kb, old)
    kb.add_file(group, "test.txt", b"slow")
    try:
        assert started.wait(3)
        assert kb.search("alpha")
        if delete:
            kb.delete_doc(old)
        else:
            kb.add_file(group, "test.txt", b"beta")
    finally:
        release.set()
    # A marker behind both jobs ensures the stale worker has returned.
    indexed(kb, kb.add_file(group, "marker.txt", b"marker"))
    assert not kb.search("slow") and not kb.search("alpha")
    assert bool(kb.search("beta")) != delete
    assert len(kb.docs()) == (1 if delete else 2)
    kb.db.close()


def test_locked_usage_retains_charges_and_retries_once(tmp_path):
    path = str(tmp_path / "stats.db")
    stats = Stats(path)
    busy = sqlite3.connect(path)
    try:
        stats.db.execute("PRAGMA busy_timeout=5")
        day = time.strftime("%Y-%m-%d")
        stats.reserve("op", day, "u", "k", "chat", 125)
        busy.execute("BEGIN IMMEDIATE")
        with pytest.raises(AccountingUnavailable):
            stats.record("c", "m", "chat", 100, 20, user_id="u", key_id="k", operation="op")
        assert stats.degraded and stats.storage()["pending_usage"] == 1
        with pytest.raises(AccountingUnavailable):
            stats.reserve("new", day, "u", "k", "chat", 1)
        busy.rollback()
        stats.flush()
        stats.record("c", "m", "chat", 100, 20, user_id="u", key_id="k", operation="op")
        stats.record("c", "m", "chat", 1, 2, user_id="u", key_id="k")
        assert not stats.degraded and stats.storage()["pending_usage"] == 0
        assert stats.today("u") == dict(messages=2, tokens=123, extras=0)
        assert stats.tokens("key", "k", day) == 123
        assert stats.db.execute("SELECT COUNT(*) FROM quota_holds").fetchone() == (0,)
    finally:
        busy.close()
        stats.db.close()


def test_restart_preserves_unsettled_credit(tmp_path):
    path = str(tmp_path / "stats.db")
    stats = Stats(path)
    day = time.strftime("%Y-%m-%d")
    stats.reserve("a", day, "u", "k", "chat", 25)
    stats.reserve("a", day, "u", "k", "chat", 45)
    stats.db.close()
    stats = Stats(path)
    try:
        stats.recover()
        stats.recover()
        assert stats.today("u") == dict(messages=1, tokens=45, extras=0)
        assert stats.tokens("key", "k", day) == 45
        assert stats.summary()["total"]["errors"] == 1
    finally:
        stats.db.close()


def test_finalizer_recovers_after_account_lock(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.db"))
    owner = accounts.admin()["id"]
    runs = Runs(str(tmp_path / "stats.db"), lambda _: None, accounts)
    journal = runs.journal
    journal.db.execute("PRAGMA busy_timeout=5")
    other = sqlite3.connect(accounts.path)
    calls = []

    @asynccontextmanager
    async def generate(notify):
        yield None

    async def render(stream):
        calls.append("sent")
        yield {"type": "run.started"}
        yield {"type": "text.delta", "text": "hello"}
        other.execute("BEGIN IMMEDIATE")

    async def run():
        state = dict(run_source={"conversation_id": "c"}, new_message={"role": "user", "text": "hi"})
        rid = await runs._admit(owner, "one", "sig", state, SimpleNamespace(open=generate), render)
        await runs.tasks[rid]
        assert runs.storage()["pending_finalizers"] == 1
        with pytest.raises(HTTPException) as error:
            await runs._admit(owner, "two", "sig", state, None, None)
        assert error.value.status_code == 503
        other.rollback()
        await asyncio.wait_for(runs._recovery, 3)
        assert calls == ["sent"] and not runs.finalizers
        assert journal.read(owner, rid)["status"] == "completed"
        chat = accounts.get_chat(owner, "c")
        assert chat["messages"][-1]["answer"] == "hello"
        next_run, _ = journal.create(owner, "two", "sig", dict(conversation_id="c", revision=chat["revision"]),
                                     dict(role="user", text="next"))
        batch = [(next_run, 1, json.dumps({"type": "text.delta", "text": "once"}))]
        journal.append(next_run, "running", batch)
        journal.append(next_run, "completed", batch)
        assert accounts.get_chat(owner, "c")["messages"][-1]["answer"] == "once"
        await runs.close()

    try:
        asyncio.run(run())
    finally:
        other.close()
        accounts.db.close()
