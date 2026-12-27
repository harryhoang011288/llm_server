"""Bounded integer comparisons and dependent measurement calculations for plain user turns."""
from dataclasses import dataclass
from decimal import Decimal
import json
import re

from .plan_evidence import conversion_args, converted_answer


_INT = r"([0-9]{1,12})"
_TWO = r"(?: and | và |, )"
_KEY = r"([^\W\d][\w-]{0,39})"
_JSON_PAIR = re.compile(
    r"(?:return (?:only json|json only) with (?:integer (?:keys|values)|keys)|chỉ trả về json với (?:khóa|giá trị số nguyên)) "
    + _KEY + _TWO + _KEY + r"(?: (?:as integers|là số nguyên))?", re.I)


def _pair_output(request, left, right, labels):
    """Serialize a pair only when both output keys and both integer results are known."""
    keys = _JSON_PAIR.fullmatch(request)
    if not keys:
        return None
    names = [key.casefold() for key in keys.groups()]
    if names[0] in labels[0] and names[1] in labels[1]:
        return json.dumps({keys[1]: left, keys[2]: right}, ensure_ascii=False)
    if names[1] in labels[0] and names[0] in labels[1]:
        return json.dumps({keys[1]: right, keys[2]: left}, ensure_ascii=False)


def comparison(text, allow_json):
    """Match both the unit of comparison and the requested operation. Abstain on implicit rounding."""
    if len(text) > 480:
        return None
    pair = re.fullmatch(r"(?:compare|so sánh) ([^.!?\n]+)\. (?:calculate|compute|tính) "
                        r"(?:the )?([^.!?\n]+)\. ([^.!?\n]+)[.!]?", text, re.I)
    if not pair:
        return None
    inputs, operation, request = pair[1], pair[2].casefold(), pair[3]
    if operation in ("distance between them", "absolute difference", "khoảng cách giữa chúng"):
        values = re.fullmatch(r"(-?\d{1,12})(?: and | to | và | với )(-?\d{1,12})", inputs, re.I)
        if values and re.fullmatch(r"return only the number|chỉ ghi số", request, re.I):
            return str(abs(int(values[1]) - int(values[2])))
    if operation in ("difference in totals", "difference between totals", "chênh lệch giữa hai tổng"):
        values = re.fullmatch(_INT + r" (payments? of|lần trả) " + _INT + r" (?:to|with|and|với|và) "
                              + _INT + r" \2 " + _INT, inputs, re.I)
        if values and re.fullmatch(r"return only the absolute difference(?: in digits)?|chỉ ghi số dương", request, re.I):
            return str(abs(int(values[1]) * int(values[3]) - int(values[4]) * int(values[5])))
    if not allow_json:
        return None
    if operation in ("both hourly rates", "hourly rates", "số món mỗi giờ"):
        values = re.fullmatch(_INT + r" (items in|units in|món trong) " + _INT + r" (hours|giờ) (?:with|and|với|và) "
                              + _INT + r" \2 " + _INT + r" \4", inputs, re.I)
        if values and int(values[3]) and int(values[6]):
            a, r = divmod(int(values[1]), int(values[3]))
            b, s = divmod(int(values[5]), int(values[6]))
            if not r and not s:
                return _pair_output(request, a, b, (("first", "rate1", "first_rate"), ("second", "rate2", "second_rate")))
    if operation in ("increase and percent growth", "increase and percentage growth", "mức tăng và phần trăm tăng trưởng"):
        values = re.fullmatch(r"(?:(?:sales of|revenue of|doanh số) )?" + _INT + r" (?:and|và) " + _INT, inputs, re.I)
        if values and 0 < int(values[1]) <= int(values[2]):
            gain = int(values[2]) - int(values[1])
            percent, remainder = divmod(gain * 100, int(values[1]))
            if not remainder:
                return _pair_output(request, gain, percent, (("gain", "increase", "delta"), ("percent", "percentage", "growth_pct")))


@dataclass(frozen=True)
class Adjustment:
    conversion: str
    operator: str
    amount: str
    unit: str

    def expression(self, result):
        """Bind the second call to the actual input, result and unit of the first."""
        converted = converted_answer(self.conversion, result)
        if not converted:
            return None
        value, unit = converted.split()
        value = value.replace(",", "")
        if unit == self.unit and re.fullmatch(r"-?\d{1,12}(?:\.\d{1,10})?", value):
            return f"{value} {self.operator} {self.amount}"

    def answer(self, result, calculation):
        expression = self.expression(result)
        if not expression:
            return None
        left, _, value = calculation.partition(" = ")
        if left != expression or not re.fullmatch(r"-?\d{1,16}(?:\.\d{1,12})?", value):
            return None
        first = Decimal(expression.split()[0])
        offset = Decimal(self.amount)
        if Decimal(value) == (first + offset if self.operator == "+" else first - offset):
            return f"{result}\n{calculation} {self.unit}"


def adjustment(text):
    """Allow only a single additive offset in the exact output unit, excluding absolute temperatures."""
    if len(text) > 200:
        return None
    m = re.fullmatch(r"(.+?),? (?:then|sau đó|rồi) (add|subtract|cộng|trừ) "
                     r"(\d{1,9}(?:\.\d{1,6})?) (\w+)[.!?]?", text, re.I)
    if not m or m[4] in ("K", "kelvin", "celsius", "fahrenheit") or re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", m[3]):
        return None
    args = conversion_args(m[1])
    if args and args["to_unit"] == m[4] and not m[1].rstrip().endswith((".", "!", "?")):
        sign = "+" if m[2].casefold() in ("add", "cộng") else "-"
        return Adjustment(m[1], sign, m[3], m[4])
