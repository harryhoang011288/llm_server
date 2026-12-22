"""Concurrent usage writes share commits but retain individual accounting."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

from llmserver.stats import Stats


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
