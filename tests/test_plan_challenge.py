"""Validate the independent scenario set and challenge scoring without an LLM or internet."""
from collections import Counter
from dataclasses import replace
import json

import pytest

from tools import benchmark_plan_on as original
from tools.plan_challenge import Scenario
from tools.plan_challenge.inventory import SUITES, fingerprint, generate, normalized, pack
from tools.plan_challenge.score import assess, automatic, cited, digest, evidence_issue, matches, stats
from test_adaptive_plans import Script


@pytest.fixture(scope="module")
def cases():
    return list(generate())


def test_distinct_case_inventory(cases):
    before = {normalized(c.prompt) for suite in original.SUITES.values() for c in suite()}
    now = {normalized(c.prompt) for _, c in cases}
    assert len(now) == len(cases) == len({c.name for _, c in cases}) == 1000
    assert not before & now
    assert Counter(s for s, _ in cases) == {s: count for s, (_, _, count) in SUITES.items()}
    assert set(c.lang for _, c in cases) == {"en", "vi", "mixed"}
    assert len({(s, c.group) for s, c in cases}) >= 180
    assert all(not c.web or s == "web" for s, c in cases)


def test_every_scenario_has_an_independent_contract(cases):
    for suite, case in cases:
        spec = pack(suite, case)
        assert json.loads(json.dumps(spec, allow_nan=False))["prompt"] == case.prompt
        assert case.check in {"exact", "number", "calculation", "measurement", "time", "percent",
                              "sequence", "json", "cited", "review"}
        assert not set(case.required).intersection(case.forbidden)
        available = set(case.tools) | ({"search_documents"} if case.documents else set())
        if case.web:
            available.add("web_search")
        assert set(case.required) <= available
        if case.check == "review":
            assert case.rubric and case.expected is None
        elif case.check == "cited":
            assert case.documents
            for value, text in case.expected.items():
                assert value.isdigit() and value in text
                assert any(text in doc for doc in case.documents)
        else:
            assert case.expected is not None


def test_workbook_fingerprints_are_repeatable_and_sensitive(cases):
    suite = "tables"
    original_cases = {c.name: c for s, c in cases if s == suite}
    for _, c in generate([suite]):
        assert fingerprint(suite, c) == fingerprint(suite, original_cases[c.name])
    c = next(c for c in original_cases.values() if c.files)
    for change in (dict(files=()), dict(check="new"), dict(prompt="new"), dict(evidence=("other",))):
        assert fingerprint(suite, c) != fingerprint(suite, replace(c, **change))


@pytest.mark.parametrize("text,key,ok", [
    ('{"id":"0007","qty":0}', {"qty": 0, "id": "0007"}, True),
    ('{"id":"7","qty":0}', {"qty": 0, "id": "0007"}, False),
    ('{"value":0,"value":1}', {"value": 1}, False),
    ('{"value":0.0}', {"value": 0}, False),
    ('{"value":false}', {"value": 0}, False),
    ('[1, {"v":1}]', [1, {"v": True}], False),
    ('[1,2]', [2, 1], False),
    ('[1,2,1]', [1, 2, 1], True),
    ('[]', [], True),
    ('```json\n[]\n```', [], False),
])
def test_exact_json_contract(text, key, ok):
    assert matches(dict(answer=text, expected=key, check="json")) is ok


@pytest.mark.parametrize("text,valid", [
    ("6 [2], 42 [3]", True), ("42 [3]; 6 [2]", True),
    ("6 [1], 42 [3]", False), ("6 [2], 42 [1]", False), ("6 [2]", False),
    ("6 [2], 6 [2], 42 [3]", False), ("6 [2], 42 [4]", False),
])
def test_value_must_cite_the_right_fact(text, valid):
    hits = [dict(n=1, passage="Unit6 length is 42. Unit6 size is 6."),
            dict(n=2, passage="Unit6 speed is 6."), dict(n=3, passage="Unit6 speed is 42.")]
    expected = {"6": "Unit6 speed is 6.", "42": "Unit6 speed is 42."}
    assert cited(text, expected, [dict(kind="docs", status="done", results=hits)]) is valid


def event(tool, query, summary):
    return dict(kind="tool", tool=tool, status="done", query=query, summary=summary)


def test_ordered_operations_require_the_actual_intermediate_result():
    first = event("convert_units", "4, kg, g", "4 kg = 4,000 g")
    second = event("calculator", "4000 * 3", "4000 * 3 = 12000")
    row = dict(name="ordered", forbidden=(), required=("convert_units", "calculator"), expected=12000, group="scale-after",
               prompt="Convert 4 kg to g, then triple it.", check="number",
               evidence=(), events=[first, second], tool_calls=2)
    assert not evidence_issue(row)
    for events in [[first], [second, first], [first, dict(second, summary="4 * 3000 = 12000")],
                   [first, dict(second, status="error")], [first, dict(second, reused=True)]]:
        assert evidence_issue(dict(row, events=events))
    assert evidence_issue(dict(row, forbidden=("*",)))
    assert evidence_issue(dict(row, required=("calculator", "calculator")))


def test_incomplete_and_disallowed_answers_fail_before_literal_grading():
    r = dict(check="exact", answer="OK", expected="OK", error=None, plans=[["Answer"]], finish="stop",
             assessment="insufficient", events=[], required=(), forbidden=(), evidence=(), group="test", tool_calls=0)
    assert automatic(r)[0] == "pass"
    assert automatic(dict(r, assessment="done", finish="length"))[0] == "truncated"
    assert automatic(dict(r, assessment="done", required=("search_documents",)))[0] == "tool"
    assert automatic(dict(r, assessment="done", error="engine error"))[0] == "error"


def test_conversion_order_and_dimensions(cases):
    selected = {c.name: pack(s, c) for s, c in cases if s == "workflow"}
    length = event("convert_units", "12, km, m", "12 km = 12,000 m")
    mass = event("convert_units", "8, kg, g", "8 kg = 8,000 g")
    row = dict(selected["flow-dual-read-0"], events=[mass, length], tool_calls=2)
    assert not evidence_issue(row)
    assert evidence_issue(dict(row, events=[length, length]))
    assert evidence_issue(dict(row, events=[mass, dict(length, outcome="insufficient")]))
    row = dict(selected["flow-scale-before-0"], tool_calls=2)
    calc = event("calculator", "12 * 8", "12 * 8 = 96")
    assert not evidence_issue(dict(row, events=[calc, event("convert_units", "96, km, m", "96 km = 96,000 m")]))
    assert evidence_issue(dict(row, events=[calc, event("convert_units", "96, kg, g", "96 kg = 96,000 g")]))


def test_exhausted_search_only_justifies_absence():
    search = dict(kind="docs", status="done", outcome="insufficient", results=[])
    row = dict(group="doc-missing", check="exact", required=("search_documents",), forbidden=(),
               evidence=(), events=[search], tool_calls=1)
    assert not evidence_issue(row)
    assert evidence_issue(dict(row, group="doc-facts", check="cited"))
    assert evidence_issue(dict(row, events=[]))


def test_real_plan_does_not_receive_the_oracle():
    case = Scenario("test", "test", "en", "Describe the weather.", expected="DO-NOT-DISCLOSE",
                    rubric="not visible")
    engine = Script("I cannot check it.")
    engine.name, engine.ctx = "script", 8192
    row = original.measure(case, original.CountCalls(engine, 42), {}, scorer=None)
    assert not row["error"] and row["plans"] and engine.calls and row["passed"] is None
    assert case.expected not in str(engine.calls) and case.rubric not in str(engine.calls)


def test_scoring_detects_changed_inputs_results_and_duplicate_observations(monkeypatch, tmp_path):
    case = Scenario("a", "g", "en", "Copy only A.", expected="A")
    monkeypatch.setattr("tools.plan_challenge.score.generate", lambda suites: [("test", case)])
    row = dict(pack("test", case), profile={"planning_mode": "on"}, input_hash=fingerprint("test", case),
               answer="It is A.", plans=[["Answer"]], assessment="done", finish="stop", error=None,
               tool_calls=0, model_calls=1, events=[], metrics={"total_ms": 144})
    raw = tmp_path / "test.jsonl"
    raw.write_text(json.dumps(row))
    reviews = {"a": dict(label="format", reason="Extra prose.", digest=digest(row))}
    scored = assess(tmp_path, reviews, ["test"])
    assert stats(scored)["passed"] == 0 and stats(scored)["core"] == 1
    assert stats(scored)["median_ms"] == 144 and stats(scored)["model_calls"] == 1
    for change in (dict(answer="B"), dict(expected="B"), dict(input_hash="other")):
        raw.write_text(json.dumps(dict(row, **change)))
        with pytest.raises(ValueError):
            assess(tmp_path, reviews, ["test"])
    raw.write_text((json.dumps(row) + "\n") * 2)
    with pytest.raises(ValueError):
        assess(tmp_path, reviews, ["test"])
