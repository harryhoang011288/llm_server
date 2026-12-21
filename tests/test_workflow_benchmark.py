"""Exercise the offline benchmark and check scoring against plausible mistakes."""
import json

import httpx
import pytest

from tools import benchmark_workflows as bench
from tools.benchmark_tools import call


@pytest.fixture(scope="module")
def catalog():
    registry = bench.ToolRegistry(None, None)
    return [registry.tools[n] for n in bench.CATALOG]


def trial(catalog, case, actions, answer):
    """Mock only model responses. Actual tools still run inside the server loop."""
    def respond(request):
        body = json.loads(request.content)
        i = sum(m["role"] == "tool" for m in body["messages"])
        msg = {"tool_calls": [call(*actions[i])]} if i < len(actions) else {"content": answer}
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
        return bench.evaluate(case, catalog, client)


def example(label):
    return next(c for c in bench.cases() if c["task"] == label)


def test_workflow_replay(catalog):
    cases = list(bench.cases())
    assert len(cases) == 72
    assert len({c["task"] for c in cases}) == 12
    assert all(sum(c["lang"] == lang for c in cases) == 24 for lang in bench.LANGS)
    assert list(cases[0]["files"]) == list(reversed(cases[36]["files"]))
    assert cases[0]["result"] != cases[36]["result"]
    rows = [bench.evaluate(c, catalog) for c in cases]
    assert bench.scores(rows)["success"] == [72, 72]
    assert bench.scores(rows)["export_ok"] == [6, 6]


def test_wrong_scope_cannot_pass_with_correct_answer(catalog):
    case = example("filter")
    name, args = case["steps"][0]
    for wrong in (dict(args, file="Orders-old.xlsx"), dict(args, sheet="Plan"),
                  dict(args, where="Region = West"), dict(args, function="average")):
        row = trial(catalog, case, [(name, wrong)], case["result"])
        assert row["selected"] and row["answer_ok"]
        assert not row["arguments"] and not row["success"]


def test_ambiguity_needs_a_question_and_no_call(catalog, monkeypatch):
    # Exercise the scorer on bad model replies without the server answering first.
    monkeypatch.setattr("llmserver.tool_loop.analysis_scope", lambda messages, ctx: None)
    case = example("ask_file")
    assert trial(catalog, case, [], "Orders.xlsx or Orders-old.xlsx?")["success"]
    for vague in ("Yes", "Which workbook?", "Orders.xlsx?", "Orders.xlsx and Orders-old.xlsx"):
        assert not trial(catalog, case, [], vague)["success"]
    row = trial(catalog, case, example("select_file")["steps"], case["result"])
    assert row["answer_ok"] and not row["success"]


def test_export_checks_cells_and_order(catalog):
    case = example("export")
    name, args = case["steps"][0]
    row = trial(catalog, case, [(name, dict(args, descending=False))], case["result"])
    assert row["executed"] and row["answer_ok"]
    assert not row["export_ok"] and not row["success"]
    wrong_cells = dict(case, output=[["ID", "Net"], ["K0", 0]])
    row = trial(catalog, wrong_cells, case["steps"], case["result"])
    assert row["arguments"] and not row["export_ok"] and not row["success"]


def test_sheet_discovery_requires_inspection(catalog):
    case = example("discover_sheet")
    title = case["steps"][1][1]["sheet"]
    assert title not in case["manifest"] and title not in case["prompt"]
    row = trial(catalog, case, case["steps"][1:], case["result"])
    assert not row["selected"] and not row["success"]
