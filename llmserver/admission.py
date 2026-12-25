"""Bounded, per-engine scheduling policy. Only the gateway event loop grants work."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import time

from .tokens import count_tokens

# A weighted rotation skips empty classes without accumulating idle credits.
ROTATION = ("interactive", "continuation", "background", "interactive", "continuation",
            "interactive", "summary", "background", "continuation", "interactive")
# Under pressure, shift one background turn to memory work blocking a chat.
BUSY = ("interactive", "continuation", "summary", "interactive", "continuation",
        "interactive", "background", "summary", "continuation", "interactive")
WORKLOADS = tuple(dict.fromkeys(ROTATION))
AGING_SECONDS = 30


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
        size += 6 + count_tokens(json.dumps(message, ensure_ascii=False))
    tools = options.get("tools") or options.get("client_tools") or []
    if tools or options.get("server_tools"):
        schemas = [*tools, *(t.spec() for t in options.get("server_tools") or [])]
        size += count_tokens(json.dumps(schemas, ensure_ascii=False))
    return size + max(0, options.get("max_tokens") or 0)


@dataclass(eq=False)
class Ticket:
    owner: str = ""
    workload: str = "interactive"
    tokens: int = 0
    since: float = field(default_factory=time.monotonic)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    held: int | None = None
    prepare: bool = False
    notify: object = None

    @classmethod
    def for_request(cls, messages, options, owner="", workload="interactive"):
        # The worker may narrow schemas, add instructions or avoid inference
        # altogether. Only its actual backend invocation has a known cost.
        prepare = any(options.get(key) for key in (
            "task_plan", "web", "kb_collections", "server_tools", "client_tools", "office"))
        if not prepare and options.get("quota"):
            options = {**options, "max_tokens": options["quota"].initial_output}
        return cls(owner, workload, 0 if prepare else estimate_tokens(messages, options), prepare=prepare)


class Rotation:
    def __init__(self):
        self.cursor = self.turn = 0
        self.served = OrderedDict()

    def rank(self, ticket, now, busy=False):
        if now - ticket.since >= AGING_SECONDS:
            return -1, 0, ticket.since
        cycle = BUSY if busy else ROTATION
        distance = (cycle * 2).index(ticket.workload, self.cursor) - self.cursor
        return distance, self.served.get(ticket.owner, 0), ticket.since

    def grant(self, ticket, busy=False):
        cycle = BUSY if busy else ROTATION
        self.cursor = ((cycle * 2).index(ticket.workload, self.cursor) + 1) % len(ROTATION)
        self.turn += 1
        self.served[ticket.owner] = self.turn
        self.served.move_to_end(ticket.owner)
        if len(self.served) > 1024:
            self.served.popitem(last=False)
