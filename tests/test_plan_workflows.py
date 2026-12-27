"""Paired offline workflows. Grade the delivered answer, evidence and side effects directly."""
import threading

import pytest

from llmserver.plan_execution import ExecutionPlan
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tools import Tool
from test_adaptive_plans import Script, call, messages, run
from test_plan_continuation import Segments
from test_plan_final import SCHEMA, answer
from test_plan_recovery import session
from tools.benchmark_plans import correct


@pytest.fixture(params=["en", "vi"])
def vi(request):
    return request.param == "vi"


def test_empty_deep_reply_is_incomplete(vi):
    prompt = "Giải thích bộ nhớ đệm." if vi else "Explain caching."
    text, report = answer(run(Script("[]", ""), prompt, "deep"))
    assert not text and report["state"] == "insufficient"


def test_native_format_after_silent_tool_round(vi):
    prompt = "Tìm số lượng táo." if vi else "Look up the apple count."
    tool = Tool("look", "Count", None, lambda *_: "5")
    script = Script('["[look] Count apples","[answer] Report"]', call("look"), "<think>...</think>",
                    '{"result":5}', '["math"]', "4", "[]")
    text, report = answer(run(script, prompt, "deep", response_format=SCHEMA, server_tools=[tool]))
    assert correct(text, {"result": 5}) and report["state"] == "insufficient"
    assert script.calls[3][1]["response_format"] == script.calls[5][1]["response_format"] == SCHEMA


def test_conflicting_citations(vi, monkeypatch):
    key = "Giá" if vi else "Price"
    prompt = "Tìm giá và trích dẫn nguồn." if vi else "Find prices and cite sources."
    hits = [dict(url=f"https://example.org/{i}", title=key, snippet=f"{key}: {i}") for i in (40, 41)]
    monkeypatch.setattr("llmserver.lookups.web_search", lambda plan: hits)
    fixed = "40 [1] và 41 [2]" if vi else "40 [1] and 41 [2]"
    backend = Script('["[web_search] Find prices","[answer] Report"]', call("web_search", query=key),
                     "40 [1]", '["evidence"]', fixed, "[]")
    text, report = answer(run(backend, prompt, "deep", web=True))
    assert text == fixed and report["corrected"] and report["confidence"] == "mixed"


def test_long_continuation(vi):
    prompt = "Viết hướng dẫn chi tiết." if vi else "Write a detailed guide."
    part = "Sao lưu thư mục" if vi else "Back up directory"
    first = "\n".join(f"{part} {n}." for n in range(125))
    last = "\nKiểm tra bản sao." if vi else "\nVerify the copy."
    backend = Segments(("stop", '["[answer] Write guide"]'), ("length", first), ("stop", first[-40:], last), ("stop", "[]"))
    text, _ = answer(run(backend, prompt, "deep", max_tokens=2048))
    assert text == first + last and len(backend.calls) == 4


def test_interrupted_write(vi, tmp_path):
    prompt = "Lưu báo cáo." if vi else "Save the report."
    cp = session(tmp_path, text=prompt)
    cp.graph = ExecutionPlan()
    cp.graph.revise(["[make_file] Save report", "[answer] Report"])
    cp.begin(cp.graph.bind("make_file"), False)
    resumed = session(tmp_path, cp.token, text=prompt)
    tool = Tool("make_file", "Save", None, lambda *_: pytest.fail("Repeated write"))
    warning = "Kiểm tra tệp đã tải xuống." if vi else "Check downloads first."
    script = Script(warning)
    events = list(stream_with_tools(script, messages(prompt), threading.Event(), server_tools=[tool],
                                    task_plan=PlanOptions("standard", checkpoint=resumed)))
    text, report = answer(events)
    assert text == warning and "tools" not in script.calls[0][1] and report["state"] == "insufficient"
