"""Resolve bounded comparisons with explicit selection, tie, ordering and output rules."""
from decimal import Decimal
from fractions import Fraction
import json
import operator
import re

from . import office_comparisons, office_sorting
from .plan_values import named_values


_LABEL = r"[^\W\d_][\w-]{0,31}"
_UNSIGNED = r"(?![1-9][0-9]{0,2}\.[0-9]{3}(?![0-9]))[0-9]{1,12}(?:\.[0-9]{1,8})?"
_NUMBER = rf"[+-]?{_UNSIGNED}"
_ONLY = r"(?:(?:return|give|print|output) (?:only|just) (?:the )?|chỉ (?:ghi|trả lời|trả về) )"
_ONE = _ONLY + r"(?:label|name|key|tên|nhãn) "
_ARRAY = r"(?:(?:return|give|output) (?:only )?(?:a )?json array|(?:chỉ )?(?:ghi|trả về) mảng json)"
_ORDER = r"(?:in (?:input|original|the original) order|theo thứ tự (?:nhập|ban đầu))"
_TEST = {"gt": operator.gt, "lt": operator.lt, "gte": operator.ge, "lte": operator.le,
         "eq": operator.eq, "ne": operator.ne}
_OPS = {k: v for k, v in office_comparisons.patterns().items() if k in _TEST}
_BOUND = re.compile(r"(?:" + office_comparisons.groups(_OPS) + rf") *(?P<value>{_NUMBER})")
_COUNT = re.compile(_ONLY + r"(?:(?:count|number) of (?:scores|values)|số lượng (?:giá trị|điểm)) (.+)")
_SINGLE = re.compile(_ONE + r"(?:(?:with (?:a )?(?:value|score)|có (?:giá trị|điểm)) )?(.+)")
_FILTER = re.compile(_ARRAY + r" (?:of (?:names|labels|keys)(?: scoring| (?:with|whose) (?:values|scores)(?: are)?)?|"
                     r"(?:các )?(?:tên|nhãn) có (?:giá trị|điểm)) (.+) " + _ORDER)


def _bounds(text):
    """Each bound must have an explicit inclusion rule. Bare 'between' is ambiguous."""
    if m := re.fullmatch(rf"strictly between ({_NUMBER}) and ({_NUMBER})", text):
        low, high = sorted(map(Decimal, m.groups()))
        return [(operator.gt, low), (operator.lt, high)]
    if m := re.fullmatch(rf"between ({_NUMBER}) and ({_NUMBER}),? inclusive", text):
        low, high = sorted(map(Decimal, m.groups()))
        return [(operator.ge, low), (operator.le, high)]
    if m := re.fullmatch(rf"từ ({_NUMBER}) trở (lên|xuống)", text):
        return [(operator.ge if m[2] == "lên" else operator.le, Decimal(m[1]))]
    conditions = re.split(" and | và ", text)
    if len(conditions) > 2:
        return None
    tests = []
    for condition in conditions:
        if not (m := _BOUND.fullmatch(condition)):
            return None
        op = next(k for k in _TEST if m[k])
        tests.append((_TEST[op], Decimal(m["value"])))
    return tests


# Direction is read by the same ordering rules as spreadsheet tasks. Restrict this
# route to numeric orders and an explicit policy for equally scored labels.
_STABLE = re.compile(
    r"(?:sort|rank|order|xếp|sắp xếp) (?:the )?(?:labels|names|keys|tên|nhãn) (?:by|theo) "
    r"([a-z]+ing (?:score|value)|(?:score|value|điểm|giá trị),? (?:in )?"
    r"(?:[a-z]+ing|asc|desc|(?:lowest|highest|smallest|largest) first|"
    r"(?:lowest|highest|smallest|largest) to (?:lowest|highest|smallest|largest)|\w+ dần)(?: order)?)[.,] "
    r"(?:(?:keep|leave) (?:ties|equal values|tied labels) in (?:input|original) order|"
    r"(?:keep|preserve) (?:the )?(?:original|input) order (?:for|on) ties|"
    r"khi bằng nhau,? giữ (?:nguyên )?thứ tự (?:nhập|ban đầu))[.,] "
    r"(?:json array only|" + _ARRAY + r")")
_TIED = re.compile(
    r"(?:which (?:labels |names )?(?:are tied|tie) for (first|last)(?: place)?\? "
    r"(?:print|return|give|output) (?:only )?(?:their |the )?(?:labels|names|keys) " + _ORDER +
    r",? separated by commas(?: only)?|chỉ (?:ghi|trả về) (?:các )?(?:tên|nhãn) đồng hạng (nhất|cuối) " +
    _ORDER + r",? (?:ngăn )?cách nhau bằng dấu phẩy)")
_RANK = re.compile(_ONE + r"(?:(?:of|with) the (second|third|fourth)[ -](highest|lowest|largest|smallest) "
                   r"(?:score|value)|có (?:điểm|giá trị) (cao|thấp|lớn|nhỏ) thứ (hai|ba|tư))")
_NEAREST = re.compile(_ONE + rf"(?:with (?:the )?(?:value|score) (?:closest|nearest) to (zero|{_NUMBER})|"
                      rf"có (?:giá trị|điểm) gần (?:số )?({_NUMBER}) nhất)")
_RANGE = re.compile(
    r"(?:how far apart are the (?:largest and smallest|highest and lowest) (?:values|scores)|"
    r"what is the (?:numeric )?range of (?:the )?(?:values|scores))\? "
    r"(?:return|give|output) (?:only|just) (?:(?:a|the) )?number|"
    r"chỉ (?:ghi|trả về) (?:số )?chênh lệch giữa (?:giá trị lớn nhất và nhỏ nhất|điểm cao nhất và thấp nhất)")


def _plain(value):
    return format(value.normalize(), "f") if value else "0"


def _labels(values, ask, allow_json):
    if _RANGE.fullmatch(ask):
        return _plain(max(values.values()) - min(values.values()))
    if m := _NEAREST.fullmatch(ask):
        target = Decimal(0 if m[1] == "zero" else m[1] or m[2])
        distances = {key: abs(v - target) for key, v in values.items()}
        closest = min(distances.values())
        nearest = [k for k, d in distances.items() if d == closest]
        return nearest[0] if len(nearest) == 1 else None
    if m := _RANK.fullmatch(ask):
        rank = {"second": 2, "third": 3, "fourth": 4, "hai": 2, "ba": 3, "tư": 4}[m[1] or m[4]]
        # A tie could mean either a competition rank or the next distinct score.
        if rank <= len(values) and len(set(values.values())) == len(values):
            descending = (m[2] or m[3]) in ("highest", "largest", "cao", "lớn")
            return sorted(values, key=values.get, reverse=descending)[rank - 1]
        return None
    if m := _TIED.fullmatch(ask):
        extreme = max if (m[1] or m[2]) in ("first", "nhất") else min
        best = extreme(values.values())
        tied = [k for k, v in values.items() if v == best]
        return ",".join(tied) if len(tied) > 1 else None
    if allow_json and (m := _STABLE.fullmatch(ask)):
        # Require an order rather than the presence of a standalone superlative.
        direction = re.sub(r"^(?:score|value|điểm|giá trị),? ", "", m[1])
        if office_sorting.follows(direction) and (order := office_sorting.order(direction)):
            return json.dumps(sorted(values, key=values.get, reverse=order == "desc"), ensure_ascii=False)
    match = _COUNT.fullmatch(ask) or _SINGLE.fullmatch(ask) or (allow_json and _FILTER.fullmatch(ask))
    if match and (tests := _bounds(match[1])):
        names = [k for k, v in values.items() if all(test(v, x) for test, x in tests)]
        if match.re is _COUNT:
            return str(len(names))
        if match.re is _FILTER:
            return json.dumps(names, ensure_ascii=False)
        return names[0] if len(names) == 1 else None


_RATE = re.compile(rf"({_LABEL}) (?:makes|produces|completes|làm|làm được|sản xuất) ({_UNSIGNED})"
                   rf"(?: (units?|items?|pieces?|món|sản phẩm))? (?:in|trong) ({_UNSIGNED}) (hours?|minutes?|days?|giờ|phút|ngày)", re.I)
_COST = re.compile(rf"(plan|option|package|gói|phương án) ({_LABEL}) (?:costs|has|trả|gồm) ([0-9]{{1,9}}) "
                   rf"(?:times|×|\*|payments? of|installments? of|lần,? mỗi lần|kỳ,? mỗi kỳ) ({_UNSIGNED})", re.I)
_NAME_ONLY = (r"\? (?:(?:(?:return|give|print|output) )?(?:(?:only|just) (?:the )?name|(?:the )?name only)|"
              r"chỉ (?:ghi|trả về) tên)")
_RATE_QUESTION = re.compile(r"(?:(?:which|who) (?:has (?:the )?(higher|lower) output|"
                            r"(?:makes|produces|completes) (more|less)) per (hour|minute|day)|"
                            r"ai làm (?:được )?(nhiều|ít) hơn mỗi (giờ|phút|ngày))" + _NAME_ONLY)
_COST_QUESTION = re.compile(r"(?:(?:which (?:plan |option |package )?)(?:costs (less|more)|is (cheaper|more expensive))|"
                            r"(?:gói|phương án) nào (rẻ|đắt) hơn)" + _NAME_ONLY)


def _weighted(first, rest):
    """Require two comparable totals or two comparable rates, with one unambiguous winner."""
    second, sep, ask = rest.partition(". ")
    if not sep:
        return None
    ask = ask.casefold()
    if question := _RATE_QUESTION.fullmatch(ask):
        a, b = _RATE.fullmatch(first), _RATE.fullmatch(second)
        if not a or not b or not a[3] or (b[3] and a[3].casefold().rstrip("s") != b[3].casefold().rstrip("s")):
            return None
        period = question[3] or question[5]
        if any(row[5].casefold().rstrip("s") != period or not Decimal(row[4]) for row in (a, b)):
            return None
        left, right = a[1], b[1]
        x, y = Fraction(a[2]) / Fraction(a[4]), Fraction(b[2]) / Fraction(b[4])
        higher = (question[1] or question[2] or question[4]) in ("higher", "more", "nhiều")
    elif question := _COST_QUESTION.fullmatch(ask):
        a, b = _COST.fullmatch(first), _COST.fullmatch(second)
        if not a or not b or a[1].casefold() != b[1].casefold():
            return None
        left, right = a[2], b[2]
        x, y = int(a[3]) * Fraction(a[4]), int(b[3]) * Fraction(b[4])
        higher = (question[1] or question[2] or question[3]) in ("more", "more expensive", "đắt")
    else:
        return None
    if left.casefold() != right.casefold() and x != y:
        return left if (x > y) == higher else right


_READINGS = re.compile(
    rf"(?:the )?({_LABEL}) (temperature|reading|score|balance) (?:was|is) ({_NUMBER}) and "
    rf"(?:the )?({_LABEL}) \2 (?:was|is) ({_NUMBER})|"
    rf"(nhiệt độ|điểm|số dư) ({_LABEL}) là ({_NUMBER}), (?:\6 )?({_LABEL}) là ({_NUMBER})", re.I)
_CHANGE = re.compile(
    rf"(?:(?:return|give|output) (?:only|just) (?:the )?signed change from ({_LABEL}) to ({_LABEL}) as a number|"
    rf"chỉ (?:ghi|trả về) (?:số biểu thị )?mức thay đổi từ ({_LABEL}) đến ({_LABEL})(?:, giữ dấu âm nếu giảm)?)")


def decision(text, allow_json):
    """Accept a whole numeric comparison with a specified response, never an embedded instruction."""
    if not isinstance(text, str) or not 6 <= len(text) <= 1500:
        return None
    parts = re.split(r"\.\s+|\n+", text.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    data, ask = (" ".join(part.split()) for part in parts)
    ask = re.sub(r"[.!?]$", "", ask)
    if pairs := named_values(data):
        if all(re.fullmatch(_NUMBER, value) for value in pairs.values()):
            return _labels({k: Decimal(v) for k, v in pairs.items()}, ask.casefold(), allow_json)
    elif (m := _READINGS.fullmatch(data)) and (change := _CHANGE.fullmatch(ask.casefold())):
        left, x, right, y = m.group(1, 3, 4, 5) if m[1] else m.group(7, 8, 9, 10)
        values = {left.casefold(): Decimal(x), right.casefold(): Decimal(y)}
        start, end = change.group(1, 2) if change[1] else change.group(3, 4)
        if start != end and set(values) == {start, end}:
            return _plain(values[end] - values[start])
    else:
        return _weighted(data, ask)
    return None
