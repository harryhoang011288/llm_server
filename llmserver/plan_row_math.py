"""Bind fully specified row arithmetic and ordered windows to columns of a scoped table."""
from datetime import date
from decimal import Decimal, Inexact, ROUND_FLOOR, localcontext
import operator
import re
import unicodedata

from office_tools._numbers import number
from office_tools._tables import in_order

from .office_comparisons import groups, patterns
from .office_sorting import order as sort_direction

_NAME = r"[^\W\d]\w{0,62}"
_LITERAL = r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?"
_OPS = {"+": operator.add, "-": operator.sub, "*": operator.mul}
_WORDS = {"plus": "+", "minus": "-", "times": "*", "cộng": "+", "trừ": "-", "nhân": "*"}
_COMPARE = {"lt": operator.lt, "gt": operator.gt, "gte": operator.ge, "lte": operator.le,
            "eq": operator.eq, "ne": operator.ne}
_COMPARISON = re.compile(groups(patterns()))
_ZERO = Decimal(0)


def _numeric(value):
    if type(value) in (int, float, Decimal):
        result = number(value)
        if result is not None and abs(result.adjusted()) <= 18 and result.as_tuple().exponent >= -18:
            return result
    raise ValueError("Expected a numeric cell")


def _combine(op, left, right):
    return lambda row: op(left(row), right(row))


def _expression(text, names, *, constant=False):
    """Read a bounded expression with multiplication before addition and subtraction."""
    tokens = re.findall(r"[0-9]+\.[0-9]+|\w+|\S", text)
    if not tokens or len(tokens) > 40:
        raise ValueError
    tokens.reverse()
    used = set()

    def atom():
        token = tokens.pop()
        if token == "(":
            value = expression()
            if tokens.pop() != ")":
                raise ValueError
            return value
        if token in ("min", "max", "abs", "floor") and tokens and tokens[-1] == "(":
            tokens.pop()
            left = expression()
            if token in ("min", "max"):
                if tokens.pop() != ",":
                    raise ValueError
                value = _combine(min if token == "min" else max, left, expression())
            elif token == "abs":
                value = lambda row: abs(left(row))
            else:
                value = lambda row: left(row).to_integral_value(rounding=ROUND_FLOOR)
            if tokens.pop() != ")":
                raise ValueError
            return value
        if re.fullmatch(_LITERAL, token):
            literal = Decimal(token)
            return lambda row: literal
        key = names[token]
        used.add(key)
        return lambda row: _numeric(row[key])

    def expression(precedence=0):
        result = atom()
        while tokens:
            op = _WORDS.get(tokens[-1], tokens[-1])
            priority = 2 if op == "*" else 1
            if op not in _OPS or priority <= precedence:
                break
            tokens.pop()
            result = _combine(_OPS[op], result, expression(priority))
        return result

    evaluate = expression()
    if tokens or not (used or constant):
        raise ValueError
    return evaluate


def _collection(text, names):
    """Pool per-row capped receipts before dividing by the sum of their billing limits."""
    product = rf"({_NAME}) *(?:\*| times | nhân ) *({_NAME})"
    en = (rf"(?:find|calculate|report) (?:the )?whole percent of billed (?:fees|amounts) collected\. "
          rf"cap ({_NAME}) at {product} per (?:row|invoice), (?:pool|sum) (?:the )?capped (?:payments|receipts) "
          r"and divide by all billed (?:fees|amounts) before rounding down")
    vi = (rf"tính (?:tỷ lệ )?phần trăm thu phí, làm tròn xuống số nguyên\. giới hạn ({_NAME}) của mỗi "
          rf"(?:hóa đơn|dòng) ở {product}, cộng các khoản đã giới hạn rồi chia cho toàn bộ phí phải thu")
    m = re.fullmatch(en, text) or re.fullmatch(vi, text)
    if not m:
        return
    receipt, count, price = [names[field] for field in m.groups()]
    if len({receipt, count, price}) != 3:
        raise ValueError

    def percentage(rows):
        collected = billed = _ZERO
        for row in rows:
            paid, units, rate = (_numeric(row[k]) for k in (receipt, count, price))
            if min(paid, units, rate) < 0:
                raise ValueError("Negative billing amount")
            billed += units * rate
            collected += min(paid, units * rate)
        if not billed:
            raise ValueError("No billed amount")
        return (100 * collected) // billed
    return percentage


def _sum(text, names):
    def bounded(expression, operation, limit):
        field = _expression(expression, names)
        if limit == "zero" and "zero" in names:
            raise ValueError
        bound = _expression("0" if limit == "zero" else limit, names, constant=True)
        return lambda rows: sum(operation(field(row), bound(row)) for row in rows)

    # In the prose form require an explicit per-row bound before totaling.
    if m := re.fullmatch(r"(?:outstanding (?:fees|balances) are|(?:the )?balance (?:due )?is) (.+), "
                         rf"floored at (zero|{_LITERAL}) (?:on|for) each (?:invoice|row|record)\. "
                         r"(?:sum|add|total) (?:those|the) balances", text):
        return bounded(m[1], max, m[2])
    if m := re.fullmatch(r"(?:phí còn nợ|số dư|số tiền còn lại) (?:trên|của) mỗi (?:hóa đơn|dòng) "
                         rf"(?:bằng|là) (.+), không dưới ({_LITERAL})\. (?:cộng|tính tổng) các (?:khoản nợ|số dư)", text):
        return bounded(m[1], max, m[2])
    if m := re.fullmatch(r"(?:cap (.+) at (.+) per (?:row|invoice)|giới hạn (.+) ở (.+) mỗi (?:dòng|hóa đơn))"
                         r"[.,] (?:then sum|then total|rồi cộng|sau đó cộng)", text):
        return bounded(m[1] or m[3], min, m[2] or m[4])
    if m := re.fullmatch(r"sum (.+?),? (floored|capped) at (.+) per (?:row|invoice|record)", text):
        return bounded(m[1], max if m[2] == "floored" else min, m[3])

    # A redundant temperature threshold must agree with a doubled positive-part formula.
    threshold = re.match(rf"(?:(?:compute|find|calculate) (?:twice|double) (?:the )?cooling degree days above|"
                         rf"tính (?:hai lần|gấp đôi) số độ ngày làm mát trên) ({_LITERAL}) °([cf])\. ", text)
    if threshold:
        text = text[threshold.end():]
    if text.startswith("sum("):
        if not text.endswith(")") or threshold:
            raise ValueError
        value = _expression(text[4:-1], names)
        return lambda rows: sum(map(value, rows))
    m = re.fullmatch(r"(?:(?:for each (?:row|record|reading)|(?:với|cho) (?:từng|mỗi) (?:dòng|lần đo)),? )?"
                     r"(?:sum(?: of)?|add(?: up)?|total|tính tổng|(?:chỉ )?cộng|tổng của) "
                     r"((?:the )?positive part of |phần dương của )?(.+)", text)
    if m:
        if threshold:
            pair = re.fullmatch(rf"({_NAME}) *\+ *({_NAME}) *- *({_LITERAL})", m[2])
            if not m[1] or not pair or pair[1] == pair[2] or Decimal(pair[3]) != 2 * Decimal(threshold[1]):
                raise ValueError
            conflicting_unit = "f" if threshold[2] == "c" else "c"
            if any(name.endswith(conflicting_unit) for name in (pair[1], pair[2])):
                raise ValueError
        total = _expression(m[2], names)
        if m[1]:
            return lambda rows: sum(max(_ZERO, total(row)) for row in rows)
        return lambda rows: sum(map(total, rows))


def _ordered(rows, key, descending):
    # Only compare like types. Fixed-width codes preserve the numeric order of their suffix.
    keys = [r[key] for r in rows]
    first = keys[0]
    if isinstance(first, str):
        code = re.fullmatch(r"([a-zA-Z]+[-_]?)?([0-9]{1,16})", first)
        if not code:
            raise ValueError
        pattern = re.escape(code[1] or "") + "[0-9]{" + str(len(code[2])) + "}"
        if not all(isinstance(k, str) and re.fullmatch(pattern, k) for k in keys):
            raise ValueError
    elif isinstance(first, date):
        if not all(type(k) is type(first) for k in keys):
            raise ValueError
    else:
        keys = list(map(_numeric, keys))
    by_key = dict(zip(keys, rows))
    if len(by_key) != len(rows):
        raise ValueError("Tied order keys")
    ordered, note = in_order([key], [(k,) for k in keys], 0, descending)
    if note or any((a[0] < b[0]) == descending for a, b in zip(ordered, ordered[1:])):
        raise ValueError("Ambiguous order")
    return [by_key[k] for k, in ordered]


_DIRECTION = r"(ascending|increasing|descending|decreasing|tăng dần|giảm dần)"
_ORDER = (rf"(?:(?:in|by|sort by|order by) {_DIRECTION} ({_NAME})(?: order)?|"
          rf"(?:(?:order|sort)(?: rows)? by |process |by |when (?:retained )?(?:rows|readings) are sorted by |"
          rf"(?:đi theo|theo|xếp|sắp xếp theo) (?:mã )?)({_NAME})(?: còn lại)? {_DIRECTION})")


def _split_order(text, names):
    # An order clause can lead the question or follow an accumulated expression.
    m = re.match(_ORDER + r"(?:(?: and ignore gaps in (?:the )?codes|(?:,| và) bỏ qua "
                          r"(?:khoảng trống giữa các mã|chỗ khuyết mã)))?[.,] (.+)", text)
    if m:
        rest = m[5]
    else:
        m = re.search(" " + _ORDER + r"(?=[,.]| (?:from|without|và|từ) )", text)
        if not m:
            return
        rest = text[:m.start()] + text[m.end():]
        if not re.match(rf"(?:(?:from|từ) (?:zero|{_LITERAL}) )?(?:accumulate|cộng dồn) ", rest):
            return
    key = names[m[2] or m[3]]
    direction = sort_direction(m[1] or m[4])
    if direction is None:
        raise ValueError
    return key, direction == "desc", rest


def _balances(change, outcome, opening=_ZERO):
    def calculate(rows):
        current = high = low = opening
        drawdown = _ZERO
        for row in rows:
            current += change(row)
            high, low = max(high, current), min(low, current)
            drawdown = max(drawdown, high - current)
        return {"opening": -low, "range": high - low, "drawdown": drawdown,
                "closing": current, "high": high, "low": low}[outcome]
    return calculate


def _cumulative(text, names):
    if m := re.fullmatch(r"(?:(?:each )?net (?:change|movement) (?:equals|is)|mức thay đổi mỗi (?:bước|dòng) là) "
                         r"(.+)\. (?:what minimum nonnegative opening (?:level|balance) keeps all closing "
                         r"(?:levels|balances) nonnegative|minimum opening balance to avoid a negative balance|"
                         r"cần dự trữ ban đầu ít nhất bao nhiêu để cuối mọi (?:bước|dòng) đều không âm)", text):
        return _balances(_expression(m[1], names), "opening")

    lead, _, request = text.partition(". ")
    start = rf"(?:from|từ) (zero|{_LITERAL})"
    m = re.fullmatch(rf"(?:{start} )?(?:accumulate|cộng dồn) (.+?)(?: {start})?"
                     r"(?: without clipping|, allowing negatives|(?:,| và) cho phép âm)?", lead)
    if not m or bool(m[1]) == bool(m[3]):
        return
    change = _expression(m[2], names)
    opening = Decimal((m[1] or m[3]).replace("zero", "0"))
    request = re.sub(r"^(?:find|report|calculate|tìm|tính) (?:the )?", "", request)
    if re.fullmatch(r"(?:final|closing) (?:balance|level)|(?:số dư|mức) cuối kỳ", request):
        return _balances(change, "closing", opening)
    if peak := re.fullmatch(r"(highest|lowest) (?:balance|level),? including (?:the )?opening (?:balance|level)", request):
        return _balances(change, "high" if peak[1] == "highest" else "low", opening)
    if re.fullmatch(r"(?:(?:distance between the highest and lowest (?:levels|balances)|range),? "
                    r"including (?:the )?opening (?:level|balance)|(?:chênh lệch giữa mức cao nhất và thấp nhất|"
                    r"biên độ),? kể cả mức đầu kỳ)", request):
        return _balances(change, "range", opening)
    if re.fullmatch(r"(?:(?:largest decline from any level to a later one|maximum drawdown)"
                    r"(?:\. include opening zero and use zero if never down|, including (?:the )?opening balance)|"
                    r"mức giảm lớn nhất từ một mốc đến mốc sau, kể cả mốc đầu\. không giảm thì ghi 0)", request):
        if opening and "include opening zero" in request:
            raise ValueError
        return _balances(change, "drawdown", opening)


def _predicate(text, names):
    tests = []
    for clause in re.split(r" and | và | vừa có ", text):
        op = _COMPARISON.search(clause)
        if not op or op.lastgroup not in _COMPARE:
            raise ValueError
        left = _expression(clause[:op.start()], names)
        right = _expression(clause[op.end():], names, constant=True)
        tests.append(_combine(_COMPARE[op.lastgroup], left, right))
    if not 1 <= len(tests) <= 4:
        raise ValueError
    # Evaluate every comparison, even after a false test, to catch missing cells.
    return lambda row: all([test(row) for test in tests])


def _streak(text, names, key):
    if m := re.fullmatch(r"(.+)\. use only retained (?:rows|steps|readings), closing gaps in "
                         rf"({_NAME}), and zero if none", text):
        if names[m[2]] != key:
            raise ValueError
        text = m[1]
    text = re.sub(r"[.?] (?:use (?:zero|0) (?:for|if) none|(?:nếu )?không có(?:,| thì) ghi 0)$", "", text)
    if m := re.fullmatch(r"(?:(?:how long is|find|report) (?:the )?)?longest (?:consecutive |uninterrupted )?"
                         r"(?:run|streak) (?:where|with|of rows where) (both )?(.+)", text):
        if m[1] and len(m[2].split(" and ")) != 2:
            raise ValueError
        condition = m[2]
    elif m := re.fullmatch(r"có nhiều nhất bao nhiêu (?:bước|dòng|lần đo) liên tiếp mà (.+)", text):
        condition = m[1]
    elif m := re.fullmatch(r"chuỗi liên tiếp dài nhất (vừa có |với )(.+) gồm bao nhiêu (?:dòng|lần đo|bước)", text):
        if m[1] == "vừa có " and " vừa có " not in m[2]:
            raise ValueError
        condition = m[2]
    else:
        return
    test = _predicate(condition, names)

    def longest(rows):
        best = run = 0
        for row in rows:
            run = run + 1 if test(row) else 0
            best = max(run, best)
        return best
    return longest


_COUNT = r"([0-9]{1,2}|two|three|four|hai|ba|bốn)"


def _window(text, names):
    if m := re.fullmatch(rf"what is the most ({_NAME}) in any {_COUNT} (?:adjacent|consecutive) "
                         rf"(?:rows|readings) combined\? use ({_NAME})", text):
        # A unit suffix is allowed, but never substitute a different quantity.
        if m[3] != m[1] and (m[1] in names or m[3] not in (m[1] + u for u in ("mm", "kg", "ml", "km"))):
            raise ValueError
        metric, size = m[3], m[2]
    elif m := re.fullmatch(rf"(?:(?:find|report) (?:the )?)?(?:maximum|largest|highest) sum of (.+) "
                           rf"(?:over|in) (?:any )?{_COUNT} (?:adjacent|consecutive) (?:rows|readings)", text):
        metric, size = m.groups()
    elif m := re.fullmatch(rf"(?:lượng|tổng) (.+?)(?: gộp)? (?:cao|lớn) nhất trong {_COUNT} "
                           r"(?:lần đo|dòng|bước) (?:liền nhau|liên tiếp(?: nhau)?)(?: là bao nhiêu)?", text):
        metric, size = m.groups()
    else:
        return
    width = int(size) if size.isdigit() else {"two": 2, "three": 3, "four": 4, "hai": 2, "ba": 3, "bốn": 4}[size]
    if width < 2:
        raise ValueError
    value = _expression(metric, names)

    def maximum(rows):
        if len(rows) < width:
            raise ValueError("No complete window")
        values = list(map(value, rows))
        best = total = sum(values[:width])
        for i in range(width, len(values)):
            total += values[i] - values[i - width]
            best = max(best, total)
        return best
    return maximum


def bind(text, columns):
    """Return a calculation for scoped, typed rows or None if any instruction remains unresolved."""
    if not isinstance(text, str) or len(text) > 512 or not columns or not all(isinstance(c, str) for c in columns):
        return None
    names = {unicodedata.normalize("NFC", c).casefold(): c for c in columns}
    if len(names) != len(columns) or any(not re.fullmatch(_NAME, key) for key in names):
        return None
    text = " ".join(unicodedata.normalize("NFC", text).casefold().split()).rstrip(".?!")
    text = text.translate(str.maketrans({"×": "*", "−": "-", "≥": ">=", "≤": "<="}))
    try:
        order = _split_order(text, names)
        if order:
            key, descending, metric = order
            calculate = _cumulative(metric, names) or _streak(metric, names, key) or _window(metric, names)
        else:
            calculate = _collection(text, names) or _sum(text, names)
    except (ValueError, IndexError, KeyError):
        return None
    if calculate is None:
        return None

    def evaluate(rows):
        if not rows:
            raise ValueError("No input rows")
        try:
            with localcontext() as ctx:
                ctx.prec = 64
                ctx.traps[Inexact] = True
                return calculate(_ordered(rows, key, descending) if order else rows)
        except (KeyError, TypeError, ArithmeticError) as exc:
            raise ValueError("Incomplete or ambiguous row arithmetic") from exc
    return evaluate
