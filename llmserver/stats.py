"""Usage statistics in SQLite."""

import logging
import os
import sqlite3
import threading
import time
import uuid
from datetime import date, timedelta
from typing import Optional

from .db_metrics import DbMetrics
from .accounts import EXTRA_ENDPOINTS, MESSAGE_ENDPOINTS


class AccountingUnavailable(RuntimeError):
    """No new quota work until the writer can commit again."""


class Stats:
    """Requests, tokens and speed, kept in a small SQLite file."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.metrics = DbMetrics()
        self.lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending = []
        self._failed_at = None
        self.write_failures = 0
        self._daily = {}
        self._daily_version = None
        with self.lock:
            # Usage is a standalone database. Avoid creating and flushing a
            # rollback journal for every short reply while keeping each
            # reservation and settlement durable before returning.
            self.db.execute("PRAGMA journal_mode=WAL").fetchone()
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS requests (
                ts REAL, day TEXT, client TEXT, model TEXT, endpoint TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER, ms INTEGER,
                tps REAL, ok INTEGER)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_day ON requests(day)")
            try:  # added with user accounts
                self.db.execute("ALTER TABLE requests ADD COLUMN user_id TEXT")
            except sqlite3.OperationalError:
                pass
            if "key_id" not in {c[1] for c in self.db.execute("PRAGMA table_info(requests)")}:
                self.db.execute("ALTER TABLE requests ADD COLUMN key_id TEXT")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_day_key ON requests(day, key_id)")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_key_ts ON requests(key_id, ts) WHERE key_id IS NOT NULL")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_day_user ON requests(day, user_id)")
            if "operation" not in {c[1] for c in self.db.execute("PRAGMA table_info(requests)")}:
                self.db.execute("ALTER TABLE requests ADD COLUMN operation TEXT")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_operation ON requests(operation)")
            self.db.execute("""CREATE TABLE IF NOT EXISTS quota_holds(
                operation TEXT PRIMARY KEY, ts REAL, day TEXT, user_id TEXT, key_id TEXT,
                endpoint TEXT, amount INTEGER)""")
            self.db.commit()
            self.db.execute("PRAGMA busy_timeout=300")

    def recover(self):
        """Called once by the owning gateway, never by a reporting connection.
        After a crash the exact final usage may be unknowable. Keep the
        last reserved ceiling as an unsuccessful charge on the original day.
        """
        with self.lock, self.db as db:
            db.execute("""INSERT INTO requests
                       (ts,day,client,model,endpoint,prompt_tokens,completion_tokens,ms,ok,user_id,key_id,operation)
                       SELECT ts,day,'interrupted','',endpoint,amount,0,0,0,user_id,key_id,operation
                       FROM quota_holds WHERE 1 ON CONFLICT(operation) DO NOTHING""")
            db.execute("DELETE FROM quota_holds")
            self._daily.clear()

    def reserve(self, operation, day, user, key, endpoint, amount):
        with self.metrics.measure("usage_reserve", self.lock):
            if self.degraded:
                raise AccountingUnavailable("Usage storage unavailable")
            try:
                with self.db as db:
                    db.execute("""INSERT INTO quota_holds VALUES(?,?,?,?,?,?,?)
                               ON CONFLICT(operation) DO UPDATE SET amount=excluded.amount""",
                               (operation, time.time(), day, user, key, endpoint, amount))
            except sqlite3.Error as exc:
                self.metrics.failure("usage_reserve", exc)
                self._failure()
                raise AccountingUnavailable("Cannot persist usage reservation") from exc

    @property
    def degraded(self):
        return self._failed_at is not None

    def storage(self):
        failed = self._failed_at
        return dict(usage_degraded=failed is not None, usage_write_failures=self.write_failures,
                    pending_usage=len(self._pending),
                    unsettled_seconds=0 if failed is None else time.monotonic() - failed)

    def _failure(self):
        self.write_failures += 1
        if self._failed_at is None:
            self._failed_at = time.monotonic()
            logging.getLogger(__name__).exception("Usage storage unavailable, retaining uncommitted charges")

    def record(self, client, model, endpoint, prompt=0, completion=0, ms=0, tps=None, ok=True, user_id=None, key_id=None, day=None, operation=None):
        # One embedding batch can finish many requests at once. Queue before
        # waiting on SQLite so callers arriving during a commit share the next
        # transaction. Everyone still waits for the commit before returning.
        row = (time.time(), day or time.strftime("%Y-%m-%d"), client or "unknown", model or "", endpoint,
               int(prompt or 0), int(completion or 0), int(ms or 0), tps, 1 if ok else 0, user_id, key_id,
               operation or uuid.uuid4().hex)
        with self._pending_lock:
            self._pending.append(row)
        self.flush()

    def flush(self):
        # Keep a failed prefix in place. All concurrent callers must either
        # observe a commit covering their own row or receive an explicit error.
        with self.metrics.measure("usage_flush", self.lock):
            with self._pending_lock:
                rows = self._pending.copy()
            if not rows and not self.degraded:
                return
            for attempt in range(3):
                try:
                    with self.db as db:
                        db.execute("BEGIN IMMEDIATE")
                        result = db.executemany("""INSERT INTO requests
                            (ts,day,client,model,endpoint,prompt_tokens,completion_tokens,ms,tps,ok,user_id,key_id,operation)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(operation) DO NOTHING""", rows)
                        db.executemany("DELETE FROM quota_holds WHERE operation=?", [(r[-1],) for r in rows])
                    break
                except sqlite3.Error as exc:
                    self.metrics.failure("usage_flush", exc)
                    self._failure()
                    # Python 3.10 has no sqlite_errorcode. Use the primary
                    # code for extended results such as SQLITE_BUSY_RECOVERY.
                    if attempt == 2 or (getattr(exc, "sqlite_errorcode", 0) & 255) not in (5, 6):
                        raise AccountingUnavailable("Usage commit pending") from exc
                    time.sleep(.025 * (attempt + 1))
            if result.rowcount != len(rows):
                self._daily.clear()  # idempotent retry, refresh from the database
            else:
                for _, day, _, _, kind, sent, received, _, _, _, uid, _, _ in rows:
                    totals = self._daily.get(uid)
                    if totals is not None and day == self._daily_version[0]:
                        totals["messages"] += kind in MESSAGE_ENDPOINTS
                        totals["extras"] += kind in EXTRA_ENDPOINTS
                        totals["tokens"] += sent + received
            with self._pending_lock:
                del self._pending[:len(rows)]
            self._failed_at = None

    def tokens(self, kind, identity, day):
        if kind == "user" and day == time.strftime("%Y-%m-%d"):
            return self.today(identity)["tokens"]
        column = "key_id" if kind == "key" else "user_id"
        with self.lock:
            return self.db.execute(f"SELECT SUM(prompt_tokens + completion_tokens) FROM requests "
                                   f"WHERE day=? AND {column}=?", (day, identity)).fetchone()[0] or 0

    def today(self, user_id: str) -> dict:
        """Messages, tokens and extras (tool results, summaries) a user has used today (for daily limits)."""
        with self.metrics.measure("usage_today", self.lock):
            # SQLite changes data_version only for commits by other connections.
            day = time.strftime("%Y-%m-%d")
            version = (day, self.db.execute("PRAGMA data_version").fetchone()[0])
            if self._daily_version != version:
                self._daily.clear()
                self._daily_version = version
            if user_id in self._daily:
                return self._daily[user_id].copy()
            m_marks = ",".join("?" * len(MESSAGE_ENDPOINTS))
            x_marks = ",".join("?" * len(EXTRA_ENDPOINTS))
            m, t, x = self.db.execute(
                f"SELECT SUM(CASE WHEN endpoint IN ({m_marks}) THEN 1 ELSE 0 END), "
                "SUM(prompt_tokens + completion_tokens), "
                f"SUM(CASE WHEN endpoint IN ({x_marks}) THEN 1 ELSE 0 END) "
                "FROM requests WHERE day = ? AND user_id = ?",
                (*MESSAGE_ENDPOINTS, *EXTRA_ENDPOINTS, day, user_id)).fetchone()
            totals = {"messages": m or 0, "tokens": t or 0, "extras": x or 0}
            self._daily[user_id] = totals
            return totals.copy()

    def summary(self, days: int = 30, user_id: Optional[str] = None) -> dict:
        # Count calendar days: a day is 23 or 25 hours long when the clocks change.
        since = (date.fromtimestamp(time.time()) - timedelta(days=days - 1)).isoformat()
        where = "day >= ?" + (" AND user_id = ?" if user_id else "")
        params = (since, user_id) if user_id else (since,)
        q = lambda sql: [dict(zip([c[0] for c in cur.description], row))
                         for cur in [self.db.execute(sql.replace("day >= ?", where), params)] for row in cur.fetchall()]
        agg = ("COUNT(*) AS requests, SUM(prompt_tokens) AS prompt_tokens, "
               "SUM(completion_tokens) AS completion_tokens, ROUND(AVG(tps), 1) AS avg_tps, "
               "SUM(1 - ok) AS errors, MAX(ts) AS last")
        with self.lock:
            return {
                "days": days, "since": since,
                "total": q(f"SELECT {agg} FROM requests WHERE day >= ?")[0],
                "by_day": q(f"SELECT day, {agg} FROM requests WHERE day >= ? GROUP BY day ORDER BY day"),
                "by_model": q(f"SELECT model, {agg} FROM requests WHERE day >= ? GROUP BY model ORDER BY requests DESC"),
                "by_client": q(f"SELECT client, {agg} FROM requests WHERE day >= ? GROUP BY client ORDER BY requests DESC"),
                "by_endpoint": q(f"SELECT endpoint, {agg} FROM requests WHERE day >= ? GROUP BY endpoint ORDER BY requests DESC"),
                "by_user": q(f"SELECT user_id, {agg} FROM requests WHERE day >= ? GROUP BY user_id ORDER BY requests DESC"),
            }

    def key_usage(self, key_ids: list[str]) -> dict:
        """Last recorded activity and settled totals on the same local day as token quotas."""
        usage = {}
        with self.lock:
            day = time.strftime("%Y-%m-%d")
            # Batch below SQLite's older parameter limit. Look up each last use
            # via idx_key_ts and read only today's rows for the requested IDs.
            for start in range(0, len(key_ids), 500):
                batch = key_ids[start:start + 500]
                marks = ",".join(["(?)"] * len(batch))
                rows = self.db.execute(f"""
                    WITH keys(id) AS (VALUES {marks})
                    SELECT id, (SELECT MAX(ts) FROM requests WHERE key_id = keys.id),
                           (SELECT COUNT(*) FROM requests WHERE day = ? AND key_id = keys.id),
                           (SELECT SUM(prompt_tokens + completion_tokens) FROM requests
                            WHERE day = ? AND key_id = keys.id)
                    FROM keys""", (*batch, day, day))
                for kid, last, count, tokens in rows:
                    usage[kid] = {"last_used": last, "usage_today": {"requests": count, "tokens": tokens or 0}}
        return usage
