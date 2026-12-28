"""Worker and HTTP contracts for recoverable answer plans."""
import json
import threading
import time

import pytest

from llmserver.plan_execution import ExecutionPlan
from llmserver.plan_evidence import evidence_report, missing_input, valid_measurement, valid_output
from llmserver.plan_runtime import Strategies
from llmserver.plan_store import Checkpoint, PlanStore
from llmserver.planning import PlanOptions, with_plan
from llmserver.tool_contract import ToolProtocolError
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool, ToolContext
from llmserver.verification import AnswerCheck
from test_adaptive_plans import Script, call, messages


def session(path, token=None, action="resume", user="ann", text="Compare prices", **kwargs):
    return Checkpoint(PlanStore(str(path / "stats.db")), user, messages(text), [], [],
                      {"id": token, "action": action, **kwargs} if token else None)


def run(cp, backend, **options):
    return list(stream_with_tools(backend, messages("Compare prices"), threading.Event(),
                                  task_plan=PlanOptions("standard", checkpoint=cp), **options))


def test_checkpoint_resume_after_restart_repeats_only_expired_work(tmp_path, monkeypatch):
    seen = []

    def search(plan):
        seen.append(plan[0]["q"])
        return [dict(title="Report", url="https://example.org", snippet="Some price")]
    monkeypatch.setattr("llmserver.lookups.web_search", search)
    cp = session(tmp_path)
    backend = Script('["[web_search] Find apples","[web_search] Find pears","[answer] Compare"]',
                     call("web_search", query="apples"), call("web_search", query="pears"), "Prices [1] [2].")
    events = run(cp, backend, web=True)
    assert events[0]["steps"][0]["criterion"] and events[0]["plan_id"] == cp.token
    cp.records["2"]["ts"] -= 301
    cp.save()
    resumed = session(tmp_path, cp.token)
    follow = Script(call("web_search", query="pear prices"), "Prices [1] [2].")
    events = run(resumed, follow, web=True)
    assert events[0]["resumed"] and events[1]["search"]["reused"]
    assert "Find pears" in str(follow.calls[0][0]) and "apples" in str(follow.calls[0][0])
    assert seen == ["apples", "pears", "pear prices"]
    assert "tools" not in follow.calls[1][1]
    again = session(tmp_path, cp.token)
    reply = Script("Prices [1] [2].")
    events = run(again, reply, web=True)
    assert len([e for e in events if "search" in e and e["search"].get("reused")]) == 2
    assert "tools" not in reply.calls[0][1]


def test_cancelled_action_and_revoked_access(tmp_path):
    cp = session(tmp_path)
    cp.graph = ExecutionPlan()
    cp.graph.revise(["[web_search] Find apples", "[calculator] Calculate totals", "[answer] Report"])
    cp.save()
    for other in (session(tmp_path, cp.token, user="bob"), session(tmp_path, cp.token, text="Other request")):
        with pytest.raises(ToolProtocolError):
            other.restore(ExecutionPlan(), {"web_search", "calculator"})
    with pytest.raises(ToolProtocolError):
        session(tmp_path, cp.token).restore(ExecutionPlan(), {"calculator"})
    for step in ("3", "9"):         # the answer, and a step that doesn't exist
        with pytest.raises(ToolProtocolError):
            session(tmp_path, cp.token, "cancel", step=step).restore(ExecutionPlan(), {"web_search", "calculator"})
    restored = session(tmp_path, cp.token, "cancel", step="1")
    graph = ExecutionPlan()
    restored.restore(graph, {"web_search", "calculator"})
    assert graph.steps[0].state == "skipped" and not graph.ready("calculator")
    restored.save()
    later = session(tmp_path, cp.token)
    later.restore(graph, {"web_search", "calculator"})
    assert graph.steps[0].state == "skipped" and not later.available(graph.steps[0])
    assert not graph.ready("calculator")


def test_interrupted_writer_can_never_be_replayed(tmp_path):
    cp = session(tmp_path)
    cp.graph = ExecutionPlan()
    cp.graph.revise(["[make_file] Save report", "[answer] Report"])
    cp.begin(cp.graph.bind("make_file"), False)
    restored = session(tmp_path, cp.token)
    tool = Tool("make_file", "Save", None, lambda *_: pytest.fail("unsafe duplicate"))
    script = Script("Check the output first.")
    events = run(restored, script, server_tools=[tool])
    assert "tools" not in script.calls[0][1]
    assert next(e["assessment"] for e in events if "assessment" in e)["state"] == "insufficient"


def test_checkpoint_limits_expiry_and_lock(tmp_path, monkeypatch):
    cp = session(tmp_path)
    with cp.store.hold(cp.token):
        with pytest.raises(ToolProtocolError):
            with cp.store.hold(cp.token):
                pytest.fail()
    for i in range(35):
        cp.store.save(str(i), "ann", {"ok": True})
    with pytest.raises(ToolProtocolError):
        cp.store.read("0", "ann")
    assert cp.store.read("34", "ann")["ok"]
    future = time.time() + 86410
    monkeypatch.setattr("llmserver.plan_store.time.time", lambda: future)
    with pytest.raises(ToolProtocolError):
        cp.store.read("34", "ann")


def test_learning_keeps_modes_scope_and_limits():
    clock = [1]
    strategies = Strategies(lambda: clock[0])
    key = ("ann", "model", "research")
    for i in range(6):
        strategies.remember(key, "standard", i >= 3, 500,
                            [("web_search", False, 90), ("search_documents", True, 50)])
    assert strategies.recommend(key, "standard", True)[0] == "deep"
    mode, eta, scores = strategies.recommend(key, "standard", False)
    assert mode == "standard" and eta == 500
    assert strategies.recommend(("bob", "model", "research"), "standard", True)[0] == "standard"
    plan = PlanOptions("standard", scores=scores)
    actions = plan.normalize(["[web_search] Find web notes", "[search_documents] Find local notes"],
                             list(scores), "Find notes")
    assert actions[0].startswith("[search_documents]")
    cancel = threading.Event()
    def cached(name, refresh=False):
        return strategies.cached(key, name, {"v": 2}, lambda: "4", cancel, refresh=refresh)
    assert cached("calculator") == ("4", False) and cached("calculator") == ("4", True)
    assert not cached("calculator", True)[1]
    for name in ("web_search", "read_url", "convert_currency", "get_datetime"):     # it can be different the next time
        assert not cached(name)[1] and not cached(name)[1]
    clock[0] += 301
    assert not cached("calculator")[1]


def test_shared_budget_across_generations():
    script = Script('["[answer] Check"]', "original", "[]")
    events = list(stream_with_tools(script, messages("Calculate totals"), threading.Event(),
                                   task_plan=PlanOptions("deep", tokens=4)))
    assert [kw["max_tokens"] for _, kw in script.calls] == [4, 2]
    assert events[-2]["limit"] == "tokens" and events[-1]["finish_reason"] == "length"
    assert events[-1]["usage"]["completion_tokens"] == 4
    assert "original" not in events
    events = list(stream_with_tools(Script(), messages("Calculate totals"), threading.Event(),
                                   task_plan=PlanOptions("deep", seconds=-1)))
    assert events[-2]["limit"] == "time"


def test_evidence_granularity_and_input_checks():
    checker = AnswerCheck("Give details\n- Price\n- Shipping", False)
    checker.looked = True
    checker.sources = {1: "Price: 42", 2: "Price: 43"}
    details, flags = evidence_report(checker, "Price 43 [1]. Price 42 [2].")
    assert not details["conflicts"][0]["attributed"] and flags
    assert details["confidence"] == "limited" and not details["parts"][-1]["matched"]
    details, _ = evidence_report(checker, "Price 42 [1]. Price 43 [2].")
    assert details["confidence"] == "mixed" and details["conflicts"][0]["attributed"]
    details, _ = evidence_report(checker, "The business has thirty overseas employees [1].")
    assert details["claims"][0]["status"] == "weak match"
    args = dict(value=5, from_unit="kg", to_unit="g")
    assert valid_measurement("Convert 5 kg to g", args, "5 kg = 5,000 g")
    assert not valid_measurement("Convert 5 kg to lb", args, "5 kg = 5,000 g")
    assert missing_input("Summarize the attached PDF", ToolContext(), messages("hi"))
    assert not missing_input("Summarize the attached PDF", ToolContext(), messages("<file name='a'>x</file>"))
    assert not valid_output(ToolContext(), dict(name="a.xlsx"))


def test_recover_http(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    opts = dict(task_plan=True, planning_mode="standard", verify_answers=True, plan_checkpoint=True)
    prompt = "Compare two colors"
    _, events = server.stream(prompt, **opts)
    token = next(p["plan_id"] for p in events if p.get("plan_id"))
    _, events = server.stream(prompt, **opts, resume_plan={"id": token})
    assert any(p.get("resumed") for p in events)
    assert len(server.engine_requests()) == 3
    assert server.chat(prompt, stream=True, **opts, plan_seconds=0).status_code == 422
    for refused in ({"action": "bad"}, {"action": "edit", "step": "1"}, {"action": "retry", "step": "1"}, {"label": "Blue"}):
        assert server.chat(prompt, stream=True, **opts, resume_plan={"id": token, **refused}).status_code == 400
    assert len(server.engine_requests()) == 3


def test_expanded_cases():
    from tools.benchmark_plans import CASES, correct
    assert len(set(name for name, _, _ in CASES)) == len(CASES) >= 100
    for i in range(0, len(CASES), 2):
        en, vi = CASES[i:i + 2]
        assert en[0].startswith("en-") and vi[0].startswith("vi-") and en[2] == vi[2]
        expected = en[2]
        assert correct(json.dumps(expected) if isinstance(expected, dict) else str(expected), expected)
        assert not correct("wrong", expected)


def test_implicit_calculator_result_survives_restart(tmp_path):
    question = "Calculate 32*13"
    cp = session(tmp_path, text=question)
    calculator = Tool("calculator", "Calculate", None, lambda *_: pytest.fail("duplicate call"))

    def execute(checkpoint):
        return list(stream_with_tools(Script("416"), messages(question), threading.Event(),
                    task_plan=PlanOptions("standard", checkpoint=checkpoint), server_tools=[calculator]))
    first = execute(cp)
    restored = execute(session(tmp_path, cp.token, text=question))
    result = [e["search"] for e in restored if "search" in e]
    assert len(result) == 1 and result[0]["reused"]
    assert result[0]["summary"] == next(e["search"]["summary"] for e in first if "search" in e)


@pytest.mark.parametrize("prompt", ["Write only the initials.", "Chỉ ghi tên viết tắt."])
def test_exact_output_does_not_receive_advisory_headings(prompt):
    original = messages(prompt)
    script = Script('["[prepare] Identify names", "[answer] Write initials"]', "MK", "[]")
    stream = list(stream_with_tools(script, original, threading.Event(), task_plan=PlanOptions("deep")))
    assert stream[0]["steps"] and len(script.calls) == 3
    assert script.calls[1][0] == messages(prompt)
    assert stream[-2] == "MK"
    edited = with_plan(original, ["[answer] Use lowercase letters"], approved=True)
    assert "Use lowercase letters" in edited[0]["content"]
    lookup = with_plan(original, ["[web_search] Find the author", "[answer] Give initials"])
    assert "Find the author" in lookup[0]["content"]


def test_polarity_scope_needs_a_single_unambiguous_sentence():
    from llmserver.plan_evidence import claims
    claim = "Atlas opened in 1998 [4]."
    fact = "Atlas opened in 1998. "
    assert claims(claim, {4: fact + "No tickets are sold after five. It is not accessible by car."})[0]["status"] == "matched"
    for sentence in ("Atlas did not open that year.", "That was not true.", "In 1998 it was not ready."):
        assert claims(claim, {4: fact + sentence})[0]["status"] == "possible contradiction"
    assert claims(claim, {4: "Atlas was not opened in 1998."})[0]["status"] == "possible contradiction"
