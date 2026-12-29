"""End-to-end typed table planning, using real office tools and alternate data and headers."""
import json
import pytest

from llmserver.plan_rows import row_plan
from llmserver.planning import PlanOptions
from llmserver.tool_registry import ToolRegistry
from test_plan_final import answer
from test_plan_tables import stream
from tools.benchmark_workflows import attachment, workbook

FILTER = "Read Debits.csv, where Stage = Done and Area != North. Sum max(0, Units * Price - Paid). Give only the number."
GROUP = "Use Debits.csv group by Area. Sum Units * Price. Give only the Area with the highest value."
JOIN = ("Inner join Debits.csv with Credit.xlsx on exact Code, where Stage = Done. Sum Units * Price - Credit. "
        "Return only JSON with n for count and net for result.")
OMIT = ("In Debits.csv remove one row at a time. Sum Units * Price. "
        "Return JSON with code for the removed Code and bill for the smallest result, ties by code A to Z.")
BODY = b"Code,Area,Units,Price,Paid,Stage\nA1,East,2,5,12,Done\nA2,West,3,4,2,Done\nA3,North,9,1,3,Done\nA4,East,1,2,1,Draft\n"


@pytest.fixture(scope="module")
def tool():
    return ToolRegistry(None, None).tools["analyze_table"]


@pytest.fixture
def files():
    return [attachment("Credit.xlsx", workbook({"Totals": [["Credit", "Code"], [1, "A2"], [4, "A1"],
                                                          [7, "A4"], [20, "A5"]]})),
            attachment("Debits.csv", BODY)]


@pytest.mark.parametrize("prompt, expected", [
    (FILTER, "10"),
    (GROUP + " Break ties by name A to Z.", "East"),
    (JOIN, {"n": 2, "net": 17}),
    (OMIT, {"code": "A2", "bill": 21}),
])
def test_checked_rows_and_projection(tool, files, prompt, expected):
    calls, frames = stream(tool, files, prompt, policy=PlanOptions("deep", auto=True))
    text, result = answer(frames)
    assert not calls and (json.loads(text) if isinstance(expected, dict) else text) == expected
    assert result["state"] == "done"
    jobs = [e["search"] for e in frames if "search" in e and e["search"]["status"] == "done"]
    assert len(jobs) == (2 if prompt == JOIN else 1)
    assert all("rows" in job["query"] and job["tool"] == "analyze_table" for job in jobs)
    if prompt == FILTER:
        assert "Stage = Done and Area != North" in jobs[0]["summary"]


def test_sheet_change_uses_named_order_even_if_tabs_and_columns_are_reversed(tool):
    book = workbook({"Blue": [["Cost", "Code"], [1, "T1"], [8, "T2"]],
                     "Red": [["Code", "Cost"], ["T2", 12], ["T3", 3]]})
    prompt = "Open July.xlsx compare sheet Red and sheet Blue. Sum Cost. Give only Blue minus Red."
    calls, frames = stream(tool, [attachment("July.xlsx", book)], prompt)
    assert not calls and answer(frames)[0] == "-6"
    jobs = [e["search"] for e in frames if "search" in e and e["search"]["status"] == "done"]
    assert "sheet Red" in jobs[0]["summary"] and "sheet Blue" in jobs[1]["summary"]


@pytest.mark.parametrize("prompt", [
    JOIN.replace("exact Code", "exact Unknown"), JOIN.replace("n for", "net for"),
    FILTER.replace("Stage", "State"), FILTER.replace(" and ", " or "), GROUP + " Show your work.",
    FILTER.replace("where", "where not"), FILTER.replace("Sum", "Use a calculator to sum"),
    JOIN.replace("Debits.csv", "Other.csv"), OMIT.replace("removed Code", "removed ID"),
])
def test_cannot_ignore_unknown_scope_or_output(files, prompt):
    assert not row_plan(prompt, files, None)


@pytest.mark.parametrize("policy,options", [(False, {}), (PlanOptions("standard"), {}),
                                             (None, {"parallel_tool_calls": False}), (None, {"tool_choice": "none"})])
def test_only_authorized_automatic_plans_can_read_both_tables(tool, files, policy, options):
    calls, frames = stream(tool, files, JOIN, "[]", "Ask for clarification.", policy=policy, **options)
    assert calls and not any("search" in f for f in frames)


@pytest.mark.parametrize("prompt,body", [
    (GROUP, BODY), (JOIN, BODY.replace(b"A2", b"A1")), (OMIT, BODY.replace(b"A2", b"A1")),
    (FILTER, BODY.replace(b"Done", b"Draft")), (FILTER, BODY.replace(b"3,4", b"x,4")),
    (FILTER, BODY + b"A6,East,1,1,0,Done\n" * 110),
])
def test_ties_duplicate_ids_empty_filters_bad_data_and_truncation_are_inconclusive(tool, files, prompt, body):
    files[-1] = attachment("Debits.csv", body)
    calls, frames = stream(tool, files, prompt)
    assert not calls and answer(frames)[1]["state"] == "insufficient"
    assert "could not verify" in answer(frames)[0]


def test_unknown_metric_reaches_writer_with_selected_data(tool, files):
    prompt = FILTER.replace("Sum max(0, Units * Price - Paid)", "Estimate the risk score")
    calls, frames = stream(tool, files, prompt, "I need a risk model.")
    assert len(calls) == 1 and not calls[0][1].get("tools")
    assert "A2" in calls[0][0][-1]["content"] and "A3" not in calls[0][0][-1]["content"]
    assert answer(frames)[1]["state"] == "insufficient"


def test_compact_expression_and_filter(tool, files):
    prompt = "In Debits.csv, sum Price * Units where Area = East. Number only."
    calls, frames = stream(tool, files, prompt)
    assert not calls and answer(frames)[0] == "12"


def test_invalid_filter_once_with_a_precise_hint():
    from llmserver.tool_recovery import Recovery
    recovery = Recovery()
    analyzer = ToolRegistry(None, None).tools["analyze_table"]
    first = {"where": "Example"}
    mistake = ValueError("Can't read the condition")
    recovery.start("analyze_table", "", first, False, 0)
    data = json.loads(recovery.failure("analyze_table", analyzer, mistake, 0, first, [], None))
    assert data["retry"] and "Column = Value" in data["hint"]
    with pytest.raises(RuntimeError, match="Identical call"):
        recovery.start("analyze_table", "", first, False, 1)
    data = json.loads(recovery.failure("analyze_table", analyzer, mistake, 1, {"where": "Other"}, [], None))
    assert not data["retry"]


def test_lookup_miss_does_not_offer_the_file_size_as_a_value(tool):
    data = attachment("orders.csv", b"Sku,Quantity\nA,3\nB,2\n")
    calls, frames = stream(tool, [data], "What is the Quantity for C in orders.csv?", "No matching record.")
    assert len(calls) == 1 and "No matching record" in calls[0][0][-1]["content"]
    assert answer(frames)[1]["state"] == "insufficient"
