"""Scheduler: parallel reply slots and the waiting queue."""

import asyncio
import math
import os
import threading
import time
from collections import Counter, deque
from contextlib import aclosing, asynccontextmanager, suppress
from types import SimpleNamespace
from typing import List

from .admission import AGING_SECONDS, RestartQueue, Rotation, Ticket, estimate_tokens, has_picture
from .ollama import ThinkSplitter
from .backends import Backend
from . import tuning
from .monitoring import Measurements
from .overflow import Place
from .tool_contract import ToolProtocolError
from .tool_loop import stream_with_tools


_END = object()
_RELEASE = object()
_BUFFER_SIZE = 32768  # pieces of a reply that may wait for a slow reader. The model is free again when it has written them


WAITING_BYTES = 256 << 20  # all waiting requests together
USUAL_REPLY = 1024  # tokens to reserve for a reply until enough have been written to know better
GROWTH = 256  # tokens reserved at a time when a reply gets longer than that
EXTRA_SEATS = 16  # chats that may work on a file, a search or another step while others use the model


class QueueFull(Exception):
    """Nothing was started. `retry_after`: seconds in which about half of the line will have moved on."""

    def __init__(self, retry_after=1, own=False, *, reason="capacity"):
        self.reason = "owner" if own else reason
        self.code = "queue_timeout" if reason == "deadline" else "queue_full"
        self.retry_after = None if reason == "deadline" else retry_after
        self.detail = {
            "owner": "Server busy with your other requests, try again shortly",
            "deadline": "Queue deadline exceeded before generation",
            "shutdown": "Server shutting down",
        }.get(self.reason, "Server busy, try again shortly")
        super().__init__(self.detail)


class _Rounds:
    """Worker-side proxy. Only the event loop mutates permit counts.

    A plain request arrives with a permit. Routed requests ask for one
    after preparing their first prompt. Hand it back between model calls,
    including while Office or a web search owns the workflow. A release
    bypasses the output buffer so a slow reader cannot pin an idle model.
    """
    def __init__(self, backend, send, held, quota=None, cost=None, place=None):
        self.quota = quota
        self.cost = cost
        self.place = place  # None: the first engine. Else it had no room, and this round goes to another one
        self.backend = backend
        self.send = send
        self.held = held

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def release(self):
        if self.held:
            self.held = False
            self.send(_RELEASE)

    def stream(self, messages, cancel, **opts):
        if self.quota:
            prompt = self.quota.prepare(self.backend, messages, opts)
        if not self.held and not self._ask(messages, cancel, opts):
            return
        try:
            if not cancel.is_set():
                if self.quota:
                    yield from self.quota.stream(SimpleNamespace(stream=self._run), messages, cancel, prepared_prompt=prompt, **opts)
                else:
                    yield from self._run(messages, cancel, **opts)
        finally:
            self.release()

    def _ask(self, messages, cancel, opts, first_only=False):
        """Waits for a permit. False: the reply was stopped meanwhile."""
        grant = threading.Event()
        tokens, reply = self.cost(messages, opts)
        if not self.send((grant, dict(tokens=tokens, reply=reply, pictures=has_picture(messages), first_only=first_only))):
            return False
        while not grant.wait(0.05):
            if cancel.is_set():
                return False
        self.held, self.place = True, grant.place
        return True

    def _run(self, messages, cancel, **opts):
        if self.place:
            began = False
            try:
                for piece in self.place.engine.stream(messages, cancel, **opts):
                    began = True
                    yield piece
                return
            except Exception as exc:
                if began or cancel.is_set():
                    raise
                self.place.engine.failed(exc)
            self.release()
            if not self._ask(messages, cancel, opts, first_only=True):
                return
        yield from self.backend.stream(messages, cancel, **opts)


class Scheduler:
    """Lets requests take turns on the model, with a cap on how many may wait."""

    def __init__(self, backend: Backend, max_queue: int, parallel: int = 1, others=()):
        self.backend = backend
        self.others = [Place(engine) for engine in others]  # they take what the first engine has no room for
        self.max_queue = max_queue
        self.active = 0
        self.parked = 0
        self._returning = deque()
        self.rotation = Rotation()
        self.reserved = 0
        self.served = 0
        self.metrics = Measurements()
        self.max_wait = float(os.environ.get("LLM_QUEUE_WAIT_SECONDS", "600"))
        if not 0 < self.max_wait <= 86400:
            raise ValueError("LLM_QUEUE_WAIT_SECONDS must be positive and at most 86400")
        self.predict = os.environ.get("LLM_QUEUE_PREDICTION") == "enforce"
        self._queue = deque()
        self._booked = set()  # places reserved while a run commits its journal record
        self.restart = None
        self._streams = set()
        self._positions = {}
        self._expired = False
        self.interactive_pressure = False
        self._blocked_at = None
        self._blocked_time = 0.
        self._protected = None
        self.context_bypasses = 0
        self._summaries = set()
        self._background = set()    # background work that holds a permit
        self._background_seats = 0  # background work that was let in, also between two rounds
        self._seated = Counter()    # who asked -> their requests that were let in
        self._holds = deque(maxlen=32)  # seconds for which the last permits were held
        self._lengths = deque(maxlen=64)  # tokens of the last replies
        self.usual = USUAL_REPLY
        self.on_idle = self._idle_timer = None
        self.resize(parallel)

    @property
    def waiting(self):
        return len(self._queue)

    @property
    def waiting_bytes(self):
        """Include a background submission while its journal transaction is in flight."""
        return sum(t.size for t in self._queue) + sum(t.size for t in self._booked)

    @property
    def held(self):
        return len(self.restart.waiters) if self.restart else 0

    def pace_restart(self):
        if self.max_queue and not self.held:
            # Leave normal capacity for independent owners. A disabled queue stays disabled.
            self.restart = RestartQueue(min(8, 1 + self.max_queue // 2), min(128, self.max_queue * 2), WAITING_BYTES)

    def resize(self, parallel: int):
        """Change the configured engine size while idle."""
        self.parallel = max(1, parallel)
        self.limit = self.parallel

    def set_limit(self, limit):
        self.limit = max(1, min(self.parallel, limit))
        self._wake()

    @property
    def seats(self):
        """Requests that may be at work, at the model or between two rounds. Each has a thread of its own."""
        return self.parallel + self._more + EXTRA_SEATS

    @property
    def _more(self):
        """Replies at once on the other engines."""
        return sum(place.limit for place in self.others)

    @property
    def occupied(self):
        """Replies at once on the first engine."""
        return self.active - self.parked - sum(place.occupied for place in self.others)

    @property
    def capacity(self):
        return getattr(self.backend, "ctx", None) or 0

    def cost(self, messages, options):
        """The context to reserve for a model round, and how much of it is for the reply.

        An engine that pauses a reply when the context runs out (LlamaServerBackend.pauses) gets as many at once as
        are likely to fit: with the usual length, not the longest one that they may have. Pictures can't be read
        again after a pause, so those rounds keep all they may need."""
        if not getattr(self.backend, "pauses", False) or has_picture(messages):
            return estimate_tokens(messages, options), math.inf
        reply = min(max(0, options.get("max_tokens") or 0), self.usual)
        return estimate_tokens(messages, {**options, "max_tokens": reply}), reply

    def _learn(self, tokens):
        """Three of four recent replies were not longer than the usual length."""
        if tokens:
            self._lengths.append(tokens)
            if len(self._lengths) >= 8:
                self.usual = max(GROWTH, sorted(self._lengths)[len(self._lengths) * 3 // 4])

    def _grow(self, ticket):
        """The reply got longer than expected. Nobody else starts until the context has room again."""
        if ticket.held is not None:
            books = ticket.place or self
            more = min(GROWTH, books.capacity - ticket.held)
            ticket.held += more
            books.reserved += more

    def _held_back(self, ticket):
        """Waits although there is room, so that there is some for the others: background work leaves one place at
        the model free if there are two or more, and half of the seats. Nobody has more seats than are free."""
        if ticket.prepare:
            return (ticket.background and self._background_seats >= self.seats // 2
                    or ticket.owner != "" and self._seated[ticket.owner] > self.seats - self.active)
        limit = self.limit + self._more
        return ticket.background and limit > 1 and len(self._background) >= limit - 1

    def _engine_for(self, ticket):
        """Where a round can start now: `self` (the first engine), the Place of another one, or None."""
        other = None if ticket.first_only else next((place for place in self.others if place.fits(ticket)), None)
        if other and getattr(self.backend, "status", "ok") != "ok":
            return other  # the first engine is starting again after a crash
        if self.occupied < self.limit and (not self.capacity or
                                           self.reserved + min(ticket.tokens, self.capacity) <= self.capacity):
            return self
        return other

    def _fits(self, ticket):
        if self._held_back(ticket):
            return False
        if ticket.prepare:
            return self.active < self.seats and (self.max_queue > 0 or self.occupied < self.limit
                                                 or any(place.occupied < place.limit for place in self.others))
        return self._engine_for(ticket) is not None

    @property
    def busy(self):
        return self.waiting + len(self._returning) >= max(4, 2 * self.limit)

    def _order(self):
        # A returning round already has a workflow thread. At the thread cap,
        # only those rounds can progress, regardless of age or priority.
        candidates = list(self._returning)
        if self.active < self.seats:
            candidates.extend(self._queue)
        now = time.monotonic()
        busy = self.busy
        candidates.sort(key=lambda t: self.rotation.rank(t, now, busy))
        if busy and self._summaries:
            # Prefer another class over a second concurrent summary. Never
            # idle a slot for this, or demote aged or protected requests.
            candidates.sort(key=lambda t: t.workload == "summary" and now - t.since < AGING_SECONDS)
        if busy and any(t.workload == "interactive" for t in candidates):
            # Yield at the start of a burst. After one second normal rotation
            # applies, even if more interactive requests keep arriving.
            candidates.sort(key=lambda t: t.workload in ("summary", "background") and now - t.since < 1)
        # After a bypass the original winner owns the next eligible grant,
        # even when rotation has moved on to another workload.
        if self._protected in candidates:
            candidates.remove(self._protected)
            candidates.insert(0, self._protected)
        candidates.sort(key=self._held_back)
        return candidates

    def _winner(self, order):
        if not order:
            return None
        head = order[0]
        if self._fits(head):
            return head
        if self.others and not head.prepare and not any(self._takes(place, head) for place in self.others):
            # The first in line has to wait for the first engine. That is no reason to leave another one idle.
            for ticket in order[1:]:
                if not ticket.prepare and self._fits(ticket) and self._engine_for(ticket) is not self:
                    return ticket
        if self.occupied >= self.limit:
            return None
        # Only fill a context gap with one small, ready model round. An
        # unprepared workflow has no reliable size. Aged requests drain first.
        if (self._protected is not None or head.prepare or self._held_back(head) or head.tokens > self.capacity
                or time.monotonic() - head.since >= AGING_SECONDS):
            return None
        budget = min(2048, self.capacity // 4, self.capacity - self.reserved)
        return next((t for t in order[1:] if not t.prepare and 0 < t.tokens <= budget and not self._held_back(t)), None)

    @staticmethod
    def _takes(place, ticket):
        return place.limit and not ticket.first_only and place.engine.takes(ticket)

    @property
    def context_blocked_seconds(self):
        return self._blocked_time + (time.monotonic() - self._blocked_at if self._blocked_at is not None else 0.)

    def _wake(self):
        # The indexing thread only reads this flag, never the changing queues.
        self.interactive_pressure = self.busy and any(t.workload == "interactive" for t in self._queue)
        order = self._order()
        if order and self.occupied < self.limit and not self._fits(order[0]) and not self._held_back(order[0]):
            if self._blocked_at is None:
                self._blocked_at = time.monotonic()
        elif self._blocked_at is not None:
            self._blocked_time += time.monotonic() - self._blocked_at
            self._blocked_at = None
        winner = self._winner(order)
        if winner is not None:
            winner.ready.set()
        if self._positions:
            for number, ticket in enumerate(order if self.active < self.seats else self._queue, 1):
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
        if self.restart:
            self.restart.close()
        if self._idle_timer:
            self._idle_timer.cancel()
        for ticket in (*self._returning, *self._queue):
            ticket.ready.set()
        for q in self._streams:
            q.put_nowait(RuntimeError("Server shutting down"))

    def retry_after(self):
        """Seconds until about half of the line has moved on, for a request that is turned away."""
        if not self._holds:
            return 1
        return max(1, min(60, math.ceil(sum(self._holds) / len(self._holds) * self.waiting / 2 / (self.limit + self._more))))

    def wait_for(self, position):
        """For a queue event: about how long the request at this position still has to wait, once it is known."""
        if not self._holds:
            return {}
        return dict(wait_seconds=math.ceil(sum(self._holds) / len(self._holds) * position / (self.limit + self._more)))

    def _refusal(self, reason):
        self.metrics.counts["rejected"] += 1
        self.metrics.refusals[reason] += 1
        return QueueFull(self.retry_after(), own=reason == "owner", reason=reason)

    def _set_deadline(self, ticket):
        # The initial wait includes restart pacing. Never time out a tool's
        # return to the model as if the request had not started.
        now = time.monotonic()
        ticket.latest_start = min(ticket.latest_start, now + self.max_wait)
        if not math.isfinite(ticket.expires):
            return
        remaining = ticket.expires - now
        ticket.latest_start = min(ticket.latest_start, ticket.expires - min(1, max(.05, remaining * .10)))
        if now >= ticket.latest_start:
            raise self._refusal("deadline")
        if len(self._holds) < 8 or ticket.prepare:
            return
        # Conservative estimate in observation mode by default. Measure
        # rounds rather than treating a parked tool as a busy model slot.
        slots = self.limit + self._more
        ahead = self.active - self.parked + self.waiting + len(self._returning) + self.held
        typical = sorted(self._holds)[len(self._holds) * 3 // 4]
        cost = max(.25, min(4., ticket.tokens / max(1, self.usual)))
        estimated = typical * (ahead // slots + cost)
        if ahead >= slots and estimated > ticket.latest_start - now:
            self.metrics.predicted_late += 1
            if self.predict:
                raise self._refusal("deadline")

    def reserve_run(self, ticket):
        """Reserve before the journal acknowledges a run. Only the event loop mutates this set."""
        self._set_deadline(ticket)
        self.check_capacity(ticket)
        self._booked.add(ticket)

    def unreserve_run(self, ticket):
        self._booked.discard(ticket)

    def check_capacity(self, ticket):
        if self._expired or getattr(self.backend, "configuring", False):
            raise self._refusal("shutdown" if self._expired else "configuring")
        available = self._fits(ticket) and not self._returning and self.active < self.seats
        waiting = self.waiting + len(self._booked)
        must_wait = not available or waiting
        full = (must_wait and waiting >= self.max_queue
                or self.active + waiting >= self.parallel + self._more + self.max_queue)
        # Nobody may have more places in the line than are still free. So one app that sends hundreds of
        # requests gets about half of them, a second one a quarter, and there is always room for the next person.
        own = (must_wait and not full and ticket.owner
               and sum(t.owner == ticket.owner for t in (*self._queue, *self._booked)) > self.max_queue - waiting)
        if full or own:
            raise self._refusal("owner" if own else "capacity")
        if must_wait and self.waiting_bytes + ticket.size > WAITING_BYTES:
            raise self._refusal("bytes")

    async def stream(self, messages: List[dict], **opts):
        """Async generator of text pieces; waits for its turn first."""
        ticket = Ticket.for_request(messages, opts, cost=self.cost)
        async with self.slot(ticket=ticket), aclosing(self.generate(messages, opts, ticket.since, ticket)) as pieces:
            async for piece in pieces:
                yield piece

    def _give_back(self, ticket):
        """The permit of a round, and the context it had reserved."""
        self._summaries.discard(ticket)
        self._background.discard(ticket)
        self._holds.append(time.monotonic() - ticket.granted)
        books = ticket.place or self
        books.reserved -= ticket.held
        if ticket.place:
            ticket.place.occupied -= 1
        ticket.held = ticket.place = None

    def _release(self, ticket):
        self._give_back(ticket)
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
                if not returning and time.monotonic() >= ticket.latest_start:
                    raise self._refusal("deadline")
                ticket.ready.clear()
                order = self._order()
                winner = self._winner(order)
                # Another engine can stop being ready just now. Then the loop looks again.
                engine = self._engine_for(ticket) if winner is ticket and not ticket.prepare else None
                if winner is ticket and (engine or ticket.prepare):
                    if not returning:
                        if getattr(self.backend, "configuring", False):
                            raise self._refusal("configuring")
                        self.active += 1
                        self._background_seats += ticket.background
                        self._seated[ticket.owner] += 1
                        if ticket.prepare:
                            # Workflow capacity is bounded separately. This ticket
                            # competes in rotation only when its prompt is ready.
                            self.parked += 1
                            ticket.notify = notify
                            return
                    else:
                        self.parked -= 1
                    if engine is self:
                        if ticket is not order[0]:
                            self._protected = order[0]
                            self.context_bypasses += 1
                    else:
                        ticket.place = engine
                        engine.occupied += 1
                        engine.served += 1
                    ticket.held = min(ticket.tokens, engine.capacity)
                    engine.reserved += ticket.held
                    self.rotation.grant(ticket, self.busy)
                    ticket.granted = time.monotonic()
                    if ticket.workload == "summary":
                        self._summaries.add(ticket)
                    if ticket.background:
                        self._background.add(ticket)
                    elapsed = time.monotonic() - ticket.since
                    self.metrics.samples[ticket.workload + "_queue_seconds"].append(elapsed)
                    if not returning or ticket.workload != "continuation":
                        self.metrics.samples["queue_seconds"].append(elapsed)
                    return
                # An age boundary may change the winner between wake and claim.
                if winner is not None:
                    winner.ready.set()
                if notify and position != self._positions[ticket]:
                    position = self._positions[ticket]
                    await notify(position)
                if returning:
                    await ticket.ready.wait()
                else:
                    try:
                        await asyncio.wait_for(ticket.ready.wait(), ticket.latest_start - time.monotonic())
                    except asyncio.TimeoutError:
                        raise self._refusal("deadline") from None
            if returning:
                raise RuntimeError("Server shutting down")
            self.metrics.counts["cancelled"] += 1
            raise QueueFull(reason="shutdown")
        except QueueFull:
            raise
        except BaseException:
            if not returning:
                self.metrics.counts["cancelled"] += 1
            raise
        finally:
            self._positions.pop(ticket, None)
            queue.remove(ticket)
            if self._protected is ticket:
                self._protected = None
            self._wake()

    @asynccontextmanager
    async def slot(self, on_queue=None, ticket=None):
        ticket = ticket or Ticket()
        ticket.since = time.monotonic()
        # A durable ticket already has a counted place and a deadline.
        booked = ticket in self._booked
        if not booked:
            self._set_deadline(ticket)
        restart = self.restart if not booked and self.restart and self.restart.pacing() else None
        if restart and not await restart.enter(ticket):
            if restart.closed:
                raise self._refusal("shutdown")
            raise self._refusal("deadline" if time.monotonic() >= ticket.latest_start else "restart")
        try:
            async with self._slot(on_queue, ticket):
                yield
        finally:
            if restart:
                restart.leave()

    @asynccontextmanager
    async def _slot(self, on_queue, ticket):
        if ticket in self._booked:
            self._booked.remove(ticket)  # _claim enqueues before its first await
        else:
            self.check_capacity(ticket)
        if self._idle_timer:
            self._idle_timer.cancel()
            self._idle_timer = None
        await self._claim(ticket, notify=on_queue)
        try:
            yield
        finally:
            if ticket.held is None:
                self.parked -= 1
            else:
                self._give_back(ticket)
            self.active -= 1
            self._background_seats -= ticket.background
            self._seated[ticket.owner] -= 1
            if not self._seated[ticket.owner]:
                del self._seated[ticket.owner]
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
        ended = asyncio.Event()

        tool_opts = {k: opts.pop(k, None) for k in ("web", "kb_collections", "server_tools", "client_tools",
                                                    "tool_choice", "parallel_tool_calls", "tool_ctx", "kb_min_similarity", "office",
                                                    "withheld_tools")}
        uses_tools = opts.get("task_plan") or any(
            tool_opts[k] for k in ("web", "kb_collections", "server_tools", "client_tools", "office"))

        # Reserve space before scheduling a callback, so pending callbacks are bounded too.
        space = threading.Semaphore(_BUFFER_SIZE)

        parked_at = None

        def release_model():
            nonlocal parked_at
            if ticket.held is not None:
                parked_at = time.monotonic()
                self._release(ticket)

        def send(item):
            nonlocal written
            if cancel.is_set():
                return False
            if isinstance(item, str):
                written += len(item) // 4 or 1
                if written > ticket.reply:
                    ticket.reply += GROWTH
                    loop.call_soon_threadsafe(self._grow, ticket)
            if item is _RELEASE:
                loop.call_soon_threadsafe(release_model)
                return True
            space.acquire()
            if cancel.is_set():
                return False
            loop.call_soon_threadsafe(q.put_nowait, item)
            return True

        def worker():
            gen = None
            try:
                rounds = _Rounds(self.backend, send, ticket.held is not None, opts.pop("quota", None), self.cost, ticket.place)
                if uses_tools:
                    gen = stream_with_tools(rounds, messages, cancel, **tool_opts, **opts)
                else:
                    gen = rounds.stream(messages, cancel, **opts)
                for piece in gen:
                    # The direct path has no offered tools and bypasses the tool loop's validation.
                    if not uses_tools and isinstance(piece, dict) and piece.get("tool_calls"):
                        raise ToolProtocolError("Backend selected a tool outside the current offer")
                    if not send(piece):
                        return
            except Exception as e:  # pass errors to the request
                send(e)
            finally:
                if not cancel.is_set():
                    send(_END)
                with suppress(Exception):
                    gen.close()  # a reply that was stopped: ends its engine connection before the next one starts
                with suppress(RuntimeError):  # the loop is closed
                    loop.call_soon_threadsafe(ended.set)

        t = threading.Thread(target=worker, daemon=True)
        started = time.monotonic()
        first = True
        written = 0  # tokens of this round's reply, estimated
        outcome = "cancelled"
        t.start()
        visible = ThinkSplitter()
        workload = ticket.workload
        self._streams.add(q)
        try:
            while True:
                item = await q.get()
                space.release()
                if isinstance(item, tuple) and isinstance(item[0], threading.Event):
                    grant, round_ = item
                    for name, value in round_.items():
                        setattr(ticket, name, value)
                    written = 0
                    if ticket.prepare:
                        ticket.prepare = False
                        if self.max_queue == 0 and not self._fits(ticket):
                            self.metrics.counts["rejected"] += 1
                            raise QueueFull()
                    else:
                        ticket.since = time.monotonic()
                        self.metrics.samples["tool_wait_seconds"].append(ticket.since - parked_at)
                        ticket.workload = "continuation"
                    await self._claim(ticket, returning=True, notify=ticket.notify)
                    ticket.notify = None
                    grant.place = ticket.place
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
                    self.metrics.output(item, ticket.workload)
                    self._learn((item.get("usage") or {}).get("completion_tokens"))
                    if "_engine_ms" in item:
                        item = {k: v for k, v in item.items() if k != "_engine_ms"}
                        if not item:
                            continue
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
            # Wait for the end of the step at work, without holding one of the threads that all requests share.
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ended.wait(), 0.5 if self._expired else None)
            if ticket.held is not None:
                self._release(ticket)  # cancellation/error before the release frame
