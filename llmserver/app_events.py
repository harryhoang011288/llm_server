"""Versioned Web Chat events. Payloads stay flat for existing clients."""
import json
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EventType = Literal[
    "run.queued", "run.started", "run.progress", "run.stage", "plan.mode", "plan.updated",
    "tool.started", "tool.completed", "tool.failed", "tool.calls", "text.delta", "text.draft",
    "answer.checked", "answer.finished", "usage.updated", "run.completed", "run.failed",
    "run.waiting_input", "run.waiting_approval", "run.incomplete", "run.cancelled",
    "run.interrupted", "run.paused",
]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    version: Literal[1] = 1
    type: EventType
    run_id: str
    sequence: int = Field(ge=1)
    timestamp: float = Field(default_factory=time.time)


def event_frame(rid, sequence, event):
    return Envelope.model_validate({**event, "run_id": rid, "sequence": sequence}).model_dump()


def encode(data):
    """JSON in one line for every client: some end a line at U+0085, U+2028 and U+2029 too, such as httpx in Python."""
    text = json.dumps(data, ensure_ascii=False)
    for char in "\x85\u2028\u2029":
        text = text.replace(char, f"\\u{ord(char):04x}")
    return text


def sse(data):
    return "data: " + encode(data) + "\n\n"


def waiting_for_input(event):
    return event.get("stage") == "waiting" or event.get("assessment", {}).get("state") == "waiting"


class Outcome:
    """Finishing an SSE stream does not imply the requested task was solved."""
    def __init__(self):
        self.status = "completed"

    def observe(self, frame):
        if waiting_for_input(frame):
            self.status = "waiting_input"
        elif self.status == "completed" and (frame.get("stage") == "budget" or
                frame.get("finish_reason") == "length" or
                frame.get("assessment", {}).get("state", "done") != "done"):
            self.status = "incomplete"
