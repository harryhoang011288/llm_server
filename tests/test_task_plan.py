"""Task plans are advisory, bounded and separate from the answer."""
import json
import threading

from llmserver.planning import parse_steps, plan_frame, with_plan
from llmserver.tool_loop import stream_with_tools


class Script:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def stream(self, messages, cancel, **kwargs):
        self.calls.append((messages, kwargs))
        yield next(self.replies)
        yield {"usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}


def test_plan_before_answer_and_cancellation():
    messages = [{"role": "user", "content": "Compare A and B"}]
    backend = Script(['["Check criteria", "Compare options"]', "Answer"])
    cancel = threading.Event()
    stream = stream_with_tools(backend, messages, cancel, task_plan=True)
    assert next(stream) == {"plan": ["Check criteria", "Compare options"]}
    assert len(backend.calls) == 1
    assert "tools" not in backend.calls[0][1]
    cancel.set()
    assert not list(stream)
    assert len(backend.calls) == 1
    assert messages[0]["content"] == "Compare A and B"


def test_adjust_after_failure(monkeypatch):
    def unavailable(plan):
        raise RuntimeError("Unavailable")

    monkeypatch.setattr("llmserver.tool_loop.web_search", unavailable)
    call = {"tool_calls": [{"id": "call1", "type": "function",
                             "function": {"name": "web_search", "arguments": '{"query":"release notes"}'}}]}
    backend = Script(['["Check release news"]', call, '["Explain missing evidence"]', "No evidence"])
    messages = [{"role": "user", "content": "What changed?"}]
    events = list(stream_with_tools(backend, messages, threading.Event(), web=True, task_plan=True))
    assert events[0] == {"plan": ["Check release news"]}
    assert events[2]["search"]["status"] == "error"
    assert events[3] == {"plan": ["Explain missing evidence"]}
    assert events[4] == "No evidence"
    assert events[-1]["usage"]["total_tokens"] == 40
    assert "Check release news" in backend.calls[1][0][-1]["content"]
    revision = json.loads(backend.calls[2][0][-1]["content"])
    assert revision["results"][-1]["success"] is False
    assert "Explain missing evidence" in backend.calls[3][0][-1]["content"]
    assert messages == [{"role": "user", "content": "What changed?"}]


def test_invalid_plans_and_default_api():
    for raw in ('["<b>oops</b>"]', '["a", "b", "c", "d", "e"]', '["unfinished', "prose", '[null]'):
        assert parse_steps(raw) == []
    assert parse_steps('<think>hidden</think>["Check facts"]') == ["Check facts"]
    messages = [{"role": "user", "content": "Hi"}]
    backend = Script(["invalid", "Hello"])
    assert list(stream_with_tools(backend, messages, threading.Event(), task_plan=True))[:2] == [{"plan": []}, "Hello"]
    backend = Script(["Hello"])
    assert list(stream_with_tools(backend, messages, threading.Event()))[0] == "Hello"
    assert len(backend.calls) == 1



def test_plan_actions_are_display_metadata():
    steps = ["[prepare] Assess options", "[web_search] Check sources", "[answer] Compare results"]
    assert plan_frame(steps) == {
        "plan": ["Assess options", "Check sources", "Compare results"],
        "plan_tools": ["prepare", "web_search", "answer"],
    }
    assert plan_frame(["Plain step"]) == {"plan": ["Plain step"], "plan_tools": [""]}
    message = with_plan([{"role": "user", "content": "Compare"}], steps)[0]["content"]
    assert "[web_search]" not in message and "Check sources" in message
