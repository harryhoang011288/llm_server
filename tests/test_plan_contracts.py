"""Post-repair verification checks explicit requirements, independently of routing and retry policy."""
import threading
import pytest

from llmserver.plan_checks import completion_issue
from llmserver.plan_contracts import output_issue, plain_conversation, writing_request
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.verification import AnswerCheck
from test_adaptive_plans import Script, messages


@pytest.mark.parametrize("question,valid,invalid", [
    ("How many? Number only.", "-1,300.50", "14:30"),
    ("Còn bao nhiêu? Chỉ ghi số.", "23", "Ba thùng."),
    ("Our options changed. Reply only lift or stairs.", "Stairs.", "yes"),
    ("Tiếp tục. Chỉ ghi mở hoặc đóng.", "mở", "mơ"),
    ("When is it? HH:MM only.", "22:57", "23:61"),
    ("Give only a JSON array of names.", '["Jo"]', '{"users":["Jo"]}'),
    ("Chỉ ghi mảng JSON.", "[]", "[bad]"),
])
def test_last_instruction(question, valid, invalid):
    assert not output_issue(question, valid, [])
    assert output_issue(question, invalid, [])


@pytest.mark.parametrize("q", ["Write about 250 to 400 words.", "Write 150-200 words per section.",
                               "Write 400–500 words each.", "The report has 300 to 500 words.",
                               "Write 300–400 words and 200–250 words.", "Write 500 to 200 words."])
def test_no_ambiguous_length(q):
    assert not writing_request(q)


def test_whole_answer_length_headings_and_figures():
    q = ("We trained 45 drivers on 12 routes. Write in English, 100 to 200 words. Use both figures as digits. "
         "Use these headings in order, each on its own line. Context / Plan")
    text = "## Context\n45 and 12\n**Plan**\n" + "good " * 95
    assert not output_issue(q, text, [])
    assert 'missing' in output_issue(q, text.replace("12", "112"), [])
    assert 'headings' in output_issue(q, text.replace("Plan", "Next"), [])
    assert 'words' in output_issue(q, text + "ok " * 101, [])
    assert 'words' in output_issue("Viết bằng tiếng Việt, từ 200 đến 300 từ.", "Quá ngắn.", [])


def test_search_needs_evidence_and_ordered_arithmetic():
    q = ("Use a web search. Use the calculator tool after searching. "
         "Put just the numeric result on the last line.")
    check = AnswerCheck(q, False)
    calc = {"search":dict(status="done", kind="tool", outcome="done", tool="calculator")}
    check.add(calc)
    check.add({"search":dict(status="done", kind="web", outcome="done", results=[])})
    assert "search results" in output_issue(q, "12", check.actions)
    check.add({"search":dict(status="done", kind="web", outcome="done", results=[{"n":1, "passage":"Six."}])})
    assert "calculator" in output_issue(q, "12", check.actions)
    check.add(calc)
    assert "final line" in output_issue(q, "12 [1]", check.actions)
    assert not output_issue(q, "6 [1] + 6 [1]\n12", check.actions)
    assert not output_issue("Do not search the web. Put just the number on the last line.", "12", [])


def test_empty_filtered_ranking_can_be_superseded():
    check = lambda results: completion_issue("Highest score?", "Red", {"analyze_table"}, [object()], {}, results)
    empty = "test.csv: 12 rows, 0 match where Cost > 50"
    assert check([empty])
    assert not check([empty, "test.csv: 12 rows, 5 match where Cost > 5"])
    assert not completion_issue("Count of matches?", "0", {"analyze_table"}, [1], {}, [empty])


def test_history_guard_and_report_only_verification():
    q = "And how many now? Number only."
    history = [*messages("I have a few bags."), dict(role="assistant", content="How many?"), *messages(q)]
    assert plain_conversation(history, q)
    assert not plain_conversation([dict(role="system", content="Use words."), *history], q)
    assert not plain_conversation([dict(role="tool", content="bad"), *history], q)
    engine = Script("I cannot tell.")
    frames = list(stream_with_tools(engine, history, threading.Event(),
                                    task_plan=PlanOptions("standard", auto=True, local_simple=True)))
    assert len(engine.calls) == 1 and not any(f.get("stage") == "escalating" for f in frames if isinstance(f, dict))
    assert "".join(f for f in frames if isinstance(f, str)) == "I cannot tell."
    assert next(f["assessment"]["state"] for f in frames if isinstance(f, dict) and "assessment" in f) == "insufficient"
