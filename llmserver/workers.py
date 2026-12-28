"""Bounded gateway work. Each parser or installed plugin gets a fresh interpreter."""
import asyncio
from collections import deque
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

from .extract import FileError, NoImageText, NoPdfText
from .raw_files import MAX_FILE_BYTES, MAX_FILE_MB
from .paths import HERE

MEMORY = 1536 * 1024 * 1024
# lookup: web searches, passages: knowledge base searches (much shorter, so they don't wait behind the web),
# database: questions to the SQL Server, which gets at most 4 at once
# web: PDFs that a web search or the crawler found
_LIMITS = {"document": 2, "web": 2, "plugin": 2, "lookup": 4, "passages": 4, "builtin": 4, "database": 4}
_lock = threading.Lock()
_counts = {name: dict(limit=n, active=0, completed=0, failed=0, timed_out=0, cancelled=0, rejected=0,
                      waiting=0, queued=0, waiting_bytes=0)
           for name, n in _LIMITS.items()}
_live = set()
_available = threading.Condition(_lock)
_lines = {name: deque() for name in _LIMITS}  # who waits for a place, the first one first
DOCUMENT_WAIT = 60.0
DOCUMENT_QUEUE = 16
DOCUMENT_BYTES = 256 << 20
TOOL_WAIT = 30.0
TOOL_QUEUE = 32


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


def _wait(name, stop, cancel, size):
    """Called with _lock held. Bound queued processes, memory and wait time."""
    stats, line, document = _counts[name], _lines[name], name == "document"
    if len(line) >= (DOCUMENT_QUEUE if document else TOOL_QUEUE) or stats["waiting_bytes"] + size > DOCUMENT_BYTES:
        stats["rejected"] += 1
        raise WorkerBusy(f"{name.capitalize()} queue full. Try again shortly.")
    deadline = time.monotonic() + (DOCUMENT_WAIT if document else TOOL_WAIT)
    line.append(stop)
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
                raise WorkerBusy(f"{name.capitalize()} queue timed out. Try again shortly.")
            if line[0] is stop and stats["active"] < stats["limit"]:
                return
            _available.wait(min(remaining, .1))
    finally:
        line.remove(stop)
        _live.discard(stop)
        stats["waiting"] -= 1
        stats["waiting_bytes"] -= size
        _available.notify_all()


@contextmanager
def capacity(name, cancel=None, size=0):
    """A place for one job of this kind. With a cancel event it waits its turn; without one, a busy moment is an
    error at once."""
    stats = _counts[name]
    stop = threading.Event()
    with _lock:
        if stats["active"] >= stats["limit"] or _lines[name]:
            if cancel is not None:
                _wait(name, stop, cancel, size)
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
            _available.notify_all()


def apart(name, cancel, fn, *args, timeout=None):
    """fn(*args) in a thread of its own, in a place of this kind. When the chat is stopped or the time is up, its
    thread goes on at once. The place is free again only when the job has really ended."""
    result, done, gone = {}, threading.Event(), threading.Event()

    def run():
        try:
            with capacity(name, gone):
                result["value"] = fn(*args)
        except BaseException as exc:
            result["error"] = exc
        finally:
            done.set()

    end = time.monotonic() + (math.inf if timeout is None else timeout)
    threading.Thread(target=run, daemon=True, name=f"{name}-job").start()
    while not done.wait(max(0, min(.05, end - time.monotonic()))):
        if cancel is not None and cancel.is_set():
            gone.set()
            raise Cancelled("Worker cancelled")
        if time.monotonic() >= end:
            gone.set()
            raise TimeoutError(f"no answer within {timeout:g} s")
    if "error" in result:
        raise result["error"]
    return result["value"]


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


def document(filename, data, cancel=None, *, index=False, read=None, picture=None):
    """The text of a file. index: its passages and the pages that are scans (see passages.index).
    picture: this page as a JPEG in base64."""
    if len(data) > MAX_FILE_BYTES:
        raise FileError(f"File is larger than {MAX_FILE_MB} MB")
    try:
        return run_job("document", dict(filename=filename, index=index, read=read, picture=picture), 60, cancel, data)
    except (WorkerBusy, Cancelled):
        raise
    except (RuntimeError, ValueError, OSError) as exc:
        raise FileError(str(exc)) from exc


def web_pdf(data, timeout=20):
    """[title, text of the first pages] of a PDF from the web. Raises FileError."""
    try:
        return run_job("web", {"web_pdf": True}, timeout, threading.Event(), data)
    except (RuntimeError, ValueError, OSError) as exc:
        raise FileError(str(exc)) from exc


async def cancellable(fn, *args):
    cancel = threading.Event()
    try:
        return await asyncio.to_thread(fn, *args, cancel)
    finally:
        cancel.set()
