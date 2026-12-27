"""Integration checks for automatic tool restraint, follow-ups and explicit corrections."""
import threading

import pytest

from llmserver.plan_restrictions import copy_target, exclude_tools
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from test_adaptive_plans import Script, messages


@pytest.fixture(scope="module")
def tools():
    catalog = ToolRegistry(None, None).tools
    return [catalog[name] for name in ("calculator", "convert_units", "get_datetime")]


def run(tools, prompt, *, history=(), backend=None, **kwargs):
    return list(stream_with_tools(backend or Script(), [*history, *messages(prompt)], threading.Event(),
                                  server_tools=tools, task_plan=PlanOptions("standard", auto=True, local_simple=True),
                                  **kwargs))


def response(frames):
    return "".join(f for f in frames if isinstance(f, str))


@pytest.mark.parametrize("prompt, value", [
    ("Without using any tools, copy only the serial number RX-0098-21.", "RX-0098-21"),
    ("Không gọi công cụ nào. Chỉ sao chép mã linh kiện DK-205-013.", "DK-205-013"),
    ("Return the expression 90 / (3 + 6) exactly as written. Do not evaluate it.", "90 / (3 + 6)"),
    ("Chỉ chép lại nguyên văn biểu thức 44 * 2. Không tính.", "44 * 2"),
    ("Can you convert 15 cm to g? Answer YES or NO only.", "NO"),
])
def test_copy_or_incompatible_request(tools, prompt, value):
    frames = run(tools, prompt, web=True)
    assert value == response(frames)
    assert any("plan" in f for f in frames)
    assert not any("search" in f for f in frames)


def test_user_ban_removes_even_a_single_tool_and_lookups(tools):
    backend = Script("OK")
    frames = run(tools[:1], "Do not use any tools. Explain how to add.", backend=backend,
                 web=True, kb_collections=["notes"])
    assert response(frames) == "OK"
    assert backend.calls and all(not opts.get("tools") for _, opts in backend.calls)


def test_quoted_prohibition_is_data():
    for prompt in ('Translate “Do not use tools” into French.', 'Explain the phrase "without any tools".',
                   "Calculate 57 - 4", "Calculate 57 * 3, then copy the result."):
        assert not exclude_tools(prompt)
        assert copy_target(prompt) is None


def test_clarify_then_convert(tools):
    first = "Convert 81 h."
    question = response(run(tools, first))
    assert "unit" in question
    history = [*messages(first), {"role": "assistant", "content": question}]
    frames = run(tools, "To min, please. Only the number.", history=history)
    assert response(frames) == "4860"
    missing = run(tools, "Convert from kg to g. Ask me for the amount.")
    assert "quantity" in response(missing) and not any("search" in f for f in missing)


def test_correct_the_operand_before_dispatch(tools):
    frames = run(tools, "Convert 23 km to m. Actually, use 28 km instead. Return only the number.")
    assert response(frames) == "28000"
    assert [f["search"]["summary"] for f in frames if isinstance(f, dict)
            and f.get("search", {}).get("status") == "done"] == ["28 km = 28,000 m"]


def test_masked_input_stays_out_of_the_answer_even_when_output_is_capped(tools):
    prompt = 'Redact the email address in "Send to lee@example.org tomorrow." with [PRIVATE].'
    frames = run(tools, prompt)
    assert response(frames) == "Send to [PRIVATE] tomorrow."
    assert "lee@example.org" not in str(frames)
    limited = run(tools, prompt, max_tokens=2)
    assert not response(limited) and limited[-1]["finish_reason"] == "length"


@pytest.mark.parametrize("prompt", [
    "No tools. Just explain it.", "Could you answer this without tools?", "Please solve it without any tools.",
    "How much is (13 + 27) without tools?", "No tools allowed, thanks.", "Without tools, give the result.", "Explain this. Please don't use any tools.",
])
def test_abbreviated_prohibitions_in_a_directive(prompt):
    assert exclude_tools(prompt)


@pytest.mark.parametrize("prompt", [
    "Search the web for a desk that requires no tools for assembly.",
    "Use the database to see which technicians have no tools assigned.",
    "Find a shelf that can be assembled without tools.",
    "No tools are required for this desk. Check online prices.",
])
def test_descriptions_of_equipment_do_not_remove_server_tools(tools, prompt):
    assert not exclude_tools(prompt)
    backend = Script("OK", "[]", "OK", "[]")
    run(tools[:1], prompt, backend=backend, web=True)
    assert any(s["function"]["name"] == "web_search" for _, opts in backend.calls for s in opts.get("tools", ()))
