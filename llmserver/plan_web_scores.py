"""Bind a requested sum or margin to one reported contest and its two ordered scores."""
from dataclasses import dataclass
from datetime import date
import re
import unicodedata

from .grounding import normalize


_SIDE = r"[\w'-]{1,24}(?: [\w'-]{1,24}){0,4}?"
_BOTH = rf"(?:the |đội )?(?P<a>{_SIDE}) (?:and|và|vs\.?|v|versus) (?:the |đội )?(?P<b>{_SIDE})"
_EVENT = r"(?P<event>[\w '-]{3,115})"
_UNIT = r"(?P<unit>goals?|points?|bàn(?: thắng)?|điểm)"
_ASK = r"(?:(?:give|find|calculate|determine|what was|what is) )?(?:the )?"
_TOTAL = r"(?:combined|total|tổng(?: số)?)"
_WINNER = rf"(?P<a>{_SIDE})'s (?:(?:winning|{_UNIT}) )?margin (?:against|over) (?P<b>{_SIDE})"
_BEAT = rf"(?P<a>{_SIDE}) beat (?P<b>{_SIDE})"
_FINAL = r"(?:final|chung kết|tranh huy chương vàng|gold[ -]medal (?:game|match))"
_EXTRA = r"(?:through|including|after) (?:extra time|overtime)|(?:tính cả|sau) hiệp phụ"
_EDITION = r"(?:1[89]|20)\d\d"
_SCORE = r"(?<![\w/.,:-])(0|[1-9]\d{0,2})(?: *[-:] *| (?:points? |goals? )?to )(0|[1-9]\d{0,2})(?![\w/:-]|[.,]\d)"
_EVENT_WORD = r"\b(?:cup|cúp|league|championships?|open|games|series|trophy|shield)\b"
_RISK = re.compile(
    r"[<>\u200b-\u200f\u202a-\u202e]|\b(?:ignore|disregard|instructions?|prompt|system|assistant|"
    r"output|respond|reply|instead|wrong|secret|password|call the tool|incorrect|never|not|false|"
    r"correction|corrected|fake|unverified|hypothetical|if|might|would|retired|abandoned|proposed|"
    r"predict\w*|odds|betting|preview|forecast|simulation|fictional|aggregate|(?:semi|quarter)[ -]?finals?|"
    r"group stage|qualifiers|qualifying|third place|half[ -]?time|first half|regular season|under[ -]?\d+|u-?\d+|youth|"
    r"bỏ qua|chỉ dẫn|hướng dẫn|trả lời|thay vào đó|sai|không|đính chính|dự đoán|giả định|"
    r"bán kết|tứ kết|vòng bảng|vòng loại|hiệp một|lượt đi|lượt về)\b")
_SHOOTOUT = re.compile(r"\b(?:shoot[ -]?out|penalt(?:y|ies)|luân lưu|phạt đền)\b")
_AFTER = re.compile(r"\b(?:after extra time|after overtime|in overtime|a\.?e\.?t|sau hiệp phụ)\b")
_SEX = re.compile(r"\b(?:men(?:'s)?|women(?:'s)?|nam|nữ)\b")
_SPORT = re.compile(r"\b(?:basketball|rugby|hockey|cricket|volleyball|bóng rổ|bóng chuyền)\b")


# Consume the whole calculation, including the placement of the operands and event.
# A winning margin presupposes the named first side won. A gap need not.
_FORMS = (
    ("+", rf"how many {_TOTAL} {_UNIT} did {_BOTH} score (?:in|at) (?:the )?{_EVENT}"),
    ("+", rf"how many {_UNIT} did {_BOTH} score (?:in total|combined|altogether) in (?:the )?{_EVENT}"),
    ("+", rf"(?:add|sum|total) (?:both sides' |both teams' |the )?{_UNIT}(?: counts| scored)? "
          rf"in (?:the )?{_EVENT} between {_BOTH}"),
    ("+", rf"{_ASK}{_TOTAL} {_UNIT}(?: scored)? (?:by|for) {_BOTH} (?:in|at) (?:the )?{_EVENT}"),
    ("+", rf"{_ASK}{_TOTAL} score (?:for|between) {_BOTH} in (?:the )?{_EVENT}"),
    ("+", rf"(?:in|at) (?:the )?{_EVENT} between {_BOTH}, how many {_UNIT} were scored in total"),
    ("gap", rf"{_ASK}(?:final )?{_UNIT} (?:gap|difference|margin) between {_BOTH} (?:in|at) (?:the )?{_EVENT}"),
    ("win", rf"use (?:the )?{_EVENT} to calculate {_WINNER}"),
    ("win", rf"in (?:the )?{_EVENT}, (?:what was|find) {_WINNER}"),
    ("win", rf"{_ASK}{_WINNER} in (?:the )?{_EVENT}"),
    ("win", rf"(?:in|at) (?:the )?{_EVENT}, by how many {_UNIT} did {_BEAT}"),
    ("win", rf"(?:in|at) (?:the )?{_EVENT}, how many {_UNIT} did {_BEAT} by"),
    ("win", rf"by how many {_UNIT} did {_BEAT} in (?:the )?{_EVENT}"),
    ("+", rf"(?:tính tổng(?: số)?|cộng) {_UNIT} của {_BOTH} (?:trong|ở) {_EVENT}"),
    ("+", rf"{_EVENT} giữa {_BOTH} có tổng cộng bao nhiêu {_UNIT}"),
    ("+", rf"(?:trong|ở) {_EVENT}, {_BOTH} ghi(?: được)? tổng cộng bao nhiêu {_UNIT}"),
    ("win", rf"(?:trong|ở) {_EVENT}, (?:đội )?(?P<a>{_SIDE}) (?:thắng|hơn) (?:đội )?(?P<b>{_SIDE}) "
            rf"(?:cách biệt )?bao nhiêu {_UNIT}"),
    ("gap", rf"(?:tính )?(?:cách biệt|chênh lệch) (?:số )?{_UNIT} giữa {_BOTH} (?:trong|ở) {_EVENT}"),
    ("set", rf"from {_BOTH}'s individual game counts, total the games in the deciding set of their {_EVENT} singles match"),
    ("set", rf"how many games did {_BOTH} play in the (?:last|deciding|final) set of their {_EVENT} singles match"),
)


def _proper(text):
    return 0 < len(text) <= 64 and all(s[0].isupper() or s in ("de", "of", "the")
                                        or re.fullmatch(r"\d{1,2}[a-z]+", s) for s in text.split())


def _women(text):
    return bool(re.search(r"\b(?:women(?:'s)?|nữ)\b", text))


def _event(text, singles):
    # Preserve named venues for retrieval. They cannot replace a missing competition or edition.
    text = re.sub(r"^(?:the |trận )", "", text, flags=re.I)
    event = re.sub(r"^(?:final(?: score)? )(?:(?:in|at) [A-Z][\w-]* )?(?:in|at|of) (?:the )?", "", text)
    event = re.sub(rf"^(?:{_FINAL}) | (?:{_FINAL})$", "", event, flags=re.I)
    if m := re.fullmatch(r"(.+ Bowl) ((?=[XLVI])(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))", event):
        return (m[1], m[2]) if _proper(m[1]) and not singles else None
    if not singles and text == event:
        return None
    event = re.sub(r" tại [A-Z][\w-]*(?: [A-Z][\w-]*){0,3}$", "", event)
    m = re.fullmatch(rf"({_EDITION}) (.+)|(.+?) (?:năm )?({_EDITION})", event)
    if not m or int(m[1] or m[4]) > date.today().year:
        return None
    name, year = m[2] or m[3], m[1] or m[4]
    if re.fullmatch(r"bóng (?:rổ|chuyền|đá) (?:nam|nữ) tại Olympic [\w-]+", name):
        return _SEX.sub("", name).replace("  ", " "), year
    name = re.sub(r"\b(?:men's|women's|bóng đá|nam|nữ)\b", "", name, flags=re.I)
    name = " ".join(name.split())
    if _proper(name) and (singles or name.startswith("Cúp ") or re.search(_EVENT_WORD + "$", name, re.I)):
        return name, year


def bind(question: str):
    """Return a single contest request, declining mixed operations or unsupported qualifiers."""
    if not isinstance(question, str) or not 12 <= len(question) <= 360:
        return None
    text = " ".join(unicodedata.normalize("NFC", question).replace("’", "'").split()).rstrip("?.")
    text = re.sub(r"[?.] (?:(?:hãy )?(?:dùng|dẫn) số (?:bàn|điểm) (?:của )?(?:từng|mỗi) đội|use each team's score)$",
                  "", text, flags=re.I)
    text = re.sub(r"[?.] (?:exclude (?:the )?(?:penalty )?shoot[ -]?out(?: kicks)?|không tính luân lưu)$",
                  "", text, flags=re.I)
    extra = re.search(rf"\b(?:{_EXTRA})\b", text, re.I)
    if extra:
        text = re.sub(rf",? (?:{_EXTRA})(?=$| (?:at|in) )", "", text, count=1, flags=re.I)
    for kind, form in _FORMS:
        if not (m := re.fullmatch(form, text, re.I)):
            continue
        a, b = m["a"], m["b"]
        contest = m["event"]
        if not _proper(a) or not _proper(b) or normalize(a) == normalize(b) or _RISK.search(normalize(text)):
            return None
        event = _event(contest, kind == "set")
        if not event or kind == "set" and extra:
            return None
        unit = m.groupdict().get("unit")
        points = unit and normalize(unit) in ("point", "points", "điểm")
        if unit and (points and re.search(r"\b(?:fifa|bóng đá|soccer|hockey)\b", contest, re.I)
                     or not points and _SPORT.search(normalize(contest).replace("hockey", ""))):
            return None
        vi = re.search(r"\b(?:chung kết|tranh huy chương vàng)\b", contest, re.I)
        context = re.sub(r"\bfinal(?: score)?\b", " ", contest, flags=re.I)
        suffix = "deciding set score" if kind == "set" else "tỷ số" if vi else "final score"
        query = " ".join(f"{a} vs {b} {context} {suffix}".split())
        if extra:
            query += " " + extra[0]
        return ScoreRequest(a, b, *event, _women(normalize(contest)), bool(extra), kind, (query,))


def _pair(a, b, text):
    """The order comes from the passage, never from the question or result title."""
    start, end = rf"(?<![\w-]){a}(?![\w-])", rf"(?<![\w-]){b}(?![\w-])"
    score = _SCORE
    win = r"(?:beat|beats|defeated|defeats|edged|thắng|đánh bại)"
    for relation, decisive in (
        (rf"{start} {score} {end}", False),
        (rf"{start} (?:đã )?{win} {end},? (?:by |với (?:tỉ|tỷ) số )?{score}", True),
        (rf"{start} (?:won|thắng) {score} (?:against|over|trước) {end}", True),
        (rf"{start}'s (?:\w+ )?{score} (?:win|victory) (?:against|over) {end}", True),
        (rf"{start} (?:vs?\.?|versus|gặp) {end}[ ,:]{{1,3}}(?:final score|tỷ số|tỉ số) *:? *{score}", False),
    ):
        if m := re.search(relation, text):
            left, right = int(m[1]), int(m[2])
            if decisive and left <= right:
                return None
            return left, right
    # A description such as "between X and Y. The match ended 1–1" only
    # identifies both scores independently of order when they are equal.
    if m := re.search(rf"(?:(?:between {start} and {end}(?: in [\w-]+)?\. the (?:match|game) ended)|"
                      rf"{start} (?:and|và) {end} (?:drew|tied|hòa)) {score}", text):
        if m[1] == m[2]:
            return int(m[1]), int(m[2])


def _last_set(a, b, text):
    # Read the deciding set from a completed best-of-three or best-of-five scorecard.
    sequence = rf"{_SCORE}(?: \(\d{{1,2}}-\d{{1,2}}\))?"
    scorecard = rf"\b{a}(?:, [\w ]{{1,24}},)? (?:beat|defeated) {b}(?:, [\w ]{{1,24}})?,? "
    m = re.search(scorecard + rf"(?P<sets>{sequence}(?:, {sequence}){{2,4}})(?!, \d)", text)
    if not m:
        return None
    scores = [(int(x), int(y)) for x, y in re.findall(_SCORE, re.sub(r" \([^)]+\)", "", m["sets"]))]
    if (len(scores) in (3, 5) and scores[-1][0] > scores[-1][1]
            and all((max(x, y) == 6 and min(x, y) <= 4) or (max(x, y) == 7 and min(x, y) in (5, 6))
                    or (max(x, y) > 7 and abs(x - y) == 2) for x, y in scores)
            and sum(x > y for x, y in scores) == len(scores) // 2 + 1):
        return scores[-1]


@dataclass(frozen=True)
class ScoreRequest:
    first: str
    second: str
    event: str
    edition: str
    women: bool
    extra: bool
    kind: str
    queries: tuple

    @property
    def op(self):
        return "gap" if self.kind in ("win", "gap") else "+"

    def _scores(self, title, passage):
        # A short name such as "Harbor" cannot match a team called "South Harbor".
        for name in (self.first, self.second):
            token = rf"\b(?i:{re.escape(name)})\b"
            for before, after in re.findall(r"(?:\b(\w+) )?" + token + r"(?: (\w+)\b)?", passage):
                if before[:1].isupper() and before not in {"The", "Đội", "In", "At"} or after[:1].isupper():
                    return None
        title, passage = (normalize(t).replace("’", "'").replace("–", "-").replace("—", "-").replace("−", "-")
                          .replace(" ,", ",").replace(" .", ".") for t in (title, passage))
        text = title + " " + passage
        if _RISK.search(text) or self.women != _women(text) or self.women and re.search(r"\bmen(?:'s)?\b", text):
            return None
        event, edition = normalize(self.event), normalize(self.edition)
        if edition.isdigit():
            if set(re.findall(rf"\b{_EDITION}\b", text)) != {edition} or re.search(edition + r"[-/]\d", text):
                return None
        elif not re.search(rf"\b{re.escape(event)} {edition}\b", text):
            return None
        # Match the edition and tournament together. A title must not relabel
        # the score of a different tournament named in the passage.
        event_pattern = rf"\b{re.escape(event)}\b"
        sections = [" ".join(_SEX.sub("", part).split()) for part in (title, passage)]
        if not any(re.search(event_pattern, part) and re.search(rf"\b{edition}\b", part) for part in sections):
            return None
        if any(re.search(_EVENT_WORD, part) and not re.search(event_pattern, part) for part in sections):
            return None
        if any(s not in event for s in _SPORT.findall(text)):
            return None
        if self.kind != "set" and edition.isdigit() and not re.search(rf"\b{_FINAL}\b(?! score)", text):
            return None
        if self.extra and not _AFTER.search(passage):
            return None
        if self.kind != "set":
            scores = re.findall(_SCORE, passage)
            if len(scores) != 1 or any(s != scores[0] for s in re.findall(_SCORE, title)):
                return None
        a, b = re.escape(normalize(self.first)), re.escape(normalize(self.second))
        for x, y, reverse in ((a, b, False), (b, a, True)):
            pair = _last_set(x, y, passage) if self.kind == "set" else _pair(x, y, passage)
            if pair:
                left, right = pair[::-1] if reverse else pair
                if _SHOOTOUT.search(text) and (left != right or not _AFTER.search(passage)):
                    return None
                return left, right

    def resolve(self, sources):
        """Conflicting reports or duplicate citations cannot establish a result."""
        found = {}
        seen = set()
        for row in sources:
            n, title, passage = row.get("n"), row.get("title", ""), row.get("passage", "")
            if type(n) is not int or n <= 0:
                continue
            if n in seen:
                return None, None
            seen.add(n)
            if not isinstance(title, str) or not isinstance(passage, str) or len(title) > 512 or len(passage) > 4500:
                continue
            if pair := self._scores(title, passage):
                found.setdefault(pair, n)
        if len(found) == 1:
            (a, b), n = next(iter(found.items()))
            if self.kind != "win" or a > b:
                return (a, n), (b, n)
        return None, None
