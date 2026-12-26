"""The displayed checks, draft review and correction should agree on the requested output."""
import json
import threading

import pytest

from llmserver.plan_requirements import requirements
from llmserver.planning import PlanOptions, choose_mode, with_plan
from llmserver.tool_loop import stream_with_tools
from llmserver.verification import AnswerCheck
from test_adaptive_plans import Script, messages, run


PARTS = "Explain briefly\n1. Explain deployment costs\n2. Explain deployment risks\n3. Explain deployment timelines"
TYPED = "QX-283 has 5 units. Return JSON only with keys id (string), qty (integer)."
VI = "QX-283 có 5 đơn vị. Chỉ trả về JSON với khóa id (chuỗi), qty (số nguyên)."


@pytest.mark.parametrize("prompt,mode,check", [
    ("Summarize caching in 2 bullets.", "standard", "2 bullet points"),
    ("Tóm tắt bằng 3 gạch đầu dòng.", "standard", "3 gạch đầu dòng"),
    ("Use sections: Goals, Risks, and Timeline.", "standard", "3 section headings"),
    ("Viết các mục: Mục tiêu, Rủi ro.", "standard", "2 tiêu đề"),
    ("Briefly cover\n- Price\n- Shipping", "standard", "2 parts"),
    (PARTS, "deep", "3 parts"),
    (TYPED, "standard", "2 JSON fields and types"),
    (VI, "standard", "2 trường JSON và kiểu dữ liệu"),
])
def test_plan_shows_the_checks_even_with_invalid_planner_output(prompt, mode, check):
    assert choose_mode(messages(prompt), "auto") == mode
    assert choose_mode(messages(prompt), "fast") == "fast"
    for proposed in ([], ["[answer] Write the answer"]):
        steps = PlanOptions(mode).normalize(proposed, [], prompt)
        assert steps[-2].startswith("[answer] ") and "Write the answer" not in steps[-2]
        assert steps[-1].startswith("[verify] ") and check in steps[-1]
        assert "QX-283" not in str(steps)
        assert all(len(s) <= 120 and s.isprintable() for s in steps)
        assert not any(s.startswith("[verify]") for s in PlanOptions(mode, verify=False).normalize(proposed, [], prompt))


def test_keep_automatic_progress_out_of_answer_but_keep_edits_and_tools():
    steps = ["[prepare] Identify the outcomes", "[answer] Explain deployment costs", "[verify] Check each part"]
    original = messages(PARTS)
    assert with_plan(original, steps) == original
    edited = with_plan(original, steps, approved=True)
    assert all(s.split("] ")[1] in edited[-1]["content"] for s in steps)
    tool = with_plan(original, [steps[0], "[web_search] Find prices", *steps[1:]])[-1]["content"]
    assert "Find prices" in tool and "Identify the outcomes" not in tool and "Check each part" not in tool
    assert original == messages(PARTS)
    script = Script(json.dumps(steps[:2]), "Costs, risks and timelines.", "[]")
    events = run(script, PARTS, "deep")
    assert script.calls[1][0] == original
    assert json.loads(script.calls[2][0][-1]["content"])["steps"][-1] == "Check coverage of all 3 parts"
    assert events[-3]["assessment"]["state"] == "done"


def test_each_part_must_have_support_and_a_revision_cannot_swap_omissions():
    original = "Deployment costs are low."
    script = Script("[]", original, "Deployment risks and timelines are uncertain.")
    events = run(script, PARTS)
    report = events[-2]["assessment"]
    assert [r["matched"] for r in report["parts"]] == [True, False, False]
    assert not report["corrected"] and report["state"] == "insufficient"
    assert [e for e in events if isinstance(e, str)] == [original]
    assert "Requested part 2" in script.calls[-1][0][-1]["content"]
    updated = run(Script("[]", original, "Costs, risks and timelines."), PARTS)
    assert updated[-2]["assessment"]["corrected"] and updated[-2]["assessment"]["state"] == "done"


@pytest.mark.parametrize("prompt", [TYPED, VI])
def test_json_repairs_consider_case_sensitive_keys_and_types(prompt):
    check = AnswerCheck(prompt, False)
    assert check.report('{"id":"QX-283","qty":5}') == []
    assert check.report('{"id":"QX-283","qty":true}') == ["Requested JSON field 2 must have type integer."]
    assert check.report('{"ID":"QX-283","qty":5}') == ["Requested JSON field 1 is missing."]
    assert check.report('{"id":1,"qty":5.0}') and check.report("[]")
    assert check.report('{"id":"QX-283","qty":5,"qty":5}')
    assert check.report('{"id":"QX-283","qty":NaN}')
    bad, good = '{"id":"QX-283","qty":"5"}', '{"id":"QX-283","qty":5}'
    script = Script("[]", bad, good)
    events = run(script, prompt)
    assert [e for e in events if isinstance(e, str)] == [good]
    assert events[-2]["assessment"]["corrected"] and len(script.calls) == 3
    assert "tools" not in script.calls[-1][1]


def test_json_fields_are_bounded_and_ambiguous_specs_get_syntax_checks_only():
    check = AnswerCheck('Return only JSON with exactly these keys "ID" (string) and ok (boolean).', False)
    assert not check.report('{"ok":true,"ID":"k"}')
    assert check.report('{"ID":"k","ok":true,"extra":null}') == ["Remove unrequested JSON fields."]
    assert requirements("Return JSON with only the keys id and qty.").exact
    for prompt in ("JSON only with keys user.name, details.", "JSON only with keys id, id.",
                   "JSON only with keys " + ", ".join(f"key{x}" for x in range(13))):
        assert not requirements(prompt).fields
        assert not AnswerCheck(prompt, False).report("{}")
        assert AnswerCheck(prompt, False).report("oops")


def test_section_mentions_do_not_substitute_for_headings():
    check = AnswerCheck("Write sections: Goals, Risks, and Timeline.", False)
    assert not check.report("## Goals\nImprove search.\n**Risks:** Latency.\n3. Timeline\nJune.")
    assert check.report("Goals\nManage risks.\nTimeline: June.") == ["Requested section 2 is missing."]
    assert check.report("Goals\n```\nRisks\n```\nTimeline") == ["Requested section 2 is missing."]


@pytest.mark.parametrize("prompt", ["Give 2-4 bullets.", "Give at most 4 bullet points.",
                                    "Give 3 bullets per section.", "Viết ít nhất 2 gạch đầu dòng."])
def test_avoid_inventing_exact_counts(prompt):
    assert not requirements(prompt).bullets
    assert not AnswerCheck(prompt, False).report("- First\n- Second\n- Third")


def test_avoid_turning_data_into_instructions():
    for prompt in ("Choose one\n- Low cost\n- Fast shipping", "Read this example\n```\n" + PARTS + "\n```",
                   "<file name='a'>" + PARTS + "</file>\nSummarize it."):
        assert not requirements(prompt).parts
        assert not AnswerCheck(prompt, False).report("Fast shipping.")
    assert choose_mode(messages("Rewrite this: give 2 bullets"), "auto") == "fast"
    assert AnswerCheck("Give 2 bullets", False).report("- First\n```\n- Second\n```")
    assert not requirements("Write a JSON parser in Python.").json_output
    assert not requirements("Return JSON examples and explain each one.").json_output
    long_list = "\n".join(f"- Explain item {i}" for i in range(14))
    assert choose_mode(messages(long_list), "auto") == "deep"
    assert not requirements(long_list).parts


@pytest.mark.parametrize("local", [True, False])
def test_preview_and_live_steps_match_and_auto_review_runs_once(local):
    given = messages(TYPED)
    preview = list(stream_with_tools(Script("[]"), given, threading.Event(),
                   task_plan=PlanOptions("standard", preview=True, auto=True)))
    script = Script(*([] if local else ["[]"]), '{"id":"A","qty":false}', "[]", '{"id":"A","qty":5}', "[]")
    policy = PlanOptions("standard", auto=True, local_json=local)
    events = list(stream_with_tools(script, given, threading.Event(), task_plan=policy))
    assert preview[0]["plan"] == events[0]["plan"] and preview[0]["steps"] == events[0]["steps"]
    assert events[-3]["assessment"]["corrected"] and events[-3]["assessment"]["escalated"]
    assert sum(e.get("stage") == "correcting" for e in events if isinstance(e, dict)) == 1
    assert len(script.calls) == (4 if local else 5)
