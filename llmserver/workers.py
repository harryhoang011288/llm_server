"""Bounded gateway work. Each parser or installed plugin gets a fresh interpreter."""
import asyncio
from collections import deque
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

from .extract import FileError, MAX_FILE_BYTES, NoImageText, NoPdfText
from .paths import HERE

MEMORY = 1536 * 1024 * 1024
_LIMITS = {"document": 2, "plugin": 2, "lookup": 4, "builtin": 4}
_lock = threading.Lock()
_counts = {name: dict(limit=n, active=0, completed=0, failed=0, timed_out=0, cancelled=0, rejected=0)
           for name, n in _LIMITS.items()}
_live = set()
_available = threading.Condition(_lock)
_documents = deque()
_counts["document"].update(waiting=0, queued=0, waiting_bytes=0)
DOCUMENT_WAIT = 5.0
DOCUMENT_QUEUE = 4
DOCUMENT_BYTES = 64 << 20


class WorkerBusy(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


def snapshot():
    with _lock:
        return {name: dict(counts) for name, counts in _counts.items()}


def shutdown():
    with _lock:
        for event in _live:
            event.set()
        _available.notify_all()


def _wait_document(stats, stop, cancel, size):
    """Called with _lock held. Bound queued processes, memory and wait time."""
    if len(_documents) >= DOCUMENT_QUEUE or stats["waiting_bytes"] + size > DOCUMENT_BYTES:
        stats["rejected"] += 1
        raise WorkerBusy("Document queue full. Try again shortly.")
    deadline = time.monotonic() + DOCUMENT_WAIT
    _documents.append(stop)
    _live.add(stop)
    stats["queued"] += 1
    stats["waiting"] += 1
    stats["waiting_bytes"] += size
    try:
        while True:
            if stop.is_set() or cancel.is_set():
                stats["cancelled"] += 1
                raise Cancelled("Worker cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stats["rejected"] += 1
                raise WorkerBusy("Document queue timed out. Try again shortly.")
            if _documents[0] is stop and stats["active"] < stats["limit"]:
                return
            _available.wait(min(remaining, .1))
    finally:
        _documents.remove(stop)
        _live.discard(stop)
        stats["waiting"] -= 1
        stats["waiting_bytes"] -= size
        _available.notify_all()


@contextmanager
def capacity(name, cancel=None, size=0):
    stats = _counts[name]
    stop = threading.Event()
    with _lock:
        if stats["active"] >= stats["limit"] or (name == "document" and _documents):
            if name == "document" and cancel is not None:
                _wait_document(stats, stop, cancel, size)
            else:
                stats["rejected"] += 1
                raise WorkerBusy(f"No free {name} worker. Try again shortly.")
        stats["active"] += 1
        _live.add(stop)
    outcome = "failed"
    try:
        yield stop
        outcome = "completed"
    except TimeoutError:
        outcome = "timed_out"
        raise
    except Cancelled:
        outcome = "cancelled"
        raise
    finally:
        with _lock:
            stats["active"] -= 1
            stats[outcome] += 1
            _live.discard(stop)
            if name == "document":
                _available.notify_all()


def lookup(fn, *args):
    with capacity("lookup"):
        return fn(*args)


def _execute(folder, timeout, stop, cancel):
    # Files avoid unbounded pipes and allow arbitrary plugin stdout. The child
    # waits for the start byte until the Windows job limits have been applied.
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen([sys.executable, "-m", "llmserver.worker_job", str(folder)],
                            cwd=HERE, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=os.name == "posix", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
    job = None
    try:
        if os.name == "nt":
            from .backends import _windows_job
            api, job = _windows_job(MEMORY)
            if not api.AssignProcessToJobObject(job, int(proc._handle)):
                raise RuntimeError("Cannot apply worker limits")
        proc.stdin.write(b"1")
        proc.stdin.close()
        while proc.poll() is None:
            if stop.is_set() or cancel is not None and cancel.is_set():
                raise Cancelled("Worker cancelled")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"no answer within {timeout:g} s")
            stop.wait(0.025)
        if proc.returncode:
            raise RuntimeError("Worker exited without a result")
    finally:
        proc.stdin.close()
        if job:
            api.CloseHandle(job)
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif proc.poll() is None:
            proc.kill()
        proc.wait()


def run_job(name, request, timeout, cancel=None, data=None, ctx=None):
    with capacity(name, cancel, len(data or b"")) as stop, TemporaryDirectory(prefix="llm-job-") as tmp:
        folder = Path(tmp)
        (folder / "request").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        if data is not None:
            (folder / "input").write_bytes(data)
        _execute(folder, timeout, stop, cancel)
        result = folder / "response"
        if result.stat().st_size > (64 << 20 if name == "document" else 2 << 20):
            raise ValueError("Worker result too large")
        reply = json.loads(result.read_bytes())
        if "error" in reply:
            error = NoPdfText if reply.get("ocr") else NoImageText if reply.get("image_ocr") else ValueError
            raise error(reply["error"])
        if cancel is not None and cancel.is_set():
            raise Cancelled("Worker cancelled")
        value = reply["value"]
        # Only the gateway publishes downloads, under the account's quota lock.
        if ctx is not None:
            for index, file in enumerate(reply["files"]):
                raw = (folder / str(index)).read_bytes()
                meta = ctx.save_file(file["name"], raw, file["mime"], preserve_existing=file["preserve"])
                value = value.replace(file["id"], meta["id"])
        return value


def document(filename, data, cancel=None, *, index=False):
    if len(data) > MAX_FILE_BYTES:
        raise FileError("File is larger than 30 MB")
    try:
        return run_job("document", dict(filename=filename, index=index), 60, cancel, data)
    except (WorkerBusy, Cancelled):
        raise
    except (RuntimeError, ValueError, OSError) as exc:
        raise FileError(str(exc)) from exc


async def cancellable(fn, *args):
    cancel = threading.Event()
    try:
        return await asyncio.to_thread(fn, *args, cancel)
    finally:
        cancel.set()
