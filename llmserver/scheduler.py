"""Scheduler: parallel reply slots and the waiting queue."""

import asyncio
import threading
import time
from collections import deque
from contextlib import aclosing, asynccontextmanager
from typing import List

from .backends import Backend
from . import tuning
from .monitoring import Measurements
from .tool_loop import stream_with_tools


_END = object()
_BUFFER_SIZE = 64


class QueueFull(Exception):
    pass


class Scheduler:
    """Lets requests take turns on the model, with a cap on how many may wait."""

    def __init__(self, backend: Backend, max_queue: int, parallel: int = 1):
        self.backend = backend
        self.max_queue = max_queue
        self.active = 0
        self.served = 0
        self.metrics = Measurements()
        self._queue = deque()
        self._streams = set()
        self._positions = {}
        self._expired = False
        self.on_idle = self._idle_timer = None
        self.resize(parallel)

    @property
    def waiting(self):
        return len(self._queue)

    def resize(self, parallel: int):
        """Change the configured engine size while idle."""
        self.parallel = max(1, parallel)
        self.limit = self.parallel

    def set_limit(self, limit):
        self.limit = max(1, min(self.parallel, limit))
        self._wake()

    def _wake(self):
        if self._queue and self.active < self.limit:
            self._queue[0].set()

    def _advance(self):
        self._wake()
        # Only web clients that opted in need updates when the queue moves.
        if self._positions:
            for number, event in enumerate(self._queue, 1):
                if event in self._positions and self._positions[event] != number:
                    self._positions[event] = number
                    event.set()

    def defer_idle(self, delay):
        if self._idle_timer:
            self._idle_timer.cancel()
        self._idle_timer = asyncio.get_running_loop().call_later(delay, self.on_idle)

    def expire(self):
        """End stalled work after the drain period, before Uvicorn cancels connections."""
        self._expired = True
        if self._idle_timer:
            self._idle_timer.cancel()
        for ready in self._queue:
            ready.set()
        for q in self._streams:
            q.put_nowait(RuntimeError("Server shutting down"))

    def check_capacity(self):
        if self._expired or getattr(self.backend, "configuring", False):
            raise QueueFull()
        if (self.active >= self.limit or self.waiting) and self.waiting >= self.max_queue:
            self.metrics.counts["rejected"] += 1
            raise QueueFull()

    async def stream(self, messages: List[dict], **opts):
        """Async generator of text pieces; waits for its turn first."""
        queued_at = time.monotonic()
        async with self.slot(), aclosing(self.generate(messages, opts, queued_at)) as pieces:
            async for piece in pieces:
                yield piece

    @asynccontextmanager
    async def slot(self, on_queue=None):
        """Admission and waiter registration run on one event loop without a yield."""
        self.check_capacity()
        if self._idle_timer:
            self._idle_timer.cancel()
            self._idle_timer = None
        start = time.monotonic()
        if self.active >= self.limit or self.waiting:
            ready = asyncio.Event()
            self._queue.append(ready)
            if on_queue:
                self._positions[ready] = len(self._queue)
            position = None
            try:
                while not self._expired and (self._queue[0] is not ready or self.active >= self.limit):
                    ready.clear()
                    if on_queue:
                        current = self._positions[ready]
                        if current != position:
                            await on_queue(current)
                            position = current
                    await ready.wait()
                if self._expired:
                    raise QueueFull()
            except BaseException:
                self.metrics.counts["cancelled"] += 1
                raise
            finally:
                self._positions.pop(ready, None)
                self._queue.remove(ready)
                self._advance()
        self.active += 1
        # Settings are applied from another thread. Recheck after claiming the slot.
        if getattr(self.backend, "configuring", False):
            self.active -= 1
            self._wake()
            raise QueueFull()
        self._wake()
        self.metrics.samples["queue_seconds"].append(time.monotonic() - start)
        try:
            yield
        finally:
            self.active -= 1
            self.served += 1
            self._wake()
            if (self.on_idle and not self.active and not self.waiting and not self._expired
                    and getattr(getattr(self.backend, "args", None), "adaptive_draft", False)):
                self.defer_idle(tuning.IDLE_SECONDS)

    async def generate(self, messages, opts, queued_at=None):
        """Runs the blocking backend in a thread and relays its output."""
        if self._expired:
            raise RuntimeError("Server shutting down")
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        cancel = threading.Event()

        tool_opts = {k: opts.pop(k, None) for k in ("web", "kb_collections", "server_tools", "client_tools",
                                                    "tool_choice", "parallel_tool_calls", "tool_ctx", "kb_min_similarity", "office")}
        uses_tools = opts.get("task_plan") or any(
            tool_opts[k] for k in ("web", "kb_collections", "server_tools", "client_tools", "office"))

        # Reserve space before scheduling a callback, so pending callbacks are bounded too.
        space = threading.Semaphore(_BUFFER_SIZE)

        def send(item):
            space.acquire()
            if cancel.is_set():
                return False
            loop.call_soon_threadsafe(q.put_nowait, item)
            return True

        def worker():
            try:
                gen = (stream_with_tools(self.backend, messages, cancel, **tool_opts, **opts) if uses_tools
                       else self.backend.stream(messages, cancel, **opts))
                for piece in gen:
                    if not send(piece):
                        return
            except Exception as e:  # pass errors to the request
                send(e)
            finally:
                if not cancel.is_set():
                    send(_END)

        t = threading.Thread(target=worker, daemon=True)
        started = time.monotonic()
        first = True
        outcome = "cancelled"
        t.start()
        self._streams.add(q)
        try:
            while True:
                item = await q.get()
                space.release()
                if item is _END:
                    outcome = "completed"
                    break
                if isinstance(item, Exception):
                    if not self._expired:
                        outcome = "timed_out" if isinstance(item, TimeoutError) else "failed"
                    raise item
                if isinstance(item, dict):
                    self.metrics.output(item)
                if first and isinstance(item, str) and item:
                    now = time.monotonic()
                    self.metrics.samples["first_output_seconds"].append(now - started)
                    if queued_at is not None:
                        self.metrics.samples["ttft_seconds"].append(now - queued_at)
                    first = False
                yield item
        finally:
            self._streams.discard(q)
            self.metrics.counts[outcome] += 1
            if outcome == "completed":
                self.metrics.samples["generation_seconds"].append(time.monotonic() - started)
            cancel.set()  # client left or finished: stop generating
            space.release()  # wake a producer blocked by a full buffer
            await asyncio.to_thread(t.join, 0.5 if self._expired else None)
