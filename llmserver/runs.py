"""Explicit background execution. A reader never owns the task or a model permit."""
import asyncio
from contextlib import aclosing
import json
import logging
import os
import sqlite3
import threading
import time
from typing import Annotated
import uuid

from fastapi import Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BeforeValidator

from . import turns
from .db_metrics import DbMetrics
from .app_events import encode, event_frame, Outcome, sse
from .scheduler import QueueFull

LIVE = ("queued", "running")
HEARTBEAT = 15
MAX_INPUT = 2 * 1024 * 1024
MAX_OUTPUT, MAX_EVENTS = 8 * 1024 * 1024, 65536  # the events of one run: room for a reply of 50,000 tokens
log = logging.getLogger(__name__)


class OutputLimit(Exception):
    """This run may not store more events."""


def event_cursor(value):
    """Accept only decimal sequence IDs that fit an exact JavaScript integer."""
    value = str(value)
    if len(value) <= 16 and value.isascii() and value.isdecimal():
        cursor = int(value)
        if cursor < 2**53:
            return cursor
    raise HTTPException(400, "Use a non-negative event cursor up to 9007199254740991")


class Journal:
    """Only this gateway owns the journal. Never replay a write on startup."""
    def __init__(self, path, accounts=None):
        self.accounts = accounts
        self.metrics = DbMetrics()
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.db as db:
            # Rollback journals enable SQLite's atomic transactions across
            # attached databases. Event batches only lock the journal.
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA foreign_keys=ON")
            if accounts:
                db.execute("ATTACH DATABASE ? AS account", (accounts.path,))
            db.execute("""CREATE TABLE IF NOT EXISTS runs(
                id TEXT PRIMARY KEY, owner TEXT, created REAL, status TEXT, request_id TEXT, signature TEXT,
                UNIQUE(owner, request_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS foreground_submissions(
                owner TEXT, nonce TEXT, created REAL, PRIMARY KEY(owner, nonce))""")
            db.execute("CREATE INDEX IF NOT EXISTS submission_age ON foreground_submissions(created)")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                run TEXT REFERENCES runs(id) ON DELETE CASCADE, seq INTEGER, data TEXT, PRIMARY KEY(run, seq))""")
            columns = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
            for name in ("cid", "revision", "source", "parent", "phase", "checkpoint", "successor"):
                if name not in columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {name} TEXT")
            if "ended" not in columns:
                db.execute("ALTER TABLE runs ADD COLUMN ended REAL")
            db.execute("CREATE INDEX IF NOT EXISTS runs_by_chat ON runs(owner,cid,created)")
            db.execute("BEGIN IMMEDIATE")
            for rid, in db.execute("SELECT id FROM runs WHERE status IN ('queued','running')").fetchall():
                self._finish(rid, "interrupted")
            if accounts:
                # A backup can contain an open turn without the temporary journal.
                for rid, in db.execute("SELECT run_id FROM account.chat_turns WHERE status='active'").fetchall():
                    turns.finish(db, rid, "interrupted")
            db.execute("DELETE FROM runs WHERE created < ?", (time.time() - 86400,))

    def claim_foreground(self, owner, nonce):
        """A lost POST acknowledgement must not repeat a tool dispatch after restart."""
        with self.lock, self.db as db:
            now = time.time()
            db.execute("DELETE FROM foreground_submissions WHERE created < ?", (now - 3600,))
            return db.execute("INSERT OR IGNORE INTO foreground_submissions VALUES (?,?,?)",
                              (owner, nonce, now)).rowcount == 1

    def release_foreground(self, owner, nonce):
        with self.lock, self.db as db:
            db.execute("DELETE FROM foreground_submissions WHERE owner=? AND nonce=?", (owner, nonce))

    def previous(self, owner, request_id, signature):
        with self.lock:
            old = self.db.execute("""SELECT id, signature FROM runs WHERE owner=? AND request_id=?
                                  AND (created>=? OR status IN ('queued','running'))""",
                                  (owner, request_id, time.time() - 86400)).fetchone()
            if old and old[1] != signature:
                raise HTTPException(409, "Request ID already used for another run")
            return old[0] if old else None

    def create(self, owner, request_id, signature, source=None, new_message=None, parent=None):
        source = source or {}
        cid = source.get("conversation_id")
        encoded = json.dumps(source, ensure_ascii=False)
        if len(encoded.encode()) > MAX_INPUT:
            raise HTTPException(413, "Use a saved conversation for large background requests")
        with self.metrics.measure("run_create", self.lock), self.db as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM runs WHERE created < ? AND status NOT IN ('queued','running')",
                       (time.time() - 86400,))
            prior = self.previous(owner, request_id, signature)
            if prior:
                return prior, False
            rid = uuid.uuid4().hex
            if parent:
                updated = db.execute("""UPDATE runs SET successor=? WHERE id=? AND owner=? AND successor IS NULL
                                      AND status NOT IN ('queued','running','cancelled','completed')""",
                                     (rid, parent, owner))
                if updated.rowcount != 1:
                    raise HTTPException(409, "Run already recovered or unavailable")
            db.execute("""DELETE FROM runs WHERE id IN (SELECT id FROM runs WHERE owner=?
                       AND status NOT IN ('queued','running') ORDER BY created DESC LIMIT -1 OFFSET 31)""", (owner,))
            revision = None
            if cid is not None:
                revision = turns.begin(db, owner, cid, rid, request_id, source.get("revision"),
                                       new_message, parent, source.get("continuation"))
            db.execute("""INSERT INTO runs(id,owner,created,status,request_id,signature,cid,revision,source,parent)
                          VALUES(?,?,?,'queued',?,?,?,?,?,?)""",
                       (rid, owner, time.time(), request_id, signature, cid, revision, encoded, parent))
            if source.get("require_approval"):
                self._finish(rid, "waiting_approval")
            return rid, True

    def _finish(self, rid, status):
        revision = turns.finish(self.db, rid, status) if self.accounts else None
        self.db.execute("UPDATE runs SET status=?,phase=NULL,ended=?,revision=COALESCE(?,revision) WHERE id=?",
                        (status, time.time(), revision, rid))

    def append(self, rid, status, rows=()):
        with self.metrics.measure("run_append" if status in LIVE else "run_finish", self.lock), self.db as db:
            if status not in LIVE:
                db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM runs WHERE id=? AND status IN ('queued','running')", (rid,)).fetchone():
                return
            # A cancelled to_thread call can still commit. The single producer
            # assigns immutable sequence numbers, so a retry may overlap it.
            db.executemany("INSERT INTO events VALUES(?,?,?) ON CONFLICT(run,seq) DO NOTHING", rows)
            if status not in LIVE:
                self._finish(rid, status)
                return
            event = json.loads(rows[-1][2]) if rows else {}
            phase = {"plan.mode": "planning", "plan.updated": "planning", "tool.started": "waiting_tool",
                     "tool.completed": "running", "tool.failed": "running", "text.delta": "answering",
                     "answer.checked": "verifying"}.get(event.get("type"), event.get("stage"))
            db.execute("""UPDATE runs SET status=?, phase=COALESCE(?,phase),checkpoint=COALESCE(?,checkpoint)
                          WHERE id=?""", (status, phase, event.get("plan_id"), rid))

    def read(self, owner, rid, after=None):
        with self.metrics.measure("run_read", self.lock):
            row = self.db.execute("""SELECT status,created,cid,revision,parent,phase,checkpoint,successor,ended
                                   FROM runs WHERE owner=? AND id=?""", (owner, rid)).fetchone()
            if not row or (row[0] not in LIVE and row[1] < time.time() - 86400):
                raise HTTPException(404, "Run not found")
            info = dict(run_id=rid, status=row[0], created=row[1])
            fields = ("conversation_id", "revision", "parent_run_id", "phase", "plan_id", "successor_run_id", "ended")
            info.update((k, v) for k, v in zip(fields, row[2:]) if v is not None)
            if after is None:
                return info
            if row[0] not in LIVE:
                info["sequence"] = self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run=?", (rid,)).fetchone()[0]
            return info, self.db.execute("SELECT seq,data FROM events WHERE run=? AND seq>? ORDER BY seq LIMIT 128",
                                         (rid, after)).fetchall()

    def listing(self, owner, cid=None, active=False):
        with self.lock:
            rows = self.db.execute("""SELECT id FROM runs WHERE owner=? AND (? IS NULL OR cid=?)
                                    AND (status IN ('queued','running') OR (?=0 AND created>=?))
                                    ORDER BY created DESC LIMIT 100""",
                                   (owner, cid, cid, int(active), time.time() - 86400)).fetchall()
            return {"runs": [self.read(owner, rid) for rid, in rows]}

    def forget(self, owner):
        with self.lock, self.db as db:
            db.execute("DELETE FROM runs WHERE owner=?", (owner,))

    def decline(self, owner, rid):
        with self.lock, self.db as db:
            changed = db.execute("""UPDATE runs SET status='cancelled',ended=? WHERE owner=? AND id=?
                                  AND status='waiting_approval' AND successor IS NULL""", (time.time(), owner, rid))
            if changed.rowcount:
                db.execute("UPDATE account.chat_turns SET status='active' WHERE run_id=?", (rid,))
                self._finish(rid, "cancelled")

    def recovery(self, owner, rid, action):
        with self.lock:
            info = self.read(owner, rid)
            allowed = {"approve": ("waiting_approval",), "resume": ("interrupted", "paused", "incomplete"),
                       "retry": ("failed", "interrupted", "incomplete")}
            if info["status"] not in allowed[action] or info.get("successor_run_id"):
                raise HTTPException(409, "This run cannot be recovered with that action")
            raw = self.db.execute("SELECT source FROM runs WHERE id=?", (rid,)).fetchone()[0]
            if not raw:
                raise HTTPException(409, "No recovery data for this run")
            source = json.loads(raw)
            if info.get("conversation_id"):
                source["revision"] = info["revision"]
                source["continuation"] = False
            source.pop("require_approval", None)
            if action != "approve":
                if info.get("plan_id"):
                    for data, in self.db.execute("SELECT data FROM events WHERE run=? ORDER BY seq", (rid,)):
                        mode = json.loads(data).get("planning_mode")
                        if mode in ("standard", "deep"):
                            source["planning_mode"] = mode
                            break
                    source.pop("approved_plan", None)
                    source.update(resume_plan={"id": info["plan_id"]}, plan_checkpoint=True)
                elif source.get("server_tools") or source.get("office_tools"):
                    raise HTTPException(409, "Cannot safely repeat tool work without a checkpoint")
            return source


class Runs:
    def __init__(self, stats_path, release, accounts, delivery_samples=None):
        self.journal = Journal(os.path.join(os.path.dirname(stats_path), "runs.db"), accounts)
        self.tasks = {}
        self.stops = {}
        self.finalizers = {}
        self.failures = 0
        self._recovery = None
        self._closing = False
        self.release = release
        self._followers = {}
        self.delivery_samples = delivery_samples

    @property
    def follower_count(self):
        return sum(map(len, self._followers.values()))

    async def _append(self, rid, status, rows):
        await asyncio.to_thread(self.journal.append, rid, status, rows)
        listeners = self._followers.get(rid, {})
        for changed in listeners:
            if not changed.is_set():
                listeners[changed] = time.monotonic()
                changed.set()

    async def start(self, request, generation, render, signature):
        owner = request.state.user["id"]
        key = request.headers.get("idempotency-key")
        if key is not None and not 1 <= len(key) <= 128:
            raise HTTPException(400, "Invalid idempotency key")
        state = request.scope["state"]
        # A transport cancellation during the SQLite commit must not orphan a
        # queued turn or release its quota before the task has taken ownership.
        admission = asyncio.create_task(self._admit(owner, key, signature, state, generation, render))
        try:
            rid = await asyncio.shield(admission)
        except asyncio.CancelledError:
            await admission
            raise
        return await asyncio.to_thread(self.journal.read, owner, rid)

    async def _admit(self, owner, key, signature, state, generation, render):
        if self._closing or self.finalizers:
            raise HTTPException(503, "Run storage is recovering. Try again shortly.")
        source = state["run_source"]
        rid, created = await asyncio.to_thread(self.journal.create, owner, key, signature, source,
                                               state.get("new_message"), state.get("parent_run"))
        if created and not source.get("require_approval"):
            state["background_run"] = True
            task = asyncio.create_task(self._run(rid, generation, render))
            self.tasks[rid] = task

            def finish(done):
                # A task cancelled before its first instruction never enters
                # _run's finally block. Never leave its placeholder active.
                if done.cancelled() or done.exception() is not None:
                    self._defer(rid, self.stops.get(rid, "interrupted"), ())
                self.release(state)
                self.tasks.pop(rid, None)
                self.stops.pop(rid, None)

            task.add_done_callback(finish)
        return rid

    async def _run(self, rid, generation, render):
        seq = size = 0
        rows, waiting = [], []  # numbered events, and text of one kind that becomes one more event
        joined = {"text.delta": "text", "text.draft": "draft"}
        kind = "text.delta"
        deadline = None
        first_text = True
        writer = asyncio.Lock()
        status = "failed"
        outcome = Outcome()

        def add(event, limited=True):
            nonlocal seq, size
            encoded = encode(event_frame(rid, seq + 1, event))
            size += len(encoded.encode())
            if limited and (size > MAX_OUTPUT or seq >= MAX_EVENTS):
                raise OutputLimit
            seq += 1
            rows.append((rid, seq, encoded))

        def add_waiting(limited=True):
            if waiting:
                pieces = {"pieces": len(waiting)} if len(waiting) > 1 else {}
                add({"type": kind, joined[kind]: "".join(waiting), **pieces}, limited)
                waiting.clear()

        async def flush(state="running"):
            nonlocal deadline
            add_waiting()
            if rows:
                await self._append(rid, state, rows.copy())
                rows.clear()
                deadline = None

        async def write(event, state="running"):
            nonlocal deadline, first_text, kind
            async with writer:
                text = event["type"] in joined
                if text:
                    if event["type"] != kind:
                        add_waiting()
                        kind = event["type"]
                    waiting.append(event[joined[kind]])
                else:
                    add_waiting()
                    add(event)
                immediate = not text or first_text or len(waiting) >= 32
                if text:
                    first_text = False
                if immediate:
                    await flush(state)
                elif deadline is None:
                    deadline = time.monotonic() + .1

        async def frames(output):
            # Leave the model read in flight when the batch timer fires.
            pending = None
            try:
                while True:
                    if deadline is None:
                        frame = await anext(output)
                    else:
                        pending = asyncio.create_task(anext(output))
                        done, _ = await asyncio.wait([pending], timeout=max(0, deadline - time.monotonic()))
                        if not done or (deadline is not None and time.monotonic() >= deadline):
                            async with writer:
                                await flush()
                        frame = await pending
                        pending = None
                    yield frame
            except StopAsyncIteration:
                return
            finally:
                if pending is not None:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

        async def position(number):
            await write(dict(type="run.queued", queue_position=number, **generation.scheduler.wait_for(number)), "queued")

        try:
            async with (generation.open(position) as events, aclosing(render(events)) as output,
                        aclosing(frames(output)) as timed):
                async for frame in timed:
                    outcome.observe(frame)
                    await write(frame)
                    if "error" in frame:
                        return
            status = outcome.status
        except OutputLimit:
            # Like an answer that reached its token limit: keep the text and let the user continue.
            add_waiting(limited=False)
            add(dict(type="answer.finished", finish_reason="length"), limited=False)
            status = "incomplete"
        except asyncio.CancelledError:
            status = self.stops.get(rid, "interrupted")
        except QueueFull as full:
            await write(dict(type="run.failed", error={"message": full.detail}))
        except Exception:
            log.exception("Run %s failed", rid)
        finally:
            add_waiting(limited=False)
            await self._finalize(rid, status, rows)

    async def _finalize(self, rid, status, rows):
        try:
            await self._append(rid, status, rows)
        except sqlite3.Error:
            self.failures += 1
            log.exception("Cannot finalize run %s, retaining final batch", rid)
            self._defer(rid, status, rows)
        except asyncio.CancelledError:
            self._defer(rid, status, rows)
            raise

    def _defer(self, rid, status, rows):
        self.finalizers.setdefault(rid, (status, tuple(rows), time.monotonic()))
        if not self._closing and (self._recovery is None or self._recovery.done()):
            self._recovery = asyncio.create_task(self._recover())

    async def _recover(self):
        # Retry only SQLite transactions. No model, renderer or external
        # operation can run again. New submissions stop until the queue drains.
        delay = .05
        while self.finalizers:
            if not self._closing:
                await asyncio.sleep(delay)
            for rid, (status, rows, _) in list(self.finalizers.items()):
                try:
                    await self._append(rid, status, rows)
                except sqlite3.Error:
                    self.failures += 1
                else:
                    del self.finalizers[rid]
            if self._closing:
                break  # Startup reconciles remaining open rows as interrupted.
            delay = min(5, delay * 2)

    def storage(self):
        now = time.monotonic()
        return dict(pending_finalizers=len(self.finalizers), run_write_failures=self.failures,
                    oldest_finalizer_seconds=max((now - x[2] for x in self.finalizers.values()), default=0))

    async def close(self):
        self._closing = True
        for listeners in self._followers.values():
            for changed in listeners:
                changed.set()
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._recovery:
            await self._recovery
        if self.finalizers:
            await self._recover()
        await asyncio.to_thread(self.journal.db.close)

    def register(self, app):
        async def lookup(rid, request, after=None):
            return await asyncio.to_thread(self.journal.read, request.state.user["id"], rid, after)

        @app.get("/app/v1/runs")
        def listing(request: Request, status: str = "all"):
            if status not in ("all", "active"):
                raise HTTPException(400, "Use all or active")
            return self.journal.listing(request.state.user["id"], active=status == "active")

        @app.get("/app/v1/conversations/{cid}/runs")
        def by_conversation(cid: str, request: Request):
            return self.journal.listing(request.state.user["id"], cid)

        @app.get("/app/v1/conversations/{cid}/messages/{rid}")
        def message(cid: str, rid: str, request: Request):
            accounts = self.journal.accounts
            with accounts.lock:
                row = accounts.db.execute("SELECT assistant FROM chat_turns WHERE user_id=? AND cid=? AND run_id=?",
                                          (request.state.user["id"], cid, rid)).fetchone()
            if not row or not row[0]:
                raise HTTPException(404, "Message unavailable")
            return json.loads(row[0])

        @app.get("/app/v1/runs/{rid}")
        async def status(rid: str, request: Request):
            return await lookup(rid, request)

        @app.post("/app/v1/runs/{rid}/pause")
        @app.post("/app/v1/runs/{rid}/cancel")
        async def cancel(rid: str, request: Request):
            info = await lookup(rid, request)
            pause = request.url.path.endswith("/pause")
            if not pause and info["status"] == "waiting_approval":
                await asyncio.to_thread(self.journal.decline, request.state.user["id"], rid)
            if pause and info["status"] not in LIVE:
                raise HTTPException(409, "Run is not active")
            await self.stop(rid, "paused" if pause else "cancelled")
            return await lookup(rid, request)

        @app.get("/app/v1/runs/{rid}/events")
        async def replay(rid: str, request: Request, after: Annotated[int, BeforeValidator(event_cursor)] = 0,
                         last_event_id: str = Header("0")):
            # EventSource reconnects with the original URL and the last ID it received.
            cursor = max(after, event_cursor(last_event_id))
            await lookup(rid, request)
            return self.stream(request.state.user["id"], rid, cursor)

    async def stop(self, rid, target="cancelled"):
        task = self.tasks.get(rid)
        if task:
            if not task.done() and not getattr(task, "cancelling", lambda: False)():
                self.stops[rid] = target
                task.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
            if task.cancelled() and rid in self.finalizers:
                # Cancel before _run was scheduled. The caller expects to
                # observe the terminal status immediately on a healthy DB.
                status, rows, _ = self.finalizers[rid]
                await self._finalize(rid, status, rows)

    async def forget(self, owner):
        """Stops and deletes every run of an account that was deleted."""
        for run in (await asyncio.to_thread(self.journal.listing, owner, active=True))["runs"]:
            await self.stop(run["run_id"])
        await asyncio.to_thread(self.journal.forget, owner)

    def stream(self, owner, rid, after=0, background=None):
        async def follow(cursor):
            changed = asyncio.Event()
            listeners = self._followers.setdefault(rid, {})
            listeners[changed] = None
            try:
                while not self._closing:
                    # Clear before reading so a concurrent commit cannot be lost.
                    notified = listeners[changed]
                    listeners[changed] = None
                    changed.clear()
                    info, rows = await asyncio.to_thread(self.journal.read, owner, rid, cursor)
                    if notified is not None and self.delivery_samples is not None:
                        self.delivery_samples.append(time.monotonic() - notified)
                    for cursor, data in rows:
                        yield f"id: {cursor}\ndata: {data}\n\n"
                    if len(rows) == 128:
                        continue
                    if info["status"] not in LIVE:
                        if cursor < info["sequence"]:
                            end = dict(type="run." + info["status"], timestamp=info.get("ended", info["created"]), **info)
                            yield f"id: {info['sequence']}\n" + sse(event_frame(rid, info["sequence"], end))
                        yield "data: [DONE]\n\n"
                        return
                    try:
                        await asyncio.wait_for(changed.wait(), HEARTBEAT)
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"
            finally:
                del listeners[changed]
                if not listeners:
                    del self._followers[rid]

        return StreamingResponse(follow(after), media_type="text/event-stream",
                                 background=background, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
