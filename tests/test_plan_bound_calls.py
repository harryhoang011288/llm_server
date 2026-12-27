"""Verify calculation chains through the real dispatcher, graph and saved-plan store."""
import json
import threading

import pytest

from llmserver.plan_execution import ExecutionPlan
from llmserver.plan_store import Checkpoint, PlanStore
from llmserver.planning import PlanOptions, choose_mode
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from test_adaptive_plans import Script, messages


FIRST = "Use the calculator to multiply 14 by 6. Use the converter to convert that many km to m. Give just the final number."
LAST = "Convert 9 kg to g using the converter, then use the calculator to triple that result. Reply with the final number only."
DUAL = ("Use the unit converter for 2 km to m and for 33 kg to g. "
        "Return only a JSON array of the two integers in that order.")


def run(text, checkpoint=None, **kw):
    tools = ToolRegistry(None, None).tools
    model = Script()
    q = messages(text)
    plan = PlanOptions(choose_mode(q, "auto"), auto=True, checkpoint=checkpoint)
    frames = list(stream_with_tools(model, q, threading.Event(), task_plan=plan, **kw,
                                    server_tools=[tools["calculator"], tools["convert_units"]]))
    assert not model.calls
    return frames


@pytest.mark.parametrize("prompt, expected, tools, query", [
    (FIRST, 84000, ["calculator", "convert_units"], "84.0, km, m"),
    (LAST, 27000, ["convert_units", "calculator"], "9000 * 3"),
    (DUAL, [2000, 33000], ["convert_units", "convert_units"], "33.0, kg, g"),
])
def test_measurement_calls_are_bound_and_checked(prompt, expected, tools, query):
    frames = run(prompt, parallel_tool_calls=False)
    assert json.loads("".join(f for f in frames if isinstance(f, str))) == expected
    events = [f["search"] for f in frames if isinstance(f, dict) and f.get("search", {}).get("status") == "done"]
    assert [e["tool"] for e in events] == tools
    assert events[1]["query"] == query
    steps = next(f["steps"] for f in frames if isinstance(f, dict) and "plan" in f)
    assert [s["tool"] for s in steps[:2]] == tools
    assert (steps[0]["id"] in steps[1]["depends_on"]) is (prompt != DUAL)
    assert next(f["assessment"] for f in frames if isinstance(f, dict) and "assessment" in f)["state"] == "done"


def test_chain_dependency_survives_checkpoint(tmp_path):
    store = PlanStore(str(tmp_path / "stats.db"))
    cp = Checkpoint(store, "user", messages(FIRST), [], [])
    run(FIRST, checkpoint=cp)
    graph = ExecutionPlan()
    Checkpoint(store, "user", messages(FIRST), [], [], {"id": cp.token}).restore(graph, {"convert_units", "calculator"})
    assert [step.tool for step in graph.prerequisites("convert_units")] == ["calculator"]


def test_first_failure_never_invokes_the_dependent_tool(monkeypatch):
    def broken(tool, args, *unused):
        assert tool.name == "calculator"
        return "14 * 6 = 840"

    monkeypatch.setattr(ToolRegistry, "run", broken)
    events = [f for f in run(FIRST) if isinstance(f, dict)]
    assert len([f for f in events if f.get("search", {}).get("status") == "done"]) == 1
    assert next(f["assessment"] for f in events if "assessment" in f)["state"] == "insufficient"


def test_dual_conversions_return_in_request_order():
    frames = run(DUAL)
    assert json.loads("".join(f for f in frames if isinstance(f, str))) == [2000, 33000]
    assert len({f["search"]["step_id"] for f in frames if isinstance(f, dict) and "search" in f}) == 2


@pytest.mark.parametrize("text,expected", [
    ("West=0, North=-1, East=0, South=2. Sort labels by increasing value. Keep ties in input order. "
     "JSON array only.", ["North", "West", "East", "South"]),
    ("Convert 00:05 UTC+01:00 to UTC-02:00. HH:MM only.", "21:05"),
])
def test_fully_specified_decision_needs_no_external_context(text, expected):
    frames = run(text)
    answer = "".join(f for f in frames if isinstance(f, str))
    assert (json.loads(answer) if isinstance(expected, list) else answer) == expected
    assert not any("search" in f for f in frames if isinstance(f, dict))


def test_user_revisions_require_plain_history():
    history = [*messages("The city is Oslo."), {"role": "assistant", "content": "Paris."},
               *messages("Change the city to Madrid. Give only the city.")]
    model = Script()
    plan = PlanOptions("standard", auto=True)
    result = list(stream_with_tools(model, history, threading.Event(), task_plan=plan))
    assert "".join(f for f in result if isinstance(f, str)) == "Madrid"
    assert not model.calls
    policy = [{"role": "system", "content": "Respond with the country."}]
    backend = Script("[]", "Spain")
    other = list(stream_with_tools(backend, policy + history, threading.Event(), task_plan=plan))
    assert "".join(f for f in other if isinstance(f, str)) == "Spain"
    assert backend.calls
