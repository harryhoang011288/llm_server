"""Bind complete statistical requests to named columns of already scoped spreadsheet rows."""
from datetime import date
from decimal import Decimal, DecimalException, Inexact, localcontext
from itertools import pairwise
import re

from office_tools import _dates, _numbers
from office_tools._order import one_name
from office_tools._tables import in_order

from .office_sorting import order as sort_direction


# Column names are data, never regular expressions. Quote names containing spaces or units.
_FIELD = r'(?:[^\W\d][\w-]{0,62}|"[^"\n]{1,64}"|\x60[^\x60\n]{1,64}\x60|\[[^\]\n]{1,64}\])'
_ASK = r"(?:(?:calculate|compute|find|give|report|what is|tính|tìm|lấy|cho biết) )?(?:the )?"
_FLOOR = (r"(?:[,.;]? (?:round(?:ed|ing)? down(?: only)?(?: after averaging| at the end)?|"
          r"(?:chỉ )?làm tròn xuống(?: lúc cuối| sau khi lấy trung bình| ở bước cuối)?))")
_PAIR = rf"(?:between |of |giữa |của )?({_FIELD}) (relative to|versus|vs\.?|against|and|so với|và|minus|trừ|−|-) ({_FIELD})"
_ERRORS = {
    "mse": r"mse|mean squared? (?:error|difference)s?|(?:trung bình|bình quân) (?:các )?bình phương (?:sai số|độ lệch)",
    "sse": r"sum of squared (?:errors|differences)|tổng (?:các )?bình phương (?:sai số|độ lệch)",
    "mae": r"mae|mean absolute (?:error|difference)s?|(?:trung bình|bình quân) (?:các )?(?:sai số|độ lệch) tuyệt đối",
    "absolute": r"sum of absolute (?:errors|differences)|tổng (?:các )?(?:sai số|độ lệch) tuyệt đối",
    "span": (r"(?:range of|width of the (?:narrowest|smallest) interval containing (?:every|all)) signed (?:errors?|differences?)|"
             r"(?:khoảng biến thiên của|độ rộng của khoảng (?:ngắn|nhỏ) nhất chứa (?:toàn bộ|mọi)) sai số có dấu"),
}
_RANK = r"(?:nearest[ -]rank|theo (?:phương pháp )?thứ hạng)"
_PERCENT = r"([1-9][0-9]?|100)(st|nd|rd|th)?"
_FORMULA = (r"(?:sort (?:in )?ascending(?: order)?,? (?:keep|retain) duplicates and use (?:position |rank )?"
            r"ceil\((0[.,]\d{1,6}|1) ?[×*] ?n\)(?:,? starting at (?:one|1))?|"
            r"(?:sắp )?xếp tăng dần,? giữ (?:các )?giá trị lặp và lấy vị trí "
            r"(0[.,]\d{1,6}|1) ?[×*] ?n làm tròn lên(?:,? bắt đầu từ (?:một|1))?)")
_DIRECTION = r"(?:ascending|increasing|descending|decreasing|tăng dần|giảm dần)"
_ROWS = r"(?:readings|rows|samples|observations|records|measurements)"
_ORDER = (rf"(?:(?:sort|arrange|order)(?: (?:the )?(?:retained )?{_ROWS})? by (?:{_DIRECTION} )?"
          rf"({_FIELD})(?: (?:in )?{_DIRECTION}(?: order)?)?|"
          rf"(?:sắp(?: xếp)?(?: theo)?|theo) (?:mã |cột )?({_FIELD})(?: còn lại)? {_DIRECTION})")
_CHANGE = (rf"(?:(?:maximum|greatest|largest) absolute (?:change|difference|jump) (?:in|of) ({_FIELD}) "
           rf"between (?:two )?(?:neighbou?ring|consecutive|adjacent|successive) {_ROWS}|"
           rf"(?:độ thay đổi|mức thay đổi|chênh lệch) tuyệt đối lớn nhất của ({_FIELD}) "
           r"giữa (?:hai )?(?:lần đo|dòng|mẫu) (?:liên tiếp|kề nhau|liền nhau))")


def _field(name):
    return name[1:-1].strip() if name[0] in '[\x60"' else name


def _number(value):
    # No locale is available for an isolated row. Do not guess thousands separators,
    # coerce empty cells or mix percentages, currency and unlabelled amounts.
    if isinstance(value, str):
        value = value.strip()
        if len(value) > 40 or not re.fullmatch(r"[+-]?[0-9]+(?:[.,][0-9]+)?", value):
            raise ValueError("Expected an unambiguous decimal")
        if _numbers.UNCLEAR.fullmatch(value.replace(",", ".")):
            raise ValueError("Unclear decimal separator")
    elif type(value) not in (int, float, Decimal):
        raise ValueError("Missing or nonnumeric value")
    n = _numbers.number(value, isinstance(value, str) and "," in value)
    if n is None or abs(n.adjusted()) > 18 or n.as_tuple().exponent < -18:
        raise ValueError("Invalid or excessively precise number")
    return n


def _ordered(rows, key, value):
    """Only one consistent ordering with unique keys can identify adjacent readings."""
    items = []
    kinds = set()
    padded = any(isinstance(r[key], str) and re.fullmatch(r"0[0-9]+", r[key].strip()) for r in rows)
    for row in rows:
        v = row[key]
        if padded:
            if not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,18}", v.strip()):
                raise ValueError("Mixed codes and numbers")
            kinds.add(len(v.strip()))
            v = _number(v)
        elif isinstance(v, date) or isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?", v):
            v = _dates.read(v, None)
            if v is None or v.tzinfo is not None:
                raise ValueError("Invalid or offset date")
            kinds.add("date")
        elif isinstance(v, str) and (code := re.fullmatch(r"([^\W\d_]+[-_]?)([0-9]{1,18})", v.strip())):
            # Fixed-width suffixes sort the same as text and numbers.
            kinds.add((one_name(code[1]), len(code[2])))
            v = one_name(v)
        elif isinstance(v, str) and v.isalpha() and len(v) <= 64:
            kinds.add("text")
            v = one_name(v)
        else:
            kinds.add("number")
            v = _number(v)
        items.append((v, _number(row[value])))
    if len(kinds) != 1 or len(items) < 2 or len({v for v, _ in items}) != len(items):
        raise ValueError("Need at least two unambiguously ordered readings")
    ordered, note = in_order([key, value], items, 0)
    if note:
        raise ValueError("Uncertain order")
    return [x for _, x in ordered]


def _unit(header):
    # Recognize labelled headers, including WeightKg and weight_kg. Never convert units.
    m = re.search(r"\(([^()]+)\)$|\[([^\[\]]+)\]$|(?:[_\s-]|(?<=[a-z])(?=[A-Z])|(?=[°%]))"
                  r"((?i:kg|g|mg|lb|mm|cm|m|km|ml|l|s|ms|min|hr|kph|mph|°?[cf]|usd|eur|vnd|%))$", header.strip())
    return next((one_name(x) for x in m.groups() if x), "") if m else ""


def _errors(text, fields):
    for operation, phrase in _ERRORS.items():
        match = re.fullmatch(rf"(?:{phrase}) {_PAIR}({_FLOOR})?", text)
        if not match:
            continue
        first, _, second, floor = match.groups()
        a, b = fields.get(_field(first)), fields.get(_field(second))
        if not a or not b or a == b or _unit(a) != _unit(b) or floor and operation not in ("mae", "mse"):
            return None

        def calculate(rows):
            errors = [_number(row[a]) - _number(row[b]) for row in rows]
            if operation == "span":
                return max(errors) - min(errors)
            total = sum(d * d for d in errors) if operation in ("sse", "mse") else sum(map(abs, errors))
            if operation not in ("mae", "mse"):
                return total
            return total // len(rows) if floor else total / len(rows)

        return calculate


def _percentile(text, fields):
    # An optional algorithm description must agree with the requested percentile.
    parts = re.split(r"[?.;] ", text)
    if len(parts) > 2:
        return None
    clause = parts[0]
    if m := re.fullmatch(rf"which ({_FIELD}) is at (?:the )?{_RANK} {_PERCENT} percentile", clause):
        name, pct, suffix = m.groups()
    elif m := re.fullmatch(rf"{_RANK} {_PERCENT} percentile (?:of|for) ({_FIELD})", clause):
        pct, suffix, name = m.groups()
    elif m := re.fullmatch(rf"{_PERCENT} percentile (?:of|for) ({_FIELD})(?:,? (?:using )?(?:the )?{_RANK}(?: method)?)", clause):
        pct, suffix, name = m.groups()
    elif m := re.fullmatch(rf"phân vị (?:thứ )?([1-9][0-9]?|100) (?:của|cho) ({_FIELD}) {_RANK}", clause):
        pct, name = m.groups()
        suffix = None
    else:
        return None
    p = int(pct)
    ordinal = "th" if 11 <= p <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(p % 10, "th")
    column = fields.get(_field(name))
    if not column or suffix and suffix != ordinal:
        return None
    if len(parts) == 2:
        formula = re.fullmatch(_FORMULA, parts[1])
        if not formula or Decimal((formula[1] or formula[2]).replace(",", ".")) * 100 != p:
            return None

    def percentile(rows):
        values = sorted(_number(row[column]) for row in rows)
        return values[(p * len(values) - 1) // 100]

    return percentile


def _change(text, fields):
    parts = re.split(r"[.,;] (?:then |rồi |sau đó )?| (?:then|rồi|sau đó) ", text)
    if len(parts) != 2:
        return None
    order = re.fullmatch(_ORDER, parts[0])
    change = re.fullmatch(_ASK + _CHANGE, parts[1])
    if not order or not change:
        return None
    # Do not let words in a column name satisfy or contradict the direction.
    direction = parts[0][:order.start(1)] + parts[0][order.end(1):] if order[1] else parts[0][order.end(2):]
    if re.search(_DIRECTION, direction) and not sort_direction(direction):
        return None
    key = fields.get(_field(order[1] or order[2]))
    value = fields.get(_field(change[1] or change[2]))
    if not key or not value or key == value:
        return None
    # Reversing the order leaves all absolute differences unchanged.
    return lambda rows: max(abs(a - b) for a, b in pairwise(_ordered(rows, key, value)))


def _trim(values):
    if len(values) < 3:
        raise ValueError("Trimming both ends would leave no values")
    return sum(values) - min(values) - max(values)


_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
           "một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5}
_EXTREMES = (r"(?:exactly )?(?:one|1) (?:(?:highest|largest) and (?:one|1) (?:lowest|smallest)|"
             r"(?:lowest|smallest) and (?:one|1) (?:highest|largest))")
_TRIM = (rf"(?:for |in )(?:each|every) (?:entry|row|record),? (?:discard|drop|remove) {_EXTREMES} "
         r"([\w-]+) (?:score|rating|value)(?:,? even (?:in ties|if tied))?[.;,] (?:then )?"
         r"(?:add|sum|total) (?:the )?(?:(\w+) )?(?:retained|remaining) (?:scores?|ratings?|values?)"
         r"(?: across (?:all )?(?:entries|rows|records))?")
_TRIM_VI = (r"(?:từng|mỗi) (?:bài|dòng),? (?:loại|bỏ) (?:đúng )?(?:một|1) điểm cao nhất và (?:một|1) điểm thấp nhất "
            r"của (?:ban )?(giám khảo|\w+)(?:,? kể cả khi (?:hòa|bằng nhau))?[.;,] (?:rồi )?"
            r"(?:cộng|tính tổng) (?:(\w+) )?điểm còn lại(?: của (?:mọi|tất cả các) (?:dòng|bài))?")


def _panel(fields, role):
    """Bind one complete labelled series, e.g. reviewer 1 ... N, not arbitrary numeric columns."""
    roots = ("giám khảo", "judge") if role in ("giám khảo", "judge") else (role,)
    for root in roots:
        family = [name for name in fields if name.startswith(root)]
        if not family:
            continue
        if any(name.startswith(other) for other in roots if other != root for name in fields):
            return None
        suffixes = [name[len(root):] for name in family]
        if len(family) > 26:
            return None
        labels = "abcdefghijklmnopqrstuvwxyz"[:len(family)]
        numbers = [str(i + 1) for i in range(len(family))]
        for separator in ("", " ", "_", "-"):
            if any(set(suffixes) == {separator + label for label in series} for series in (labels, numbers)):
                return [fields[name] for name in family]
        return None


def _trimmed(text, fields):
    if m := re.fullmatch(rf"(?:sum|total) (?:of )?({_FIELD}) after (?:discarding|removing|dropping) {_EXTREMES} value|"
                         rf"tổng (?:cột )?({_FIELD}) sau khi (?:bỏ|loại) (?:đúng )?một giá trị lớn nhất và một giá trị nhỏ nhất",
                         text):
        if column := fields.get(_field(m[1] or m[2])):
            return lambda rows: _trim([_number(row[column]) for row in rows])
        return None
    m = re.fullmatch(_TRIM, text) or re.fullmatch(_TRIM_VI, text)
    if not m or not (columns := _panel(fields, m[1])) or len(columns) < 3:
        return None
    retained = len(columns) - 2
    if m[2] and _COUNTS.get(m[2], m[2]) not in (retained, str(retained)):
        return None
    return lambda rows: sum(_trim([_number(row[c]) for c in columns]) for row in rows)


def bind(text, columns):
    """Return a scalar computation, or None when the request does not fully specify one."""
    if not isinstance(text, str) or not 1 <= len(text) <= 512 or not 1 <= len(columns) <= 128:
        return None
    fields = {one_name(c): c for c in columns if isinstance(c, str) and 0 < len(c) <= 128}
    if len(fields) != len(columns) or "" in fields:
        return None
    text = re.sub(r"[.?!]$", "", one_name(text))
    text = re.sub("^" + _ASK, "", text)
    calculation = (_errors(text, fields) or _percentile(text, fields) or _change(text, fields)
                   or _trimmed(text, fields))
    if calculation is None:
        return None

    def evaluate(rows):
        if not rows or len(rows) > 10000:
            raise ValueError("Invalid row count")
        try:
            with localcontext() as ctx:
                ctx.prec = 90
                ctx.traps[Inexact] = True  # No implicit rounding of a repeating decimal.
                return calculation(rows)
        except (KeyError, TypeError, DecimalException) as exc:
            raise ValueError("Unsafe or incomplete statistical inputs") from exc

    return evaluate
