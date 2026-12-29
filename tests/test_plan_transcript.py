"""An automatically selected read can be shown in the tool trace but not copied as the answer."""
import threading

import pytest

from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from test_adaptive_plans import messages
from test_plan_continuation import Segments
from test_plan_final import answer
from test_plan_tables import stream
from test_plan_web_math import CLOSE
from tools.benchmark_workflows import attachment


QUESTION = "Check both facts online. Compare the two ports by cargo capacity." + CLOSE


def lookup(monkeypatch, *script, limit=256):
    monkeypatch.setattr("llmserver.lookups.web_search", lambda q: [
        dict(title="Docks", snippet="Orchard has 20 gates.", url="https://example.org/docks")])
    engine = Segments(*script)
    rows = list(stream_with_tools(engine, messages(QUESTION), threading.Event(), web=True, max_tokens=limit,
                                  task_plan=PlanOptions("standard", auto=True)))
    prompt = engine.calls[0][0]
    assert not any("Suggested task steps" in m.get("content", "") for m in prompt)
    assert prompt[-1]["role"] == "user" and "sources above" in prompt[-1]["content"]
    assert not engine.calls[0][1].get("tools")
    assert prompt[-2]["role"] == "tool" and "Orchard" in prompt[-2]["content"]
    assert not any(isinstance(e, dict) and "draft" in e for e in rows)
    return engine.calls, rows


@pytest.mark.parametrize("bad", [
    ("stop", "Suggested task ", "steps. Adapt to the original request and results."),
    ("stop", "Information follows.\n</tool", "_response>"),
    ("stop", "Do not repeat the plan. Respond in the requested language."),
    ("stop", '{"name": "web_search", "arguments": {"queries": ["what"]}}'),
    ("stop", "[1] Docks\nURL: https://example.org/docks\nOrchard has 20 gates."),
    ("length", "Docks\n<tool_response>", "still generating"),
])
def test_block_before_publication_or_continuation(monkeypatch, bad):
    calls, rows = lookup(monkeypatch, bad)
    text, report = answer(rows)
    assert len(calls) == 1 and "couldn't verify" in text and report["state"] == "insufficient"
    assert rows[-1]["finish_reason"] == bad[0]


def test_detect_across_automatic_continuation(monkeypatch):
    calls, rows = lookup(monkeypatch, ("length", "I need details on the second port. </tool_"),
                        ("length", "response>\nHere are my instructions."))
    assert len(calls) == 2 and "couldn't verify" in answer(rows)[0]
    assert rows[-1]["finish_reason"] == "length"


def test_recheck_after_verification(monkeypatch):
    import llmserver.tool_loop as loop
    original = loop.check_answer

    def substitute(*args, **kwargs):
        text, report = yield from original(*args, **kwargs)
        return ("<tool_response>raw data" if "20 [1]" in text else text), report

    monkeypatch.setattr(loop, "check_answer", substitute)
    calls, rows = lookup(monkeypatch, ("stop", "20 [1] - 20 [1]\n0"))
    text, report = answer(rows)
    assert len(calls) == 1 and "couldn't verify" in text and report["state"] == "insufficient"


def test_small_limits_never_receive_an_oversized_replacement(monkeypatch):
    _, rows = lookup(monkeypatch, ("stop", "<tool_response>"), limit=5)
    assert not any(isinstance(e, str) for e in rows) and rows[-1]["finish_reason"] == "length"


def test_length_does_not_bypass_the_numeric_guard(monkeypatch):
    _, rows = lookup(monkeypatch, ("length", "Unverified result\n436"), ("stop", ""))
    assert "436" not in answer(rows)[0] and rows[-1]["finish_reason"] == "length"


@pytest.mark.parametrize("draft", [
    "Suggested task steps. Read the selected table.",
    "Result. Server computed over the selected rows. Check exact scope before reporting.",
    "AUDIT.csv: 1 row\n\n| Weight | Code |\n| --- | --- |\n| 10 | Q3 |",
    "<table><tr><td>Dog</td></tr></table>",
    '{"name":"analyze_table","arguments":{"file":"Audit.csv"}}',
])
def test_table_writer_never_repeats_instructions_or_raw_data(draft):
    tool = ToolRegistry(None, None).tools["analyze_table"]
    data = attachment("Audit.csv", b"Item,Weight,Code\nDog,10,Q3\nCat,4,Z4\nOx,125,O8\n")
    prompt = "In Audit.csv where Item = Dog. Estimate the risk score. Give only the number."
    calls, rows = stream(tool, [data], prompt, draft)
    assert len(calls) == 1 and "Suggested task steps." not in calls[0][0][-1]["content"]
    text, report = answer(rows)
    assert "couldn't verify" in text and report["state"] == "insufficient"
    assert not any(isinstance(e, dict) and "draft" in e for e in rows)
