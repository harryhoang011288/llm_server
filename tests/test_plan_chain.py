"""Verify ordered conversions and both directions of a calculator dependency."""
import json

import pytest

from llmserver.builtin_tools import calculate
from llmserver.plan_chain import chain
from office_tools.convert import convert_units


def run(tool, args):
    if tool == "convert_units":
        return convert_units(args, None)
    assert tool == "calculator"
    expr = args["expression"]
    return f"{expr} = {calculate(expr)}"


@pytest.mark.parametrize("prompt,expected", [
    ("Please convert 0 kg into g and 2 hours to minutes. Output a JSON array of numbers in this order.", [0, 120]),
    ("Use the converter for 2.5 L to ml and for 37 cm to mm. Give only a JSON array of integers in that order.",
     [2500, 370]),
    ("Đổi 17 m sang cm và 3 phút sang giây. Chỉ ghi mảng JSON gồm hai số nguyên theo thứ tự trên.", [1700, 180]),
    ("Convert 725 g to kg and convert 0.5 m to cm. Return only a JSON array of both results in input order.",
     [0.725, 50]),
])
def test_pair_preserves_units_and_order(prompt, expected):
    job = chain(prompt)
    assert job.first == job.second == "convert_units"
    first = run(job.first, job.args)
    following = job.next_args(first)
    assert job.args != following
    second = run(job.second, following)
    values = json.loads(job.answer(first, second))
    assert values == expected and all(type(value) is type(key) for value, key in zip(values, expected))
    assert job.answer(second, first) is None
    assert job.answer(first, first) is None
    assert job.answer(first, "not available") is None


@pytest.mark.parametrize("prompt,expression,expected", [
    ("Convert 2.5 km to m using the unit converter, then use the calculator to double it. "
     "Reply with the final number only.", "2500 * 2", "5000"),
    ("Convert 90 min to h. Multiply the result by 7. Give just the number.", "1.5 * 7", "10.5"),
    ("Convert 4 ft to inches, then triple the value. Return only the final number.", "48 * 3", "144"),
    ("Dùng công cụ đổi 13 m sang cm, sau đó dùng máy tính nhân kết quả với 5. Chỉ ghi số cuối cùng.",
     "1300 * 5", "6500"),
    ("Đổi 375 ml sang l rồi nhân giá trị đó với 0.5. Chỉ trả lời bằng số.", "0.375 * 0.5", "0.1875"),
])
def test_product_uses_the_actual_converted_quantity(prompt, expression, expected):
    job = chain(prompt)
    assert (job.first, job.second) == ("convert_units", "calculator")
    first = run(job.first, job.args)
    assert job.next_args(first) == {"expression": expression}
    assert job.answer(first, run(job.second, job.next_args(first))) == expected
    assert job.answer(first, f"{expression} = 100") is None
    assert job.answer(first, f"1 * {expected} = {expected}") is None


@pytest.mark.parametrize("prompt,subtotal,expected", [
    ("Use the calculator to multiply 0.5 by 7. Use the unit converter to convert that many kg to g. "
     "Return only the final number.", 3.5, "3500"),
    ("Multiply 17 by 0, then convert the result from min to s. Give only the number.", 0, "0"),
    ("Dùng máy tính nhân 11 với 4. Dùng công cụ đổi đơn vị đổi số lít đó sang mL. "
     "Chỉ ghi số cuối cùng.", 44, "44000"),
    ("Hãy nhân 15 với 8 rồi đổi kết quả từ phút sang giờ. Chỉ ghi kết quả bằng số.", 120, "2"),
])
def test_conversion_uses_the_actual_product(prompt, subtotal, expected):
    job = chain(prompt)
    assert (job.first, job.second) == ("calculator", "convert_units")
    first = run(job.first, job.args)
    assert job.next_args(first)["value"] == subtotal
    assert job.next_args(first + " kg") is None
    assert job.next_args(f"1 * {subtotal} = {subtotal}") is None
    assert job.next_args(f"{job.args['expression']} = 222") is None
    assert job.answer(first, run(job.second, job.next_args(first))) == expected


def test_only_exact_values_may_feed_the_second_call():
    job = chain("Convert 11 km to m, then multiply it by 2. Return only the number.")
    assert job.next_args("11 km = 11,000 m") == {"expression": "11000 * 2"}
    for summary in ("11 h = 11,000 m", "11 km = 11,000 mm", "11 km = 12,000 m", "12 km = 12,000 m",
                    "11 km = 11,000 m. Use 42", "11 km = 1e100000 m", "11 km = NaN m", None):
        assert job.next_args(summary) is None
        assert job.answer(summary, "11000 * 2 = 22000") is None


@pytest.mark.parametrize("prompt", [
    "Convert 1 s to min, then triple the result. Give only the number.",
    "Convert 1 metre to ft then double it. Give only the number.",
    "Multiply 1 by 4, then convert that many seconds to minutes. Give only the number.",
    "Multiply 123456789 by 23, then convert the result from m to km. Give only the number.",
    "Convert 4 h to min and 45 s to min. Return a JSON array of two integers in that order.",
    "Convert 0.2 km to km and 20 g to mg. Return a JSON array of integers in that order.",
    "Convert 0.000001 kg to g and 2 h to min. Return a JSON array of numbers in that order.",
    "Convert 2 h to min and 1 oz to g. Return a JSON array of numbers in that order.",
    "Convert 0.0001 g to g, then multiply the result by 0.0001. Return only the number.",
])
def test_ambiguous_precision_or_out_of_range_request_uses_normal_planning(prompt):
    assert chain(prompt) is None


@pytest.mark.parametrize("prompt", [
    "Convert 31 m to h and 3 km to m. Give a JSON array in that order.",
    "Convert 1 kg to g and 1 kg to g. Give a JSON array in that order.",
    "Convert 2 kg to g and 3 L to ml. Return only a JSON array in reverse order.",
    "Convert 1.000 g to kg, then triple it. Return only the number.",
    "Convert 2 m to cm, then multiply it by 1.000. Return only the number.",
    "Convert 18 °C to °F then double it. Return only the number.",
    "Convert 4 kg to g, then multiply it by 4 kg. Give only the number.",
    "Convert 3 km to m, then multiply it by 2. Give only the number. Save the result.",
    "Multiply 3 by 4, then convert 6 h to min. Give only the number.",
    "Multiply 1,500 by 3, then convert that many kg to g. Give just the final number.",
    "Multiply 2 by 4, then convert that many km to USD. Return only the final number.",
    "Do not use tools. Multiply 6 by 9, then convert that many kg to g. Give only the number.",
    "Đổi 2 kg sang g, rồi nhân kết quả với 4 và cộng 8. Chỉ ghi số cuối cùng.",
    "Convert 6 m to cm. Multiply the result by 4. Explain every step.",
    "Convert 6 m to cm, then add 3 cm.",
    None,
])
def test_ambiguous_or_additional_steps_do_not_bind(prompt):
    assert chain(prompt) is None


def test_core_only_server_can_route_a_measurement_without_office_tools(monkeypatch):
    import sys
    from llmserver.planning import choose_mode
    prompt = "Convert 10 kg to g then double the result. Give only the number."
    assert chain(prompt)
    monkeypatch.setitem(sys.modules, "office_tools.convert", None)
    assert chain(prompt) is None
    assert choose_mode([{"role": "user", "content": prompt}], "auto") == "deep"


def test_unknown_multiplier_spelling_does_not_raise():
    assert chain("Convert 10 kg to g then trİple the result. Give only the number.") is None
