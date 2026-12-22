"""Scheduler: parallel reply slots and the waiting queue."""

import asyncio
import threading
import time
from collections import deque
from contextlib import aclosing, asynccontextmanager
from typing import List

from .admission import Rotation, Ticket, estimate_tokens
from .ollama import ThinkSplitter
from .backends import Backend
from . import tuning
from .monitoring import Measurements
from .tool_loop import stream_with_tools


_END = object()
_RELEASE = object()
_BUFFER_SIZE = 64


class QueueFull(Exception):
    pass


class _Rounds:
    """Worker-side proxy. Only the event loop mutates permit counts.

    A request arrives with its first permit. Hand it back between model calls,
    including while Office or a web search owns the workflow. Control messages
    share the bounded stream so disconnect and backpressure apply to them too.
    """
    def __init__(self, backend, send, quota=None):
        self.quota = quota
        self.backend = backend
        self.send = send
        self.held = True

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def release(self):
        if self.held:
            self.held = False
            self.send(_RELEASE)

    def stream(self, messages, cancel, **opts):
        if not self.held:
            grant = threading.Event()
            if not self.send((grant, estimate_tokens(messages, opts))):
                return
            while not grant.wait(0.05):
                if cancel.is_set():
                    return
            self.held = True
        try:
            if not cancel.is_set():
                if self.quota:
                    yield from self.quota.stream(self.backend, messages, cancel, **opts)
                else:
                    yield from self.backend.stream(messages, cancel, **opts)
        finally:
            self.release()


class Scheduler:
    """Lets requests take turns on the model, with a cap on how many may wait."""

    def __init__(self, backend: Backend, max_queue: int, parallel: int = 1):
        self.backend = backend
        self.max_queue = max_queue
        self.active = 0
        self.parked = 0
        self._returning = deque()
        self.rotation = Rotation()
        self.reserved = 0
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

    @property
    def occupied(self):
        return self.active - self.parked

    @property
    def capacity(self):
        return getattr(self.backend, "ctx", None) or 0

    def _fits(self, ticket):
        return self.occupied < self.limit and (not self.capacity or
                self.reserved + min(ticket.tokens, self.capacity) <= self.capacity)

    def _order(self):
        # A returning round already has a workflow thread. At the thread cap,
        # only those rounds can progress, regardless of age or priority.
        candidates = list(self._returning)
        if self.active < self.parallel + 4:
            candidates.extend(self._queue)
        now = time.monotonic()
        return sorted(candidates, key=lambda t: self.rotation.rank(t, now))

    def _wake(self):
        order = self._order()
        # Drain capacity for the winner instead of starving long prompts with
        # a succession of smaller ones that happen to fit.
        if order and self._fits(order[0]):
            order[0].ready.set()
        if self._positions:
            for number, ticket in enumerate(order if self.active < self.parallel + 4 else self._queue, 1):
                if ticket in self._positions and self._positions[ticket] != number:
                    self._positions[ticket] = number
                    ticket.ready.set()

    def defer_idle(self, delay):
        if self._idle_timer:
            self._idle_timer.cancel()
        self._idle_timer = asyncio.get_running_loop().call_later(delay, self.on_idle)

    def expire(self):
        """End stalled work after the drain period, before Uvicorn cancels connections."""
        self._expired = True
        if self._idle_timer:
            self._idle_timer.cancel()
        for ticket in (*self._returning, *self._queue):
            ticket.ready.set()
        for q in self._streams:
            q.put_nowait(RuntimeError("Server shutting down"))

    def check_capacity(self, ticket):
        if self._expired or getattr(self.backend, "configuring", False):
            raise QueueFull()
        available = self._fits(ticket) and not self._returning and self.active < self.parallel + 4
        if ((not available or self.waiting) and self.waiting >= self.max_queue
                or self.active + self.waiting >= self.parallel + self.max_queue):
            self.metrics.counts["rejected"] += 1
            raise QueueFull()

    async def stream(self, messages: List[dict], **opts):
        """Async generator of text pieces; waits for its turn first."""
        ticket = Ticket(tokens=estimate_tokens(messages, opts))
        async with self.slot(ticket=ticket), aclosing(self.generate(messages, opts, ticket.since, ticket)) as pieces:
            async for piece in pieces:
                yield piece

    def _release(self, ticket):
        self.reserved -= ticket.held
        ticket.held = None
        self.parked += 1
        self._wake()

    async def _claim(self, ticket, returning=False, notify=None):
        queue = self._returning if returning else self._queue
        queue.append(ticket)
        if notify:
            self._positions[ticket] = len(queue)
        self._wake()
        position = None
        try:
            while not self._expired:
                ticket.ready.clear()
                order = self._order()
                if order and order[0] is ticket and self._fits(ticket):
                    if not returning:
                        self.active += 1
                        if getattr(self.backend, "configuring", False):
                            self.active -= 1
                            raise QueueFull()
                    else:
                        self.parked -= 1
                    ticket.held = min(ticket.tokens, self.capacity)
                    self.reserved += ticket.held
                    self.rotation.grant(ticket)
                    elapsed = time.monotonic() - ticket.since
                    self.metrics.samples[ticket.workload + "_queue_seconds"].append(elapsed)
                    if not returning:
                        self.metrics.samples["queue_seconds"].append(elapsed)
                    return
                # An age boundary may change the winner between wake and claim.
                if order and self._fits(order[0]):
                    order[0].ready.set()
                if notify and position != self._positions[ticket]:
                    position = self._positions[ticket]
                    await notify(position)
                await ticket.ready.wait()
            if returning:
                raise RuntimeError("Server shutting down")
            raise QueueFull()
        except BaseException:
            if not returning:
                self.metrics.counts["cancelled"] += 1
            raise
        finally:
            self._positions.pop(ticket, None)
            queue.remove(ticket)
            self._wake()

    @asynccontextmanager
    async def slot(self, on_queue=None, ticket=None):
        ticket = ticket or Ticket()
        self.check_capacity(ticket)
        if self._idle_timer:
            self._idle_timer.cancel()
            self._idle_timer = None
        ticket.since = time.monotonic()
        await self._claim(ticket, notify=on_queue)
        try:
            yield
        finally:
            if ticket.held is None:
                self.parked -= 1
            else:
                self.reserved -= ticket.held
                ticket.held = None
            self.active -= 1
            self.served += 1
            self._wake()
            if (self.on_idle and not self.active and not self.waiting and not self._expired
                    and getattr(getattr(self.backend, "args", None), "adaptive_draft", False)):
                self.defer_idle(tuning.IDLE_SECONDS)

    async def generate(self, messages, opts, queued_at, ticket):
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
            if cancel.is_set():
                return False
            space.acquire()
            if cancel.is_set():
                return False
            loop.call_soon_threadsafe(q.put_nowait, item)
            return True

        def worker():
            try:
                rounds = _Rounds(self.backend, send, opts.pop("quota", None))
                if uses_tools:
                    gen = stream_with_tools(rounds, messages, cancel, **tool_opts, **opts)
                elif rounds.quota:
                    gen = rounds.quota.stream(self.backend, messages, cancel, **opts)
                else:
                    gen = self.backend.stream(messages, cancel, **opts)
                for piece in gen:
                    if isinstance(piece, dict) and "search" in piece:
                        # A deterministic Office operation may precede any inference.
                        rounds.release()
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
        visible = ThinkSplitter()
        workload = ticket.workload
        self._streams.add(q)
        try:
            while True:
                item = await q.get()
                space.release()
                if item is _RELEASE:
                    parked_at = time.monotonic()
                    self._release(ticket)
                    continue
                if isinstance(item, tuple) and isinstance(item[0], threading.Event):
                    grant, ticket.tokens = item
                    ticket.since = time.monotonic()
                    self.metrics.samples["tool_wait_seconds"].append(ticket.since - parked_at)
                    ticket.workload = "continuation"
                    await self._claim(ticket, returning=True)
                    grant.set()
                    continue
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
                if visible and isinstance(item, str) and visible.feed(item)[1].strip():
                    elapsed = time.monotonic() - queued_at
                    self.metrics.samples["first_answer_seconds"].append(elapsed)
                    self.metrics.samples[workload + "_first_answer_seconds"].append(elapsed)
                    visible = None
                yield item
        finally:
            self._streams.discard(q)
            self.metrics.counts[outcome] += 1
            if outcome == "completed":
                self.metrics.samples["generation_seconds"].append(time.monotonic() - started)
            cancel.set()  # client left or finished: stop generating
            space.release()  # wake a producer blocked by a full buffer
            await asyncio.to_thread(t.join, 0.5 if self._expired else None)
