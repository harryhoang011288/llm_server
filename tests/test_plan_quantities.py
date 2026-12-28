"""Exercise verified numeric answers through the real calculator dispatcher."""
import threading

import pytest

from llmserver.builtin_tools import calculate
from llmserver.plan_quantities import quantity
from llmserver.planning import PlanOptions
from llmserver.tool_loop import stream_with_tools
from llmserver.tool_registry import ToolRegistry
from test_adaptive_plans import Script, messages

BILL = "I bought 2 shirts at $10.05 each and 4 belts at $0.30. Output just the total cost."


@pytest.mark.parametrize("text,expected", [
    (BILL, "21.3"),
    ("Mua 2 áo giá 9 USD mỗi áo và 7 quần giá 0.14 USD mỗi quần. Chỉ ghi tổng tiền.", "18.98"),
    ("Subtract 12 from 7. Number only.", "-5"),
    ("Lấy 8 trừ 3. Chỉ ghi số.", "5"),
    ("17 boxes hold 15 pens each. Return just the total pens.", "255"),
    ("Có 5 hộp, mỗi hộp có 12 túi. Chỉ ghi tổng số túi.", "60"),
    ("How many 8-seat cars do we need to carry 17 guests? Give only the number.", "3"),
    ("Cần bao nhiêu thuyền để chở 30 khách nếu mỗi thuyền chở tối đa 10 khách? Chỉ trả về số.", "3"),
    ("Put 13 toys in boxes of 6. How many toys are left? Number only.", "1"),
    ("Chia đều 7 bút cho 10 người. Chỉ ghi số bút dư.", "7"),
    ("The list price is £64 before a 12.5% discount. Give only the discounted price.", "56"),
    ("Giá gốc 875 đồng giảm 100%. Chỉ ghi tiền cần trả.", "0"),
])
def test_exact_calculations(text, expected):
    expr, result = quantity(text)
    assert calculate(expr) == result == expected
    local = PlanOptions("standard", auto=True).standalone(text, [])
    assert local.answer == expected and not local.tool


@pytest.mark.parametrize("text", [
    BILL.replace("$0.30", "€0.30"), BILL.replace("at $0.30", "for $0.30"),
    BILL.replace("and 4", "plus tax and 4"), BILL + " Apply tax.",
    "Cần bao nhiêu thuyền để chở 30 khách nếu mỗi xe chở 10 khách? Chỉ trả về số.",
    "The price is $19.99 before a 25% discount. Output just the final price.",
    "The price is $100 before a 150% discount. Output just the final price.",
    "3 boxes hold 4 pens each. Return only the total boxes.",
    "Chia đều 8 bút cho 0 người. Chỉ ghi số bút dư.",
    "Put 13 toys in bags of 0. How many toys are left? Number only.",
    "Subtract 12 from 7. Output the absolute result.", None,
])
def test_partial_or_ambiguous_task_defers_to_writer(text):
    assert quantity(text) is None


def test_bound_amount_uses_one_real_call():
    backend = Script()
    policy = PlanOptions("standard", auto=True)
    frames = list(stream_with_tools(backend, messages(BILL), threading.Event(), task_plan=policy,
                                    server_tools=[ToolRegistry(None, None).tools["calculator"]]))
    assert not backend.calls
    assert "".join(f for f in frames if isinstance(f, str)) == "21.3"
    frames = [f for f in frames if isinstance(f, dict)]
    assert [e["search"]["query"] for e in frames if e.get("search", {}).get("status") == "done"] == [
        "2 * 10.05 + 4 * 0.30"]
    assert next(e["assessment"] for e in frames if "assessment" in e)["state"] == "done"
