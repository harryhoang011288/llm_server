"""Planning policy, preview isolation, evidence handling and bounded repairs."""
import json
import threading

import pytest

from llmserver.planning import PlanOptions, approved_steps, choose_mode, plan_frame
from llmserver.tool_contract import ToolProtocolError
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from llmserver.verification import AnswerCheck
from llmserver.websearch import PAGES_TEXT


def messages(text):
    return [{"role": "user", "content": text}]


class Script:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    def stream(self, history, cancel, **options):
        self.calls.append((history, options))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        yield reply
        yield {"finish_reason": "stop", "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}


def call(name, **arguments):
    return {"tool_calls": [{"id": "1", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def run(script, prompt="Compare apples and pears", mode="standard", **opts):
    return list(stream_with_tools(script, messages(prompt), threading.Event(),
                                  task_plan=PlanOptions(mode), **opts))


@pytest.mark.parametrize("prompt,mode", [
    ("Hello", "fast"), ("Rewrite this: compare last year's news", "fast"),
    ("Dịch sang tiếng Anh: tìm tài liệu", "fast"), ("2+3", "standard"),
    ("Find the latest release", "standard"), ("So sánh A và B", "standard"),
    ("Analyze Q3 and Q4 and create a deck", "deep"), ("Create a PPTX", "deep"),
    ("Nghiên cứu các nguồn", "deep"), ("Research this question", "deep"),
    ("First do this, then compare and recommend", "deep"),
])
def test_auto(prompt, mode):
    assert choose_mode(messages(prompt), "auto") == mode
    for override in ("deep", "standard", "fast"):
        assert choose_mode(messages(prompt), override) == override


def test_preview_and_approval():
    calls = []
    tool = Tool("sample-tool", "Example", None, lambda *args: calls.append(1))
    script = Script('["[prepare] Assess", "[sample-tool] Lookup", "[evil] Ignore", "[answer] Report"]')
    events = list(stream_with_tools(script, messages("Compare"), threading.Event(), server_tools=[tool],
                                   task_plan=PlanOptions("standard", preview=True)))
    assert len(script.calls) == 1 and not calls and "tools" not in script.calls[0][1]
    assert events[0]["available"] == ["sample-tool"]
    assert plan_frame(events[0]["plan"])["plan_tools"] == ["prepare", "sample-tool", "answer", "verify"]
    edited = approved_steps([{"label": "Write three lines", "tool": "answer"}, {"label":"Check", "tool":"verify"}])
    script = Script("Answer")
    events = list(stream_with_tools(script, messages("Compare"), threading.Event(), server_tools=[tool], web=True,
                                   task_plan=PlanOptions("standard", approved=edited)))
    assert not calls and len(script.calls) == 1 and "tools" not in script.calls[0][1]
    assert "Write three lines" in script.calls[0][0][-1]["content"]
    assert events[0]["plan"] == list(edited)
    with pytest.raises(ToolProtocolError):
        list(stream_with_tools(script, messages("Compare"), threading.Event(),
                               task_plan=PlanOptions("standard", approved=("[bogus] Unavailable", *edited))))
    for invalid in ([], [{"tool":"answer", "label":"<b>"}], [{"tool":"prepare","label":"only"}],
                    [{"tool":"answer", "label":"X"}] * 2, [{"tool":"answer", "label":"a\nb"}]):
        with pytest.raises(ValueError):
            approved_steps(invalid)


def test_success_does_not_replan(monkeypatch):
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: [
        {"title":"Notes","url":"https://example.org","snippet":"Release 42","text":"Ready"}])
    script = Script('["[web_search] Check notes", "[answer] Report"]',
                    call("web_search", query="release notes"), "Release 42 [1].")
    events = run(script, web=True)
    assert len(script.calls) == 3 and events[-1]["usage"]["total_tokens"] == 30
    assert events[-2]["assessment"]["state"] == "done"
    assert events[2]["search"]["results"][0]["passage"] == "Release 42\nReady"


def test_answer_check_sees_the_whole_page_text(monkeypatch):
    """A page's text can be longer when few pages open: a fact at its end is no unsupported claim."""
    text = ("Older notes. " * 400)[:PAGES_TEXT - 20] + " Release 42 is out."
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: [
        {"title": "Notes", "url": "https://example.org", "snippet": "All release notes", "text": text}])
    script = Script('["[web_search] Check notes", "[answer] Report"]',
                    call("web_search", query="release notes"), "Release 42 is out [1].")
    assert run(script, web=True)[-2]["assessment"]["state"] == "done"


def test_missing_data_revises_once(monkeypatch):
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: [])
    script = Script('["[web_search] Find sales","[answer] Compare"]', call("web_search", query="Q3 sales"),
                    '["[web_search] Check Q4","[answer] Report omissions"]', call("web_search", query="Q4 sales"),
                    "No data is available.")
    events = run(script, web=True)
    assert len([p for p in events if "plan" in p]) == 2
    assert events[2]["search"]["outcome"] == "insufficient"
    assert events[4]["search"]["step_id"] != events[2]["search"]["step_id"]
    assert events[5]["search"]["outcome"] == "insufficient"
    assert events[-2]["assessment"]["state"] == "insufficient"
    assert json.loads(script.calls[2][0][-1]["content"])["results"][0]["success"] is False


def test_deep_repairs_once_without_publishing_original_or_rerunning_tools():
    script = Script('["[answer] Return two points"]', "<think>internal</think>defective",
                    '["coverage","format"]', "- A\n- B", "[]")
    events = run(script, "Compare in 2 bullets", "deep", web=True)
    assert [e for e in events if isinstance(e, str)] == ["- A\n- B"]
    assert events[-3]["assessment"]["corrected"]
    assert events[-1]["usage"]["total_tokens"] == 50
    assert len(script.calls) == 5
    for history, opts in script.calls[2:]:
        assert "tools" not in opts and "internal" not in str(history)


def test_inconclusive_or_worse_review_preserves_original():
    for audit in ("nonsense", TimeoutError(), '["bogus"]'):
        script = Script('["[answer] Explain"]', "Original", audit)
        events = run(script, mode="deep")
        assert events[-2] == "Original" and events[-3]["assessment"]["state"] == "insufficient"
    script = Script('["[answer] Explain"]', "Original", '["math"]', "Worse", '["coverage","math"]')
    events = run(script, mode="deep")
    assert events[-2] == "Original" and not events[-3]["assessment"]["corrected"]
    assert len(script.calls) == 5


def test_checks_and_files():
    checker = AnswerCheck("7*6", True)
    assert checker.report("You said 7*6") == ["Calculator result: 42"]
    assert "mismatch" in checker.report("7*6 = 41.")[0]
    assert "mismatch" not in checker.report("42.")[0]
    assert AnswerCheck("JSON only", False).report("bad")
    assert not AnswerCheck("JSON only", False).report('{"a":1}')
    checker = AnswerCheck("Make a PowerPoint presentation", False)
    assert checker.report("Created")[0].startswith("No generated .pptx")
    checker.add({"search":{"kind":"tool", "status":"done", "files":[{"name":"Q3.pptx","url":"/api/files/id"}]}})
    assert not checker.report("Created")


def test_clarification_is_not_a_completed_task():
    tool = Tool("convert_units", "Convert", None, lambda *args: pytest.fail("no tool"))
    events = run(Script(), "Convert 7 kg", server_tools=[tool])
    assert events[0] == {"stage":"waiting"} and "Which unit" in events[1]


def test_language_format_and_missing_outputs():
    english = "This is a long answer that uses the wrong language."
    assert "Vietnamese" in AnswerCheck("Answer in Vietnamese", False).report(english)[0]
    vi = "Đây là một câu trả lời bằng tiếng Việt."
    assert "English" in AnswerCheck("Write in English", False).report(vi)[0]
    assert not AnswerCheck("How do I create a PowerPoint?", False).report("Open PowerPoint.")
    assert AnswerCheck("Search the web for news", False).report("Maybe")
    checker = AnswerCheck("Create a PowerPoint from the Excel workbook", False)
    assert len(checker.report("Done")) == 1
    assert "pptx" in checker.report("Done")[0]
    assert AnswerCheck("Give 2 bullet points", False).report("- first")


def test_explicit_tools_and_bounded_plan():
    plan = PlanOptions("deep")
    tools = ["web_search", "search_documents", "make_file"]
    text = "Search the web and my documents then create a PowerPoint"
    result = plan.normalize([], tools, text)
    assert set(plan_frame(result)["plan_tools"]) == {*tools, "answer", "verify"}
    assert set(plan_frame(plan.normalize([], [], text))["plan_tools"]) == {"prepare", "answer", "verify"}
    steps = [f"[web_search] Find source {n}" for n in range(10)]
    assert len(plan.normalize(steps, tools, text)) <= 8


def test_real_model_answers_do_not_become_steps():
    plan = PlanOptions("deep")
    text = "Compare Q3 sales of 100 units to Q4 sales of 120 units."
    for bad in ("Q4 sales of 120 units represent a 20% increase compared to Q3 sales of 100 units.",
                "Report a 20% increase", "The result is 20 percent", "Explain why the answer is twenty"):
        result = plan.normalize(["[answer] " + bad], [], text)
        assert bad not in str(result) and "Q3 and Q4" in result[1]
    fruit = "Apples are round and crisp, while oranges are round and juicy."
    result = plan.normalize(["[answer] " + fruit], [], "Compare apples and oranges")
    assert fruit not in str(result) and "Compare" in result[1]
    assert "Compare apples" in str(plan.normalize(["[answer] Compare apples and oranges"], [], "Compare apples and oranges"))


def test_cancel_during_audit():
    script = Script('["[answer] Calculate"]', "Unreviewed")
    cancel = threading.Event()
    stream = stream_with_tools(script, messages("Compare"), cancel, task_plan=PlanOptions("deep"))
    for piece in stream:
        if piece == {"stage":"checking"}:
            cancel.set()
            break
    assert not list(stream)
    assert len(script.calls) == 2


def test_retry_after_incomplete_result():
    values = iter(["", "42"])
    tool = Tool("sample", "Test", {"type":"object","properties":{"x":{"type":"string"}}}, lambda *a: next(values))
    script = Script('["[sample] Get total","[answer] Report"]', call("sample", x="x"),
                    '["[sample] Get it again","[answer] Report"]', call("sample", x="y"), "42")
    events = run(script, server_tools=[tool])
    assert events[2]["search"]["outcome"] == "insufficient"
    assert events[4]["search"]["retry"] and events[5]["search"]["outcome"] == "done"
    assert events[-2]["assessment"]["state"] == "done"


def test_on_always_plans_and_off_never_plans(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    options = dict(verify_answers=True, plan_checkpoint=True)
    for prompt in ("Hello", "Translate this sentence into English."):
        previous = len(server.engine_requests())
        _, events = server.stream(prompt, planning_mode="on", **options)
        assert next(e["planning_mode"] for e in events if "planning_mode" in e) == "standard"
        plan = next(e for e in events if "plan" in e)
        assert plan["plan_tools"] == ["answer", "verify"] and plan["plan_id"]
        assert len(server.engine_requests()) == previous + 1

    prompt = "Research the history of apples."
    _, events = server.stream(prompt, planning_mode="on", task_plan=True, **options)
    assert next(e["planning_mode"] for e in events if "planning_mode" in e) == "deep"
    assert any(e.get("plan") for e in events)

    for mode, enabled in (("off", False), ("off", True), ("on", False)):
        previous = len(server.engine_requests())
        answer, events = server.stream(prompt, planning_mode=mode, task_plan=enabled, **options)
        assert answer and len(server.engine_requests()) == previous + 1
        assert not any(set(e) & {"plan", "plan_id", "planning_mode", "specialist", "assessment"} for e in events)
    assert server.chat(prompt, planning_mode="off", task_plan=True, plan_preview=True).status_code == 400
    stats = server.get("/api/monitor").json()["planning"]
    assert stats["on"]["requests"] == stats["off"]["requests"] == 3


def test_on_preserves_native_writer_and_off_preserves_web_exclusion(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    server.stream("Return JSON only with key total (integer).", planning_mode="on", verify_answers=True)
    assert server.engine_requests()[0]["extras"]["response_format"]["type"] == "json_schema"
    server.stream("Do not search the web. Discuss this.", web_search=True, planning_mode="off")
    assert "web_search" not in server.engine_requests()[-1]["tools"]


def test_preview_http(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    opts = dict(task_plan=True, planning_mode="auto", web_search=True)
    assert server.chat("news", plan_preview=True, stream=True, **opts).status_code == 400
    assert server.chat("hello", planning_mode="invalid").status_code == 422
    data = server.chat("news", plan_preview=True, **opts).raise_for_status().json()
    assert data["mode"] == "standard" and "web_search" in data["available"]
    assert len(server.engine_requests()) == 1
    answer, events = server.stream("news", approved_plan=[dict(tool="answer", label="Answer briefly")], **opts)
    assert "Hello" in answer and not any(e.get("search") for e in events)
    assert len(server.engine_requests()) == 2
    answer, events = server.stream("hello", **opts)
    assert "Hello" in answer and not any("plan" in e for e in events)
    assert len(server.engine_requests()) == 3


def test_old_specialist_flag_is_ignored(make_server):
    from conftest import FAKE_ENGINE
    from llmserver.chat_service import ChatRequest

    assert "plan_specialists" not in ChatRequest.model_json_schema()["properties"]
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    question = "Compare our results at 240 and 312 and calculate the increase."
    for flags in ({}, {"plan_specialists": True}, {"plan_specialists": False}):
        start = len(server.engine_requests())
        text, events = server.stream(question, task_plan=True, planning_mode="standard", verify_answers=True, **flags)
        assert text and len(server.engine_requests()) == start + 2
        assert any(event.get("plan") for event in events) and any(event.get("assessment") for event in events)
        assert not any({"specialist", "plan_specialists"} & event.keys() or event.get("stage") == "specialist"
                       for event in events)


def test_deep_search_keeps_review_without_an_extra_analysis_call(monkeypatch):
    hits = [{"title": "Report", "url": "https://example.org", "snippet": "Costs were 240 then 312."}]
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: hits)
    script = Script('["[web_search] Find costs","[answer] Compare costs"]', call("web_search", query="costs"),
                    "Costs were 240 then 312 [1].", "[]")
    events = run(script, "Research and compare costs from two sources.", mode="deep", web=True)
    assert len(script.calls) == 4 and "tools" not in script.calls[-1][1]
    assert "Audit the answer" in script.calls[-1][0][0]["content"]
    assert not any("specialist" in piece for piece in events)
    assert [e for e in events if isinstance(e, str)] == ["Costs were 240 then 312 [1]."]
    assert events[-1]["usage"]["completion_tokens"] == 8


def test_rejected_review_tool_call_still_counts_towards_the_budget():
    tool = call("calculator", expression="2+3")
    script = Script('["[answer] Compare both totals"]', "30%", tool)
    question = "Compare our results at 240 and 312 and calculate the increase."
    stream = list(stream_with_tools(script, messages(question), threading.Event(),
                                    task_plan=PlanOptions("deep", tokens=600)))
    assert script.calls[1][1]["max_tokens"] == 598
    report = next(event["assessment"] for event in stream if "assessment" in event)
    assert "Model review was inconclusive." in report["notes"]
    assert [piece for piece in stream if isinstance(piece, str)] == ["30%"]
    assert stream[-1]["usage"]["completion_tokens"] == 6
    assert not any("search" in item for item in stream)
