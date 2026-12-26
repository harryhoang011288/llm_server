"""Every published replacement is subject to the original output contract."""
import threading

import pytest

from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, call, messages, run

SCHEMA = {"type": "json_schema", "json_schema": {"name": "receipt", "schema": {
    "type": "object", "required": ["result"], "properties": {"result": {"type": "integer"}}}}}


def answer(events):
    report, = [e["assessment"] for e in events if isinstance(e, dict) and "assessment" in e]
    return "".join(e for e in events if isinstance(e, str)), report


def test_local_correction_cannot_replace_an_object_with_a_number():
    tool = Tool("calculator", "Calculate", None, lambda *_: "42")
    text, report = answer(run(Script('{"result":41}'), "Calculate 7*6", server_tools=[tool], response_format=SCHEMA))
    assert text == '{"result":41}' and not report["corrected"] and report["state"] == "insufficient"


@pytest.mark.parametrize("candidate,valid", [('{"result":5}', True), ('{"result":"5"}', False),
                                             ('{"result":1,"result":5}', False), ("5", False)])
def test_only_the_writer_and_repair_receive_the_schema(candidate, valid):
    backend = Script('["[answer] Return quantity"]', '{"result":4}', '["math"]', candidate, '[]')
    text, report = answer(run(backend, "How many apples are in two plus three?", "deep", response_format=SCHEMA))
    assert [i for i, (_, kw) in enumerate(backend.calls) if kw.get("response_format") == SCHEMA] == [1, 3]
    assert text == (candidate if valid else '{"result":4}')
    assert report["corrected"] is valid and report["state"] == ("done" if valid else "insufficient")


def test_no_schema_resolution_or_unchecked_repairs():
    fmt = {"type": "json_schema", "json_schema": {"schema": {"$ref": "https://example.invalid/schema"}}}
    backend = Script('["[answer] Answer"]', '{}', '["math"]', '42', '[]')
    text, report = answer(run(backend, mode="deep", response_format=fmt))
    assert text == "{}" and report["state"] == "insufficient" and not report["corrected"]


def lookup(backend, **limits):
    tool = Tool("look", "Look up a price", {"type": "object", "properties": {}}, lambda *_: "10")
    return list(stream_with_tools(backend, messages("Look up the price. Return JSON only with key price (integer)."),
                                  threading.Event(), server_tools=[tool], task_plan=PlanOptions("deep", **limits)))


@pytest.mark.parametrize("silence", ["", "<think>Done.</think>"])
def test_tool_free_fallback_is_the_only_reviewed_answer(silence):
    backend = Script('["[look] Look up the price","[answer] Report"]', call("look"), silence,
                     "price: 10", '["format"]', '{"price":10}', "[]")
    events = lookup(backend)
    text, report = answer(events)
    assert text == '{"price":10}' and report["corrected"] and report["state"] == "done"
    assert "tools" not in backend.calls[3][1] and events[-1]["usage"]["completion_tokens"] == 14
    assert any(isinstance(e, dict) and e.get("draft") == "price: 10" for e in events)


def test_fallback_shares_budget_with_audit():
    backend = Script('["[look] Look up the price","[answer] Report"]', call("look"), "", "price: 10")
    events = lookup(backend, tokens=8)
    assert events[-1]["finish_reason"] == "length" and events[-1]["usage"]["completion_tokens"] == 8
    assert not any(isinstance(e, str) for e in events)


def test_failed_repair_keeps_the_original_draft():
    backend = Script('["[answer] Answer"]', '{"result":4}', '["math"]', TimeoutError())
    text, report = answer(run(backend, mode="deep", response_format={"type": "json_object"}))
    assert report["state"] == "insufficient" and text == '{"result":4}' and not report["corrected"]
