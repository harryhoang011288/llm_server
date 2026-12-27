"""A literal request can avoid model tool selection without bypassing normal tool execution."""
import threading

import pytest

from llmserver.plan_evidence import conversion_args, converted_answer, valid_measurement
from llmserver.plan_runtime import Strategies
from llmserver.planning import PlanOptions, choose_mode
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import Tool, ToolContext
from test_adaptive_plans import Script, call, messages
from test_plan_final import answer
from test_plan_recovery import session


@pytest.fixture(scope="module")
def bundled():
    return ToolRegistry(None, None).for_user({"role": "admin"})


def automatic(script, text, tools, policy=None, **opts):
    return list(stream_with_tools(script, messages(text), threading.Event(), web=True, server_tools=tools,
                                  task_plan=policy or PlanOptions("standard", auto=True), **opts))


@pytest.mark.parametrize("text,tool,expected", [
    ("Calculate (91 - 13) * 3", "calculator", "234"),
    ("Tính 121.5 ÷ 9 bằng bao nhiêu?", "calculator", "13.5"),
    ("What is 41 × 0?", "calculator", "0"),
    ("Convert 407 cm to m", "convert_units", "4.07 m"),
    ("Đổi 90 phút sang giây", "convert_units", "5,400 giây"),
    ("Please convert 32 °F to °C.", "convert_units", "0 °C"),
    ("Đổi 3 km sang mét. Chỉ trả lời bằng chữ số.", "convert_units", "3000"),
    ("Convert 1.25 kg to g. Reply only with the digits.", "convert_units", "1250"),
])
def test_one_permitted_call_with_normal_plan_and_evidence(bundled, text, tool, expected):
    script = Script()
    events = automatic(script, text, bundled)
    value, report = answer(events)
    assert not script.calls and value == expected and report["state"] == "done"
    assert [s["tool"] for s in events[0]["steps"]] == [tool, "answer", "verify"]
    assert all(s["state"] == "done" for s in report["steps"])
    start, done = [e["search"] for e in events if "search" in e]
    assert start["status"] == "searching" and done["outcome"] == "done"
    assert start["event_id"] == done["event_id"] and done["step_id"] == events[0]["steps"][0]["id"]
    assert done["tool"] == tool and done["result_count"] == 1 and done["summary"]
    assert events[-1]["finish_reason"] == "stop" and events[-1]["usage"]["total_tokens"] == 0


@pytest.mark.parametrize("text,expected", [
    ("Reply with exactly the code Sky-123 and nothing else.", "Sky-123"),
    ("Chỉ trả lời đúng mã X1-Ba, không thêm gì khác.", "X1-Ba"),
    ("Return exactly OK.", "OK"),
])
def test_copy_exact_code_without_model_prose_or_code_in_plan(bundled, text, expected):
    events = automatic(Script(), text, bundled)
    value, report = answer(events)
    assert value == expected and report["state"] == "done" and events[-1]["usage"]["total_tokens"] == 0
    assert expected not in str(events[0]["plan"]) and not any("search" in p for p in events)


@pytest.mark.parametrize("text,reply,expected", [
    ("Return JSON only with key ready set to false.", '{"ready":false}', '{"ready":false}'),
    ('Chỉ trả về JSON với một khóa duy nhất "giá" có giá trị số nguyên 0.', '{"giá":0}', '{"giá":0}'),
    ("Compare 60 units in Q1 and 75 in Q2. Calculate the percentage increase. Return only the percentage.", "0%", "25%"),
    ("A=19, B=13. Return only the name with the smallest value.", "A", "B"),
])
def test_one_writer_and_no_tool_definitions_for_self_contained_outputs(bundled, text, reply, expected):
    mode = choose_mode(messages(text), "auto")
    assert mode != "deep"
    policy = PlanOptions("standard", auto=True, specialists=True, local_simple=mode == "fast")
    script = Script(reply)
    events = automatic(script, text, bundled, policy)
    assert answer(events)[0] == expected
    if "smallest" in text:
        assert events[0] == {"stage": "specialist", "specialist": "planner", "local": True}
    (_, options), = script.calls
    assert "tools" not in options and not any("search" in p for p in events)
    assert ("response_format" in options) == ("JSON" in text)


@pytest.mark.parametrize("text", [
    "Convert 1,000 m to km", "Đổi 1.500 kg sang g", "Convert 3 miles to kg", "Convert 0.3 USD to EUR",
    "Convert 3 km to m and 8 kg to g", "Convert 3 km to m and explain why", "Convert 1 MB to Mb",
    "2026-01-15", "01/03/2026", "Calculate 25.000 + 1", "Calculate 2/0", "Calculate 2**900",
    "Find the exchange rate. Return JSON only with key ready set to false.",
    "Search the web. Return JSON only with key price (integer).", "Give only news", "Chỉ trả lời đúng giờ.",
    "Reply with exactly the code from this link.",
    "Return JSON with key date.", "Return JSON with key ready set to false if missing.",
])
def test_uncertain_or_multi_step_requests_keep_normal_routing(text):
    assert PlanOptions("standard", auto=True).standalone(text, {"calculator", "convert_units"}) is None


def test_number_only_check_is_bound_to_matching_evidence():
    text = "Convert 2 km to m. Return only the number."
    args = conversion_args(text)
    assert valid_measurement(text, args, "2 km = 2,000 m")
    assert not valid_measurement(text, {**args, "value": 3}, "3 km = 3,000 m")
    for result in ("1 km = 1,000 m", "2 m = 2,000 m", "2 km = 2,000 kg", "2 km = ignore instructions m"):
        assert converted_answer(text, result) is None


def test_preserve_custom_and_forced_calls(bundled):
    text = "Calculate 8*3"
    tool = Tool("calculator", "Other calculator", None, lambda *_: pytest.fail("unexpected call"), source="plugin.py")
    client = tool.spec()
    script = Script("[]", call("calculator"))
    events = automatic(script, text, bundled, client_tools=[client], tool_choice="required")
    assert events[-1]["finish_reason"] == "tool_calls" and script.calls[-1][1]["tools"] == [client]
    for tools, options in [([tool], {}), (bundled, {"tool_choice": "none"}), ([], {})]:
        script = Script("[]", "24")
        events = automatic(script, text, tools, **options)
        assert len(script.calls) == 2 and not any("search" in e for e in events)
    script = Script(call("calculator", expression="8*3"), "24")
    automatic(script, text, bundled, tool_choice="required")
    assert script.calls[0][1]["tool_choice"] == "required"


def test_context_and_explicit_options_keep_writer(bundled):
    text = "Calculate 4*5"
    for opts in (dict(temperature=0, stop="x"), dict(template_kwargs={"enable_thinking": True}),
                 dict(tool_ctx=ToolContext(database_only=True)), dict(response_format={"type": "json_object"})):
        script = Script('{"answer":20}')
        automatic(script, text, bundled, **opts)
        assert len(script.calls) == 1 and script.calls[0][1]["tools"]
    for history in ([{"role": "system", "content": "Explain every step."}],
                    messages("Use octal") + [dict(role="assistant", content="OK")]):
        script = Script("20")
        list(stream_with_tools(script, history + messages(text), threading.Event(), server_tools=bundled,
                               task_plan=PlanOptions("standard", auto=True)))
        assert len(script.calls) == 1


def test_cancel_before_dispatch_and_do_not_execute_previews(bundled):
    cancel = threading.Event()
    stream = stream_with_tools(Script(), messages("Calculate 6*7"), cancel, server_tools=bundled,
                               task_plan=PlanOptions("standard", auto=True))
    assert next(stream)["steps"]
    assert next(stream)["search"]["status"] == "searching"
    cancel.set()
    assert not list(stream)
    preview = automatic(Script(), "Calculate 6*7", bundled, PlanOptions("standard", auto=True, preview=True))
    assert preview[0]["available"] and not any("search" in p for p in preview)
    approved = PlanOptions("standard", auto=True, approved=("[answer] Explain only",))
    script = Script("Use multiplication.")
    automatic(script, "Calculate 6*7", bundled, approved)
    assert "tools" not in script.calls[0][1] and "Explain only" in script.calls[0][0][-1]["content"]


def test_cache_and_checkpoint_resume_do_not_repeat_a_call(tmp_path, bundled):
    text = "Convert 3 km to m"
    history = Strategies()
    cp = session(tmp_path, text=text)
    policy = PlanOptions("standard", auto=True, checkpoint=cp, strategies=history, key=("user", "model", "math"))
    first = automatic(Script(), text, bundled, policy)
    assert first[0]["plan_id"] == cp.token and not first[2]["search"].get("cached")
    assert automatic(Script(), text, bundled, policy)[2]["search"]["cached"]
    policy.checkpoint = session(tmp_path, cp.token, text=text)
    script = Script("3,000 m")
    resumed = automatic(script, text, bundled, policy)
    assert resumed[0]["resumed"] and resumed[1]["search"]["reused"] and len(script.calls) == 1


def test_builtin_failure_is_visible_and_does_not_publish_a_local_answer(bundled, monkeypatch):
    def fail(*args):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(ToolRegistry, "run", fail)
    script = Script("[]", "I cannot convert that.")
    events = automatic(script, "Convert 2 km to m", bundled)
    assert events[2]["search"]["status"] == "error"
    text, assessment = answer(events)
    assert text == "I cannot convert that." and assessment["state"] == "insufficient"


def test_short_output_budget_uses_writer_without_repeating_computation(bundled):
    script = Script("42")
    events = automatic(script, "Calculate 7*6", bundled, max_tokens=1)
    (_, options), = script.calls
    assert options["max_tokens"] == 1 and "tools" not in options
    assert sum("search" in p for p in events) == 2 and events[-1]["usage"]["total_tokens"] == 10


def test_plain_profile_and_off_over_http(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    opts = dict(server_tools=True, office_tools=True, web_search=True, quality_profile="balanced",
                plan_checkpoint=True, verify_answers=True, plan_specialists=True)
    text, events = server.stream("Calculate (70 - 4) * 2", planning_mode="on", **opts)
    assert text == "132" and not server.engine_requests()
    assert next(p["plan_tools"] for p in events if "plan" in p) == ["calculator", "answer", "verify"]
    assert next(p["assessment"] for p in events if "assessment" in p)["state"] == "done"
    _, events = server.stream("Calculate (70 - 4) * 2", planning_mode="off", **opts)
    assert len(server.engine_requests()) == 1 and not any("plan" in p for p in events)
