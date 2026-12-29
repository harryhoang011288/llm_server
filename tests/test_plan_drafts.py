"""An answer that is checked before it is final: the page reads it as a draft, apps only get the checked text."""
import json
import threading

from llmserver import turns
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import call, messages
from test_plan_continuation import Segments

PLAN = ("stop", '["[answer] Compare the plans"]')
QUESTION = "Compare the two plans."


def run(backend, prompt=QUESTION, mode="deep", **opts):
    return list(stream_with_tools(backend, messages(prompt), threading.Event(), task_plan=PlanOptions(mode),
                                  max_tokens=128, **opts))


def parts(events):
    draft = "".join(e["draft"] for e in events if isinstance(e, dict) and "draft" in e)
    return draft, "".join(e for e in events if isinstance(e, str))


def test_draft_comes_as_it_is_written_and_the_answer_after_the_check():
    events = run(Segments(PLAN, ("stop", "Plan A ", "costs ", "10."), ("stop", "[]")))
    assert parts(events) == ("Plan A costs 10.",) * 2
    where = [events.index(e) for e in ({"stage": "drafting"}, {"draft": "costs "}, {"stage": "checking"}, "Plan A costs 10.")]
    assert where == sorted(where)


def test_a_corrected_answer_replaces_the_draft():
    events = run(Segments(PLAN, ("stop", "Plan A."), ("stop", '["coverage"]'), ("stop", "Plan A costs 10, plan B 12."),
                          ("stop", "[]")))
    assert parts(events) == ("Plan A.", "Plan A costs 10, plan B 12.")


def test_a_held_answer_that_is_continued_is_one_draft():
    events = run(Segments(PLAN, ("length", "Plan A costs ten"), ("stop", " and plan B costs twelve."), ("stop", "[]")))
    assert parts(events) == ("Plan A costs ten and plan B costs twelve.",) * 2


def test_text_before_a_tool_call_is_never_the_answer():
    backend = Segments(("stop", '["[look] Look it up", "[answer] Report it"]'),
                       ("tool_calls", "Let me look. ", call("look")), ("stop", "It costs 10."), ("stop", "[]"))
    tool = Tool("look", "Look up a price", {"type": "object", "properties": {}}, lambda args, ctx: "10")
    events = run(backend, "Look up the price.", server_tools=[tool])
    assert parts(events)[1] == "It costs 10."
    kinds = [next(iter(e)) for e in events if isinstance(e, dict)]
    assert kinds.index("draft") < kinds.index("search") < len(kinds) - 1 - kinds[::-1].index("draft")


def test_ordinary_replies_have_no_draft():
    events = run(Segments(PLAN, ("stop", "Plan A ", "costs 10.")), mode="standard")
    assert parts(events) == ("", "Plan A costs 10.")


def saved(status, *events, current=None):
    return turns.answer(events, status, current or {"role": "assistant", "answer": ""})


def test_a_stopped_check_keeps_the_draft_in_the_saved_chat():
    draft = [{"type": "run.stage", "stage": "drafting"}, {"type": "text.draft", "draft": "Let me look."},
             {"type": "tool.completed", "search": {"event_id": "1", "kind": "docs"}},
             {"type": "run.stage", "stage": "drafting"}, {"type": "text.draft", "draft": "<think>hm</think>Plan A"},
             {"type": "text.draft", "draft": " is cheaper."}, {"type": "run.stage", "stage": "checking"}]
    stopped = saved("cancelled", *draft)
    assert stopped["answer"] == "Plan A is cheaper." and stopped["finish"] == "stopped"
    assert stopped["reasoning"] == "hm" and stopped["verification"] == [turns.UNCHECKED]
    done = saved("completed", *draft, {"type": "text.delta", "text": "Plan B is cheaper."})
    assert done["answer"] == "Plan B is cheaper." and "verification" not in done
    assert saved("cancelled", *draft[:3])["answer"] == ""


def test_only_the_page_gets_drafts(make_server):
    from test_app_runs import frames, wait_for_result
    s = make_server("--model", "echo")
    data = dict(messages=[{"role": "user", "content": "Compare the two plans."}], task_plan=True, planning_mode="deep",
                verify_answers=True, max_tokens=200, stream=True)
    app = s.post("/v1/chat/completions", json=data).raise_for_status().text
    assert "draft\"" not in app and "You said" in app
    page = [json.loads(line[6:]) for line in s.post("/app/v1/chat/completions", json=data).text.splitlines()
            if line.startswith("data: {")]
    draft = "".join(e["draft"] for e in page if e.get("type") == "text.draft")
    text = "".join(e["text"] for e in page if e.get("type") == "text.delta")
    assert draft and draft == text
    assert s.post("/app/v1/chat/completions", json={**data, "stream": False}).json()["text"] == text

    url = "/app/v1/conversations/drafted"
    body = {**{k: v for k, v in data.items() if k not in ("messages", "stream")}, "message": "Compare the two plans."}
    rid = s.post(url + "/runs", json=body).raise_for_status().json()["run_id"]
    assert wait_for_result(s, rid)["status"] in ("completed", "incomplete")
    events = frames(s.get(f"/app/v1/runs/{rid}/events"))
    assert "".join(e["draft"] for e in events if e["type"] == "text.draft") == draft
    assert len([e for e in events if e["type"] == "text.draft"]) < 12                # stored in batches, not word by word
    assert s.get(url).json()["messages"][-1]["answer"] == text


def test_saved_plan_keeps_final_steps_and_references_only():
    steps = [dict(tool="web_search", id="1", label="Search", state="pending"),
             dict(tool="verify", id="2", label="Review", state="pending")]
    final = [dict(s, state="done") for s in steps]
    report = dict(steps=final, state="done", notes=[], corrected=False, claims=[{"sources": [1]}], private="hidden")
    row = saved("completed", dict(planning_mode="standard", plan_specialists=True, approved=True),
                dict(plan=["Search", "Review"], steps=steps, plan_id="id"),
                dict(search=dict(event_id="1", step_id="1", status="done", kind="web", results=[{"n": 1}])),
                dict(plan=["Review"], steps=steps), dict(stage="escalating", planning_mode="deep"),
                dict(stage="specialist", specialist="reviewer", local=True), dict(assessment=report),
                dict(type="text.delta", text="Result [1]"), dict(finish_reason="stop"))
    assert row["steps"] == final and len(row["plans"]) == 2
    assert row["assessment"]["claims"][0]["sources"] == [row["searches"][0]["results"][0]["n"]]
    assert "private" not in row["assessment"] and "specialists" not in row and "useSpecialists" not in row
    assert row["runMode"] == "standard" and row["planningMode"] == "deep" and "approved" not in row


def test_saved_plan_retains_resume_identity_on_pause_and_interruption():
    for status, finish in (("paused", "paused"), ("interrupted", "error")):
        row = saved(status, dict(planning_mode="standard", plan_specialists=False),
                    dict(plan=["Write"], plan_id="id", steps=[dict(id="1", tool="answer", state="pending")]),
                    dict(stage="drafting"), dict(type="text.draft", draft="Unfinished"))
        assert row["finish"] == finish and row["planId"] == "id" and "useSpecialists" not in row
        assert row["steps"][0]["id"] == "1" and row["verification"] == [turns.UNCHECKED]


def test_early_and_review_clarifications_have_one_outcome():
    from llmserver.app_events import Outcome
    from llmserver.plan_metrics import Sample

    for piece in (dict(stage="waiting"), dict(assessment=dict(state="waiting", corrected=False))):
        sample, outcome = Sample(0), Outcome()
        sample.observe("Which date?")
        sample.observe(piece)
        outcome.observe(piece)
        assert outcome.status == "waiting_input" and sample.waiting
        assert sample.finish(True)["complete"] == 0
