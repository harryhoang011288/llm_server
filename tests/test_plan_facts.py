"""Questions about facts are looked up before the model answers, and numbers of sources that nobody gave are taken out."""
import threading

import pytest

from llmserver.citations import RealSources
from llmserver.plan_facts import fact_question
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, call, messages


@pytest.mark.parametrize("text,asked", [
    ("Who painted the Mona Lisa?", "Who painted the Mona Lisa"), ("Can you tell me who wrote Pride and Prejudice?", "who wrote Pride and Prejudice"),
    ("population of Singapore", "population of Singapore"), ("How tall is the Eiffel Tower?", "How tall is the Eiffel Tower"),
    ("What does DNA stand for?", "What does DNA stand for"), ("latest Node.js LTS version", "latest Node.js LTS version"),
    ("Ai sáng tác bài Tiến quân ca?", "Ai sáng tác bài Tiến quân ca"), ("Cho mình hỏi là thủ đô của Úc là gì vậy ạ?", "thủ đô của Úc là gì"),
    ("mức giảm trừ gia cảnh năm 2026", "mức giảm trừ gia cảnh năm 2026"), ("ty gia usd hom nay", "ty gia usd hom nay"),
    ("Sông Mê Kông chảy qua mấy nước", "Sông Mê Kông chảy qua mấy nước"), ("weather in Hue this week", "weather in Hue this week"),
])
def test_questions_about_facts(text, asked):
    assert fact_question(text) == asked


@pytest.mark.parametrize("text", [
    "hello", "Who are you?", "Bạn là ai?", "What can you do?", "Write a poem about the capital of France", "How do I reverse a list in Python?", "AI là gì?",
    "Which is better, Python or Java?", "What does this error mean?", "tóm tắt tài liệu này", "Viết email xin nghỉ phép", "Tôi nên ăn gì hôm nay",
    "doanh thu tháng này là bao nhiêu", "Who won the most sales this month?", "How many rows are in my file?", "What time is it?", "hôm nay là thứ mấy", "Đặt lịch họp ngày mai",
    "Who was the first president? Write a poem about him.", "Who is it?\nJohn", "Where is " + "x" * 200, "ai cũng biết", "How much is 5 miles in km",
])
def test_everything_else_is_left_to_the_model(text):
    assert fact_question(text) == ""


def test_beside_the_database_only_what_cannot_be_in_it():
    assert fact_question("weather in Hue today", company=True) and fact_question("lương tối thiểu vùng 2026", company=True)
    for text in ("giá iPhone 18 Pro Max bao nhiêu", "How many people bought the red chair?", "Who is John Smith?", "số điện thoại của anh Nam"):
        assert not fact_question(text, company=True)


@pytest.fixture
def web(monkeypatch):
    asked = []

    def search(queries):
        asked.append([q["q"] for q in queries])
        return [{"title": "Mona Lisa", "url": "https://example.org/m", "snippet": "Leonardo da Vinci painted the Mona Lisa."}]
    monkeypatch.setattr("llmserver.lookups.web_search", search)
    return asked


def ask(script, text, history=(), **opts):
    events = list(stream_with_tools(script, [*history, *messages(text)], threading.Event(), web=True, **opts))
    return "".join(e for e in events if isinstance(e, str)), [e["search"] for e in events if isinstance(e, dict) and e.get("search", {}).get("status") == "done"]


@pytest.mark.parametrize("plan", [None, PlanOptions("standard", auto=True)])
def test_a_fact_is_looked_up_first(web, plan):
    script = Script("Leonardo da Vinci painted it [1].")
    answer, searches = ask(script, "Who painted the Mona Lisa?", task_plan=plan)
    assert answer == "Leonardo da Vinci painted it [1]." and web == [["Who painted the Mona Lisa"]] and len(searches) == len(script.calls) == 1
    assert "Leonardo da Vinci painted the Mona Lisa." in str(script.calls[0])


def test_the_model_can_search_for_more(web):
    script = Script(call("web_search", queries=["Mona Lisa painter born"]), "He was born in Vinci [2].")
    answer, searches = ask(script, "Who painted the Mona Lisa?", history=messages("Hi") + [{"role": "assistant", "content": "Hello!"}])
    assert answer == "He was born in Vinci [2]." and len(web) == len(searches) == 2


def test_it_is_left_alone(web):
    """Their own documents and tools, an app's tools and a fixed format come first."""
    plugin = Tool("prices", "The company's prices", None, lambda args, ctx: "", source="prices.py")
    for opts in ({"response_format": {"type": "json_object"}}, {"tool_choice": "none"}, {"server_tools": [plugin]},
                 {"client_tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}}}]}):
        ask(Script("Leonardo."), "Who painted the Mona Lisa?", **opts)
    ask(Script("Mix flour and water."), "How do I bake bread?")
    assert web == []


@pytest.mark.parametrize("plan", [None, PlanOptions("standard", auto=True)])
def test_a_source_that_nobody_gave_is_taken_out(web, plan):
    answer, _ = ask(Script(*["[]"] * bool(plan), "Bake it at 220 degrees [1]. Let it cool [2][3]."), "How do I bake bread?", task_plan=plan)
    assert answer == "Bake it at 220 degrees. Let it cool."
    assert ask(Script("As [1] says, bake it."), "What does [1] say about bread?")[0] == "As [1] says, bake it."    # their own numbers


@pytest.mark.parametrize("text,highest,clean", [
    ("Facts [1][2] and [3], more [1, 2].", 0, "Facts and, more."), ("Facts [1][2] and [3].", 2, "Facts [1][2] and."), ("Facts [1][5] x", 2, "Facts [1] x"),
    ("a = row[1] and `x [1]` and\n```\ny [1]\n```\nz [1]", 0, "a = row[1] and `x [1]` and\n```\ny [1]\n```\nz"),
    ("[1] first line\n[2] second", 0, "[1] first line\n[2] second"), ("see [1](http://x)", 0, "see [1](http://x)"), ("a [ b ] [x] [12", 0, "a [ b ] [x] [12"),
    ("**Ottawa** [1]\n\nIt", 0, "**Ottawa**\n\nIt"), ("x" + " " * 200 + "y  ", 0, "x" + " " * 200 + "y  "),
])
def test_only_real_sources(text, highest, clean):
    for size in (1, 2, 3, 4, 5, 7, 1000):       # however the text arrives
        sources = RealSources(highest)
        assert "".join(sources.feed(text[i:i + size]) for i in range(0, len(text), size)) + sources.end() == clean
