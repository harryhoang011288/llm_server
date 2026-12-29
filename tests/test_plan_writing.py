"""Bound explicitly ranged prose while protecting caller instructions, progress and actual completion status."""
import threading

import pytest

from llmserver.plan_writing import prose, stalled
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from test_adaptive_plans import messages
from test_plan_continuation import Segments, PLAN, text

REQUEST = "Write a guide of 150 to 220 words. Use these headings in order. Handling / Storage"
POLICY = PlanOptions("standard", auto=True)


def run(model, question=REQUEST, policy=POLICY, cancel=None, **kw):
    return list(stream_with_tools(model, messages(question), cancel or threading.Event(),
                                  task_plan=policy, max_tokens=256, **kw))


def line(n):
    return " ".join(f"item{i}" for i in range(n)) + "."


@pytest.mark.parametrize("question", [
    "Write a poem of 200 to 300 words.", "Write 300–400 words. Repeat the opening every paragraph.",
    "Write a guide of 200-400 words per chapter.", "Translate into English. Write 300 to 400 words.",
    "Write 400 to 600 words as a table.", "Write about 300 to 400 words.", "Copy exactly. Write 500 to 600 words.",
])
def test_no_shortcut_on_ambiguous_or_structured_requests(question):
    assert prose(question) is None


def test_explicit_range_can_continue_and_finish_cleanly():
    first, last = "Handling\n" + line(91), "\nStorage\n" + line(86).replace("item", "box")
    model = Segments(("length", first), ("stop", last))
    records = run(model)
    assert text(records) == first + last and len(model.calls) == 2
    assert "Handling\nStorage" in model.calls[0][0][-1]["content"]
    assert model.calls[1][0][-1] == dict(role="assistant", content=first)
    assert records[-1]["usage"]["completion_tokens"] == 260
    assert any(r.get("assessment", {}).get("state") == "done" for r in records if isinstance(r, dict))
    assert records[0]["plan"] and records[0]["plan"][-1].startswith("[verify]")


@pytest.mark.parametrize("body", [line(224), ("Here are the same details again despite the requested progress.\n" * 8)])
def test_early_stop_is_visible_and_incomplete(body):
    model = Segments(("length", body))
    records = run(model)
    assert len(model.calls) == 1 and text(records) == body
    assert records[-1]["finish_reason"] == "length"
    assert not any(r.get("assessment") for r in records if isinstance(r, dict))


def test_writing_still_checks_requested_length_and_ending():
    engine = Segments(("stop", "An unfinished draft"))
    records = run(engine)
    assert text(records) == "An unfinished draft"
    report = next(r["assessment"] for r in records if isinstance(r, dict) and "assessment" in r)
    assert report["state"] == "insufficient" and not report["attempted"]
    assert not stalled(line(150))
    assert prose("Viết từ 250 đến 400 từ bằng tiếng Việt.").vi


def test_caller_specific_controls_preserve_planning_path():
    for options in (dict(stop="END"), dict(template_kwargs={"enable_thinking": True})):
        engine = Segments(PLAN, ("stop", "All done."))
        run(engine, **options)
        assert len(engine.calls) == 2
    engine = Segments(PLAN, ("length", line(224)), ("stop", " End."))
    run(engine, policy=PlanOptions("standard", auto=True, continuations=1))
    assert len(engine.calls) == 3


def test_deadline_leaves_visible_prefix_and_does_not_publish_an_interrupted_segment(monkeypatch):
    clock = [10.]
    monkeypatch.setattr("llmserver.plan_runtime.time.monotonic", lambda: clock[0])

    class Writer:
        calls = 0

        def stream(self, history, cancel, **kw):
            self.calls += 1
            if self.calls == 1:
                yield line(80)
                yield {"finish_reason":"length","usage":{"completion_tokens":256}}
            else:
                yield "unvalidated"
                clock[0] += 120
                yield "discard"

    writer = Writer()
    rows = run(writer, policy=PlanOptions("standard", auto=True, seconds=90))
    assert writer.calls == 2 and text(rows) == line(80)
    assert rows[-2] == {"stage":"budget", "limit":"time"}
    assert rows[-1]["finish_reason"] == "length"


def test_no_replay_on_cancellation():
    cancel = threading.Event()

    class Writer:
        def stream(self, history, stop, **kw):
            yield "Visible"
            cancel.set()
            yield {"finish_reason":"length"}

    rows = run(Writer(), cancel=cancel)
    assert text(rows) == "Visible" and not any('assessment' in r for r in rows)


def test_stalled_suffix_is_not_appended_to_a_useful_prefix():
    first = line(100)
    model = Segments(("length", first), ("stop", "\n" + "The same repeated claim, without new supporting material.\n" * 5))
    records = run(model, policy=PlanOptions("deep", auto=True))
    assert len(model.calls) == 2 and text(records) == first
    assert records[-1]["finish_reason"] == "length"


def test_later_heading_releases_per_section_limit():
    writer = prose(REQUEST)
    assert writer.limit(line(95), None, 256) < writer.limit("Handling\n" + line(95), None, 256)


def test_short_label_repair_cannot_replace_streamed_prose():
    writer = Segments(PLAN, ("length", "Bản nháp"), ("stop", "CÓ"))
    events = run(writer, "Viết từ 150 đến 220 từ. Chỉ ghi CÓ hoặc KHÔNG.")
    assert text(events) == "CÓ"
