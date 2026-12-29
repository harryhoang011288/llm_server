"""Consent, goal identity and evidence coverage across plan edits and recovery."""
import threading

import pytest

from llmserver import state
from llmserver.lookups import coverage
from llmserver.plan_execution import ExecutionPlan, paired_lookup
from llmserver.plan_runtime import task_type
from llmserver.planning import PlanOptions, approved_steps, choose_mode
from llmserver.tool_contract import ToolProtocolError
from llmserver.tool_loop import stream_with_tools
from test_adaptive_plans import Script, call, messages, run
from test_plan_execution import assessment, batch, result
from test_plan_recovery import session


def planned(backend, text, **options):
    return list(stream_with_tools(backend, messages(text), threading.Event(), web=True,
                                  task_plan=PlanOptions("standard", **options)))


@pytest.mark.parametrize("prompt", ["Do not search the web. Summarize caching in 2 bullets.",
                                    "Không tìm trên web. Tóm tắt bằng 2 gạch đầu dòng."])
def test_no_web_is_not_a_lookup_requirement(prompt):
    backend = Script('["[web_search] Search online","[answer] Summarize caching"]', "- A\n- B")
    assert choose_mode(messages(prompt), "auto") == "standard" and task_type(prompt) == "format"
    report = assessment(planned(backend, prompt, auto=True))
    assert report["state"] == "done" and not report["escalated"] and not report["notes"]
    assert all("tools" not in opts for _, opts in backend.calls)


@pytest.mark.parametrize("prompt,edited", [("Give 2 bullets", "Give 3 bullets instead"),
                                           ("Viết 2 gạch đầu dòng", "Viết 3 gạch đầu dòng")])
def test_approved_count_replaces_old_check_even_after_resume(tmp_path, prompt, edited):
    steps = approved_steps([dict(tool="answer", label=edited), dict(tool="verify", label="Check for exactly 2 bullet points")])
    cp = session(tmp_path, text=prompt)
    backend = Script("- A\n- B", "- A\n- B\n- C")
    events = planned(backend, prompt, approved=steps, checkpoint=cp)
    assert assessment(events)["corrected"] and "3 bullet points" in backend.calls[1][0][-1]["content"]
    assert "3 bullet points" in events[0]["plan"][-1] and "supersedes" in backend.calls[0][0][-1]["content"]
    again = session(tmp_path, cp.token, text=prompt)
    assert assessment(planned(Script("- A\n- B\n- C"), prompt, checkpoint=again))["state"] == "done"


@pytest.mark.parametrize("prompt", ["Find apple and pear prices.", "Tìm giá táo và lê."])
def test_changed_goal_does_not_resolve_failed_lookup(monkeypatch, prompt):
    hits = iter([[], [result("Pears cost 12")]])
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: next(hits))
    script = Script('["[web_search] Find apple prices","[answer] Report"]', call("web_search", query="apple prices"),
                    '["[web_search] Find pear prices","[answer] Report"]', call("web_search", query="pear prices"),
                    "Pears cost 12 [1].")
    report = assessment(run(script, prompt, web=True))
    assert report["state"] == "insufficient"
    assert [(s["id"], s["state"]) for s in report["steps"] if s["tool"] == "web_search"] == [
        ("1", "insufficient"), ("4", "done")]


def test_reordered_queries_retry_and_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: [result("A price")])
    cp = session(tmp_path)
    backend = Script('["[web_search] Find apples","[web_search] Find pears","[answer] Compare"]',
                     batch(call("web_search", query="pears"), call("web_search", query="apples")), "Both [1] [2].")
    events = planned(backend, "Compare prices", checkpoint=cp)
    assert [e["search"]["step_id"] for e in events if "search" in e] == ["2", "1", "2", "1"]
    graph = ExecutionPlan()
    session(tmp_path, cp.token, action="cancel", step="2").restore(graph, {"web_search"})
    assert not graph.ready("make_file")
    with pytest.raises(ToolProtocolError):
        graph.bind("web_search", "pears")
    graph = ExecutionPlan()
    graph.revise(["[web_search] Find apple prices"])
    step = graph.bind("web_search", "apple prices")
    step.state = "insufficient"
    graph.revise(["[web_search] Check apple prices again"])
    assert graph.bind("web_search", "prices apple") is step and step.attempts == 2


def test_disjoint_parts_do_not_completely_cover_a_document():
    read = coverage(None, "a", 7, 5, 7, 3000)
    read = coverage(read, "a", 7, 1, 3, 3000)
    assert read["next_part"] == 4
    assert coverage(read, "a", 7, 3, 5, 3000)["next_part"] is None
    assert coverage(read, "b", 7, 4, 7, 3000)["next_part"] == 1


@pytest.mark.parametrize("text", ["Summarize the entire document Report.txt", "Tóm tắt toàn bộ tài liệu Report.txt"])
def test_document_deadline_blocks_export_until_resume_covers_all_parts(tmp_path, monkeypatch, text):
    class Library:
        def readable(self, collections):
            return [dict(id="sales", name="Report.txt", collection="demo")]

        def whole(self, doc):
            return [(i, "", f"Sales item {i}. " + "More about quantities. " * 150) for i in range(1, 3)]

        def doc_file(self, doc):
            return __file__, "Report.txt"

    monkeypatch.setattr(state, "KB", Library())
    monkeypatch.setattr("llmserver.lookups.READ_SECONDS", 0)
    cp = session(tmp_path, text=text)

    def read(checkpoint, backend):
        backend.ctx = 3000
        return list(stream_with_tools(backend, messages(text), threading.Event(), kb_collections=["demo"], max_tokens=512,
                                      task_plan=PlanOptions("standard", checkpoint=checkpoint)))

    events = read(cp, Script('["[read_document] Read the whole report","[answer] Summarize sales"]',
                             call("read_document", document="Report.txt"), "Sales grew.", "Sales grew [1]."))
    first = assessment(events)["steps"][0]
    assert first["state"] == "partial" and first["coverage"]["next_part"] == 2
    notes = assessment(events)["notes"]
    assert "Document read incomplete. Next unread part 2 of 2." in notes
    assert "A tool returned no usable result." not in notes
    assert not cp.graph.ready("make_file")
    again = session(tmp_path, cp.token, text=text)
    events = read(again, Script(call("read_document", document="Report.txt", from_part=2), "Sales grew.", "Sales grew [1] [2]."))
    final = assessment(events)["steps"][0]
    assert final["id"] == first["id"] and final["coverage"]["next_part"] is None
    assert final["state"] == "done" and again.graph.ready("make_file")
    again.records[final["id"]]["ts"] -= 301
    again.save()
    fresh = ExecutionPlan()
    session(tmp_path, cp.token, text=text).restore(fresh, {"read_document"})
    assert fresh.steps[0].coverage is None and not fresh.ready("make_file")


def test_expired_lookup_keeps_its_goal_on_resume(tmp_path):
    cp = session(tmp_path)
    cp.graph = ExecutionPlan()
    cp.graph.revise(["[web_search] Find apple prices", "[make_file] Export", "[answer] Report"])
    first = cp.graph.bind("web_search", "apple prices")
    first.state = "done"
    cp.result(first, dict(kind="web", query="apple prices", step_id=first.id), "Apples cost 1")
    cp.records[first.id]["ts"] -= 301
    cp.save()
    graph = ExecutionPlan()
    session(tmp_path, cp.token).restore(graph, {"web_search", "make_file"})
    pear = graph.bind("web_search", "pear prices")
    pear.state = "done"
    assert pear.id != first.id and not graph.ready("make_file")
    retry = graph.bind("web_search", "apple prices")
    assert retry.id == first.id
    retry.state = "done"
    assert graph.ready("make_file")


def test_two_queries_share_one_fresh_record_and_invalidate_together(tmp_path, monkeypatch):
    records = [dict(title="Retail prices", url="https://example.org/r", snippet="Retail 90"),
               dict(title="Wholesale prices", url="https://example.org/w", snippet="Wholesale 75")]
    requests = []

    def search(plan):
        requests.append(plan)
        return records

    monkeypatch.setattr("llmserver.lookups.web_search", search)
    q = "Research and compare retail and wholesale prices."
    cp = session(tmp_path, text=q)
    script = Script('["[web_search] Find retail prices","[web_search] Find wholesale prices","[answer] Compare"]',
                    call("web_search", queries=["retail prices", "wholesale prices"]),
                    "Retail 90 [1]. Wholesale 75 [2].")
    events = planned(script, q, auto=True, checkpoint=cp)
    assert len(requests) == 1 and len(requests[0]) == 2
    assert len(cp.records) == 1 and cp.records["1"]["event"]["also_completed"] == "2"
    assert events[-2]["assessment"]["state"] == "done"
    for cmd, states in (({}, ["done", "done"]), (dict(action="cancel", step="2"), ["pending", "skipped"])):
        restored = session(tmp_path, cp.token, text=q, **cmd)
        graph = ExecutionPlan()
        restored.restore(graph, {"web_search"})
        assert [s.state for s in graph.steps if s.tool == "web_search"] == states
        assert len(restored.records) == (0 if cmd else 1)
    cp.records["1"]["ts"] -= 301
    cp.save()
    graph = ExecutionPlan()
    session(tmp_path, cp.token, text=q).restore(graph, {"web_search"})
    assert len(graph.missing()) == 2


def test_unrelated_hits_do_not_complete_second_lookup():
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
