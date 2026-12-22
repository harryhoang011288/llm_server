"""Observable contracts for dependency gates, repairs, concurrency and metrics."""
import json
import threading
from time import perf_counter

import pytest

from llmserver.plan_metrics import PlanMetrics, Sample
from llmserver.planning import PlanOptions
from llmserver.tool_contract import ToolProtocolError
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, call, messages, run


def assessment(events):
    return next(p["assessment"] for p in events if "assessment" in p)


def batch(*items):
    return {"tool_calls": [dict(item["tool_calls"][0], id=str(i)) for i, item in enumerate(items)]}


def result(value):
    return {"title": "Report", "url": "https://example.org", "snippet": value}


def test_dependent_arguments_require_another_turn(monkeypatch):
    seen = []
    tool = Tool("calculator", "Calculate", None, lambda *args: seen.append("calculated") or "42")
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda plan: [result("Total 42")])
    script = Script('["[calculator] Calculate totals","[web_search] Find values","[answer] Report"]',
                    batch(call("web_search", query="sales"), call("calculator")), call("calculator"), "42 [1]")
    events = run(script, server_tools=[tool], web=True)
    steps = events[0]["steps"]
    assert steps[0]["tool"] == "web_search" and steps[1]["depends_on"] == [steps[0]["id"]]
    assert [t["function"]["name"] for t in script.calls[1][1]["tools"]] == ["web_search"]
    assert "calculator" in [t["function"]["name"] for t in script.calls[2][1]["tools"]]
    assert seen == ["calculated"]
    assert all(s["state"] == "done" for s in assessment(events)["steps"])


def test_replan_cannot_bypass_a_failed_lookup(monkeypatch):
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda plan: [])
    tool = Tool("make_file", "Save", None, lambda *_: pytest.fail("must not write"))
    script = Script('["[web_search] Find revenue","[make_file] Save report","[answer] Summarize"]',
                    call("web_search", query="sales"), '["[answer] Report"]', call("make_file"), "No evidence")
    events = run(script, server_tools=[tool], web=True)
    assert assessment(events)["state"] == "insufficient"
    assert "make_file" in str(assessment(events)["notes"])
    assert not any(p["search"].get("tool") == "make_file" for p in events if "search" in p)


def test_skipped_file_has_one_targeted_opportunity():
    calls = []
    def save(args, ctx):
        calls.append(1)
        ctx.made.append({"name": "report.pptx", "url": "/api/files/id"})
        return "Saved"
    tool = Tool("make_file", "Save", None, save)
    script = Script('["[answer] Report"]', "Here is your file.", call("make_file"), "Ready.")
    events = run(script, "Create a PPTX", server_tools=[tool], web=True)
    assert [p for p in events if isinstance(p, str)] == ["Ready."]
    assert [t["function"]["name"] for t in script.calls[2][1]["tools"]] == ["make_file"]
    assert calls == [1] and assessment(events)["state"] == "done"


def test_text_alone_does_not_complete_a_write():
    calls = []
    tool = Tool("make_file", "Save", None, lambda *_: calls.append(1) or "Done")
    script = Script('["[make_file] Save file","[answer] Report"]', call("make_file"), "[]", "Done.")
    events = run(script, "Create a PPTX", server_tools=[tool])
    assert calls == [1] and assessment(events)["state"] == "insufficient"
    assert "tools" not in script.calls[-1][1]
    assert "No generated .pptx" in str(assessment(events)["notes"])


def test_parallel_reads_overlap_and_stay_in_order(monkeypatch):
    barrier = threading.Barrier(2, timeout=3)
    def search(plan):
        barrier.wait()
        return [result(plan[0]["q"])]
    monkeypatch.setattr("llmserver.tool_loop.web_search", search)
    script = Script('["[web_search] Find apples","[web_search] Find pears","[answer] Compare"]',
                    batch(call("web_search", query="apples"), call("web_search", query="pears")), "Both [1] [2].")
    rows = [p["search"] for p in run(script, web=True) if "search" in p]
    assert [r["status"] for r in rows] == ["searching", "searching", "done", "done"]
    assert [r["step_id"] for r in rows] == ["1", "2", "1", "2"]
    assert [r["results"][0]["n"] for r in rows[2:]] == [1, 2]
    assert "apples" in rows[2]["results"][0]["passage"]
    assert all(r["result_count"] == 1 and r["elapsed_ms"] >= 0 for r in rows[2:])


def test_parallel_opt_out_and_dedup(monkeypatch):
    seen = []
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda *_: seen.append(1) or [result("Yes")])
    calls = batch(*[call("web_search", query="same") for _ in range(2)])
    with pytest.raises(ToolProtocolError):
        run(Script("[]", calls), web=True, parallel_tool_calls=False)
    assert not seen
    events = run(Script("[]", calls, "[]", "Yes [1]"), web=True)
    assert seen == [1] and assessment(events)["state"] == "insufficient"


def test_cancel_before_parallel_dispatch(monkeypatch):
    cancel = threading.Event()
    seen = []
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda *_: seen.append(1) or [])
    script = Script("[]", batch(call("web_search", query="x"), call("web_search", query="y")))
    events = stream_with_tools(script, messages("Compare"), cancel, web=True, task_plan=PlanOptions("standard"))
    for p in events:
        if "search" in p:
            cancel.set()
            break
    assert not list(events) and not seen


def test_auto_escalates_once_on_conflict(monkeypatch):
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda *_: [result("Price: 40"), result("Price: 41")])
    script = Script('["[web_search] Find price","[answer] Report"]', call("web_search", query="price"),
                    "40 [1]", '["evidence"]', "40 [1] versus 41 [2]", "[]")
    events = list(stream_with_tools(script, messages("Find price"), threading.Event(), web=True,
                                   task_plan=PlanOptions("standard", auto=True)))
    assert [p for p in events if isinstance(p, str)] == ["40 [1] versus 41 [2]"]
    report = assessment(events)
    assert report["escalated"] and report["corrected"] and not report["unsupported"]
    assert "conflicting values" in script.calls[4][0][-1]["content"]
    assert all("tools" not in opts for _, opts in script.calls[3:])


def test_targeted_repairs_and_original_fallback(monkeypatch):
    tool = Tool("calculator", "Calculate", None, lambda *_: "42")
    events = run(Script("41"), "7*6", server_tools=[tool])
    assert "42" in events and "41" not in events and assessment(events)["corrected"]
    events = run(Script("[]", "\x60\x60\x60json\n{\"x\":1}\n\x60\x60\x60"), "JSON only")
    assert '{"x":1}' in events and assessment(events)["corrected"]
    events = run(Script("[]", "Summary", "Summary\nRisks"), "Include sections: Summary, Risks")
    assert "Summary\nRisks" in events and assessment(events)["corrected"]
    monkeypatch.setattr("llmserver.tool_loop.web_search", lambda *_: [result("Price: 10")])
    script = Script("[]", call("web_search", query="price"), "Price 11 [1]", "Price 12 [2]")
    events = run(script, web=True)
    assert "Price 11 [1]" in events and "Price 12 [2]" not in events
    assert assessment(events)["attempted"] and assessment(events)["unsupported"]


def test_bounded_dashboard_uses_requested_mode_and_no_payloads():
    metrics = PlanMetrics()
    for i in range(130):
        item = Sample(perf_counter())
        item.observe("private")
        item.observe({"search": {"kind": "tool", "query": "private", "status": "done"}})
        item.observe({"assessment": {"state": "done", "corrected": True, "attempted": True, "escalated": True}})
        metrics.record("auto", item, i != 129)
    snapshot = metrics.snapshot()
    assert "private" not in json.dumps(snapshot)
    m = snapshot["auto"]
    assert m["requests"] == m["successes"] == m["escalated"] == m["repairs"] == 128
    assert m["complete"] == 127 and m["first_ms"] <= m["total_ms"]
    assert snapshot["deep"]["requests"] == 0 and snapshot["deep"]["first_ms"] is None


def test_http_structured_plan_and_metrics(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    options = dict(task_plan=True, planning_mode="standard", verify_answers=True)
    _, events = server.stream("private sample", **options)
    plan = next(p for p in events if "steps" in p)
    assert plan["planning_ms"] >= 0 and plan["steps"][-1]["tool"] == "verify"
    server.stream("hi", task_plan=True, planning_mode="auto")
    m = server.get("/api/monitor").json()["planning"]
    assert "private sample" not in str(m)
    assert m["standard"]["requests"] == m["standard"]["complete"] == 1
    assert m["auto"]["requests"] == 1 and m["fast"]["requests"] == 0


def test_benchmark_scoring_is_independent_of_model_review():
    from tools.benchmark_plans import CASES, MODES, correct, summary
    assert correct("17 × 23 = 391", 391)
    assert correct("17 multiplied by 23 is 391.", 391)
    assert correct("17 nhân với 23 bằng 391", 391)
    assert not correct("17 times 22 is 391", 391)
    assert not correct("17 multiplied by 23 is 390.", 391)
    assert not correct("17 + 23 = 391", 391)
    assert not correct("3910", 391) and not correct("It is 390, or maybe 391", 391)
    assert correct('{"stock":27}', {"stock": 27})
    assert not correct('{"stock":"27"}', {"stock": 27})
    assert not correct('{"stock":27.0}', {"stock": 27})
    assert not correct("125%", "25%")
    data = [dict(mode=m, correct=i % 2 == 0, planning_ms=0, first_ms=i, total_ms=i + 1)
            for m in MODES for i in range(len(CASES))]
    assert all(r["accuracy"] == 0.5 for r in summary(data).values())


@pytest.mark.parametrize("question,target", [
    ("Compare 120 units in Q1 and 150 in Q3. Calculate the percentage increase. Return only the percentage.", "25%"),
    ("So sánh 40 sản phẩm quý 1 và 43 sản phẩm quý 2. Tính phần trăm tăng trưởng. Chỉ trả lời bằng tỷ lệ phần trăm.", "7.5%"),
    ("Calculate the percentage decrease from 200 to 150. Output only the percentage.", "25%"),
])
def test_validate_percentage_only_requests(question, target):
    events = run(Script("[]", "100%"), question)
    assert [p for p in events if isinstance(p, str)] == [target]
    assert assessment(events)["corrected"] and assessment(events)["state"] == "done"


@pytest.mark.parametrize("question", [
    "Calculate the percentage increase from 0 to 30.",
    "Calculate the percentage increase from 3 to 4.",
    "Calculate the percentage increase from 30 to 25.",
    "Calculate the percentage increase from 17 items to 20 units.",
    "Compare 12 units in Q3 and 18 in Q1. Calculate the percentage increase.",
    "Calculate the annualized percentage increase from 20 to 27.",
    "Calculate the percentage increase from 20 to 27. Explain the method.",
])
def test_avoid_guessing_ambiguous_percentages(question):
    from llmserver.verification import percentage_target
    assert percentage_target(question + " Return only the percentage.") is None
