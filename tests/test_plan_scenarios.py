"""Exercise Answer Plan On with real local handlers and reproducible model and search responses."""

from dataclasses import replace

import pytest

from llmserver import state
from llmserver.knowledge import KnowledgeBase
from llmserver.tool_registry import ToolRegistry
from test_adaptive_plans import Script, call
from test_plan_continuation import Segments
from test_plan_execution import batch
from tools import benchmark_plan_on as bench


@pytest.fixture(scope="module")
def catalog():
    return ToolRegistry(None, None).tools


@pytest.fixture(scope="module")
def cases():
    all_cases = [c for suite in bench.SUITES.values() for c in suite()]
    assert len({c.name for c in all_cases}) == len(all_cases)
    return {c.name: c for c in all_cases}


def run(case, catalog, *replies):
    engine = Script(*replies)
    engine.name, engine.ctx = "test", 8192
    row = bench.measure(case, bench.CountCalls(engine, 42), catalog)
    assert len(engine.calls) <= len(replies), "unexpected extra generation"
    assert not row["error"], row["error"]
    assert row["finish"] == "stop"
    assert row["plans"] or row["metrics"]["verdict"] == "waiting_input"
    return row, engine.calls


@pytest.mark.parametrize("name,tool", [
    ("parentheses", "calculator"), ("negative", "calculator"), ("zero", "calculator"),
    ("decimal", "calculator"), ("time-units", "convert_units"), ("distance", "convert_units"),
    ("temperature", "convert_units"),
])
def test_local_jobs(cases, catalog, name, tool):
    row, calls = run(cases[name], catalog)
    assert not calls and row["passed"] and row["assessment"] == "done"
    assert row["model_calls"] == 0 and row["tool_calls"] == row["metrics"]["tools"] == 1
    event, = row["events"]
    assert event["tool"] == tool and event["outcome"] == "done" and event["summary"]


@pytest.mark.parametrize("name,word", [
    ("target", "unit"), ("source", "đơn vị"), ("comparison", "compare"),
    ("missing-file", "tệp"), ("missing-table", "attach"),
])
def test_clarification_is_a_valid_stop(cases, catalog, name, word):
    row, calls = run(cases[name], catalog)
    assert row["metrics"]["verdict"] == "waiting_input"
    assert word in row["answer"] and row["answer"].endswith("?")
    assert not calls and not row["tool_calls"] and not row["events"]
    assert row["passed"] is None  # remains subject to the rubric


@pytest.mark.parametrize("name,draft,target", [
    ("decrease", "50%", "25%"), ("increase", "10%", "12.5%"),
])
def test_wrong_percentage_is_corrected_before_release(cases, catalog, name, draft, target):
    row, calls = run(cases[name], catalog, draft)
    assert row["answer"] == target and row["passed"] and row["metrics"]["repairs"] == 1
    assert len(calls) == 1 and not calls[0][1].get("tools")


def test_boolean_contract_and_bad_predictions(cases, catalog):
    case = cases["boolean"]
    row, calls = run(case, catalog, '{"ready": false}')
    assert row["passed"] and not row["tool_calls"]
    assert len(calls) == 1 and calls[0][1]["response_format"] and not calls[0][1].get("tools")
    for answer in ('{"ready":0}', '{"ready":"false"}', '{"ready":false,"ready":false}', 'true'):
        assert not bench.grade(case, answer, [])
    # A syntactically valid answer that misses the target is not a benchmark pass.
    assert not bench.grade(cases["en-order-0"], "A,B,C", [])
    row, _ = run(cases["en-order-0"], catalog)
    assert row["passed"] and row["answer"] == "B,A,C"


def test_array_contract_rejects_wrong_order_or_prose(cases):
    case = cases["json-array"]
    assert bench.grade(case, '["red", "blue"]', [])
    for text in ('["blue","red"]', 'Result: ["red", "blue"]', '{"values":["red","blue"]}'):
        assert not bench.grade(case, text, [])


def test_truncated_answer_matching_the_key_still_fails(catalog):
    case = bench.Case("translate", "language", "en", "Translate hello into French.", "Bonjour")
    engine = Segments(("length", case.expected))
    engine.name = "test"
    row = bench.measure(case, bench.CountCalls(engine, 42), catalog, continuations=0)
    assert row["answer"] == case.expected and row["finish"] == "length"
    assert row["model_calls"] == 1 and not row["error"] and not row["passed"]


def test_attached_csv_is_actually_read(cases, catalog):
    row, calls = run(cases["orders"], catalog)
    assert row["tool_calls"] == 1 and row["answer"] == "55"
    assert row["assessment"] == "done" and "55" in row["events"][0]["summary"]
    assert not calls and row["events"][0]["tool"] == "analyze_table"


@pytest.mark.parametrize("name,options", [
    ("ask_file", ("Orders.xlsx", "Orders-old.xlsx")), ("ask_sheet", ("Plan", "Actual_")),
    ("ask_column", ("Net", "Gross")),
])
def test_ambiguous_workbook_preserves_choices(cases, catalog, name, options):
    row, calls = run(cases[name], catalog)
    assert not calls and not row["tool_calls"]
    assert all(option in row["answer"] for option in options)


@pytest.fixture
def museum(monkeypatch):
    def search(queries):
        hits = []
        for q in queries:
            if "ticket" in q["q"]:
                title, snippet = "Price", "One Pine Museum ticket costs $12."
            elif "Lake" in q["q"]:
                title, snippet = "Lake", "Lake Gallery opens at 10:00."
            else:
                title, snippet = "Pine", "Pine Museum opens at 09:00."
            hits.append(dict(title=title, url="https://example.org/" + title, snippet=snippet))
        return hits
    monkeypatch.setattr("llmserver.lookups.web_search", search)


def test_two_independent_sources_keep_call_order(cases, catalog, museum):
    row, _ = run(cases["ambiguous-hours"], catalog,
                 '["[web_search] Find Pine","[web_search] Find Lake","[answer] Report"]',
                 batch(call("web_search", queries=["Pine Museum hours"]),
                       call("web_search", queries=["Lake Gallery hours"])),
                 "Pine Museum opens at 09:00 [1]. Lake Gallery opens at 10:00 [2].")
    assert row["tool_calls"] == 2 and row["assessment"] == "done"
    assert [(s["n"], s["title"]) for e in row["events"] for s in e["results"]] == [(1, "Pine"), (2, "Lake")]


def test_price_precedes_calculation(cases, catalog, museum):
    row, calls = run(cases["ambiguous-price"], catalog,
                     '["[web_search] Find ticket price","[calculator] Calculate cost","[answer] Report"]',
                     call("web_search", queries=["Pine Museum ticket price"]),
                     call("calculator", expression="4 * 12"), "One Pine Museum ticket costs $12 [1].\n4 × $12 = $48.")
    offered = [{t["function"]["name"] for t in opts.get("tools", [])} for _, opts in calls]
    assert "calculator" not in offered[1] and "calculator" in offered[2]
    assert row["tool_calls"] == 2 and row["events"][0]["kind"] == "web"
    assert "48" in row["events"][1]["summary"] and row["assessment"] == "done"


def test_skipped_search_gets_one_focused_retry(cases, catalog, museum):
    row, calls = run(cases["ambiguous-time"], catalog, '["[web_search] Find hours","[answer] Report"]',
                     "I have no source.", call("web_search", queries=["Pine Museum opening time"]),
                     "Pine Museum opens at 09:00 [1].")
    assert row["stages"].count("recovering") == 1 and row["tool_calls"] == 1
    assert [t["function"]["name"] for t in calls[2][1]["tools"]] == ["web_search"]
    assert row["answer"] == "Pine Museum opens at 09:00 [1]." and row["assessment"] == "done"


@pytest.mark.parametrize("name,reply", [("exclude-web", "14:15"), ("exclude-web-vi", "08:45")])
def test_web_permitted_but_excluded_by_request(cases, catalog, name, reply, monkeypatch):
    monkeypatch.setattr("llmserver.lookups.web_search", lambda *_: pytest.fail("web explicitly excluded"))
    row, calls = run(cases[name], catalog, reply)
    assert all(not opts.get("tools") for _, opts in calls)
    assert row["tool_calls"] == 0 and row["answer"] == reply


def test_search_replay_requires_matching_case_and_query(monkeypatch):
    data, query = {}, [{"q": "local hours", "plain": "local hours"}]
    live = [{"title": "Transit", "snippet": "Open until 16:00."}]
    monkeypatch.setattr(bench.lookups, "web_search", lambda _: live)
    with bench.web_fixture("hours", data, False):
        assert bench.lookups.web_search(query) == live
    monkeypatch.setattr(bench.lookups, "web_search", lambda _: pytest.fail("replay made a live request"))
    with bench.web_fixture("hours", data, True):
        assert bench.lookups.web_search(query) == live
    for name, changed in [("times", query), ("hours", [{"q": "new time"}])]:
        with pytest.raises(ValueError, match="Unmatched web queries"):
            with bench.web_fixture(name, data, True), pytest.raises(ValueError, match="No recorded results"):
                bench.lookups.web_search(changed)


@pytest.mark.parametrize("text,valid", [
    ("7200 [1], 8400 [2]", True), ("7200 [2], 8400 [1]", False), ("7200 [1]", False),
    ("7200 [1], 8400 [3]", False), ("7200, 8400", False), ("[7200] [8400]", False),
    ("7200 [1] 8400 [2] 123", False), ("7200 [1], 7200 [2], 8400 [2]", False),
])
def test_document_answers_require_the_right_evidence(cases, text, valid):
    events = [dict(kind="docs", status="done", results=[dict(n=1, passage="Port 7200"), dict(n=2, passage="Port 8400")])]
    assert bench.grade(cases["doc-conflicts"], text, events) is valid


LOOKUP = '["[web_search] Look up opening time","[answer] Report"]'


def test_local_clock_cannot_complete_a_search(cases, catalog, museum):
    row, calls = run(cases["ambiguous-time"], catalog, LOOKUP, call("get_datetime", timezone="Europe/London"),
                     "It opens at 05:00.", call("web_search", queries=["Pine Museum opening time"]),
                     "Pine Museum opens at 09:00 [1].")
    assert row["stages"].count("recovering") == 1 and row["tool_calls"] == 2
    assert [t["function"]["name"] for t in calls[3][1]["tools"]] == ["web_search"]
    assert row["answer"] == "Pine Museum opens at 09:00 [1]." and row["assessment"] == "done"


@pytest.mark.parametrize("replacement,accepted", [
    ("Pine Museum opens at 09:00 [1].", True), ("Pine Museum opens at 10:00 [3].", False),
])
def test_one_text_repair_cannot_invent_a_reference(cases, catalog, museum, replacement, accepted):
    draft = "Pine Museum opens at 09:00 [4]."
    row, calls = run(cases["ambiguous-time"], catalog, LOOKUP, call("web_search", queries=["Pine Museum"]),
                     draft, "[]", replacement, "[]")
    assert row["tool_calls"] == 1 and row["stages"].count("correcting") == 1
    assert not any(kw.get("tools") for _, kw in calls[3:])
    assert row["assessment"] == ("done" if accepted else "insufficient")
    assert row["answer"] == (replacement if accepted else draft)


@pytest.mark.parametrize("timeout", [False, True])
def test_empty_search_and_timeout_are_not_successes(cases, catalog, monkeypatch, timeout):
    def search(queries):
        if timeout:
            raise TimeoutError("Search unavailable")
        return []
    monkeypatch.setattr("llmserver.lookups.web_search", search)
    row, _ = run(cases["ambiguous-time"], catalog, LOOKUP, call("web_search", queries=["Pine Museum"]),
                 '["[answer] Explain"]', "I could not find the hours.", "[]")
    assert row["assessment"] == "insufficient" and row["tool_calls"] == 1
    assert row["events"][0]["status"] == ("error" if timeout else "done")
    assert not row["metrics"]["successes"] and not row["metrics"]["complete"]


def test_duplicate_attempt_is_not_a_second_execution(cases, catalog, museum):
    lookup = call("web_search", queries=["Pine Museum opening time"])
    row, _ = run(cases["ambiguous-time"], catalog, LOOKUP, batch(lookup, lookup), "[]",
                 "Pine Museum opens at 09:00 [1].", "[]")
    assert row["metrics"]["tools"] == 2 and row["tool_calls"] == 1
    assert [e["status"] for e in row["events"]] == ["done", "error"]


def test_filter_changes_the_evidence(cases, catalog):
    row, _ = run(cases["filtered"], catalog)
    event, = row["events"]
    assert event["tool"] == "analyze_table" and "City = Hanoi" in event["summary"]
    assert "18" in event["summary"] and row["answer"] == "18" and row["assessment"] == "done"


def test_missing_document_answer_requires_an_actual_lookup(cases):
    case = cases["doc-missing"]
    assert not bench.grade(case, "UNKNOWN", [])
    assert not bench.grade(case, "UNKNOWN", [dict(kind="docs", status="error")])
    assert not bench.grade(case, "UNKNOWN", [dict(kind="web", status="done")])
    assert bench.grade(case, "UNKNOWN", [dict(kind="docs", status="done", results=[])])
    source = dict(n=1, passage="Willow port 6301")
    assert not bench.grade(case, "6301 [1]", [dict(kind="docs", status="done", results=[source])])


def test_production_port_comes_from_the_indexed_document(tmp_path, monkeypatch, cases, catalog):
    kb = KnowledgeBase(str(tmp_path), None)
    monkeypatch.setattr(state, "KB", kb)
    try:
        case = cases["doc-competing"]
        bench.index_documents(kb, case)
        row, calls = run(case, catalog)
        assert row["passed"] and row["assessment"] == "done"
        assert not calls and row["tool_calls"] == 1
        assert row["events"][0]["results"][0]["passage"] == "Juniper101 production port is 7200."

        # A custom system instruction still controls the writer.
        custom = replace(case, history=(("system", "Preserve the user's exact format."),))
        row, calls = run(custom, catalog, '["[search_documents] Check port","[answer] Report"]',
                         call("search_documents", query="Juniper101 production port"), "7200 [1]")
        assert row["passed"] and row["assessment"] == "done"
        assert row["events"][0]["results"][0]["passage"] == "Juniper101 production port is 7200."
        assert "7200" in calls[-1][0][-1]["content"] and row["tool_calls"] == 1
    finally:
        kb.db.close()


def test_on_over_http_uses_local_tools_and_clarifies_before_dispatch(make_server, cases):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    opts = dict(task_plan=True, planning_mode="on", verify_answers=True, server_tools=True)
    for name, tool in [("decimal", "calculator"), ("temperature", "convert_units")]:
        case = cases[name]
        text, frames = server.stream(case.prompt, **opts)
        assert text == case.expected
        assert next(frame["plan_tools"] for frame in frames if "plan" in frame)[0] == tool
        assert next(frame["assessment"] for frame in frames if "assessment" in frame)["state"] == "done"
    text, frames = server.stream(cases["target"].prompt, **opts)
    assert "unit" in text and text.endswith("?")
    assert not any("search" in frame for frame in frames) and not server.engine_requests()
