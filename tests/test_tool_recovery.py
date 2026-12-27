"""A tool call with wrong arguments may be corrected once, and which failures are not tried again."""
import json
import threading
from types import SimpleNamespace

import pytest

from llmserver.tool_loop import stream_with_tools
from llmserver.tool_recovery import total_hint
from llmserver.tools import Tool
from office_tools.analyze_table import find_col


class Script:
    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.history = []
        self.offers = []

    def stream(self, messages, cancel, tools=None, **opts):
        self.history.append(list(messages))
        self.offers.append([s["function"]["name"] for s in tools or []])
        if self.rounds and tools:
            calls = [dict(id=str(i), type="function", function=dict(name=tools[0]["function"]["name"],
                         arguments=raw)) for i, raw in enumerate(self.rounds.pop(0))]
            yield {"tool_calls": calls}
        else:
            yield "answer"


def run(backend, name="analyze_table", source="built-in", fail=None, requires=None):
    seen = []

    def execute(args, ctx):
        seen.append(args)
        if fail:
            raise fail
        if args["column"] == "bad":
            raise ValueError("no column 'bad'; columns are: Amount")
        return "total=42"

    tool = Tool(name, "demo", dict(type="object", required=["column"],
                properties={"column": {"type": "string"}}), execute, source=source, requires=requires)
    list(stream_with_tools(backend, [{"role": "user", "content": "sum Amount"}],
                           threading.Event(), server_tools=[tool]))
    return seen


GOOD = '{"column":"Amount"}'
BAD = '{"column":"bad"}'


@pytest.mark.parametrize("first", ["{", "[]", "{}", BAD])
def test_repair(first):
    script = Script([first], [GOOD])
    seen = run(script)
    assert seen[-1] == {"column": "Amount"}
    assert len(seen) == (2 if first == BAD else 1)
    feedback = json.loads(script.history[1][-1]["content"])
    assert feedback["retry"] and "column" in feedback["hint"]
    assert script.history[2][-1]["content"] == "total=42"
    assert script.offers[-1] == ["analyze_table"]       # a comparison may need a second figure


def test_duplicate_and_second_failure():
    script = Script([BAD], ['{ "column" : "bad" }'], [GOOD])
    assert run(script) == [{"column": "bad"}]
    assert not json.loads(script.history[2][-1]["content"])["retry"]
    assert not script.offers[-1]
    assert run(Script(["{}"], ["[]"], [GOOD])) == []
    assert run(Script([BAD], [GOOD, GOOD])) == [{"column": "bad"}, {"column": "Amount"}]
    assert run(Script([GOOD, GOOD]), name="make_file") == [{"column": "Amount"}]


def test_a_changed_call_that_works_keeps_the_tool():
    """After one wrong name the 4B looked at the columns, or asked for the first of two figures, and then could not go on."""
    look, second = '{"column":"Amount","operation":"describe"}', '{"column":"Amount","where":"Year = 2026"}'
    for then in (look, second):
        script = Script([BAD], [then], [GOOD])
        assert run(script) == [{"column": "bad"}, json.loads(then), {"column": "Amount"}] and script.offers[2] and not script.offers[-1]
    assert run(Script([BAD], [second, GOOD])) == [{"column": "bad"}, json.loads(second), {"column": "Amount"}]
    assert run(Script([BAD], ['{"column":"bad","operation":"describe"}'], [GOOD]))[-1]["operation"] == "describe"


def test_calls_side_by_side_are_one_try():
    """Asked to compare two quarters, the 4B made the same mistake in both calls. The second one closed the tool, and there was no answer."""
    other = '{"column":"bad","where":"Quarter = 3"}'
    script = Script([BAD, other], [GOOD, '{"column":"Amount","where":"Quarter = 3"}'])
    assert [a["column"] for a in run(script)] == ["bad", "bad", "Amount", "Amount"] and script.offers[1]
    assert all(json.loads(m["content"])["retry"] for m in script.history[1][-2:])
    assert [a["column"] for a in run(Script([BAD, GOOD], [other], [GOOD]))] == ["bad", "Amount", "bad"]      # a second failure still closes it


@pytest.mark.parametrize("name,source,error", [
    ("analyze_table", "built-in", TimeoutError("still running")),
    ("analyze_table", "built-in", ValueError("ambiguous column")),
    ("analyze_table", "custom.py", ValueError("bad")),
    ("read_url", "built-in", ValueError("bad")),
    ("convert_currency", "built-in", ValueError("bad")),
])
def test_do_not_retry(name, source, error):
    script = Script([BAD], [GOOD])
    assert len(run(script, name, source, error, "web" if name in ("read_url", "convert_currency") else None)) == 1
    assert not script.offers[-1]
    assert not json.loads(script.history[1][-1]["content"])["retry"]


def test_ask_instead_of_guessing_columns():
    table = SimpleNamespace(header=["Net Revenue", "Gross Revenue"])
    with pytest.raises(ValueError, match="ambiguous.*Net Revenue, Gross Revenue"):
        find_col(table, "Revenue")
    assert find_col(table, "Net Revenue") == 0
    assert find_col(SimpleNamespace(header=["Net Revenue"]), "Revenue") == 0


def test_rejected_object_keeps_fields_but_broken_json_is_sanitized():
    for raw, expected in [('{"file":"input.xlsx"}', '{"file":"input.xlsx"}'), ("{", "{}")]:
        script = Script([raw], [GOOD])
        run(script)
        assert script.history[1][-2]["tool_calls"][0]["function"]["arguments"] == expected


def test_suggestion_uses_explicit_scope_only():
    ctx = SimpleNamespace(files=[SimpleNamespace(name="April.xlsx")])
    def suggest(q, **fields):
        return total_hint({"operation": "sum", **fields}, [dict(role="user", content=q)], ctx)
    question = "Sum Revenue from April.xlsx sheet Sales"
    expected = dict(operation="total", file="April.xlsx", sheet="Sales", column="Revenue")
    assert suggest(question) == expected
    assert suggest("Tính tổng cột Revenue trong April.xlsx trang Sales") == expected
    assert not suggest(question, sheet="Other")
    assert not suggest(question, column="Gross")
    assert not suggest(question + " and Tax")
    assert not suggest("Sum Revenue from April.xlsx")
    assert not suggest("<file>" + question + "</file> Please help")
    ctx.files *= 2
    assert not suggest(question)
