"""Durable delivery, migration and bounded SQL telemetry."""
import asyncio
from contextlib import asynccontextmanager, closing
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from llmserver import chat_store
from llmserver.accounts import Accounts
from llmserver.runs import Journal, Runs


def test_commit_during_read_and_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr("llmserver.runs.HEARTBEAT", .05)

    async def run():
        delivery = []
        runs = Runs(str(tmp_path / "stats.db"), None, None, delivery)
        rid, _ = runs.journal.create("u", None, "s")
        read = runs.journal.read
        fetched, resume = threading.Event(), threading.Event()

        def delayed(*args):
            result = read(*args)
            fetched.set()
            assert resume.wait(3)
            return result

        monkeypatch.setattr(runs.journal, "read", delayed)
        stream = runs.stream("u", rid).body_iterator
        first = asyncio.create_task(anext(stream))
        try:
            assert await asyncio.to_thread(fetched.wait, 2)
            await runs._append(rid, "running", [(rid, 1, '{"sequence":1}')])
            resume.set()
            assert await asyncio.wait_for(first, 2) == 'id: 1\ndata: {"sequence":1}\n\n'
            assert delivery and delivery[0] >= 0
            assert await asyncio.wait_for(anext(stream), 2) == ": heartbeat\n\n"
        finally:
            resume.set()
            await stream.aclose()
            await runs.close()

    asyncio.run(run())


def test_idle_followers_resume_and_disconnect(tmp_path):
    async def run():
        runs = Runs(str(tmp_path / "stats.db"), None, None)
        journal = runs.journal
        rid, _ = journal.create("u", None, "s")
        streams = [runs.stream("u", rid).body_iterator for _ in range(3)]
        requests = [asyncio.create_task(anext(stream)) for stream in streams]
        try:
            for _ in range(200):
                if journal.metrics.snapshot().get("run_read", {}).get("calls_total") == 3:
                    break
                await asyncio.sleep(.01)
            await asyncio.sleep(.25)
            assert journal.metrics.snapshot()["run_read"]["calls_total"] == 3
            requests[-1].cancel()
            with pytest.raises(asyncio.CancelledError):
                await requests[-1]
            assert len(runs._followers[rid]) == 2
            await runs._append(rid, "running", [(rid, 1, '{"sequence":1}')])
            assert await asyncio.wait_for(asyncio.gather(*requests[:2]), 2) == ['id: 1\ndata: {"sequence":1}\n\n'] * 2
            await runs._append(rid, "completed", [(rid, i, json.dumps({"sequence": i})) for i in range(2, 132)])
            for stream in (*streams[:2], runs.stream("u", rid, after=1).body_iterator):
                frames = [v async for v in stream]
                assert frames[-1] == "data: [DONE]\n\n"
                assert len(frames) == 132
                for seq, frame in enumerate(frames[:-1], 2):
                    event_id, data = frame.split("\n", 1)
                    assert event_id == f"id: {seq}" and json.loads(data[6:])["sequence"] == seq
            assert not runs._followers
        finally:
            await runs.close()

    asyncio.run(run())


def test_first_text_and_stalled_producer(tmp_path):
    @asynccontextmanager
    async def generate(notify):
        yield None

    async def run():
        runs = Runs(str(tmp_path / "stats.db"), None, None)
        second = asyncio.Event()

        async def render(events):
            yield dict(type="text.delta", text="one")
            await second.wait()
            yield dict(type="text.delta", text="two")
            await asyncio.Event().wait()

        rid, _ = runs.journal.create("u", None, "s")
        task = asyncio.create_task(runs._run(rid, SimpleNamespace(open=generate), render))
        stream = runs.stream("u", rid).body_iterator
        try:
            assert '"one"' in await asyncio.wait_for(anext(stream), 2)
            second.set()
            assert '"two"' in await asyncio.wait_for(anext(stream), 2)
            assert not task.done()
            task.cancel()
            await task
            assert "run.interrupted" in await asyncio.wait_for(anext(stream), 2)
        finally:
            await stream.aclose()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await runs.close()

    asyncio.run(run())


def test_long_replies_are_kept(tmp_path, monkeypatch):
    """After about 14,000 words a reply just failed: every word was one stored event, and 2 MB was the limit."""
    accounts = Accounts(str(tmp_path / "accounts.db"))
    owner = accounts.admin()["id"]
    words = [f"{i} " for i in range(20000)]

    @asynccontextmanager
    async def generate(notify):
        yield None

    async def render(events):
        for word in words:
            yield dict(type="text.delta", text=word)
        yield dict(type="answer.finished", finish_reason="stop")

    async def stopped(events):
        yield dict(type="text.delta", text="one ")
        yield dict(type="text.delta", text="two ")
        yield dict(type="text.delta", text="three")
        asyncio.current_task().cancel()
        await asyncio.sleep(1)

    async def run():
        runs = Runs(str(tmp_path / "stats.db"), lambda _: None, accounts)

        async def reply(cid, render=render):
            state = dict(run_source=dict(conversation_id=cid), new_message=dict(role="user", text="count"))
            rid = await runs._admit(owner, cid, "sig", state, SimpleNamespace(open=generate), render)
            await runs.tasks[rid]
            rows = runs.journal.db.execute("SELECT seq,data FROM events WHERE run=? ORDER BY seq", (rid,)).fetchall()
            events = [json.loads(data) for _, data in rows]
            assert [seq for seq, _ in rows] == [e["sequence"] for e in events] == list(range(1, len(rows) + 1))
            message = accounts.get_chat(owner, cid)["messages"][-1]
            text = [e for e in events if e["type"] == "text.delta"]
            assert message["answer"] == "".join(e["text"] for e in text)
            return message, events, sum(e.get("pieces", 1) for e in text)

        try:
            message, events, pieces = await reply("whole")
            assert message["answer"] == "".join(words) and message["status"] == "completed"
            assert pieces == len(words) and len(events) < 1000
            for name, limit in (("MAX_OUTPUT", 20000), ("MAX_EVENTS", 9)):  # what is written stays, and "Continue" is offered
                with monkeypatch.context() as m:
                    m.setattr("llmserver.runs." + name, limit)
                    message, events, pieces = await reply(name)
                assert message["status"] == "incomplete" and message["finish"] == "length"
                assert "".join(words).startswith(message["answer"]) and 200 < pieces < len(words)
                assert events[-1]["type"] == "answer.finished"
            message, _, _ = await reply("stopped", stopped)  # text that still waited to be stored
            assert message["answer"] == "one two three" and message["status"] == "interrupted"
        finally:
            await runs.close()
            accounts.db.close()

    asyncio.run(run())


def test_mixed_storage_and_incremental_turn(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.db"))
    uid = accounts.admin()["id"]
    old = dict(messages=[dict(role="user", text="Café"), dict(role="assistant", answer="a" * 65536)])
    with closing(accounts.db) as db:
        with db:
            db.executemany("INSERT INTO chats VALUES (?,?,?,0,?)",
                           [(cid, uid, "test", json.dumps(old)) for cid in ("c", "untouched")])
        assert accounts.get_chat(uid, "c") == old
        revision = accounts.put_chat(uid, "c", dict(old, revision="legacy"), conditional=True)
        assert accounts.list_chats(uid, "CAFÉ")[0]["id"] == "c"
        assert not accounts.list_chats("another", "Café")
        db.executescript("""
            CREATE TRIGGER guard_update BEFORE UPDATE ON chat_messages WHEN OLD.pos<2
            BEGIN SELECT RAISE(ABORT,'rewrote history'); END;
            CREATE TRIGGER guard_delete BEFORE DELETE ON chat_messages WHEN OLD.pos<2
            BEGIN SELECT RAISE(ABORT,'deleted history'); END;
        """)
        journal = Journal(str(tmp_path / "runs.db"), accounts)
        with closing(journal.db):
            rid, _ = journal.create(uid, None, "s", dict(conversation_id="c", revision=revision),
                                    dict(role="user", text="question"))
            journal.append(rid, "completed", [(rid, 1, '{"type":"text.delta","text":"result"}')])
        db.executescript("DROP TRIGGER guard_update; DROP TRIGGER guard_delete;")
        with closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
            db.backup(backup)
    restored = Accounts(str(tmp_path / "backup.db"))
    with closing(restored.db) as db:
        chat = restored.get_chat(uid, "c")
        assert chat["messages"][:2] == old["messages"]
        assert chat["messages"][-1]["answer"] == "result"
        assert restored.get_chat(uid, "untouched") == old
        with pytest.raises(LookupError):
            restored.put_chat(uid, "c", dict(old, revision=revision), conditional=True)
        restored.delete_chat(uid, "c")
        for table in ("chat_messages", "chat_layout", "chat_turns"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)


def test_limit_rollback_and_busy_metrics(tmp_path, monkeypatch):
    accounts = Accounts(str(tmp_path / "accounts.db"))
    journal = Journal(str(tmp_path / "runs.db"), accounts)
    with closing(accounts.db) as db, closing(journal.db):
        uid = accounts.admin()["id"]
        revision = accounts.put_chat(uid, "c", dict(messages=[dict(role="user", text="x" * 800)]))
        source = dict(conversation_id="c", revision=revision)
        monkeypatch.setattr(chat_store, "MAX_SIZE", 1000)
        with pytest.raises(HTTPException) as exc:
            journal.create(uid, None, "s", source, dict(role="user", text="hi"))
        assert exc.value.status_code == 413
        assert accounts.get_chat(uid, "c")["revision"] == revision
        assert db.execute("SELECT count(*) FROM chat_turns").fetchone() == (0,)
        journal.db.execute("PRAGMA busy_timeout=1")
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            journal.create(uid, None, "s")
        db.rollback()
        stats = journal.metrics.snapshot()["run_create"]
        assert stats["busy_total"] == stats["errors_total"] == 1
        assert stats["calls_total"] == 2 and stats["duration_ms_p95"] > 0
