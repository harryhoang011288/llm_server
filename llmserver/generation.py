"""Transport-independent execution shared by chat, Ollama and background runs."""
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from enum import Enum
import time

from .scheduler import Scheduler


class Kind(str, Enum):
    TEXT = "text.delta"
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
        for kind in (Kind.PLAN, Kind.CHECK, Kind.STAGE, Kind.TOOL, Kind.CALLS):
            if kind.value in value:
                return cls(kind, value)
        return cls(Kind.STATS, value)


@dataclass
class Generation:
    scheduler: Scheduler
    messages: list
    options: dict

    async def events(self, queued_at):
        async with aclosing(self.scheduler.generate(self.messages, self.options.copy(), queued_at)) as stream:
            async for piece in stream:
                yield Event.parse(piece)

    @asynccontextmanager
    async def open(self, notify=None):
        queued_at = time.monotonic()
        async with self.scheduler.slot(notify), aclosing(self.events(queued_at)) as events:
            yield events

    async def collect(self, render=None):
        async with self.open() as events:
            if render is None:
                return [event.data async for event in events]
            async with aclosing(render(events)) as output:
                return [item async for item in output]
