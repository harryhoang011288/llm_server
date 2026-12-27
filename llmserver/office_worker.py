"""A private Office executor. The gateway alone authenticates users and publishes files."""

import asyncio
import http.client
import json
import logging
import math
import multiprocessing
import os
import secrets
import select
import socket
import threading
import time

from . import state as shared
from .office_metrics import measure, observe, snapshot
from .raw_files import MAX_FILE_BYTES
from .office_base import OfficeError
from .web_answers import OwnSearch
from .web_index import WebIndex
from .office_mcp import execute, operations

log = logging.getLogger(__name__)
HOST = "127.0.0.1"
MAX_REQUEST = 2 * 1024 * 1024  # includes cached research evidence and expanded chat arguments
MAX_RESPONSE = MAX_FILE_BYTES + 128 * 1024
AT_ONCE = 3  # Office jobs in all worker processes together, about
WAIT = 60    # seconds a job waits for a free place


def _execute(files, body):
    from office_tools._mcp_files import Store
    from .office_verify import Pending

    job = json.loads(body)
    tool = operations()[job["operation"]]
    store = Store(files, job["account"])
    store.cache_tables = True
    if tool.requires == "web":
        shared.SETTINGS.update(brave_api_key=job["search_key"], search_backup=job["search_backup"])
        if job["search_index"] and not shared.OWN_SEARCH:
            shared.OWN_SEARCH = OwnSearch(WebIndex(job["search_index"]))
        store.evidence = job["evidence"]
    # The normal verifier runs before this outer buffer receives any bytes. Only
    # the gateway commits them, under the same quota lock as uploads and deletes.
    pending = Pending(store)
    start = time.perf_counter()
    result = execute(tool, job["arguments"], pending)
    result["_execution_ms"] = (time.perf_counter()-start)*1000
    raw = b""
    if result["success"] and pending.output:
        name, ext, raw = pending.output
        result["attachment"] = [name, ext]
    # One JSON line and optional original binary bytes, without base64 expansion.
    return json.dumps(result, ensure_ascii=False, allow_nan=False).encode() + b"\n" + raw


def _serve(listener, control, token, root, days, most):
    import uvicorn
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Route, Router
    from uvicorn.protocols.http.auto import AutoHTTPProtocol
    from .tool_files import FileStore

    files = FileStore(root, days, purge_on_start=False)
    operations()  # load the registry before signaling readiness
    authorization = ("Bearer " + token).encode()

    slots = threading.BoundedSemaphore(most)

    def execute_job(body):
        with slots:
            return _execute(files, body)

    async def run(request: Request):
        if "origin" in request.headers or not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), authorization):
            return Response(status_code=403)
        size = request.headers.get("content-length", "")
        if not size.isdigit() or len(size) > 8 or int(size) > MAX_REQUEST or "transfer-encoding" in request.headers:
            return Response(status_code=413)
        body = await request.body()
        if len(body) != int(size):
            return Response(status_code=400)
        return Response(await asyncio.to_thread(execute_job, body), media_type="application/octet-stream",
                        headers={"X-Worker-Pid": str(os.getpid())})

    class Protocol(AutoHTTPProtocol):
        def connection_made(self, transport):
            # Send the end of a reply at once. Without this, every step on an open connection waits 40 ms.
            transport.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            super().connection_made(transport)

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            try:
                control.send_bytes(b"ready")
            except OSError:
                self.should_exit = True  # gateway stopped during startup

        async def on_tick(self, counter):
            # A closed control pipe signals shutdown. Windows PeekNamedPipe
            # can raise ERROR_BROKEN_PIPE here instead of reporting readable EOF.
            try:
                closed = control.poll()
            except (EOFError, OSError):
                closed = True
            if closed or not multiprocessing.parent_process().is_alive():
                return True
            return await super().on_tick(counter)

    app = Router([Route("/execute", run, methods=["POST"])], redirect_slashes=False)
    config = uvicorn.Config(app, http=Protocol, proxy_headers=False, access_log=False, log_config=None,
                            timeout_keep_alive=60, lifespan="off", ws="none", timeout_graceful_shutdown=2)
    Server(config).run(sockets=[listener])


class OfficeWorker:
    """One private process, its port and its jobs."""

    def __init__(self, port, files, most=AT_ONCE):
        self.port, self.files = port, files
        self._stop = threading.Event()
        self._first = threading.Event()
        self._thread = threading.Thread(target=self._supervise, name="office-supervisor", daemon=True)
        self._lock = threading.Lock()
        self._capacity = threading.Condition(self._lock)
        self._limit = self._most = most
        self._waiting = 0
        self._ocr_active = 0
        self._idle = []
        self._reused = self._failures = self._healthy = 0
        self._retry_at = 0
        self._target = None
        self._starts = self._completed = self._active = 0

    def start(self):
        """Returns at once: the worker takes about two seconds, and the web page needn't wait for it."""
        self._thread.start()

    def close(self):
        self._stop.set()
        self._thread.join(6)

    def snapshot(self):
        with self._lock:
            starting = self._thread.is_alive() and not self._first.is_set()
            return {"status": "ok" if self._target else "starting" if starting else "unavailable",
                    "ocr_active": self._ocr_active,
                    "timings": snapshot(), "reused": self._reused, "limit": self._limit,
                    "circuit_open": time.monotonic() < self._retry_at,
                    "port": self.port, "pid": self._target[0] if self._target else None,
                    "restarts": max(0, self._starts - 1), "active": self._active, "completed": self._completed}

    def _supervise(self):
        delay = 1
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._run_once()
            except Exception as exc:
                log.error("Office worker on %s:%s unavailable (%s)", HOST, self.port, type(exc).__name__)
            self._first.set()
            if self._stop.wait(delay):
                break
            delay = 1 if time.monotonic() - started > 60 else min(delay * 2, 30)

    def _run_once(self):
        ctx = multiprocessing.get_context("spawn")
        token = secrets.token_urlsafe(32)
        parent, child = ctx.Pipe()
        # Retain the binding until the last connection attempt. A foreign listener
        # can never receive a job or the secret, even during crash recovery.
        with parent, child, socket.socket() as listener:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((HOST, self.port))
            self.port = listener.getsockname()[1]
            proc = ctx.Process(target=_serve, name="office-worker", daemon=True,
                               args=(listener, child, token, self.files.root, self.files.keep / 86400, self._most))
            proc.start()
            child.close()
            try:
                deadline = time.monotonic() + 18
                while not self._stop.is_set() and not parent.poll(0.1):
                    if not proc.is_alive() or time.monotonic() > deadline:
                        raise TimeoutError("Worker startup failed")
                if self._stop.is_set() or parent.recv_bytes() != b"ready":
                    return
                with self._lock:
                    self._target = (proc.pid, token)
                    self._failures = self._retry_at = 0
                    self._starts += 1
                self._first.set()
                log.info("Office worker ready on %s:%d (pid %s)", HOST, self.port, proc.pid)
                while proc.is_alive() and not self._stop.wait(0.25):
                    pass
                if not self._stop.is_set():
                    log.warning("Office worker exited (%s). Restarting.", proc.exitcode)
            finally:
                with self._lock:
                    self._target = None
                    for _, conn in self._idle:
                        conn.close()
                    self._idle.clear()
                    self._capacity.notify_all()
                parent.close()  # the child observes EOF, including on an unexpected parent exit
                proc.join(3)
                if proc.is_alive():
                    proc.kill()
                    proc.join(1)
                proc.close()

    def call(self, op, arguments, store):
        job = dict(operation=op, arguments=arguments, account=store.user)
        if operations()[op].requires == "web":
            job.update(evidence=getattr(store, "evidence", {}), search_key=shared.SETTINGS.get("brave_api_key", ""),
                       search_backup=shared.SETTINGS.get("search_backup", True),
                       search_index=shared.OWN_SEARCH.index.folder if shared.OWN_SEARCH else "")
        try:
            body = json.dumps(job, ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, TypeError, RecursionError) as exc:
            raise OfficeError("INVALID_ARGUMENT", "Invalid Office arguments.") from exc
        if len(body) > MAX_REQUEST:
            raise OfficeError("INVALID_ARGUMENT", "Office arguments exceed the worker request limit.")
        ocr = op == "pdf_ocr"
        if self._thread.is_alive():
            self._first.wait(20)  # a request right after the server started: the worker is on its way

        def available():
            return not self._target or (self._active < self._limit and not (ocr and self._ocr_active))

        cancel = getattr(store, "cancel", None)
        end = time.monotonic() + WAIT
        with measure("worker_queue"), self._capacity:
            self._waiting += 1
            try:
                while not self._capacity.wait_for(available, .1 if cancel else WAIT):
                    if cancel and cancel.is_set():
                        raise OfficeError("CANCELLED", "Stopped before it started.")
                    if time.monotonic() >= end:
                        raise OfficeError("WORKER_BUSY", "The Office worker is busy. Try again shortly.")
            finally:
                self._waiting -= 1
            target = self._target
            if not target or time.monotonic() < self._retry_at:
                raise OfficeError("WORKER_UNAVAILABLE", "Office worker unavailable.")
            self._active += 1
            self._ocr_active += int(ocr)
        try:
            with measure("worker_round_trip"):
                result, raw = self._request(body, target, op)
            with self._lock:
                self._completed += 1
                if self._target == target:
                    self._healthy += 1
                    self._failures = 0
                    if self._healthy >= 8:
                        self._limit = min(self._most, self._limit + 1)
                        self._healthy = 0
            if "attachment" in result:
                name, ext = result.pop("attachment")
                try:
                    with measure("file_publish"):
                        result["data"].update(store.save(name, ext, raw))
                except OSError as exc:
                    raise OfficeError("SAVE_FAILED", "Check file storage and available space.") from exc
            return result
        finally:
            with self._capacity:
                self._active -= 1
                self._ocr_active -= int(ocr)
                self._capacity.notify_all()

    def _connection(self):
        while self._idle:
            last, conn = self._idle.pop()
            if time.monotonic() - last < 45 and conn.sock and not select.select([conn.sock], [], [], 0)[0]:
                self._reused += 1
                return conn
            conn.close()
        conn = http.client.HTTPConnection(HOST, self.port, timeout=2)
        conn.auto_open = False  # never reconnect outside the binding lock
        conn.connect()
        return conn

    def _request(self, body, target, op):
        conn = None
        try:
            with measure("worker_connect"), self._lock:
                if self._target != target or self._stop.is_set():
                    raise ConnectionError()
                pid, token = target
                conn = self._connection()
            timeout = 10 if op in ("file_list", "file_search", "file_read_text") else 120
            conn.sock.settimeout(timeout)
            conn.request("POST", "/execute", body, {"Authorization": "Bearer " + token,
                                                   "Content-Type": "application/json"})
            response = conn.getresponse()
            if (response.status != 200 or response.getheader("X-Worker-Pid") != str(pid)
                    or response.length is None or response.length > MAX_RESPONSE):
                raise ConnectionError()
            header, sep, raw = response.read().partition(b"\n")
            result = json.loads(header)
            if (not sep or not isinstance(result, dict) or type(result.get("success")) is not bool
                    or bool(raw) != ("attachment" in result) or len(raw) > MAX_FILE_BYTES):
                raise ConnectionError()
            observe("worker_execution", result.pop("_execution_ms"))
            with self._lock:
                if self._target == target and conn.sock and not response.will_close:
                    self._idle.append((time.monotonic(), conn))
                    conn = None
            return result, raw
        except (OSError, http.client.HTTPException, ValueError, KeyError) as exc:
            # Transport errors reduce admission. Never replay a submitted job.
            with self._lock:
                if target == self._target:
                    self._healthy = 0
                    self._limit = max(1, self._limit - 1)
                    self._failures += 1
                    if self._failures >= 3:
                        self._retry_at = time.monotonic() + 5
            raise OfficeError("WORKER_UNAVAILABLE", "Office worker unavailable. No result was saved.") from exc
        finally:
            if conn:
                conn.close()


class OfficePool:
    """The Office workers of a server. Their work is plain Python, and one process has only one processor for that: jobs
    at the same time slowed each other down. The others start once the first one runs, and never without it."""

    def __init__(self, port, files, count=None):
        count = count or max(1, min(AT_ONCE, (os.cpu_count() or 1) // 2))
        most = math.ceil(AT_ONCE / count)
        self.workers = [OfficeWorker(0 if i else port, files, most) for i in range(count)]
        self._helper = threading.Thread(target=self._start_others, name="office-start", daemon=True)

    def _start_others(self):
        first = self.workers[0]
        first._first.wait()
        if first._target:
            for worker in self.workers[1:]:
                if not worker._stop.is_set():
                    worker.start()

    def start(self):
        self.workers[0].start()
        self._helper.start()

    def close(self):
        for worker in self.workers:
            worker._stop.set()
        self._helper.join(1)
        for worker in self.workers:
            if worker._thread.is_alive():
                worker.close()

    def call(self, op, arguments, store):
        ready = [w for w in self.workers if w._target and time.monotonic() >= w._retry_at]
        if op == "pdf_ocr" or not ready:  # reading scans needs much memory: one at a time
            return self.workers[0].call(op, arguments, store)
        return min(ready, key=lambda w: w._active + w._waiting).call(op, arguments, store)

    def snapshot(self):
        first, *others = (w.snapshot() for w in self.workers)
        for other in others:
            for key in ("ocr_active", "reused", "restarts", "active", "completed"):
                first[key] += other[key]
        first["limit"] += sum(o["limit"] for o in others if o["pid"])
        return {**first, "processes": sum(bool(w["pid"]) for w in (first, *others))}
