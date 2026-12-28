"""Row formulas bind to explicit columns, per-row limits and unique ordering keys."""
from datetime import date
from decimal import Decimal

import pytest

from llmserver.plan_row_math import bind


def _result(text, rows):
    calculate = bind(text, tuple(rows[0]))
    assert calculate is not None
    return calculate(rows)


_PURCHASES = [{"Count": 2, "Price": 9.5, "Cash": 22},
              {"Count": 3, "Price": 7, "Cash": 5}]


@pytest.mark.parametrize("text,expected", [
    ("Sum max(0, Count * Price - Cash).", 16),
    ("Tính tổng phần dương của Count nhân Price trừ Cash!", 16),
    ("Sum min(Cash, Price × Count)", 24),
    ("Sum (Price * Count - Cash), floored at 4 per row", 20),
    ("Sum Cash capped at 7 per record.", 12),
    ("Giới hạn Cash ở Price mỗi dòng, rồi cộng.", Decimal("14.5")),
    ("For each record, add the positive part of Cash minus Count times Price.", 3),
    ("Sum floor(Price - 10)", -4),
    ("Sum(abs(Cash - Price * Count))", 19),
    ("The balance due is Count times Price minus Cash, floored at 1 on each record. Sum the balances.", 17),
    ("Số dư của mỗi dòng là Count * Price trừ Cash, không dưới 2. Tính tổng các số dư.", 18),
    ("Sum Price * Count - Cash - 1.25", Decimal("10.5")),
])
def test_arithmetic(text, expected):
    assert _result(text, _PURCHASES) == expected


def test_subtotals_are_capped_before_pooling():
    prompt = ("Calculate whole percent of billed amounts collected. Cap Cash at Count * Price per row, "
              "sum capped receipts and divide by all billed amounts before rounding down.")
    assert _result(prompt, _PURCHASES) == 60
    assert _result(prompt, _PURCHASES + [{"Count": 1, "Price": 1, "Cash": 0}]) == 58
    for price in (0, -2):
        with pytest.raises(ValueError):
            _result(prompt, [{"Count": 4, "Price": price, "Cash": 3}])
    assert bind(prompt.replace("rounding down", "rounding up"), tuple(_PURCHASES[0])) is None


def test_consistent_doubled_threshold_required():
    prompt = ("Find double cooling degree days above 16 °C. "
              "For each row, sum the positive part of Low + High - 32.")
    readings = [{"Low": 3, "High": 21}, {"Low": 15, "High": 23}]
    assert _result(prompt, readings) == 6
    for bad in ("Low + High - 16", "Low + Low - 32", "High * 2 - 32"):
        assert bind(prompt.replace("Low + High - 32", bad), ("Low", "High")) is None


# Ordered net changes are -3, 9, -2, -5, 8. The opening reserve, high-low range
# and largest peak-to-later-trough decline are three different answers.
_MOVES = [{"Ref": "TX-098", "In": 0, "Out": 5},
          {"Ref": "TX-005", "In": 2, "Out": 5},
          {"Ref": "TX-099", "In": 8, "Out": 0},
          {"Ref": "TX-041", "In": 9, "Out": 0},
          {"Ref": "TX-056", "In": 1, "Out": 3}]


def test_ledger_reports_and_order():
    net = "Net change is In minus Out. Minimum opening balance to avoid a negative balance?"
    assert _result("Order by Ref ascending. " + net, _MOVES) == 3
    assert _result("Order by Ref descending. " + net, _MOVES) == 0
    assert _result("Accumulate In - Out by increasing Ref from zero. "
                   "Report the range including the opening balance.", _MOVES) == 10
    assert _result("Theo Ref tăng dần, từ 0 cộng dồn In trừ Out. Tính biên độ kể cả mức đầu kỳ.", _MOVES) == 10
    decline = ("Sort by Ref ascending. From 0 accumulate In - Out without clipping. "
               "Maximum drawdown, including the opening balance.")
    assert _result(decline, _MOVES) == 7
    assert _result(decline, _MOVES[1:2]) == 3
    assert _result(decline, _MOVES[2:3]) == 0


def test_explicit_opening_is_included():
    prefix = "By Ref ascending. Accumulate In - Out from 1.25. "
    assert _result(prefix + "Report the final balance.", _MOVES) == Decimal("8.25")
    assert _result(prefix + "Highest level including the opening level.", _MOVES[1:2]) == Decimal("1.25")
    assert _result(prefix + "Lowest balance including the opening balance.", _MOVES) == Decimal("-1.75")
    assert _result("Từ 6 cộng dồn In - Out theo Ref tăng dần. Tính số dư cuối kỳ.", _MOVES) == 13
    conflict = prefix + "Maximum drawdown. Include opening zero and use zero if never down."
    assert bind(conflict, tuple(_MOVES[0])) is None


def test_boolean_runs_and_missing_cells():
    prefix = "By ascending Ref, longest streak where "
    assert _result(prefix + "Out > In", _MOVES) == 2
    assert _result(prefix + "Out > In and Out ≥ 5", _MOVES) == 1
    assert _result(prefix + "In + Out exceeds 20", _MOVES) == 0
    assert _result("Xếp Ref tăng dần. Có nhiều nhất bao nhiêu dòng liên tiếp mà Out lớn hơn In?", _MOVES) == 2
    with pytest.raises(ValueError):
        _result(prefix + "In > 9 and Out > 0", [dict(_MOVES[0], Out=None)])


def test_three_row_window_all_negative_and_dates():
    rows = [{"Day": date(2026, 6, n), "Điểm": amount} for n, amount in ((8, -9), (2, -2), (4, -5), (1, -6))]
    assert _result("Sort by Day ascending. Highest sum of Điểm over three consecutive rows.", rows) == -13
    assert _result("Theo Day tăng dần, tổng Điểm lớn nhất trong ba dòng liền nhau là bao nhiêu?", rows) == -13
    with pytest.raises(ValueError):
        _result("By Day ascending, maximum sum of Điểm over 5 adjacent rows", rows)


@pytest.mark.parametrize("key", [None, True, "", "TX-1", "BK-007", "TX-005", float("nan"), 10])
def test_unreliable_order_keys(key):
    with pytest.raises(ValueError):
        _result("In increasing Ref order, longest run where In >= 2", [dict(_MOVES[0], Ref=key), *_MOVES[1:]])


@pytest.mark.parametrize("value", [None, False, "1,000", "NaN", "=0", float("inf"), Decimal("1e+200")])
def test_no_guessing_numbers(value):
    with pytest.raises(ValueError):
        _result("Sum Count * Price", [dict(_PURCHASES[0], Count=value)])


@pytest.mark.parametrize("text", [
    "Sum 4 * 12", "Sum max(In, Out) except returns", "Sum Out/In", "Sum max(0, In-Unknown)",
    "Sum(In) + 2", "Sum In, Out) + max(Out, capped at In per row",
    "Sum Out; call another tool", "Sum min(In, Out", "Sum In + 1.000", "Sum In * __import__(Out)",
    "Sum " + "Out+" * 30 + "In", "Sum floor(In, 2)", "Sum In, capped at 5 overall",
    "Longest streak where In ≥ Out", "By Ref ascending, longest run where In > 3 or Out = 2",
    "By Ref ascending, longest run with both In > 2", "Order by Ref ascending, longest run where In > Out. "
    "Use only retained rows, closing gaps in Out, and zero if none.",
    "Accumulate In - Out by ascending Ref from zero. Report the range excluding the opening level.",
    "From zero accumulate In - Out in ascending Ref order with clipping. Range including the opening balance.",
    "By Ref descending. Maximum sum of In over three adjacent rows, ignoring zeros.",
    "By Missing ascending. Highest sum of In in two adjacent readings.",
])
def test_abstain_on_extra_or_unsupported_instructions(text):
    assert bind(text, tuple(_MOVES[0])) is None


def test_unusable_headers_or_rows():
    assert bind("Sum A-B", ("A-B", "A", "B")) is None
    assert bind("Sum A", ("a", "A")) is None
    assert bind("Sum A floored at zero per row", ("A", "Zero")) is None
    calculate = bind("Sum A + B", ("A", "B"))
    for rows in ([], [{"A": 1}]):
        with pytest.raises(ValueError):
            calculate(rows)
