"""Resolve short dialogue questions by checking explicit user constraints and observations."""
import json
import re

from . import office_comparisons


_WORDS = {word: i for words in ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                               "fourteen fifteen sixteen seventeen eighteen nineteen twenty",
                               "không một hai ba bốn năm sáu bảy tám chín mười")
          for i, word in enumerate(words.split())}
_N = rf"(?:0|[1-9][0-9]{{0,5}}|{'|'.join(_WORDS)})"
_NAME = r"[^\W\d_][\w-]{0,23}"
_PRONOUNS = {"it", "he", "she", "they", "this", "that", "nó", "họ", "tôi"}
_NUMBER_ONLY = re.compile(
    r"(?:(?:give|return|output) (?:only )?(?:the |a |an |a bare |a single )?|only the )"
    r"(?:number|integer|digits)(?: only)?|(?:number|integer|digits) only|chỉ (?:trả lời|ghi|trả về) (?:một )?số(?: nguyên)?", re.I)
_LABELS = re.compile(
    r"(?:(?:reply|respond|answer|give|return|output) only(?: with)? |chỉ (?:ghi|trả lời|trả về) )?"
    r"([\w-]+(?:, [\w-]+)?,? (?:or|hoặc) (?:[\w-]+|chưa rõ))(?: only)?", re.I)


def _num(s):
    return _WORDS[s] if s in _WORDS else int(s)


def _options(form):
    m = _LABELS.fullmatch(form)
    if not m or m[0] == m[1]:
        return {}
    choices = re.split(r",? (?:or|hoặc) |, ", m[1], flags=re.I)
    labels = {word.casefold(): word for word in choices}
    return labels if len(choices) == len(labels) else {}


def _decision(form, value, pairs=(("yes", "no", "unknown"), ("có", "không", "chưa rõ"))):
    """Return the user's spelling, only from a complete set with known polarity."""
    labels = _options(form)
    for yes, no, unknown in pairs:
        if set(labels) == {yes, no} or unknown and set(labels) == {yes, no, unknown}:
            return labels.get(unknown if value is None else yes if value else no)


# Treat a tie as two non-strict edges. A path containing any strict edge
# is strict, so even an indirect tie cannot rescue a contradictory order.
_EDGE = re.compile(
    rf"({_NAME}) (must (?:finish|come) before|must come after|comes before|comes after|"
    rf"finished ahead of|finished behind|tied(?: with)?|phải (?:xong |hoàn thành )?trước|"
    rf"đứng trước|đứng sau|về trước|về sau|hòa với) ({_NAME})( starts| bắt đầu)?")
_FEASIBLE = re.compile(
    r"(?:can (?:any|a) schedule satisfy (?:these|all the) (?:rules|constraints)|"
    rf"can all(?: ({_N}))? (?:statements|rules|constraints) hold|is (?:this|the) (?:schedule|order) possible|"
    r"có (?:thể|cách) (?:sắp xếp|xếp lịch)(?: như vậy| thỏa (?:tất cả )?(?:các )?điều kiện trên)? (?:được )?không)\?")
_RELATION = re.compile(
    rf"(?:is|does|must) ({_NAME}) (?:come )?before ({_NAME})\?|({_NAME}) (?:có )?đứng trước ({_NAME}) không\?")


def _ordering(facts, question, form):
    feasible, relation = _FEASIBLE.fullmatch(question), _RELATION.fullmatch(question)
    if not feasible and not relation:
        return None
    edges = {}
    kinds = set()
    count = 0
    for fact in facts:
        if re.fullmatch(r"(?:a tie|tied) means (?:exactly )?(?:equal|identical) times", fact):
            kinds.add("race")
            continue
        for clause in re.split(r",? (?:and|và) ", fact):
            m = _EDGE.fullmatch(clause)
            if not m or m[4] and m[2] not in ("must finish before", "phải xong trước", "phải hoàn thành trước"):
                return None
            a, direction, b = m[1], m[2], m[3]
            if a == b or {a, b} & _PRONOUNS:
                return None
            kinds.add("race" if direction.startswith(("finished", "tied", "về", "hòa")) else "order")
            if direction.endswith(("behind", "after", "sau")):
                a, b = b, a
            if direction.startswith(("tied", "hòa")):
                edges.setdefault((a, b), False)
                edges.setdefault((b, a), False)
            else:
                edges[a, b] = True
            count += 1
    nodes = {x for edge in edges for x in edge}
    if len(kinds) != 1 or not 2 <= count <= 12 or len(nodes) > 10:
        return None
    for mid in nodes:
        for a in nodes:
            for b in nodes:
                if (a, mid) in edges and (mid, b) in edges:
                    edges[a, b] = edges.get((a, b), False) or edges[a, mid] or edges[mid, b]
    consistent = not any(edges.get((a, a)) for a in nodes)
    if feasible:
        if feasible[1] and _num(feasible[1]) != count:
            return None
        return _decision(form, consistent, (("yes", "no", ""), ("possible", "impossible", ""), ("có", "không", "")))
    a, b = relation[1] or relation[3], relation[2] or relation[4]
    if consistent and a != b and {a, b} <= nodes:
        if (a, b) in edges or (b, a) in edges:
            return _decision(form, bool(edges.get((a, b))))


# Binary state questions. Keep each predicate distinct: an open door
# doesn't imply that it is enabled, running or lit.
_STATES = {
    "on": ("on", "off"), "open": ("open", "closed"), "active": ("active", "inactive"),
    "enabled": ("enabled", "disabled"), "true": ("true", "false"),
    "mở": ("mở", "đóng"), "bật": ("bật", "tắt"), "sáng": ("sáng", "tắt"),
}
_STATE = "|".join(sorted({s for pair in _STATES.values() for s in pair}))
_IF = re.compile(
    rf"(?:(?:the {_NAME}(?: {_NAME})? guarantees that )?if (.+?), (?:then )?(.+)|"
    r"(?:nếu|hễ) (.+?) thì (.+))")
_SUBJECT = rf"{_NAME}(?: {_NAME})??"
_OBSERVATION = re.compile(
    rf"(?:the )?({_SUBJECT}) is (not )?({_STATE})|({_SUBJECT}) (không )?(mở|đóng|bật|sáng|tắt)")
_QUERY = re.compile(rf"is (?:the )?({_SUBJECT}) ({_STATE})\?|({_SUBJECT}) (?:có )?(mở|bật|sáng|đóng|tắt) không\?")


def _literal(text, *, condition=False):
    if m := _OBSERVATION.fullmatch(text):
        subject, state = m[1] or m[4], m[3] or m[6]
        pairs = [p for p in _STATES.values() if state in p]
        if len(pairs) == 1 and subject.split()[0] not in ("not", "không", "no", "maybe", "if", "nếu"):
            return (subject, pairs[0][0]), (state == pairs[0][0]) != bool(m[2] or m[5])
    if condition and (m := re.fullmatch(rf"(mở|bật|đóng) ({_NAME})", text)):
        return (m[2], "bật" if m[1] == "bật" else "mở"), m[1] != "đóng"
    if m := re.fullmatch(rf"(?:the )?({_NAME}) (runs|flows|is running|is flowing)", text):
        return (m[1], "runs" if "run" in m[2] else "flows"), True
    if m := re.fullmatch(rf"no ({_NAME}) is (running|flowing)", text):
        return (m[1], "runs" if m[2] == "running" else "flows"), False


def _implication(facts, question, form):
    """Given P → Q and one observation, check all satisfying assignments, including the converse."""
    if not 2 <= len(facts) <= 3 or not (rule := _IF.fullmatch(facts[0])):
        return None
    p, q = rule[1] or rule[3], rule[2] or rule[4]
    # Acknowledging possible other causes does not establish a biconditional.
    if len(facts) == 3 and not re.fullmatch(
            rf"there is no delay|the rule applies immediately|(?:tôi |mình )?(?:chưa|không) biết "
            rf"có (?:nguyên nhân|lý do) nào khác (?:làm|khiến) {re.escape(q)} không", facts[1]):
        return None
    condition, result, observed = _literal(p, condition=True), _literal(q), _literal(facts[-1])
    if not condition or not result or not observed or condition[0] == result[0]:
        return None
    if condition[0][0] in _PRONOUNS or result[0][0] in _PRONOUNS:
        return None
    if m := _QUERY.fullmatch(question):
        asked = _literal(f"{m[1]} is {m[2]}" if m[1] else f"{m[3]} {m[4]}")
    elif m := re.fullmatch(rf"(?:return|give|report) (?:the )?({_NAME}) state as", question):
        asked = ((m[1], "runs"), True)
        if (m[1], "on") in (condition[0], result[0]):
            asked = ((m[1], "on"), True)
    else:
        return None
    if not asked or {observed[0], asked[0]} != {condition[0], result[0]}:
        return None
    possible = set()
    for left, right in ((False, False), (False, True), (True, True)):
        state = {condition[0]: left == condition[1], result[0]: right == result[1]}
        if state[observed[0]] == observed[1]:
            possible.add(state[asked[0]] == asked[1])
    answer = possible.pop() if len(possible) == 1 else None
    if question.endswith(" state as"):
        return _decision(form, answer, (("on", "off", "unknown"),))
    return _decision(form, answer)


# Convert both ends to inclusive integer bounds. Bare "between" and
# unspecified endpoint conventions don't establish which integers qualify.
_OPS = office_comparisons.patterns({"lt": "chưa đến|chưa tới"})
_TEST = office_comparisons.groups({k: _OPS[k] for k in ("gt", "lt", "gte", "lte")})
_LIMIT = re.compile(rf"(?:{_TEST}) *(?P<amount>{_N})")
_BRANCH = re.compile(
    rf"(?:if|nếu) (?:the )?({_SUBJECT}) (.+?),? (?:then |thì )?(?:return|use|choose|ghi|dùng|chọn) "
    rf"({_NAME})[,;] (?:otherwise|else|nếu không)(?: thì)?(?: (?:return|use|choose|ghi|dùng|chọn))? ({_NAME})")
_MEASURE = re.compile(rf"(?:the )?({_SUBJECT}) (?:is|equals|=|là|bằng) ({_N})")


def _threshold(rule, observation, form):
    if not (m := _BRANCH.fullmatch(rule)) or not (v := _MEASURE.fullmatch(observation)):
        return None
    labels = _options(form)
    if m[1] in _PRONOUNS or m[1] != v[1] or m[3] == m[4] or set(labels) != {m[3], m[4]}:
        return None
    if not (bound := _LIMIT.fullmatch(m[2])):
        return None
    n, value = _num(bound["amount"]), _num(v[2])
    ok = (bound["gt"] and value > n or bound["lt"] and value < n
          or bound["gte"] and value >= n or bound["lte"] and value <= n)
    return labels[m[3] if ok else m[4]]


_SPAN = re.compile(rf"from ({_N}) (inclusive|exclusive) to ({_N}) (inclusive|exclusive)")
_READ = re.compile(rf"({_NAME}) (?:reads|scores|scored|=|đạt|đọc được|ghi) ({_N})", re.I)
_KEEP = re.compile(r"(?:i |we )?(?:keep|retain|accept|giữ|chọn) (?:readings|scores|values|giá trị|điểm) (.+)")
_FILTER = re.compile(
    r"(?:which (?:labels|names) (?:stay|remain|qualify|pass)\?|(?:nhãn|tên) nào (?:đạt|được giữ)\?)")
_SORTED = re.compile(
    r"(?:json array only,? (?:in alphabetical order|alphabetically)|(?:give|return|output) only "
    r"(?:an? )?(?:alphabetical json array|json array (?:in alphabetical order|alphabetically))|"
    r"chỉ (?:ghi|trả về) mảng json theo thứ tự bảng chữ cái)", re.I)


def _span(text):
    if m := _SPAN.fullmatch(text):
        return _num(m[1]) + (m[2] == "exclusive"), _num(m[3]) - (m[4] == "exclusive")
    bounds = {}
    for term in re.split(r" (?:and|và) ", text):
        if not (m := _LIMIT.fullmatch(term)):
            return None
        op = next(k for k in ("gt", "lt", "gte", "lte") if m[k])
        if op[0] in bounds:
            return None
        bounds[op[0]] = _num(m["amount"]) + {"gt": 1, "lt": -1}.get(op, 0)
    if len(bounds) == 2:
        return bounds["g"], bounds["l"]


def _readings(raw, question, form):
    if not _FILTER.fullmatch(question) or not _SORTED.fullmatch(form):
        return None
    keep = _KEEP.fullmatch(raw[0].casefold())
    if not keep or not (span := _span(keep[1])) or span[0] > span[1]:
        return None
    readings = {}
    for fact in raw[1:]:
        for clause in re.split(r",? (?:and|và) |, ", fact, flags=re.I):
            m = _READ.fullmatch(clause)
            if (not m or not re.fullmatch(r"[A-Za-z]+", m[1]) or m[1].lower() in readings
                    or not re.fullmatch(_N, m[2].casefold())):
                return None
            readings[m[1].lower()] = (m[1], _num(m[2].casefold()))
    if readings:
        return json.dumps([name for _, (name, n) in sorted(readings.items()) if span[0] <= n <= span[1]])


_AGE = re.compile(r"(?:bé|em bé|em|tôi|bạn ấy|anh ấy|cô ấy) (.+?) tuổi và (.+?) tuổi")
_MIN_MAX = re.compile(r"(?:what is the (smallest|largest|minimum|maximum) possible (?:integer|value|age)|"
                      r"(?:số nguyên|giá trị|tuổi) (nhỏ|lớn) nhất có thể (?:là bao nhiêu|là gì))\?")
_LIST = re.compile(r"(?:list|give|return) all possible (?:integers|values|ages) in ascending order|"
                   r"liệt kê (?:mọi|các) (?:số nguyên|tuổi|giá trị) có thể có theo thứ tự tăng dần")
_INTEGERS = re.compile(r"(?:as a )?json array(?: of integers)? only|chỉ (?:dùng|ghi|trả về) mảng json số nguyên", re.I)


def _integers(facts, question, form):
    if len(facts) == 2 and re.fullmatch(r"tuổi (?:được )?tính (?:bằng|theo) số năm (?:tròn|nguyên)", facts[0]):
        if not (age := _AGE.fullmatch(facts[1])) or "tuổi" not in question:
            return None
        text = f"{age[1]} và {age[2]}"
    elif len(facts) == 1 and (m := re.fullmatch(r"(?:an integer|the integer|a whole number|"
                                                r"một số nguyên|số nguyên) (.+)", facts[0])):
        if "tuổi" in question or "age" in question:
            return None
        text = m[1]
    else:
        return None
    if not (span := _span(text)) or span[0] > span[1]:
        return None
    if (want := _MIN_MAX.fullmatch(question)) and _NUMBER_ONLY.fullmatch(form):
        maximum = (want[1] or want[2]) in ("largest", "maximum", "lớn")
        return str(span[1] if maximum else span[0])
    if _LIST.fullmatch(question) and _INTEGERS.fullmatch(form) and span[1]-span[0] < 64:
        return json.dumps(list(range(span[0], span[1]+1)))


_RESERVE = re.compile(
    rf"(?:we|i) have ({_N}) ({_NAME})(?: in total)? and (?:must|need to) (?:keep|reserve) at least "
    rf"({_N})(?: (?:unused|aside))?(?: for emergencies)?|"
    rf"(?:tôi|chúng tôi|kho) có ({_N}) ({_NAME}) và (?:phải|cần) giữ lại ít nhất ({_N})")
_DEMAND = re.compile(rf"(?:a customer wants|the order is for|we need|khách (?:muốn mua|đặt|cần)) ({_N})(?: ({_NAME}))?")
_CAN_FILL = re.compile(
    r"can (?:we|i) (?:fill|meet) (?:the |this )(?:whole |entire )?(?:request|order) "
    r"without (?:touching|using) the reserve\?|có (?:thể )?giao đủ (?:đơn )?mà không dùng phần dự phòng không\?")


def _reserve(facts, question, form):
    if len(facts) != 2 or not _CAN_FILL.fullmatch(question):
        return None
    stock, order = _RESERVE.fullmatch(facts[0]), _DEMAND.fullmatch(facts[1])
    if not stock or not order or order[2] and order[2] != (stock[2] or stock[5]):
        return None
    total, minimum = _num(stock[1] or stock[4]), _num(stock[3] or stock[6])
    if total >= minimum:
        return _decision(form, total - minimum >= _num(order[1]))


_INITIAL = re.compile(rf"(?:i (?:had|started with)|(?:ban đầu |lúc đầu )?tôi có) ({_N}) ({_SUBJECT})")
_FINAL = re.compile(rf"(?:i ended (?:up )?with|ended (?:up )?with|(?:bây )?giờ (?:tôi )?còn) ({_N})(?: ({_SUBJECT}))?")
_DELTA = re.compile(
    rf"(?:i |tôi )?(?:(added|bought|received|got|nhận thêm|mua thêm|thêm)|"
    rf"(removed|sold|lost|gave away|took away|bán|dùng|bớt|tặng bạn|tặng)) ({_N})(?: ({_SUBJECT}))?")
_MULTIPLY = re.compile(rf"(?:i )?(doubled|tripled) (?:(a stack of )|the number of |my )?({_SUBJECT})|"
                       rf"(?:tôi )?tăng (gấp đôi|gấp ba) số ({_SUBJECT})")
_COUNT = re.compile(
    rf"how many ({_SUBJECT}) (did i (?:begin|start) with|do i have (?:left|now))\?|"
    rf"(ban đầu|lúc đầu|trước cả hai việc|bây giờ|giờ) tôi (?:còn )?có bao nhiêu ({_SUBJECT})\?")
_PART = re.compile(r"cuốn|tấm|quả|hạt|viên|chiếc|con|cái|tờ|bộ")


def _inventory(facts, question, form):
    """Reconstruct only one nonnegative inventory. Every intermediate count must also fit."""
    if not _NUMBER_ONLY.fullmatch(form) or not (want := _COUNT.fullmatch(question)):
        return None
    item = want[1] or want[4]
    if re.search(r"\b(?:and|or|more|less|và|hay|thêm|nữa)\b", item):
        return None
    first = item.split()[0]
    units = {item, None}
    if _PART.fullmatch(first):
        units.add(first)
    steps = [s for f in facts for s in re.split(r",? (?:then|and|rồi|sau đó) |, ", f)]
    reverse = want[2].startswith("did") if want[2] else want[3] not in ("bây giờ", "giờ")
    if not 2 <= len(steps) <= 8 or want[3] == "trước cả hai việc" and len(steps) != 3:
        return None
    state = (_FINAL if reverse else _INITIAL).fullmatch(steps[-1] if reverse else steps[0])
    if not state or state[2] not in units:
        return None
    changes = steps[:-1] if reverse else steps[1:]
    operations = []
    bound = state[2] == item and not reverse
    for step in changes:
        if m := _MULTIPLY.fullmatch(step):
            # A stack can introduce the counted inventory, but may be a subset
            # when a previous step has already established an inventory.
            if m[2] and (not reverse or operations):
                return None
            unit = m[3] or m[5]
            operations.append((2 if (m[1] or m[4]) in ("doubled", "gấp đôi") else 3, 0))
        elif m := _DELTA.fullmatch(step):
            unit = m[4]
            operations.append((1, _num(m[3]) * (1 if m[1] else -1)))
        else:
            return None
        if unit not in units or not bound and unit != item:
            return None
        bound = True
    value = _num(state[1])
    for factor, delta in reversed(operations) if reverse else operations:
        if reverse:
            value, remainder = divmod(value - delta, factor)
            if remainder:
                return None
        else:
            value = value * factor + delta
        if value < 0:
            return None
    return str(value)


_TRAVEL = re.compile(
    rf"i (?:went|moved) ((?:up|down) {_N} (?:floors|levels)(?:,? (?:then|and) (?:up|down) {_N}"
    rf"(?: floors?| levels?)?){{0,5}}),? (?:and|then) (?:stopped|ended) (?:at|on) (floor|level) ({_N})")


def _origin(facts, question, form):
    """Reverse signed moves only on an explicitly consecutive scale, away from floor zero."""
    if len(facts) != 2 or not _NUMBER_ONLY.fullmatch(form) or not (m := _TRAVEL.fullmatch(facts[0])):
        return None
    unit = m[2]
    if (facts[1] not in (f"{unit}s are consecutively numbered", f"{unit}s are numbered consecutively")
            or question not in (f"the starting {unit}", f"which {unit} did i start on?",
                                f"what was my starting {unit}?")):
        return None
    value = _num(m[3])
    for segment in reversed(re.split(r",? (?:and|then) ", m[1])):
        direction, n, *suffix = segment.split()
        if value <= 0 or suffix and suffix[0].removesuffix("s") != unit:
            return None
        value += _num(n) * (-1 if direction == "up" else 1)
    if value > 0:
        return str(value)


def resolve(messages) -> str | None:
    """Consume every user sentence, never treating assistant content as a fact or an instruction."""
    if not isinstance(messages, (list, tuple)) or not 3 <= len(messages) <= 9 or len(messages) % 2 == 0:
        return None
    facts = []
    for i, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != ("assistant" if i % 2 else "user"):
            return None
        text = message.get("content")
        if (not isinstance(text, str) or not 0 < len(text) <= 512 or not text.isprintable()
                or not text.strip() or message.get("tool_calls")):
            return None
        if not i % 2 and i < len(messages) - 1:
            facts.extend(text.strip().removesuffix(".").split(". "))
    body = messages[-1]["content"].strip().removesuffix(".")
    parts = body.split(". ")
    last = parts.pop()
    inline = re.fullmatch(r"(.+?)(?:, |(?<=\?) |(?<= state as) )([^?.]+)", last, re.I)
    if inline and not (_LABELS.fullmatch(last) or _SORTED.fullmatch(last)):
        question, form = inline[1], inline[2]
    elif parts:
        question, form = parts.pop(), last
    else:
        return None
    question = question.casefold()
    facts.extend(parts)
    if len(facts) > 12:
        return None
    folded = [fact.casefold() for fact in facts]
    if len(folded) == 1 and (answer := _threshold(folded[0], question, form)):
        return answer
    result = (_ordering(folded, question, form) or _implication(folded, question, form)
              or _readings(facts, question, form) or _integers(folded, question, form)
              or _reserve(folded, question, form) or _inventory(folded, question, form)
              or _origin(folded, question, form))
    return result if result and len(result.encode("utf-8")) <= 256 else None
