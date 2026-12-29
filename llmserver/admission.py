"""Bounded, per-engine scheduling policy. Only the gateway event loop grants work."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import math
import time

# A weighted rotation skips empty classes without accumulating idle credits.
ROTATION = ("interactive", "continuation", "background", "interactive", "continuation",
            "interactive", "summary", "background", "continuation", "interactive")
# Under pressure, shift one background turn to memory work blocking a chat.
BUSY = ("interactive", "continuation", "summary", "interactive", "continuation",
        "interactive", "background", "summary", "continuation", "interactive")
WORKLOADS = tuple(dict.fromkeys(ROTATION))
AGING_SECONDS = 30


def tokens_in(value):
    """About how many tokens a JSON value has: one for four bytes, but one for each digit."""
    raw = json.dumps(value, ensure_ascii=False).encode()
    digits = sum(map(raw.count, b"0123456789"))
    return digits + (len(raw) - digits) // 4


def has_picture(messages):
    return any(isinstance(m, dict) and isinstance(m.get("content"), list)
               and any(p.get("type") == "image_url" for p in m["content"]) for m in messages)


def estimate_tokens(messages, options):
    """Scheduling hint only. Quota reservation uses its own conservative counter."""
    size = 16
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            size += 2048 * sum(p.get("type") == "image_url" for p in content)
            message = {**message, "content": [p for p in content if p.get("type") != "image_url"]}
        size += 6 + tokens_in(message)
    tools = options.get("tools") or options.get("client_tools") or []
    if tools or options.get("server_tools"):
        schemas = [*tools, *(t.spec() for t in options.get("server_tools") or [])]
        size += tokens_in(schemas)
    return size + max(0, options.get("max_tokens") or 0)


def request_size(messages):
    """UTF-8 bytes of queued message text and image URLs, excluding JSON and object overhead."""
    size = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else [content]:
            if isinstance(part, dict):
                image = part.get("image_url")
                part = image.get("url") if isinstance(image, dict) else part.get("text")
            if isinstance(part, str):
                size += len(part) if part.isascii() else len(part.encode("utf-8"))
    return size


@dataclass(eq=False)
class Ticket:
    owner: str = ""  # who asked: an account in the page, or one of its apps ("" = nobody in particular)
    workload: str = "interactive"
    tokens: int = 0
    since: float = field(default_factory=time.monotonic)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    held: int | None = None
    reply: float = math.inf  # tokens of `tokens` that are for the reply. If it gets longer, more context is reserved
    prepare: bool = False
    notify: object = None
    pictures: bool = False
    remote: bool = False      # the text may go to another server (routing.Peer)
    first_only: bool = False  # another engine has just failed with it
    place: object = None      # where it runs: overflow.Place, or None for the first engine
    size: int = 0  # bytes of the request that stay in memory while it waits
    background: bool = field(init=False)
    granted: float = 0.
    expires: float = math.inf  # client's remaining budget, including delivery
    latest_start: float = math.inf  # only applies before the workflow starts

    def __post_init__(self):
        self.background = self.workload == "background"  # also in its later rounds, which are continuations

    @classmethod
    def for_request(cls, messages, options, owner="", workload="interactive", cost=None):
        # A local, tool-free plan leaves the first writer prompt intact. Queue
        # it before dispatch so its initial wait still has a deadline. Other
        # workflows need to prepare the prompt before its cost is known.
        plan = options.get("task_plan")
        prepare = bool(plan and not getattr(plan, "local_simple", False)) or any(
            options.get(key) for key in ("web", "kb_collections", "server_tools", "client_tools", "office"))
        if not prepare and options.get("quota"):
            options = {**options, "max_tokens": options["quota"].initial_output}
        ticket = cls(owner, workload, prepare=prepare, size=request_size(messages), pictures=has_picture(messages))
        if not prepare:
            ticket.tokens, ticket.reply = cost(messages, options) if cost else (estimate_tokens(messages, options), math.inf)
        return ticket


class Rotation:
    def __init__(self):
        self.cursor = self.turn = 0
        self.served = OrderedDict()  # who asked -> number and time of their last turn

    def rank(self, ticket, now, busy=False):
        turn, at = self.served.get(ticket.owner, (0, 0))
        # Age counts from the last turn of whoever asked. Else every request of an app that sent many would
        # soon be old, and the app would go before everybody who asks now.
        start = max(ticket.since, at)
        if now - start >= AGING_SECONDS:
            return -1, 0, start, ticket.since
        cycle = BUSY if busy else ROTATION
        distance = (cycle * 2).index(ticket.workload, self.cursor) - self.cursor
        return distance, turn, ticket.since, 0

    def grant(self, ticket, busy=False):
        cycle = BUSY if busy else ROTATION
        self.cursor = ((cycle * 2).index(ticket.workload, self.cursor) + 1) % len(ROTATION)
        self.turn += 1
        self.served[ticket.owner] = self.turn, time.monotonic()
        self.served.move_to_end(ticket.owner)
        if len(self.served) > 1024:
            self.served.popitem(last=False)


class RestartQueue:
    """Pace the burst that accumulated in the listener during a switch.

    Only the event loop touches the queue. Keep the usual owner rotation and
    reserve a slot through completion so a long stream cannot cause a second burst.
    """
    def __init__(self, limit, capacity, byte_limit, seconds=30):
        self.limit, self.capacity, self.byte_limit = limit, capacity, byte_limit
        self.rotation = Rotation()
        self.waiters = []
        self.active = self.size = 0
        self.opened = time.monotonic()
        self.deadline = self.opened + seconds
        self.closed = False

    def pacing(self):
        return not self.closed and (bool(self.waiters) or time.monotonic() < self.opened + 3)

    def next(self):
        now = time.monotonic()
        return min(self.waiters, key=lambda t: self.rotation.rank(t, now))

    def wake(self):
        if self.waiters and self.active < self.limit:
            self.next().ready.set()

    def close(self):
        self.closed = True
        for ticket in self.waiters:
            ticket.ready.set()

    async def enter(self, ticket):
        if len(self.waiters) >= self.capacity or self.size + ticket.size > self.byte_limit:
            return False
        self.waiters.append(ticket)
        self.size += ticket.size
        try:
            while not self.closed:
                if self.active < self.limit and self.next() is ticket:
                    self.rotation.grant(ticket)
                    self.active += 1
                    return True
                ticket.ready.clear()
                try:
                    end = min(ticket.latest_start, self.deadline)
                    await asyncio.wait_for(ticket.ready.wait(), end - time.monotonic())
                except asyncio.TimeoutError:
                    return False
            return False
        finally:
            self.size -= ticket.size
            self.waiters.remove(ticket)
            self.wake()

    def leave(self):
        self.active -= 1
        self.wake()
