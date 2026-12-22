"""Explicit background execution. A reader never owns the task or a model permit."""
import asyncio
from contextlib import aclosing
import json
import logging
import os
import sqlite3
import threading
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from .scheduler import QueueFull

LIVE = ("queued", "running")
MAX_BYTES = 2 * 1024 * 1024
log = logging.getLogger(__name__)


def app_event(fields):
    """The application protocol has no dependency on OpenAI chunk metadata."""
    choices = fields.pop("choices", [])
    if choices:
        choice = choices[0]
        if choice.get("finish_reason"):
            return dict(type="answer.finished", finish_reason=choice["finish_reason"])
        delta = choice["delta"]
        if "content" in delta:
            return dict(type="text.delta", text=delta["content"])
        return dict(type="tool.calls" if "tool_calls" in delta else "run.started", **delta)
    if "search" in fields:
        kind = {"searching": "tool.started", "done": "tool.completed"}.get(fields["search"]["status"], "tool.failed")
    else:
        kind = next((name for key, name in (("plan", "plan.updated"), ("assessment", "answer.checked"),
                     ("stage", "run.stage"), ("planning_mode", "plan.mode"), ("usage", "usage.updated"),
                     ("verification", "answer.checked")) if key in fields), "run.progress")
    return dict(type=kind, **fields)


def sse(data):
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


class Journal:
    """One gateway owns this database. A crash interrupts work, never replays writes."""
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.db as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS runs(
                id TEXT PRIMARY KEY, owner TEXT, created REAL, status TEXT, request_id TEXT, signature TEXT,
                UNIQUE(owner, request_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                run TEXT REFERENCES runs(id) ON DELETE CASCADE, seq INTEGER, data TEXT, PRIMARY KEY(run, seq))""")
            db.execute("UPDATE runs SET status='interrupted' WHERE status IN ('queued','running')")
            db.execute("DELETE FROM runs WHERE created < ?", (time.time() - 86400,))

    def previous(self, owner, request_id, signature):
        with self.lock:
            old = self.db.execute("""SELECT id, signature FROM runs WHERE owner=? AND request_id=?
                                  AND (created>=? OR status IN ('queued','running'))""",
                                  (owner, request_id, time.time() - 86400)).fetchone()
            if old and old[1] != signature:
                raise HTTPException(409, "Request ID already used for another run")
            return old[0] if old else None

    def create(self, owner, request_id, signature):
        with self.lock, self.db as db:
            db.execute("DELETE FROM runs WHERE created < ? AND status NOT IN ('queued','running')",
                       (time.time() - 86400,))
            prior = self.previous(owner, request_id, signature)
            if prior:
                return prior, False
            db.execute("""DELETE FROM runs WHERE id IN (SELECT id FROM runs WHERE owner=?
                       AND status NOT IN ('queued','running') ORDER BY created DESC LIMIT -1 OFFSET 31)""", (owner,))
            rid = uuid.uuid4().hex
            db.execute("INSERT INTO runs VALUES(?,?,?,'queued',?,?)",
                       (rid, owner, time.time(), request_id, signature))
            return rid, True

    def append(self, rid, status, rows=()):
        with self.lock, self.db as db:
            db.executemany("INSERT INTO events VALUES(?,?,?)", rows)
            # A cancelled to_thread write can finish after the terminal commit.
            db.execute("UPDATE runs SET status=? WHERE id=? AND status IN ('queued','running')", (status, rid))

    def read(self, owner, rid, after=None):
        with self.lock:
            row = self.db.execute("SELECT status, created FROM runs WHERE owner=? AND id=?", (owner, rid)).fetchone()
            if not row or (row[0] not in LIVE and row[1] < time.time() - 86400):
                raise HTTPException(404, "Run not found")
            info = dict(run_id=rid, status=row[0], created=row[1])
            if after is None:
                return info
            return info, self.db.execute("SELECT seq,data FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 128",
                                         (rid, after)).fetchall()


class Runs:
    def __init__(self, stats_path, release):
        self.journal = Journal(os.path.join(os.path.dirname(stats_path), "runs.db"))
        self.tasks = {}
        self.release = release

    async def start(self, request, generation, render, signature):
        owner = request.state.user["id"]
        key = request.headers.get("idempotency-key")
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(400, "Invalid idempotency key")
        rid, created = await asyncio.to_thread(self.journal.create, owner, key, signature)
        if created:
            state = request.scope["state"]
            state["background_run"] = True
            task = asyncio.create_task(self._run(rid, generation, render))
            self.tasks[rid] = task

            def finish(_):
                self.release(state)
                self.tasks.pop(rid, None)

            task.add_done_callback(finish)
        return await asyncio.to_thread(self.journal.read, owner, rid)

    async def _run(self, rid, generation, render):
        seq = size = 0
        rows = []
        last = time.monotonic()
        status = "failed"

        async def write(event, state="running"):
            nonlocal seq, size, last
            seq += 1
            encoded = json.dumps(dict(event, sequence=seq, run_id=rid), ensure_ascii=False)
            size += len(encoded.encode())
            if size > MAX_BYTES or seq > 16384:
                raise ValueError("Run output limit reached")
            rows.append((rid, seq, encoded))
            if event["type"] != "text.delta" or len(rows) >= 32 or time.monotonic() - last >= .1:
                batch = rows.copy()
                rows.clear()
                await asyncio.to_thread(self.journal.append, rid, state, batch)
                last = time.monotonic()

        async def position(number):
            await write(dict(type="run.queued", queue_position=number), "queued")

        try:
            async with generation.open(position) as events, aclosing(render(events)) as output:
                async for frame in output:
                    await write(frame)
                    if "error" in frame:
                        return
            status = "completed"
        except asyncio.CancelledError:
            status = "cancelled"
        except QueueFull:
            await write(dict(type="run.failed", error={"message": "Server busy, try again shortly"}))
        except Exception:
            log.exception("Run %s failed", rid)
        finally:
            await asyncio.to_thread(self.journal.append, rid, status, rows)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(self.journal.db.close)

    def register(self, app):
        async def lookup(rid, request, after=None):
            return await asyncio.to_thread(self.journal.read, request.state.user["id"], rid, after)

        @app.get("/app/v1/runs/{rid}")
        async def status(rid: str, request: Request):
            return await lookup(rid, request)

        @app.post("/app/v1/runs/{rid}/cancel")
        async def cancel(rid: str, request: Request):
            await lookup(rid, request)
            task = self.tasks.get(rid)
            if task:
                if not task.done() and not getattr(task, "cancelling", lambda: False)():
                    task.cancel()
                await asyncio.shield(asyncio.gather(task, return_exceptions=True))
                await asyncio.to_thread(self.journal.append, rid, "cancelled")
            return await lookup(rid, request)

        @app.get("/app/v1/runs/{rid}/events")
        async def replay(rid: str, request: Request, after: int = 0):
            await lookup(rid, request)

            async def follow(cursor):
                while True:
                    info, rows = await lookup(rid, request, cursor)
                    for cursor, data in rows:
                        yield "data: " + data + "\n\n"
                    if len(rows) == 128:
                        continue
                    if info["status"] not in LIVE:
                        yield sse(dict(type="run." + info["status"], **info))
                        yield "data: [DONE]\n\n"
                        return
                    await asyncio.sleep(.1)

            return StreamingResponse(follow(after), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
