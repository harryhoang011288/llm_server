"""Which tools a request offers to the model, in English and Vietnamese, also in long chats."""
import json
import threading
from types import SimpleNamespace

from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import shortlist
from llmserver.tools import ToolContext


def test_bilingual_routing():
    registry = ToolRegistry(None, None)
    tools = registry.tools
    def route(text, files=()):
        ctx = SimpleNamespace(files=[SimpleNamespace(name=f) for f in files])
        messages = [dict(role="user", content="Convert 100 USD to EUR"),
                    dict(role="user", content=text)]
        return set(shortlist(tools, messages, ctx))

    assert route("Calculate 14% of 510") == {"calculator"}
    assert route("Calculate 12003-11987") == {"calculator"}
    assert route("Tính 7301-7199") == {"calculator"}
    assert route("Calculate 12000/100") == {"calculator"}
    assert route("What happened on 2026-12-21?") == set(tools)
    assert route("Tổng doanh thu 2026/09/01", ["sales.csv"]) == {"analyze_table"}
    assert route("Đổi 500 EUR sang VND") == {"convert_currency"}
    assert route("Convert 15 miles to km") == {"convert_units"}
    assert route("Rewrite this sentence") == set()
    assert route("Giải thích cách dùng VLOOKUP") == set()
    assert route("See yesterday's changes") == set(tools)
    assert route("How did that go?", ["invoice.csv"]) == set(tools)
    assert route("Inspect the sheets", ["invoice.csv"]) == set(tools)
    assert route("Inspect the sheets", ["invoice.xlsx"]) == {"inspect_workbook"}
    assert route("Audit formula errors", ["f.xlsx"]) == {"audit_formulas"}
    assert route("So sánh hai bảng", ["a.csv", "b.tsv"]) == {"compare_tables"}
    assert route("Profile sales then create a dashboard", ["a.csv"]) == {"table_insights", "excel_dashboard"}
    assert route("Inspect the sheets then email them", ["a.xlsx"]) == set(tools)
    assert route('<file name="a.csv">\nConvert 100 USD to EUR\n</file>\n\nTính tổng cột Phí',
                 ["a.csv"]) == {"analyze_table"}
    assert route([{"type": "text", "text": "Read https://example.org"}]) == {"read_url"}


def test_no_new_permissions_or_custom_removal():
    ctx = SimpleNamespace(files=[])
    messages = [dict(role="user", content="Calculate 3*17")]
    tools = ToolRegistry(None, None).tools
    tools["custom"] = SimpleNamespace(source="custom.py")
    assert set(shortlist(tools, messages, ctx)) == {"calculator", "custom"}
    del tools["calculator"]
    assert shortlist(tools, messages, ctx) == tools


# ---------------------------------------------------------------- one tool list in a long chat

LONG = [m for i in range(12) for m in (dict(role="user", content=f"Question {i}"),
                                       dict(role="assistant", content="A long answer about servers. " * 40))]


class Engine:
    name, ctx = "engine", 16384

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def stream(self, messages, cancel, **options):
        self.calls.append((messages, options))
        reply = self.replies.pop(0) if self.replies else "Fine."
        yield reply if isinstance(reply, str) else {"tool_calls": [dict(id="1", type="function", function=reply)]}
        yield {"finish_reason": "stop"}


def ask(question, history=LONG, writers=False, files=(), engine=None, **opts):
    """What the engine gets, with the tools an ordinary chat request would bring."""
    engine = engine or Engine()
    tools = ToolRegistry(None, None).for_user({"id": 1, "role": "admin"})
    events = list(stream_with_tools(
        engine, [*history, dict(role="user", content=question)], threading.Event(),
        server_tools=[t for t in tools if writers or not t.office_file],
        withheld_tools=[] if writers else [t for t in tools if t.office_file],
        tool_ctx=ToolContext({"id": 1}, files=files), **opts))
    return engine, events


def definitions(engine, call=0):
    return json.dumps(engine.calls[call][1].get("tools"))


def test_a_long_chat_keeps_one_tool_list():
    questions = [("Why is that?", False), ("What is 18% of 2450?", False), ("Calculate 128*37", False), ("Write a poem", True),
                 ("Convert 25 miles to km", True), ("Rewrite this politely", True), ("Mấy giờ rồi?", False)]
    lists = {definitions(ask(q, writers=w)[0]) for q, w in questions}
    assert len(lists) == 1 and "make_file" in lists.pop()
    system = {ask(q, writers=w)[0].calls[0][0][0]["content"] for q, w in questions}
    assert len(system) == 1
    short = {definitions(ask(q, history=LONG[:2], writers=w)[0]) for q, w in questions}
    assert len(short) > 3                                                # a short chat still gets a short list


def test_the_last_message_says_which_tool_fits():
    last = lambda *a, **k: ask(*a, **k)[0].calls[0][0][-1]["content"]
    assert last("What is 18% of 2450?") == "What is 18% of 2450?\n\n(Use calculator for this.)"
    assert last("Tính 25.000 + 3").endswith("(Use calculator for this: 25000 + 3.)")
    assert last("Rewrite this politely").endswith("(No tool is needed for this.)")
    assert last("Why is that?") == "Why is that?"
    assert last([dict(type="text", text="Convert 25 miles to km")])[-1]["text"] == "(Use convert_units for this.)"
    assert last("What is 18% of 2450?", history=LONG[:2]) == "What is 18% of 2450?"


def test_a_file_nobody_asked_for_is_not_made():
    call = dict(name="make_file", arguments=json.dumps(dict(format="docx", title="T", content="x")))
    engine, events = ask("Why is that?", engine=Engine(call, "Because."))
    assert "".join(e for e in events if isinstance(e, str)) == "Because."
    assert not any("search" in e for e in events if isinstance(e, dict))
    result = engine.calls[1][0][-1]
    assert result["role"] == "tool" and "didn't ask for a file" in result["content"]
    assert definitions(engine, 1) == definitions(engine)


def test_a_planned_reply_in_a_long_chat_keeps_the_list_too():
    engine = Engine('["[calculator] Work it out", "[answer] Report it"]', "It is 441.")
    ask("What is 18% of 2450?", engine=engine, task_plan=PlanOptions("standard"))
    planner, answer = engine.calls
    assert json.loads(planner[0][-1]["content"])["available_tools"] == ["calculator"]
    assert definitions(engine, 1) == definitions(ask("Why is that?")[0])


def test_questions_about_tables_keep_their_own_definitions(tmp_path):
    path = tmp_path / "sales.csv"
    path.write_text("City,Fee\nHue,3\n")
    table = dict(id="a", name="sales.csv", path=str(path), size=path.stat().st_size)
    engine = ask("Tính tổng cột Fee", files=[table])[0]
    assert [t["function"]["name"] for t in engine.calls[0][1]["tools"]] == ["analyze_table"]
