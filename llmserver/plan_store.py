"""Restart-safe plan checkpoints. Only the worker can create or reuse evidence."""
from contextlib import contextmanager
from .office_metrics import measure
from dataclasses import asdict
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid

from . import state as shared
from .chat_tools import LOOKUPS, about, reads
from .plan_execution import LOCAL, Step, level, subject
from .tool_contract import ToolProtocolError


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class PlanStore:
    def __init__(self, stats_path):
        self.path = os.path.join(os.path.dirname(stats_path), "plan-checkpoints.db")
        self.lock = threading.Lock()
        self.active = set()
        self._io = threading.Lock()
        self._db = None
        self._cleanup = 0

    def close(self):
        with self._io:
            if self._db is not None:
                self._db.close()
                self._db = None

    @contextmanager
    def hold(self, token):
        with self.lock:
            if token in self.active:
                raise ToolProtocolError("Plan still stopping. Resume again in a moment.")
            self.active.add(token)
        try:
            yield
        finally:
            with self.lock:
                self.active.discard(token)

    @contextmanager
    def connection(self):
        # Serialize access to one connection. Each save remains a durable transaction.
        with measure("checkpoint_io"), self._io:
            if self._db is None:
                db = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
                try:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("PRAGMA synchronous=FULL")
                    db.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, owner TEXT, ts REAL, data TEXT)")
                    db.execute("CREATE INDEX IF NOT EXISTS plans_owner ON plans(owner, ts DESC)")
                except Exception:
                    db.close()
                    raise
                self._db = db
            with self._db as db:
                if time.monotonic() >= self._cleanup:
                    db.execute("DELETE FROM plans WHERE ts < ?", (time.time() - 86400,))
                    self._cleanup = time.monotonic() + 300
                yield db

    def save(self, token, owner, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(body.encode()) > 524288:
            raise ToolProtocolError("Plan results exceed the checkpoint limit.")
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO plans VALUES (?,?,?,?)", (token, owner, time.time(), body))
            db.execute("DELETE FROM plans WHERE id IN (SELECT id FROM plans WHERE owner=? "
                       "ORDER BY ts DESC LIMIT -1 OFFSET 32)", (owner,))

    def forget(self, owner):
        """Deletes every plan of an account that was deleted."""
        with self.connection() as db:
            db.execute("DELETE FROM plans WHERE owner=?", (owner,))

    def read(self, token, owner):
        with self.connection() as db:
            row = db.execute("SELECT data FROM plans WHERE id=? AND owner=? AND ts>=?",
                             (token, owner, time.time() - 86400)).fetchone()
        if not row:
            raise ToolProtocolError("Plan expired or unavailable. Start a new request.")
        return json.loads(row[0])


class Checkpoint:
    def __init__(self, store, owner, messages, files, collections, resume=None):
        self.store, self.owner = store, str(owner)
        self.resume = resume or {}
        self.token = self.resume.get("id") or uuid.uuid4().hex
        self.scope = fingerprint([messages, sorted(files), sorted(collections)])
        self.records = {}
        self.locked = set()
        self.cancelled = set()
        self.graph = None
        self.bullets = 0

    def save(self):
        self.store.save(self.token, self.owner, dict(scope=self.scope, bullets=self.bullets, dependency=self.graph.dependency,
                        steps=[asdict(s) for s in self.graph.steps], locked=sorted(self.locked),
                        cancelled=sorted(self.cancelled), records=self.records))

    def begin(self, step, safe):
        if not safe:
            # Persist BEFORE dispatch. Even a hard restart cannot silently repeat
            # a write whose result may never have reached the browser.
            if step.id in self.locked:
                raise ToolProtocolError("This action may already have run. Check the output first.")
            self.locked.add(step.id)
            self.save()

    def result(self, step, event, content, *, office_data=None):
        if step.state in ("done", "partial"):
            ts = time.time()
            if step.coverage and (prior := self.records.get(step.id)):
                ts = prior["ts"]  # continuing a read cannot refresh the oldest evidence
                event = {**event, "results": (prior["event"]["results"] + event["results"])[-8:]}
                content = prior["text"][:3000] + "\n" + str(content)
            self.records[step.id] = dict(event=event, text=str(content)[:6000], ts=ts)
            if office_data is not None:  # bounded, structured inputs for a later Office step
                self.records[step.id]["office_data"] = office_data
        self.save()

    def available(self, step):
        return (step.id not in self.locked and step.id not in self.cancelled and step.state != "done")

    def restore(self, graph, offered):
        self.graph = graph
        data = self.store.read(self.token, self.owner)
        if data["scope"] != self.scope:
            raise ToolProtocolError("The request, files or document access changed. Start a new plan.")
        self.bullets = data.get("bullets", 0)
        self.records = data["records"]
        self.locked, self.cancelled = set(data["locked"]), set(data["cancelled"])
        graph.dependency = tuple(data["dependency"]) if data.get("dependency") else None
        graph.steps = [Step(**row) for row in data["steps"]]
        graph.serial = max(int(s.id) for s in graph.steps)
        if any(s.tool not in LOCAL and s.tool not in offered for s in graph.steps):
            raise ToolProtocolError("A planned tool is no longer available. Check permissions.")
        invalid = set()
        if self.resume.get("action") == "cancel":
            selected = next((s for s in graph.steps if s.id == self.resume.get("step")), None)
            if not selected:
                raise ToolProtocolError("That step is no longer available.")
            if selected.tool in LOCAL:
                raise ToolProtocolError("Cancel the reply to stop the final answer or verification.")
            self.cancelled.add(selected.id)
            invalid.add(selected.id)
        for s in graph.steps:
            if s.id in self.records:
                if s.tool in LOOKUPS and not s.subject:  # checkpoints saved before lookup keys
                    s.subject = subject(self.records[s.id]["event"].get("query", ""))
                if not self.fresh(s):
                    invalid.add(s.id)
            if s.tool in ("answer", "verify"):
                invalid.add(s.id)
        # A two-query web lookup shares one evidence record. Expiration or
        # cancelling either half invalidates both before checking dependents.
        for key, record in self.records.items():
            sibling = record["event"].get("also_completed")
            if sibling and (key in invalid or sibling in invalid):
                invalid.update((key, sibling))
        for s in sorted(graph.steps, key=lambda x: level(x.tool)):
            if any(p.id in invalid for p in graph.prerequisites(s.tool)):
                invalid.add(s.id)
            if s.id not in invalid and s.coverage and s.id in self.records and s.state != "done":
                s.state = "pending"
                continue
            if s.id in invalid or s.state != "done":
                self.records.pop(s.id, None)
                s.coverage = None
                if s.id in self.cancelled:
                    s.state = "skipped"
                elif s.id in self.locked:
                    s.state = "insufficient"
                elif s.tool == "prepare":
                    s.state = "done"
                else:
                    s.state = "pending"
                    s.attempts = 0
        return [f"[{s.tool}] {s.label}" for s in graph.steps if s.state == "pending"]

    def fresh(self, step):
        record = self.records[step.id]
        tool = about(step.tool)
        if not tool.reuse or time.time() - record["ts"] > tool.reuse:
            return False
        if tool.kind == "docs":
            if not shared.KB:
                return False
            for source in record["event"].get("results", []):
                try:
                    path, _ = shared.KB.doc_file(source["url"].split("#")[0].rsplit("/", 1)[-1])
                    if os.path.getmtime(path) > record["ts"]:
                        return False
                except (ValueError, OSError):
                    return False
        for f in record["event"].get("files", []):
            if not shared.FILES or not shared.FILES.get(self.owner, f["id"]):
                return False
        # Workbook IDs are immutable and part of the Office request scope.
        if step.tool == "excel_inspect" and "office_data" in record:
            return True
        return reads(step.tool) or bool(record["event"].get("files"))
