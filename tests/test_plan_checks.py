"""Verify requested operations separately from tool execution success."""
import pytest

from llmserver.plan_checks import completion_issue, limitation
from llmserver.plan_values import label_target
from test_adaptive_plans import Script
from tools import benchmark_plan_on as bench


@pytest.mark.parametrize("question,result", [
    ("C=12, A=5, B=-1. Which labels exceed 0? Return only the letters in alphabetic order separated by commas.", "A,C"),
    ("B=2, A=5. Nhãn nào lớn hơn 2? Chỉ ghi các chữ cái theo thứ tự bảng chữ cái, cách nhau bằng dấu phẩy.", "A"),
])
def test_threshold_and_order(question, result):
    assert label_target(question) == result
    assert completion_issue(question, "B", set(), [], {})
    assert not completion_issue(question, result, set(), [], {})
    assert not label_target(question + " Explain why.")


def test_clock_needs_evidence_and_table_needs_a_read():
    question = "What is the exact current time in Lima?"
    assert completion_issue(question, "It is 11:00.", set(), [], {})
    assert not completion_issue(question, "It is 11:00.", {"get_datetime"}, [], {})
    assert not limitation(question, {"get_datetime"}, False)
    assert not limitation(question, set(), True)
    assert completion_issue("Total in Items.csv?", "25", {"calculator"}, [1], {})
    assert not completion_issue("Total in Items.csv?", "25", {"analyze_table"}, [1], {})


@pytest.mark.parametrize("question", ["Calculate 9 / 0.", "What is the percentage increase from 0 to 3?",
                                      "What is the current time in Sydney?"])
def test_direct_limitations_do_not_invent_results(question):
    engine = Script()
    engine.name, engine.ctx = "test", 8192
    case = bench.Case("invalid", "math", "en", question, tools=("calculator",))
    row = bench.measure(case, bench.CountCalls(engine, 42), bench.ToolRegistry(None, None).tools)
    assert row["assessment"] == "done" and not row["model_calls"] and not row["tool_calls"]
    assert "undefined" in row["answer"] or "live clock" in row["answer"]


def test_latest_identifier_and_empty_aggregate():
    question = "Old ID TD1. Corrected ID TD2. Return only the corrected ID."
    assert completion_issue(question, "TD1", set(), [], {})
    assert not completion_issue(question, "TD2", set(), [], {})
    assert completion_issue("Sum sales", "0", {"analyze_table"}, [1], {}, ["sum: **no numbers in that column**"])
    retry = ["sum of Cost where City = BOS: **no numbers in that column**", "sum of Cost: **300**"]
    assert not completion_issue("Sum Cost", "300", {"analyze_table"}, [1], {}, retry)
