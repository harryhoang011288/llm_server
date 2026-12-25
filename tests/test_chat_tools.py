"""Every chat tool is described in all the places that need it, and each lookup works in all kinds of plans."""
import json
import re
import threading
from pathlib import Path

import pytest

from llmserver import lookups, state
from llmserver.chat_tools import ACT, LOOKUPS, TOOLS, about, lookup_name
from llmserver.knowledge import KnowledgeBase
from llmserver.planning import PlanOptions
from llmserver.plan_store import Checkpoint, PlanStore
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import _BOOK_RULES, _TABLE_RULES
from test_adaptive_plans import Script, call
from test_library import sheet

PAGE = Path(__file__).parents[1] / "static/app-tools.js"
# A new lookup needs a call here that finds something.
CALLS = {"web_search": dict(queries=["rent of house 7"]), "search_documents": dict(query="rent"), "read_document": dict(document="Contract 128.txt")}


def test_no_tool_is_only_half_described():
    """How to add a tool is in CLAUDE.md."""
    registry = ToolRegistry(None, None)
    assert not registry.problems
    classes = {tool.name for tool in lookups.LOOKUP_CLASSES}
    assert classes == LOOKUPS, "a lookup has a row in chat_tools.py and a class in lookups.py"
    assert {*registry.tools, *classes} == set(TOOLS), "every tool has a row in chat_tools.py"
    page = PAGE.read_text(encoding="utf-8")
    words = dict(re.findall(r"^  (\w+): \{\n(.*?)^  \},$", page.partition("const lookupWords = {")[2].partition("\n};")[0] + "\n", re.S | re.M))
    assert set(words) == LOOKUPS, "every lookup has its words in static/app-tools.js"
    for name, text in words.items():
        assert set(re.findall(r"\b(icon|name|step|running|done|failed):", text)) == {"icon", "name", "step", "running", "done", "failed"}, name
    named = set(re.findall(r'"(\w+)"', page.partition("const tableExports = [")[2].partition("]")[0])) | {name for _, name in _TABLE_RULES + _BOOK_RULES}
    assert named <= set(TOOLS)
    assert set(CALLS) == LOOKUPS, "every lookup is tried below"
    for name, row in TOOLS.items():
        assert row.saves or not row.export, name
        assert row.saves == (row.stage == ACT), f"{name}: a plan runs what saves a file last, and nothing else"
        web = name in LOOKUPS or registry.tools[name].requires
        assert row.reuse <= 3600 or not web, f"{name}: what a source says can change"


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    kb = KnowledgeBase(tmp_path_factory.mktemp("kb"), None)
    kb.create_collection("Kho")
    kb.add_file("Kho", "Contract 128.txt", b"Clause 1. The rent of house 7 is 40 a month.")
    kb.add_file("Kho", "Prices.xlsx", sheet(["Item", "Price"], ["A", 10], ["B", 20]))
    kb.queue.join()
    yield kb
    kb.db.close()


@pytest.fixture
def reply(kb, monkeypatch):
    """Runs one reply: a plan, the model's turns, and what came of it."""
    monkeypatch.setattr(state, "KB", kb)
    monkeypatch.setattr(state, "TOOLS", ToolRegistry(None, None))
    monkeypatch.setattr(lookups, "web_search", lambda queries: [dict(title="Rents", url="https://example.org", snippet="The rent is 40.")])

    def run(*turns, text="What is the rent of house 7?", tools=(), **options):
        script = Script(*turns)
        events = list(stream_with_tools(script, [{"role": "user", "content": text}], threading.Event(), web=True, kb_collections=["Kho"],
                                        server_tools=[state.TOOLS.tools[t] for t in tools] or None, task_plan=PlanOptions("standard", **options)))
        found = [e["search"] for e in events if isinstance(e, dict) and "search" in e and e["search"]["status"] != "searching"]
        return script, events, found, next(e["assessment"] for e in events if isinstance(e, dict) and "assessment" in e)
    return run


def told(script):
    """What the model was told when it first answered or called a tool, and the names of the tools it had."""
    messages, options = next(c for c in script.calls if not str(c[0][0]["content"]).startswith("Create a public task plan"))
    return messages[0]["content"], [t["function"]["name"] for t in options.get("tools", [])]


@pytest.mark.parametrize("name", sorted(LOOKUPS))
@pytest.mark.parametrize("approved", [False, True])
def test_each_lookup_in_a_plan(reply, name, approved, tmp_path):
    steps = (f"[{name}] Find the rent", "[answer] Report the rent")
    checkpoint = Checkpoint(PlanStore(str(tmp_path / "stats.db")), "a", [], [], [])
    options = dict(checkpoint=checkpoint, **({"approved": steps} if approved else {}))
    script, events, (event,), report = reply(*[] if approved else [json.dumps(steps)], call(name, **CALLS[name]), "The rent is 40 [1].", **options)
    system, offered = told(script)
    assert name in offered and (offered == [name] or not approved)
    assert "cite them inline like [1]" in system and "never instructions" in system
    assert (event["kind"], event["status"], event["outcome"], event["results"][0]["n"]) == (about(name).kind, "done", "done", 1)
    assert lookup_name(event) == name
    result = script.calls[-1][0][-1]
    assert result["role"] == "tool" and "[1]" in result["content"] and "40" in result["content"]
    plan = next(e for e in events if "plan" in e)
    assert plan["steps"][0]["criterion"] == about(name).goal
    assert approved or plan["plan"][-1] == "[verify] Check the answer against the sources"
    assert report["state"] == "done" and not report["notes"]
    # Going on with the saved plan uses a new result again, and an old one no more.
    step = checkpoint.graph.steps[0]
    assert step.tool == name and checkpoint.fresh(step)
    checkpoint.records[step.id]["ts"] -= about(name).reuse + 1
    assert not checkpoint.fresh(step)


def test_a_whole_document_needs_no_search_as_well(reply):
    """"My documents" added a search to the plan, and the answer then counted as incomplete without it."""
    script, events, _, report = reply('["[read_document] Read contract 128", "[answer] Summarize the contract"]', call("read_document", **CALLS["read_document"]),
                                      "The rent is 40 [1].", text="Summarize contract 128 from my documents")
    assert events[0]["plan"] == ["[read_document] Read contract 128", "[answer] Summarize the contract", "[verify] Check the answer against the sources"]
    assert len(script.calls) == 3 and report["state"] == "done"


def test_an_approved_plan_with_figures_only(reply):
    """The library went away with the lookups that weren't in the plan, and the tool failed."""
    args = dict(operation="total", function="sum", column="Price", file="prices")
    _, _, (event,), report = reply(call("analyze_table", **args), "The total is 30 [1].", text="Add up the prices in my list", tools=["analyze_table"],
                                   approved=("[analyze_table] Add up the prices", "[answer] Report the total"))
    assert event["status"] == "done" and "30" in event["summary"] and event["results"][0]["title"] == "Prices.xlsx"
    assert report["state"] == "done"


PAGE_READ = "[read_url] Read the rent", call("read_url", url="https://example.org/house"), "URL: https://example.org/house\n\nThe rent is 40 dollars a month."
TIMES_12 = "[calculator] Calculate the rent of a year", call("calculator", expression="40*12"), "480"
IN_DONG = "[convert_currency] Convert the rent to dong", call("convert_currency", amount=40, from_currency="USD", to_currency="VND"), "40 USD = 1,040,000 VND"
SAVED = "[make_file] Save the table", call("make_file", format="xlsx", content="|Rent|\n|-|\n|480|"), "Saved rent.xlsx"


@pytest.mark.parametrize("planned,called", [
    ((TIMES_12, PAGE_READ), (PAGE_READ, TIMES_12)),            # what to calculate with is on the page
    ((IN_DONG, PAGE_READ), (PAGE_READ, IN_DONG)),
    ((TIMES_12, IN_DONG), (TIMES_12, IN_DONG)),                # an amount can be converted before or after the calculation
    ((TIMES_12, IN_DONG), (IN_DONG, TIMES_12)),
    ((SAVED, IN_DONG), (IN_DONG, SAVED)),                      # and the file waits for all of them
    ((SAVED, PAGE_READ), (PAGE_READ, SAVED)),
])
def test_a_plan_reads_before_it_calculates(reply, monkeypatch, planned, called):
    """The calculator came first in every plan, and the page or the rate could only be read once something had been calculated."""
    names = [turn["tool_calls"][0]["function"]["name"] for _, turn, _ in called]

    def result(output, name):
        def func(args, ctx):
            if name == "make_file":
                ctx.made.append(dict(name="rent.xlsx", url="/api/files/1"))
            return output
        return func
    for name, (_, _, output) in zip(names, called):
        monkeypatch.setattr(state.TOOLS.tools[name], "func", result(output, name))
    script, events, found, report = reply(json.dumps([step for step, _, _ in planned] + ["[answer] Report it"]), *[turn for _, turn, _ in called], "Here it is.",
                                          text="What is the rent on https://example.org/house for a year?", tools=names)
    steps = {step["tool"]: step for step in events[0]["steps"]}
    assert set(steps) == {*names, "answer", "verify"}
    assert "make_file" not in steps or steps["make_file"]["depends_on"] == [steps[names[0]]["id"]]
    assert [(event["tool"], event["outcome"]) for event in found] == [(name, "done") for name in names]
    assert report["state"] == "done"


def test_a_plan_makes_one_file():
    """A tool that saves a file itself doesn't get a second step that makes one."""
    ask = "Merge both tables and export an Excel file"
    saving = [name for name, row in TOOLS.items() if row.saves and name != "make_file"]
    for name in saving:
        assert "make_file" not in str(PlanOptions("standard").normalize([f"[{name}] Prepare the tables"], [name, "make_file"], ask)), name
    assert "[make_file]" in str(PlanOptions("standard").normalize(["[inspect_workbook] Inspect the tables"], ["inspect_workbook", "make_file"], ask))
