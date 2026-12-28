"""Independent scoring, visible timing, and the eligible Auto comparison cohort."""
import json
import threading

import pytest

from llmserver.plan_metrics import PlanMetrics, Sample, p95
from llmserver.planning import PlanOptions, choose_mode
from llmserver.tool_loop import stream_with_tools
from tools.benchmark_plans import CASES, COMPARISON_CASES, correct, run
from tools.compare_json_plans import comparison, measure
from test_adaptive_plans import Script, messages
from test_plan_requirements import TYPED


def test_only_visible_text_starts_timers(monkeypatch):
    times = iter([2, 3, 4])
    monkeypatch.setattr("llmserver.plan_metrics.perf_counter", lambda: next(times))
    sample = Sample(1, "standard")
    for part in ("<thi", "nk>private", "</think>", "draft"):
        sample.observe({"draft": part})
    sample.observe({"stage": "escalating", "planning_mode": "deep"})
    for part in ("<think>reasoning", "</th", "ink>", "final"):
        sample.observe(part)
    sample.observe({"usage": {"completion_tokens": 31}})
    metrics = PlanMetrics()
    metrics.record("auto", sample, True)
    data = metrics.snapshot()["auto"]
    assert data["first_ms"] == data["draft_ms"] == 1000 and data["final_ms"] == 2000
    assert data["p95_total_ms"] == 3000 and data["generated_tokens"] == 31
    assert data["initial_modes"] == {"standard": 1} and data["escalated"] == 1
    assert data["verdicts"] == {"completed": 1} and "private" not in str(metrics.samples)
    assert p95(list(range(1, 101))) == 95 and p95([]) is None


def test_duplicate_json_keys_are_never_correct():
    assert not correct('{"qty":3,"qty":5}', {"qty": 5})


def test_local_json_saves_one_call_and_leaves_the_writer_unchanged():
    cases = [case for case in CASES if isinstance(case[2], dict)]
    assert len(cases) == 18
    for case in cases:
        response = json.dumps(case[2])
        normal, local = Script("[]", response), Script(response)
        for backend in (normal, local):
            backend.name, backend.ctx = "test", 4096
        before, after = measure(normal, case, 42, False), measure(local, case, 42, True)
        assert before["correct"] and after["correct"] and before["calls"] == after["calls"] + 1
        assert normal.calls[-1] == local.calls[-1] and before["generated_tokens"] > after["generated_tokens"]


def test_learned_comparison_requires_one_fewer_call_only_for_standard():
    rows = [dict(case=name, mode="auto", initial_mode=mode, local=local, correct=True, calls=calls,
                 final_ms=100 - int(local), total_ms=105 - int(local))
            for name, mode in (("en-a", "standard"), ("vi-b", "deep"))
            for local, calls in ((False, 3), (True, 2 if mode == "standard" else 3))]
    data = comparison(rows, True)
    assert data["eligible"] == 1 and all(data["gates"].values())
    rows[1]["calls"] += 1
    assert not comparison(rows, True)["gates"]["one_less_call"]


def test_writer_comparison_keeps_local_labels_and_checks_each_answer():
    case = ("en-qty", TYPED, {"id": "QX-283", "qty": 5})
    for constrained in (False, True):
        script = Script(json.dumps(case[2]))
        script.name, script.ctx = "test", 4096
        row = measure(script, case, 42, True, constrained=constrained)
        assert row["correct"] and row["local"] and row["calls"] == 1
        assert ("response_format" in script.calls[0][1]) == row["constrained"] == constrained

    rows = [dict(case=name, mode="auto", initial_mode="deep" if not flag and name == "vi-b" else "standard",
                 constrained=flag, correct=flag or name == "en-a", calls=2 - int(flag),
                 final_ms=100 - int(flag), total_ms=105 - int(flag))
            for name in ("en-a", "vi-b", "vi-c") for flag in (False, True)]
    assert all(comparison(rows, True, writer=True)["gates"].values())
    rows[1]["correct"] = False
    rows[3]["calls"] += 2
    gates = comparison(rows, True, writer=True)["gates"]
    assert not gates["improved"] and not gates["no_extra_calls"]


def test_local_json_eligibility_and_repair():
    for opts in (dict(auto=False), dict(preview=True), dict(approved=("[answer] Answer",)),
                 dict(verify=False), dict(checkpoint=type("Resumed", (), {"resume": True})())):
        policy = PlanOptions("standard", local_json=True, **{"auto": True, **opts})
        assert not policy.local_json_plan(TYPED, [])
    assert not PlanOptions("deep", auto=True, local_json=True).local_json_plan(TYPED, [])
    policy = PlanOptions("standard", auto=True, local_json=True)
    assert not policy.local_json_plan(TYPED, ["web_search"]) and not policy.local_json_plan("Explain JSON", [])
    assert choose_mode(messages(TYPED), "auto") == "standard"
    script = Script('{"id":"A","qty":false}', "[]", '{"id":"A","qty":5}', "[]")
    events = list(stream_with_tools(script, messages(TYPED), threading.Event(), task_plan=policy))
    report = next(e["assessment"] for e in events if "assessment" in e)
    assert report["corrected"] and report["escalated"] and len(script.calls) == 4


@pytest.mark.parametrize("web_chat", [False, True])
def test_benchmark_http_contract(make_server, web_chat):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    row = run(server.client, ("en-format", TYPED, {"qty": 5}), "auto", web_chat=web_chat)
    assert row["initial_mode"] == "standard" and row["selected"] == "deep" and row["escalated"]
    assert row["final_ms"] is not None and (row["draft_ms"] is not None) == web_chat
    assert row["generated_tokens"] > 0 and not row["correct"]
    writer = server.engine_requests()[0]["extras"]["response_format"]
    assert writer["type"] == "json_schema" and writer["json_schema"]["schema"]["required"] == ["id", "qty"]
    assert all("Create a public task plan" not in str(req) for req in server.engine_requests())


def test_benchmark_pairs():
    assert len(COMPARISON_CASES) == len({c[0] for c in COMPARISON_CASES}) == 14
    for en, vi in zip(COMPARISON_CASES[::2], COMPARISON_CASES[1::2]):
        assert en[0][3:] == vi[0][3:] and en[2] == vi[2]
        assert correct(json.dumps(en[2]) if isinstance(en[2], dict) else en[2], en[2])
        assert not correct("wrong", vi[2])
