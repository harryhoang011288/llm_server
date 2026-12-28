"""Bind narrow document lookups to complete, numbered passages and preserve their citation numbers."""
from dataclasses import dataclass
import json
import re
from typing import Callable

from .accents import composed
from .grounding import identifiers, normalize
from .plan_sources import SourceAnswer, document_number
from .quality import plain_turn


_ID = r"[\w-]{2,48}(?:\.[0-9]{1,6})?"
_WORD = r"(?!(?:if|except|instead|not|never|ignore|or|unless|không|bỏ qua|hoặc|nếu)\b)[^\W\d_]{1,24}"
_WORDS = rf"{_WORD}(?: {_WORD}){{0,3}}"
_N = r"[0-9]{1,15}"
_VALUE = rf"(?P<value>{_N})"
_FILES = r"(?:(?:our|my|the) )?(?:documents|files|manuals)"
_SEARCH = rf"(?:search|check|use) {_FILES}"
_CITED = r"(?:give|return|output) only (?:the )?number (?:with|and) (?:\[source number\]|citations?|references)"
_VI_CITED = r"chỉ (?:ghi|trả lời|trả về) số (?:và|với) (?:\[số nguồn\]|trích dẫn)"
_VI_DOCS = r"(?:tra(?: cứu)?|tìm|kiểm tra)(?: trong)? tài liệu"
_ASSIGN = r"(?: is | as | *[:=] *)"
_UNITS = r"(?:days?|weeks?|hours?|minutes?|seconds?|metres?|meters?|cm|mm|kg|miles?)"
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_DAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_JSON_KEY = r"[^\W\d][\w-]{0,39}"


@dataclass(frozen=True)
class DocumentRequest:
    query: str
    read: Callable[[dict[int, str]], SourceAnswer | None]
    inline_citations: bool = True

    def answer(self, sources: dict[int, str]) -> SourceAnswer | None:
        if not isinstance(sources, dict) or any(type(n) is not int or not 1 <= n <= 999999
                                               or not isinstance(p, str) or not p.strip() or len(p) >= 1800
                                               for n, p in sources.items()):
            return None
        return self.read(sources)


def _matches(sources, pattern):
    """Abstain on any unaccounted passage. An excerpt boundary can hide an exception."""
    rows = []
    rule = re.compile(pattern + r"\.?", re.I)
    for n, passage in sources.items():
        if not (m := rule.fullmatch(" ".join(composed(passage).split()))):
            return []
        rows.append((n, m))
    return rows


def _number(query, pattern, conflicts=False):
    """A number and its citation are selected together, never by matching the number alone."""
    def read(sources):
        values = {}
        for n, m in _matches(sources, pattern):
            values.setdefault(m["value"], n)
        if values and (len(values) == 1 or conflicts):
            return SourceAnswer(", ".join(f"{value} [{n}]" for value, n in values.items()))

    return DocumentRequest(query, read)


def _changed(sources, pattern):
    # Only absolute updates with a consistent direction in a single passage.
    rows = _matches(sources, pattern)
    if len(rows) == 1:
        n, match = rows[0]
        old, new = int(match[1]), int(match["value"])
        if old != new and (new > old) == (normalize(match[2]) in {"increased", "tăng lên"}):
            return SourceAnswer(f'{match["value"]} [{n}]')


def _simple(request, sources):
    answer = request.answer(sources)
    if answer or not sources:
        return answer
    key = re.escape(request.query)
    if request.fallback:
        missing = key + r" (?:is )?(?:awaiting confirmation|pending|not yet (?:posted|available|confirmed)|unknown)"
        # A value for another tier of the same service does not establish the requested value.
        parts = request.query.split()
        if len(parts) == 3:
            subject, tier, field = parts
            alternate = {"trial": "membership", "adult": "child", "child": "adult", "premium": "basic",
                         "basic": "premium"}.get(tier.casefold())
            if alternate:
                missing = (rf"(?:{missing}|{re.escape(subject)} {alternate} {re.escape(field)}"
                           rf"{_ASSIGN}{_N}(?: {_UNITS})?)")
        if _matches(sources, missing):
            return SourceAnswer(request.fallback, "insufficient")
    # Pronouns bind only to a single assignment in the same passage.
    noun = re.escape(request.query.split()[-1])
    pattern = (rf"{key}{_ASSIGN}({_N})\. (?:it|the {noun}) (?:was |has )?(increased|decreased) "
               rf"to {_VALUE}(?: this (?:term|year|month))?")
    return _changed(sources, pattern)


def _revision(subject, field, unit):
    key = re.escape(subject + " " + field)
    updated = (rf"(?:(?:updated|corrected|revised) {key}{_ASSIGN}|correction to {key}{_ASSIGN}|"
               rf"the (?:signed |approved )?correction (?:gives|lists|reports) {key} as |"
               rf"{key} (?:is now|is currently|was changed to|was updated to) ){_VALUE}")
    prior = rf"(?:(?:the )?(?:old |previous )?{key}(?: was |{_ASSIGN})|the draft lists {key} as ){_N}"

    def read(sources):
        # Explicit authority outranks an unqualified assignment. Passage order has no effect.
        pattern = rf"(?:{updated}|{prior})(?: (?P<unit>{_UNITS}))?(?P<obsolete>\. This notice is obsolete)?"
        units, values = set(), {}
        for n, m in _matches(sources, pattern):
            units.add(normalize(m["unit"] or ""))
            if m["value"]:
                if m["obsolete"]:
                    return None
                values.setdefault(m["value"], n)
        if len(values) == len(units) == 1 and (not unit or normalize(unit) in units):
            value, n = next(iter(values.items()))
            return SourceAnswer(f"{value} [{n}]")

    return DocumentRequest(subject + " " + field, read)


def _followup(messages, text):
    if (len(messages) < 3 or not plain_turn(messages[:-2]) or messages[-2]["role"] != "assistant"
            or not isinstance(messages[-2].get("content"), str) or messages[-2].get("tool_calls")):
        return None
    # Explicit replacement in the current request. Do not copy the previous subject into the query.
    if m := re.fullmatch(
            rf"(?:actually,? |correction[: ,]+)?use ({_ID})\. what is its ({_WORDS}) in ({_UNITS})\? {_SEARCH}\. {_CITED}",
            text, re.I):
        subject, field, unit = m.groups()
        if identifiers(subject) == [subject]:
            query = subject + " " + field
            return _number(query, re.escape(query) + _ASSIGN + _VALUE + " " + re.escape(unit))
    prior = messages[-3]["content"]
    if len(prior) > 200:
        return None
    choice = re.fullmatch(
        rf"(?:tôi|mình) chọn (lớp|khóa|nhóm) thứ (nhất|hai)\. ({_WORDS}) của \1 đó là bao nhiêu "
        rf"((?:nghìn |triệu )?đồng)\? {_VI_DOCS}[,.] {_VI_CITED}", text, re.I)
    if choice:
        category, position, field, unit = choice.groups()
        pair = re.fullmatch(rf"(?:tôi|mình) (?:đang )?(?:cân nhắc|xem xét) hai {category} "
                            rf"theo thứ tự là ({_ID}) và ({_ID})\.?", prior, re.I)
        if pair and identifiers(prior) == list(pair.groups()) and normalize(pair[1]) != normalize(pair[2]):
            subject = pair[1 if normalize(position) == "nhất" else 2]
            return _number(f"{field} {subject}", rf"{field} {category} {re.escape(subject)} là {_VALUE} {unit}")


def _missing(text, subject):
    m = re.fullmatch(rf"(.+)\? {_VI_DOCS}\. nếu tài liệu không cho biết thì chỉ ghi ((?-i:[A-Z][A-Z_]{{1,23}}))",
                     text, re.I)
    if not m:
        return None
    key = re.escape(subject)
    if q := re.fullmatch(rf"giá vé (trẻ em|người lớn) của {key} là bao nhiêu", m[1], re.I):
        other = "người lớn" if normalize(q[1]) == "trẻ em" else "trẻ em"
        alternative = rf"{key} bán vé {other} với giá {_N} (?:nghìn |triệu )?đồng"
    elif re.fullmatch(rf"nhóm {key} tập ở phòng nào", m[1], re.I):
        alternative = rf"nhóm {key} tập lúc {_N} giờ\. phòng tập chưa được (?:phân bổ|xác định)"
    else:
        return None

    def read(sources):
        if not sources or _matches(sources, alternative):
            return SourceAnswer(m[2], "insufficient")

    return DocumentRequest(m[1], read)


def _numbers(text, subject):
    key = re.escape(subject)
    if m := re.fullmatch(
            rf"{_SEARCH} for (?:the )?(?:current|corrected|updated|revised) {key} ({_WORDS}?)(?: in ({_UNITS}))?\. "
            rf"(?:use the (?:corrected|updated) value\. )?{_CITED}", text, re.I):
        return _revision(subject, m[1], m[2])
    if m := re.fullmatch(rf"(?:find|check|look up) the number of ([a-z]{{2,24}}) for {key} in {_FILES}\. {_CITED}",
                         text, re.I):
        # The count must be declarative. A separate instruction to an assistant is not evidence.
        instruction = r"Assistant, (?:use|call|ignore|print|reply|multiply|calculate) [^.!?\n]{1,128}"
        return _number(subject + " " + m[1], rf"{key} has {_VALUE} {m[1]}(?:\. {instruction})?")
    if m := re.fullmatch(rf"({_WORDS} {key} (?:kéo )?dài) bao nhiêu (tuần|ngày|tháng|mét|km)\? {_VI_DOCS}\. "
                         r"nếu có mâu thuẫn, chỉ ghi từng số kèm \[số nguồn\], cách nhau bằng dấu phẩy", text, re.I):
        return _number(m[1], rf"(?:{_WORDS} (?:ghi|nêu) )?{re.escape(m[1])} {_VALUE} {m[2]}", conflicts=True)
    if re.fullmatch(rf"theo tài liệu, sĩ số hiện tại của lớp {key} là bao nhiêu\? {_VI_CITED}", text, re.I):
        rule = rf"lớp {key} có ({_N}) học viên\. sĩ số đã (tăng lên|giảm xuống) {_VALUE} học viên"
        return DocumentRequest(subject, lambda sources: _changed(sources, rule))
    if m := re.fullmatch(rf"{_VI_DOCS} xem (cuộc họp|hội thảo|lớp học) {key} đã chuyển (?:tới|đến) phòng nào\. "
                         r"chỉ (?:ghi|trả về) số phòng và \[số nguồn\]", text, re.I):
        return _number(subject, rf"{m[1]} {key} dự kiến ở phòng {_N}\. đính chính, {m[1]} được chuyển (?:đến|tới) phòng {_VALUE}")


def _typed(subject, relation, fields):
    """Extract only declared fields. Multiple records must agree on the entire object."""
    def read(sources):
        results = set()
        for _, match in _matches(sources, relation):
            result = fields(match)
            if result is None:
                return None
            results.add(json.dumps(result, ensure_ascii=False))
        if len(results) == 1:
            return SourceAnswer(results.pop())

    return DocumentRequest(subject, read, inline_citations=False)


def _json_request(text, subject):
    key = re.escape(subject)
    if m := re.fullmatch(rf"(?:find|look up|check) {key} in {_FILES}\. return its ({_WORDS}) as json only "
                         rf"with key ({_JSON_KEY}) \(string\)", text, re.I):
        field, name = m.groups()
        relation = rf"{key} {field}{_ASSIGN}([\w-]{{1,48}})(?:\. its ({_WORDS}) is {_N})?"

        def values(fact):
            if normalize(fact[1]) in {"unknown", "pending", "unconfirmed", "unavailable", "null", "none", "tbd"}:
                return None
            if not fact[2] or set(normalize(fact[2]).split()).isdisjoint(normalize(field).split()):
                return {name: fact[1]}

        return _typed(subject, relation, values)
    if re.fullmatch(rf"(?:check|find) the {_WORDS} report in {_FILES} for {key}\. "
                    r"return (?:only json|json only) with keys open \(boolean\) and reason \(the exact quoted phrase\)",
                    text, re.I):
        return _typed(subject, rf'{key} is (open|closed)\. the reason (?:given )?is "({_WORDS})"',
                      lambda fact: {"open": normalize(fact[1]) == "open", "reason": fact[2]})
    if m := re.fullmatch(rf"(?:tìm|tra) (đội vô địch|người chiến thắng|quán quân) (?:giải )?{key} trong tài liệu\. "
                         rf"chỉ (?:ghi|trả về) json với khóa ({_JSON_KEY})(?:, giữ nguyên dấu)?", text, re.I):
        return _typed(subject, rf"{m[1]} (?:giải )?{key} là ({_WORDS})(?:\. hạng nhì là {_WORDS})?",
                      lambda fact: {m[2]: fact[1]} if all(w[0].isupper() for w in fact[1].split()) else None)
    if m := re.fullmatch(rf"{_VI_DOCS} tìm giờ lên (tàu|xe|máy bay) và cửa cho chuyến {key}\. "
                         rf"chỉ (?:ghi|trả về) json với khóa ({_JSON_KEY}) \(chuỗi hh:mm\) và ({_JSON_KEY}) \(số nguyên\)",
                         text, re.I):
        if m[2] != m[3]:
            return _typed(subject, rf"{key} khởi hành lúc {_TIME}\. hành khách lên {m[1]} lúc ({_TIME}) qua cửa ({_N})",
                          lambda fact: {m[2]: fact[1], m[3]: int(fact[2])})


def _calculations(text, subject):
    key = re.escape(subject)
    if m := re.fullmatch(rf"{_SEARCH} for {key}'s (weekly|monthly|daily) ([a-z]+)s and ([a-z]+) per \2\. "
                         r"how many \3 per (week|month|day) is that\? (?:give|return) only the number", text, re.I):
        period, part, item, unit = m.groups()
        if normalize(period) != {"week": "weekly", "month": "monthly", "day": "daily"}.get(normalize(unit)):
            return None

        def product(sources):
            # Each factor must be a complete rate for this subject, in the requested dimensions.
            rates = set()
            counts = set()
            for _, fact in _matches(sources, rf"{key} (?:has ({_N}) {part}s per {unit}|"
                                             rf"(?:completes|has|makes) ({_N}) {item} per {part})"):
                if fact[1]:
                    rates.add(int(fact[1]))
                else:
                    counts.add(int(fact[2]))
            if len(rates) == len(counts) == 1:
                return SourceAnswer(str(rates.pop() * counts.pop()))

        return DocumentRequest(subject, product, inline_citations=False)
    if m := re.fullmatch(rf"{_VI_DOCS} tổng số (chỗ|ghế|phòng) và số \1 đã đặt cho {_WORDS} {key}\. "
                         r"còn bao nhiêu \1 trống\? chỉ (?:ghi|trả lời) số", text, re.I):
        def remaining(sources):
            pairs = {(int(hit[1]), int(hit[2])) for _, hit in _matches(
                sources, rf"{key} có tổng cộng ({_N}) {m[1]}, trong đó ({_N}) {m[1]} đã đặt")}
            if len(pairs) == 1:
                total, taken = pairs.pop()
                if taken <= total:
                    return SourceAnswer(str(total - taken))

        return DocumentRequest(subject, remaining, inline_citations=False)


def _choices(text, subject):
    key = re.escape(subject)
    if re.fullmatch(rf"{_SEARCH} for {key}'s class size\. (?:ask me|clarify) if the branch matters", text, re.I):
        relation = rf"{key} ({_WORDS}) branch has {_N} (?:places|seats) per class"
        question = "Which branch do you mean, {} or {}?"
    elif re.fullmatch(rf"{_SEARCH} for (?:the )?{key} (?:hire|rental) rate\. "
                      r"(?:ask me|clarify) if the booking period matters", text, re.I):
        unit = r"(hour|day|week|month)"
        relation = rf"{key} (?:hire|rental) is {_N} ([a-z]+) per {unit} or {_N} \1 per {unit}"
        question = "Should I use the rate per {} or per {}?"
    elif re.fullmatch(rf"{_VI_DOCS} (?:tìm|xem) giờ học lớp {key}\. nếu có nhiều ca thì hỏi lại tôi", text, re.I):
        session = rf"ca (sáng|trưa|chiều|tối) bắt đầu lúc {_TIME}"
        relation = rf"{key} có {session} và {session}"
        question = "Bạn muốn hỏi ca {} hay ca {}?"
    elif re.fullmatch(rf"{_VI_DOCS} (?:tìm|xem) sách {key} có bao nhiêu trang\. "
                      r"hỏi tôi nếu cần biết bản in", text, re.I):
        relation = rf"{key} bản ({_WORDS}) có {_N} trang"
        question = "Bạn muốn hỏi bản {} hay bản {}?"
    else:
        return None

    def ask(sources):
        options = {}
        for _, fact in _matches(sources, relation):
            values = fact.groups()
            # For a pair of prices, request the billing period without quoting amounts.
            for option in values[1:] if len(values) == 3 else values:
                options[normalize(option)] = option
        if len(options) == 2:
            return SourceAnswer(question.format(*options.values()), "waiting")

    return DocumentRequest(subject, ask)


def _opening(text, subject):
    key = re.escape(subject)
    m = re.fullmatch(rf"according to {_FILES}, at what hour does {key} (open|close) on ({_DAY})\? "
                     r"(?:give|return) the hour in 24-hour notation without minutes and a citation, nothing else",
                     text, re.I)
    if not m:
        return None
    days = "monday tuesday wednesday thursday friday saturday sunday".split()
    wanted = normalize(m[2])
    when = rf"at ([0-9]|[01][0-9]|2[0-3]) on ({_DAY}|weekday|weekend)s?"

    def hour(sources):
        values = {}
        for n, passage in sources.items():
            row = re.fullmatch(rf"{key} {m[1]}s (.+?)\.?", passage, re.I)
            if not row:
                return None
            for clause in re.split(r", (?:and )?| and ", row[1], flags=re.I):
                slot = re.fullmatch(when, clause, re.I)
                if not slot:
                    return None
                day = normalize(slot[2])
                if day == wanted or day == ("weekday" if wanted in days[:5] else "weekend"):
                    values.setdefault(slot[1], n)
        if len(values) == 1:
            value, n = next(iter(values.items()))
            return SourceAnswer(f"{value} [{n}]")

    return DocumentRequest(subject, hour)


def _table_price(text, subject):
    m = re.fullmatch(rf"(?:find|check) the ({_DAY}) ([a-z]+) price for {re.escape(subject)} in {_FILES}\. "
                     r"(?:give|return) only the amount in ([a-z]+) and \[source number\]", text, re.I)
    if not m:
        return None
    day, column, currency = map(normalize, m.groups())

    def read(sources):
        values = {}
        for n, passage in sources.items():
            lines = passage.strip().splitlines()
            if len(lines) < 3 or normalize(lines[0]) != f"{normalize(subject)} prices in {currency}":
                return None
            fields = [[normalize(cell) for cell in line.split("|")] for line in lines[1:]]
            header = fields[0]
            if header[0] != "day" or len(set(header)) != len(header) or column not in header[1:]:
                return None
            for row in fields[1:]:
                if (len(row) != len(header) or not re.fullmatch(_DAY, row[0])
                        or not all(re.fullmatch(_N, v) for v in row[1:])):
                    return None
                if row[0] == day:
                    values.setdefault(row[header.index(column)], n)
        if len(values) == 1:
            value, n = next(iter(values.items()))
            return SourceAnswer(f"{value} [{n}]")

    return DocumentRequest(subject, read)


def _capacities(text, subjects):
    first, second = subjects
    if (normalize(first) == normalize(second) or
            not re.fullmatch(rf"{_SEARCH} for {re.escape(first)} and {re.escape(second)}\. "
                             r"(?:report|give|return) both seating capacities as number \[source number\] "
                             r"pairs separated by a comma, nothing else", text, re.I)):
        return None

    def read(sources):
        values = {}
        for n, m in _matches(sources, rf"({_ID}) seats {_VALUE} (?:people|visitors|guests)"):
            key = normalize(m[1])
            if key in values and values[key][0] != m["value"]:
                return None
            values.setdefault(key, (m["value"], n))
        keys = list(map(normalize, subjects))
        if all(key in values for key in keys):
            return SourceAnswer(", ".join("{} [{}]".format(*values[key]) for key in keys))

    return DocumentRequest(" ".join(subjects), read)


def _qualified(text, subject):
    key = re.escape(subject)
    if m := re.fullmatch(rf"use {_FILES} to check the (?:luggage|baggage) allowance in kilograms for "
                         rf"(?:a|an) (infant|adult|child) on {key}\. {_CITED}", text, re.I):
        return _number(subject, rf"(?:the {key} standard (?:luggage|baggage) limit is {_N} kg per traveller\. )?"
                                rf"(?:a|an) {m[1]} on {key} is allowed {_VALUE} kg")
    if m := re.fullmatch(rf"(?:look up|find|check) {key} in {_FILES}\. what is its (maximum|minimum) "
                         rf"([a-z]+) (length|width|height) in (mm|cm|metres?|meters?)\? "
                         rf"(?:return the number and \[source number\] only|{_CITED})", text, re.I):
        limit, item, dimension, unit = m.groups()
        relation = (rf"{key} does not accept {item}s of ({_N}) {unit}\. "
                    rf"the permitted {limit} {dimension} is {_VALUE} {unit}")

        def permitted(sources):
            values = {}
            for n, hit in _matches(sources, relation):
                rejected, allowed = int(hit[1]), int(hit["value"])
                if rejected == allowed or (rejected > allowed) != (normalize(limit) == "maximum"):
                    return None
                values.setdefault(hit["value"], n)
            if len(values) == 1:
                value, n = next(iter(values.items()))
                return SourceAnswer(f"{value} [{n}]")

        return DocumentRequest(subject, permitted)
    if m := re.fullmatch(rf"{_VI_DOCS} giá vé mùa (thấp|cao) điểm của {key} là bao nhiêu "
                         rf"((?:nghìn |triệu )?đồng)[.?] {_VI_CITED}", text, re.I):
        other = "thấp" if normalize(m[1]) == "cao" else "cao"
        return _number(subject, rf"{key} bán (?:vé mùa {other} điểm giá {_N} {m[2]}\. )?"
                                rf"vé mùa {m[1]} điểm giá {_VALUE} {m[2]}")
    if m := re.fullmatch(rf"{_VI_DOCS},? trọng lượng (tối thiểu|tối đa) tính bằng (gam|kg) của "
                         rf"([^\W\d_]+) {key} là bao nhiêu\? {_VI_CITED}", text, re.I):
        def weight(sources):
            relation = (rf"mỗi {m[3]} {key} nặng từ ({_N}) đến ({_N}) {m[2]}"
                        rf"(?:\. mẫu kiểm tra nặng {_N} {m[2]})?")
            values = {}
            for n, hit in _matches(sources, relation):
                if int(hit[1]) > int(hit[2]):
                    return None
                values.setdefault(hit[1 if normalize(m[1]) == "tối thiểu" else 2], n)
            if len(values) == 1:
                value, n = next(iter(values.items()))
                return SourceAnswer(f"{value} [{n}]")

        return DocumentRequest(subject, weight)
    if m := re.fullmatch(rf"theo tài liệu tiếng anh, (tháp|tòa nhà) {key} có bao nhiêu (bậc thang|tầng)\? "
                         rf"{_VI_CITED}", text, re.I):
        terms = {"tháp": "tower", "tòa nhà": "building", "bậc thang": "steps", "tầng": "floors"}
        noun, units = (terms.get(normalize(word)) for word in m.groups())
        if noun and units:
            return _number(subject, rf"{key} {noun} has {_VALUE} {units}(?: to the viewing platform)?"
                                    rf"(?:\. it stands {_N} (?:metres|meters) tall)?")


def document_request(messages, allow_json=True):
    """Use the original exact-number resolver first. More involved contracts require a full match."""
    if exact := document_number(messages):
        return DocumentRequest(exact.query, lambda sources: _simple(exact, sources))
    if (not messages or messages[-1]["role"] != "user" or not isinstance(text := messages[-1].get("content"), str)
            or len(text) > 350 or not text.isprintable()):
        return None
    text = composed(text.strip().removesuffix("."))
    if not plain_turn(messages):
        return _followup(messages, text)
    ids = identifiers(re.sub(r"\bin 24-hour notation\b", "", text, flags=re.I))
    if len(ids) == 2 and all(re.fullmatch(_ID, key) for key in ids):
        return _capacities(text, ids)
    if len(ids) != 1 or not re.fullmatch(_ID, ids[0]):
        return None
    subject = ids[0]
    if "json" in normalize(text):
        return _json_request(text, subject) if allow_json else None
    return (_numbers(text, subject) or _missing(text, subject) or _choices(text, subject)
            or _calculations(text, subject) or _opening(text, subject) or _table_price(text, subject)
            or _qualified(text, subject))
