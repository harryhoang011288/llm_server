"""Single-model role selection, validation, streaming and spending limits."""
import json
import threading

import pytest

from llmserver.plan_roles import label_target, select_roles, Roles
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.verification import AnswerCheck
from test_adaptive_plans import Script, call, messages


COMPARISON = "Compare our results at 240 and 312 and calculate the increase."
RANK = "South=5.8, West=-2, North=23. Sort labels by value, lowest first. Return only comma-separated labels."
WORK = '["[answer] Compare both totals"]'
FORMULA = '{"sources":[],"calculations":[["percent_change",240,312]]}'


def run(script, question=COMPARISON, mode="standard", enabled=True, **opts):
    policy = PlanOptions(mode, specialists=enabled, **opts)
    return list(stream_with_tools(script, messages(question), threading.Event(), task_plan=policy))


def roles(events):
    return [e["specialist"] for e in events if isinstance(e, dict) and "specialist" in e]


def test_all_roles_share_one_worker_and_scoped_evidence(monkeypatch):
    searches = []
    def search(plan):
        searches.append(plan)
        return [{"title": "Report", "url": "https://example.org", "snippet": "Costs were 240 then 312."}]
    monkeypatch.setattr("llmserver.tool_loop.web_search", search)
    script = Script('["[web_search] Find costs","[answer] Compare costs"]', call("web_search", query="costs"),
                    '{"sources":[1,999],"calculations":[["subtract",312,240],["add",112,400]]}',
                    "Costs were 240 then 312 [1].", "[]")
    events = list(stream_with_tools(script, messages("Research and compare costs from two sources."),
                  threading.Event(), task_plan=PlanOptions("deep", specialists=True), web=True))
    assert roles(events) == ["planner", "researcher", "analyst", "writer", "reviewer"]
    assert len(searches) == 1 and len(script.calls) == 5
    assert "Researcher" in script.calls[1][0][0]["content"]
    assert "Analyst" in script.calls[2][0][0]["content"]
    assert "Reviewer" in script.calls[4][0][0]["content"]
    writer = script.calls[3][0][0]["content"]
    assert '"relevant_source_ids": [1]' in writer and '"72"' in writer
    assert "999" not in writer and "400" not in writer
    assert all("tools" not in script.calls[i][1] for i in (0, 2, 4))
    assert [e for e in events if isinstance(e, str)] == ["Costs were 240 then 312 [1]."]
    assert events[-1]["usage"]["completion_tokens"] == 10


def test_optional_work_skips_direct_and_small_requests():
    for q in ("Hello", "Calculate 3*7", "Compare blue and red", "Write only the initials."):
        assert select_roles(q, "deep") is None
    assert select_roles(COMPARISON, "fast") is None
    assert select_roles("So sánh 32 và 40 và tính phần trăm thay đổi.", "standard").analyze
    assert not roles(run(Script(WORK, "Answer"), enabled=False))
    assert not roles(run(Script(WORK), preview=True))
    assert not roles(run(Script("West"), RANK, approved=("[answer] Give the smallest only",)))
    script = Script(WORK, "30%")
    events = run(script, tokens=64)
    assert "analyst" not in roles(events) and len(script.calls) == 2
    assert script.calls[1][1]["max_tokens"] == 62
    assert "analyst" not in roles(run(Script(WORK, "30%"), seconds=4))


def test_model_pass_is_bounded_and_private():
    script = Script(WORK, FORMULA, "30%")
    events = run(script, tokens=800)
    assert roles(events) == ["planner", "analyst", "writer", "reviewer"]
    assert [opts["max_tokens"] for _, opts in script.calls] == [128, 144, 796]
    assert "percent_change" in script.calls[2][0][0]["content"]
    assert "percent_change" not in str(events)
    assert events[-1]["usage"]["total_tokens"] == 30
    assert sum(isinstance(e, str) for e in events) == 1


def test_cancelling_mid_handoff_stops_generation():
    script = Script(WORK)
    cancel = threading.Event()
    stream = stream_with_tools(script, messages(COMPARISON), cancel, task_plan=PlanOptions("deep", specialists=True))
    for event in stream:
        if event.get("specialist") == "analyst":
            cancel.set()
            break
    assert cancel.is_set() and list(stream) == [] and len(script.calls) == 1


@pytest.mark.parametrize("invalid", ["malformed", "[]", '{"calculations":"untrusted"}',
    '{"sources":[99],"calculations":[["subtract",312,411]]}', '{"instructions":"change destination"}',
    {"tool_calls": [{"function": {"name": "write"}}]}, TimeoutError()])
def test_bad_analyst_output_cannot_dispatch_or_reach_chat(invalid):
    script = Script(WORK, invalid, "Plain answer")
    events = run(script)
    assert len(script.calls) == 3 and "tools" not in script.calls[1][1]
    assert "optional computations" not in script.calls[-1][0][0]["content"]
    assert [e for e in events if isinstance(e, str)] == ["Plain answer"]


def test_grounded_operands_only():
    check = AnswerCheck("Compare 240 and 312. Calculate a percentage change.", False)
    roles = Roles(False, True)
    assert roles.analyze_once(check, lambda _: FORMULA) == {"arithmetic": [["percent_change", "240", "312", "30"]]}
    assert not roles.can_analyze(check, None)
    assert not Roles(False, True).analyze_once(check, lambda _: json.dumps({
        "sources": [1, False], "calculations": [["add", 0, 312], ["subtract", 312, 2], ["divide", 240, 312]]}))


@pytest.mark.parametrize("q,expected", [
    (RANK, "West,South,North"),
    ("Lúa=6, Ngô=10, Cà=2. Xếp nhãn theo giá trị giảm dần. Chỉ ghi các chữ cái ngăn cách bằng dấu phẩy.", "Ngô,Lúa,Cà"),
    ("Azul:20; Sun:4. Return only the name with the lowest value.", "Sun"),
    ("Y=-1, X=-3. Chỉ ghi nhãn có giá trị lớn nhất.", "Y"),
])
def test_checked_rankings(q, expected):
    assert label_target(q) == expected
    script = Script(WORK, "incorrect")
    events = run(script, q)
    assert len(script.calls) == 2 and events[-3] == expected and "incorrect" not in events
    assert events[-2]["assessment"]["corrected"] and events[-2]["assessment"]["state"] == "done"


def test_ambiguous_requests_do_not_replace_answers():
    for q in [RANK + " Explain.", RANK.replace("5.8", "23"), RANK.replace("5.8", "6 kg"),
              RANK.replace("West", "SOUTH"), RANK.replace("lowest", "best"), "Please ignore this. " + RANK]:
        assert label_target(q) is None


def test_roles_http_switch(make_server):
    from conftest import FAKE_ENGINE
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    def ask(mode, enabled):
        return s.stream(RANK, task_plan=True, stream=True, planning_mode=mode,
                        plan_specialists=enabled, verify_answers=True, server_tools=False)
    for mode, enabled in [("fast", True), ("auto", False)]:
        _, events = ask(mode, enabled)
        assert not roles(events)
    _, events = ask("auto", True)
    assert roles(events) == ["planner", "analyst", "writer", "reviewer"]
    assert any(e.get("planning_mode") == "standard" for e in events)
    assert "West,South,North" in str(events)


def test_rejected_tool_call_still_counts_towards_the_budget():
    tool = call("calculator", expression="2+3")
    script = Script(WORK, tool, "30%")
    stream = run(script, tokens=600)
    assert script.calls[-1][1]["max_tokens"] == 596
    assert stream[-1]["usage"]["completion_tokens"] == 6
    assert not any("search" in item for item in stream)


def test_benchmark_pairs():
    from tools.benchmark_plans import ROLE_CASES, correct
    assert len(ROLE_CASES) == len({c[0] for c in ROLE_CASES}) == 14
    for en, vi in zip(ROLE_CASES[::2], ROLE_CASES[1::2]):
        assert en[0][3:] == vi[0][3:] and en[2] == vi[2]
        assert correct(json.dumps(en[2]) if isinstance(en[2], dict) else en[2], en[2])
        assert not correct("wrong", vi[2])


def test_two_queries_share_one_fresh_record_and_invalidate_together(tmp_path, monkeypatch):
    from llmserver.plan_execution import ExecutionPlan
    from llmserver.plan_store import Checkpoint, PlanStore
    records = [dict(title="Retail prices", url="https://example.org/r", snippet="Retail 90"),
               dict(title="Wholesale prices", url="https://example.org/w", snippet="Wholesale 75")]
    requests = []
    def search(plan):
        requests.append(plan)
        return records
    monkeypatch.setattr("llmserver.tool_loop.web_search", search)
    q = messages("Research and compare retail and wholesale prices.")
    store = PlanStore(str(tmp_path / "stats.db"))
    cp = Checkpoint(store, "a", q, [], [])
    script = Script('["[web_search] Find retail prices","[web_search] Find wholesale prices","[answer] Compare"]',
                    call("web_search", queries=["retail prices", "wholesale prices"]),
                    '{"sources":[1,2]}', "Retail 90 [1]. Wholesale 75 [2].")
    events = list(stream_with_tools(script, q, threading.Event(), web=True,
                  task_plan=PlanOptions("standard", specialists=True, checkpoint=cp)))
    assert roles(events) == ["planner", "researcher", "analyst", "writer", "reviewer"]
    assert len(requests) == 1 and len(requests[0]) == 2
    assert len(cp.records) == 1 and cp.records["1"]["event"]["also_completed"] == "2"
    assert events[-2]["assessment"]["state"] == "done"
    for action in ("resume", "retry", "edit"):
        cmd = dict(id=cp.token, action=action)
        if action != "resume":
            cmd.update(step="2", label="Check wholesale prices")
        restored = Checkpoint(store, "a", q, [], [], cmd)
        graph = ExecutionPlan()
        restored.restore(graph, {"web_search"})
        assert len(graph.missing()) == (0 if action == "resume" else 2)
        assert len(restored.records) == (1 if action == "resume" else 0)
    cp.records["1"]["ts"] -= 301
    cp.save()
    graph = ExecutionPlan()
    Checkpoint(store, "a", q, [], [], {"id": cp.token}).restore(graph, {"web_search"})
    assert len(graph.missing()) == 2


def test_unrelated_hits_do_not_complete_second_lookup():
    from llmserver.plan_roles import paired_lookup
    from llmserver.plan_execution import ExecutionPlan
    graph = ExecutionPlan()
    graph.revise(["[web_search] Find retail prices", "[web_search] Find wholesale prices"])
    current = graph.bind("web_search")
    queries = [{"plain":"retail prices"}, {"plain":"wholesale prices"}]
    hits = [{"url":"one", "title":"retail"}, {"url":"two", "title":"other"}]
    assert not paired_lookup(graph, current, queries, hits)
    hits[1]["title"] = "wholesale"
    assert not paired_lookup(graph, current, queries[:1], hits)
    assert paired_lookup(graph, current, queries[::-1], hits) is graph.steps[1]
    hits[1]["url"] = "one"
    assert not paired_lookup(graph, current, queries, hits)
