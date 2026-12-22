"""Concurrent usage writes share commits but retain individual accounting."""

import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

from llmserver.backups import Backups
from llmserver.stats import Stats


def test_summary_settlement_with_live_reader_and_backup(tmp_path):
    path = str(tmp_path / "stats.db")
    stats = Stats(path)
    reader = sqlite3.connect(path)
    day = time.strftime("%Y-%m-%d")
    try:
        assert stats.db.execute("PRAGMA synchronous").fetchone() == (2,)
        stats.reserve("summary-1", day, "u", "key", "summary", 100)
        reader.execute("BEGIN")
        assert reader.execute("SELECT amount FROM quota_holds").fetchall() == [(100,)]
        # A report holding a snapshot must not stall or fail settlement.
        stats.db.execute("PRAGMA busy_timeout=10")
        stats.record("local", "model", "summary", 30, 10, user_id="u", operation="summary-1")
        assert reader.execute("SELECT amount FROM quota_holds").fetchall() == [(100,)]
        assert stats.today("u") == dict(messages=0, tokens=40, extras=1)
        backup = Backups(str(tmp_path), None, path, None).run()
        with zipfile.ZipFile(tmp_path / backup["file"]) as archive:
            restored = archive.extract("stats.db", tmp_path / "restore")
        snapshot = sqlite3.connect(restored)
        try:
            assert snapshot.execute("SELECT * FROM quota_holds").fetchall() == []
            assert snapshot.execute("SELECT operation, completion_tokens FROM requests").fetchall() == [("summary-1", 10)]
        finally:
            snapshot.close()
    finally:
        reader.close()
        stats.db.close()


def test_concurrent_records_commit_before_return(tmp_path):
    path = str(tmp_path / "usage.db")
    stats = Stats(path)
    commits = []
    stats.db.set_trace_callback(lambda sql: commits.append(sql) if sql == "COMMIT" else None)

    def record(i):
        stats.record("local", "model", "embeddings", prompt=i + 1, user_id=str(i))
        reader = sqlite3.connect(path)
        try:
            return reader.execute("SELECT prompt_tokens FROM requests WHERE user_id=?", (str(i),)).fetchall()
        finally:
            reader.close()

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            with stats.lock:  # Simulate contention while a previous write is in flight.
                futures = [pool.submit(record, i) for i in range(8)]
                deadline = time.monotonic() + 5
                while True:
                    with stats._pending_lock:
                        if len(stats._pending) == 8:
                            break
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                assert not any(f.done() for f in futures)
            for i, future in enumerate(futures):
                assert future.result() == [(i + 1,)]
                assert stats.today(str(i))["tokens"] == i + 1
        assert len(commits) == 1
        stats.record("local", "model", "chat", prompt=2, completion=3, user_id="0")
        assert stats.today("0")["tokens"] == 6
        assert len(commits) == 2
    finally:
        stats.db.close()


def test_daily_totals_follow_commits_external_changes_and_midnight(tmp_path, monkeypatch):
    path = str(tmp_path / "stats.db")
    stats = Stats(path)
    other = Stats(path)
    scans = []
    stats.db.set_trace_callback(lambda sql: scans.append(sql) if "SUM(CASE" in sql else None)
    try:
        stats.record("c", "m", "chat", 1, 2, user_id="a")
        snapshot = stats.today("a")
        snapshot["messages"] += 100  # admission adds pending reservations to a private copy
        stats.record("c", "m", "summary", 3, 4, user_id="a")
        stats.record("c", "m", "embeddings", 5, user_id="a")
        stats.record("c", "m", "ollama chat", 6, user_id="b")
        assert stats.today("a") == {"messages": 1, "extras": 1, "tokens": 15}
        assert len(scans) == 1
        other.record("c", "m", "ollama generate", 2, 1, user_id="a")
        assert stats.today("a") == {"messages": 2, "extras": 1, "tokens": 18}
        assert len(scans) == 2
        monkeypatch.setattr(time, "strftime", lambda fmt: "2099-01-01")
        assert stats.today("a") == {"messages": 0, "tokens": 0, "extras": 0}
        assert len(scans) == 3
    finally:
        stats.db.close()
        other.db.close()
