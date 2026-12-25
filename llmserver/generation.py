"""Transport-independent execution shared by chat, Ollama and background runs."""
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from typing import Callable
from enum import Enum
import time

from .admission import Ticket
from .office_metrics import measure
from .ollama import ThinkSplitter
from .scheduler import Scheduler


class GenerationError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code


class Kind(str, Enum):
    TEXT = "text.delta"
    DRAFT = "draft"
    PLAN = "plan"
    CHECK = "assessment"
    STAGE = "stage"
    TOOL = "search"
    CALLS = "tool_calls"
    STATS = "usage"


@dataclass(frozen=True)
class Event:
    kind: Kind
    data: str | dict

    @classmethod
    def parse(cls, value):
        if isinstance(value, str):
            return cls(Kind.TEXT, value)
        for kind in (Kind.PLAN, Kind.CHECK, Kind.STAGE, Kind.TOOL, Kind.CALLS, Kind.DRAFT):
            if kind.value in value:
                return cls(kind, value)
        return cls(Kind.STATS, value)


@dataclass
class GenerationResult:
    text: str
    stats: dict
    calls: list
    files: list
    plan: dict | None


@dataclass
class Generation:
    scheduler: Scheduler
    messages: list
    options: dict

    owner: str
    workload: str
    record: Callable
    preview: bool = False
    remote: bool = False
    ticket: Ticket = field(init=False)

    def __post_init__(self):
        self.ticket = Ticket.for_request(self.messages, self.options, self.owner, self.workload, self.scheduler.cost)
        self.ticket.remote = self.remote

    def slot(self, notify=None):
        return self.scheduler.slot(notify, self.ticket)

    async def events(self, queued_at):
        # Account once, including partial results on cancellation. Rejected
        # requests never enter this iterator and do not spend generation credit.
        stats, chars, ok, planned = {}, 0, False, False
        splitter = ThinkSplitter()
        try:
            if self.options.get("quota"):
                await self.options["quota"].persist()
            source = self.scheduler.generate(self.messages, self.options.copy(), queued_at, self.ticket)
            async with aclosing(source) as stream:
                async for piece in stream:
                    event = Event.parse(piece)
                    if event.kind == Kind.TEXT:
                        chars += len(splitter.feed(piece)[1])
                    elif event.kind == Kind.STATS:
                        stats = piece
                    elif event.kind == Kind.PLAN:
                        planned = True
                    yield event
                ok = planned or not self.preview
        finally:
            with measure("usage_commit"):
                await self.record(stats, chars + len(splitter.flush()[1]), ok)

    @asynccontextmanager
    async def open(self, notify=None):
        queued_at = time.monotonic()
        async with self.slot(notify), aclosing(self.events(queued_at)) as events:
            yield events

    async def collect(self, checker=None) -> GenerationResult:
        text, stats, calls, files, plan = [], {}, [], [], None
        async with self.open() as events:
            async for event in events:
                piece = event.data
                if checker:
                    checker.add(piece)
                if event.kind == Kind.TEXT:
                    text.append(piece)
                elif event.kind == Kind.STATS:
                    stats = piece
                elif event.kind == Kind.CALLS:
                    calls.extend(piece["tool_calls"])
                elif event.kind == Kind.TOOL:
                    files.extend(piece["search"].get("files") or [])
                elif event.kind == Kind.PLAN:
                    plan = piece
        return GenerationResult("".join(text), stats, calls, files, plan)
