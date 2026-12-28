"""Bind two explicit measurement steps and check each tool result before using it."""
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
import re

from .plan_evidence import conversion_args, converted_answer


# The calculator accepts a decimal point, but 1.000 can also mean one thousand.
_NUM = r"(?!-?[1-9][0-9]{0,2}\.[0-9]{3}(?![0-9]))-?(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?"
_UNIT = r"[^\W\d_]{1,16}"
_MEASURE = rf"({_NUM}) ?({_UNIT}) (?:to|into|sang|thành) ({_UNIT})"
_CONVERT = (r"(?:(?:use (?:the )?(?:unit )?converter to )?convert|"
            r"(?:dùng công cụ (?:đổi đơn vị )?)?(?:đổi|chuyển|quy đổi)) ")
_THEN = r"(?:,? (?:then|sau đó|rồi) |\. (?:then |sau đó )?)"
_FINAL = (r"[.,] (?:(?:give|return|output) (?:just|only) (?:the )?(?:final )?number|"
          r"(?:reply|respond|answer) with (?:the )?(?:final )?number only|"
          r"chỉ (?:ghi|trả lời|trả về) (?:số(?: cuối cùng)?|(?:kết quả(?: cuối cùng)? )?bằng số))[.!]?")
_DUAL = re.compile(
    r"(?:" + _CONVERT + r"|use (?:the )?(?:unit )?converter for |dùng công cụ đổi đơn vị cho )" +
    _MEASURE + r" (?:and|và) (?:for |convert |cho |đổi )?" + _MEASURE +
    r"[.,] (?:(?:return|give|output) (?:only )?(?:a )?json array(?: of (?:the |both )?(?:two )?"
    r"(integers|numbers|results))? in (?:that|this|the same|input|the given) order|"
    r"(?:chỉ )?(?:trả về|ghi) mảng json(?: (?:gồm )?hai (số nguyên|số|kết quả))? "
    r"theo thứ tự (?:đó|trên|đã cho))[.!]?", re.I)
_AFTER = re.compile(
    _CONVERT + _MEASURE + r"(?: using (?:the )?(?:unit )?converter)?" + _THEN +
    r"(?:use (?:the )?calculator to |dùng máy tính )?"
    r"(?:(double|triple|quadruple) (?:(?:the |that )?(?:result|value)|it)|"
    r"(?:multiply (?:(?:that |the )?(?:result|value)|it) by |nhân (?:kết quả|giá trị)(?: đó)? với )"
    rf"({_NUM}))" + _FINAL, re.I)
_BEFORE = re.compile(
    rf"(?:use (?:the )?calculator to |dùng máy tính )?(?:multiply|nhân) ({_NUM}) (?:by|với) ({_NUM})" +
    _THEN + _CONVERT +
    rf"(?:that many |(?:the|that) result (?:from |in )?|số |kết quả từ )({_UNIT})(?: đó)? "
    rf"(?:to|into|sang|thành) ({_UNIT})" + _FINAL, re.I)


# Exact scale within each dimension, used only to check the tool's displayed precision.
# conversion_args enforces compatibility. Do not scale absolute temperatures.
_SCALE = {unit: Fraction(scale) for names, scale in (
    ("km", 1000), ("m mét metres metre meters meter", 1), ("cm", "0.01"), ("mm", "0.001"),
    ("mile miles mi", "1609.344"), ("ft feet foot", "0.3048"), ("inches inch", "0.0254"),
    ("yd yard yards", "0.9144"), ("kg kilograms kilogram", 1000), ("g gram grams", 1),
    ("mg", "0.001"), ("lb lbs pounds pound", "453.59237"), ("oz", "28.349523125"),
    ("L l liter liters litre litres lít", 1), ("ml mL", "0.001"),
    ("h hour hours giờ", 3600), ("min minute minutes phút", 60), ("s second seconds giây", 1),
) for unit in names.split()}


def _convert(amount, src, dest):
    if src in _SCALE and dest in _SCALE:
        return conversion_args(f"Convert {amount} {src} to {dest}")


def _plain(value):
    text = format(value, "f") if value else "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _display(args):
    """Check that the built-in can display this exact value before committing to the local route."""
    if "expression" in args:
        left, right = args["expression"].split(" * ")
        expected = Fraction(left) * Fraction(right)
        if "." in args["expression"]:
            product = float(left) * float(right)
            text = str(int(product)) if product.is_integer() and abs(product) < 1e15 else format(product, ".12g")
        else:
            text = str(expected)
        pattern = r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?"
    else:
        # Core-only servers can start and choose a plan without the optional converter.
        try:
            from office_tools.convert import _fmt as format_quantity
        except ImportError:
            return None
        source = format_quantity(args["value"]).replace(",", "")
        if "e" in source or Decimal(source) != Decimal(str(args["value"])):
            return None
        expected = Fraction(source) * _SCALE[args["from_unit"]] / _SCALE[args["to_unit"]]
        text = format_quantity(float(expected)).replace(",", "")
        pattern = r"-?[0-9]{1,15}(?:\.[0-9]{1,10})?"
    if re.fullmatch(pattern, text) and Fraction(text) == expected:
        return _plain(Decimal(text))


def _value(args, summary):
    """Verify the specific conversion or multiplication, rejecting truncated or rounded results."""
    if not isinstance(summary, str) or len(summary) > 150:
        return None
    if "expression" in args:
        expression, _, value = summary.partition(" = ")
        if expression != args["expression"]:
            return None
    else:
        src, dest = args["from_unit"], args["to_unit"]
        amount = _plain(Decimal(str(args["value"])))
        if re.search(r"[eE][+-]?[0-9]", summary):
            return None
        value = converted_answer(f"Convert {amount} {src} to {dest}. Give only the number.", summary)
    if value and re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?", value):
        literal = _plain(Decimal(value))
        if literal == _display(args):
            return literal


@dataclass(frozen=True)
class Chain:
    first: str
    second: str
    args: dict
    other: dict | None = None
    integers: bool = False
    factor: str = ""
    units: tuple = ()

    def _next(self, value):
        if self.other:
            return None if self.integers and "." in value else self.other
        if self.factor:
            return {"expression": f"{value} * {self.factor}"}
        return _convert(value, *self.units)

    def exact(self):
        """Leave rounding, non-integer array elements and out-of-range products to the writer."""
        first = _display(self.args)
        if first is None or not (args := self._next(first)):
            return False
        second = _display(args)
        return second is not None and not (self.integers and "." in second)

    def next_args(self, first_result):
        value = _value(self.args, first_result)
        return self._next(value) if value is not None else None

    def answer(self, first_result, second_result):
        first = _value(self.args, first_result)
        if first is None or not (args := self._next(first)):
            return None
        second = _value(args, second_result)
        if second is None or self.integers and "." in second:
            return None
        # Both values are validated decimal literals. Preserve input order and avoid float rounding.
        return f"[{first}, {second}]" if self.other else second


def chain(text):
    """Recognize complete two-step requests with explicit output format and unambiguous units."""
    if not isinstance(text, str) or len(text) > 480:
        return None
    text = re.sub(r"^(?:please|hãy) ", "", " ".join(text.split()), flags=re.I)
    job = None
    if m := _DUAL.fullmatch(text):
        first, second = _convert(*m.group(1, 2, 3)), _convert(*m.group(4, 5, 6))
        if first and second and first != second:
            integers = (m[7] or m[8] or "").casefold() in ("integers", "số nguyên")
            job = Chain("convert_units", "convert_units", first, other=second, integers=integers)
    elif m := _AFTER.fullmatch(text):
        if first := _convert(*m.group(1, 2, 3)):
            factor = m[5] or {"double": "2", "triple": "3", "quadruple": "4"}.get(m[4].casefold())
            if not factor:
                return None
            job = Chain("convert_units", "calculator", first, factor=factor)
    elif m := _BEFORE.fullmatch(text):
        job = Chain("calculator", "convert_units", {"expression": f"{m[1]} * {m[2]}"}, units=m.group(3, 4))
    return job if job and job.exact() else None
