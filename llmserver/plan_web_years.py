"""Bind calendar-year arithmetic to two named events and dated statements in web passages."""
from dataclasses import dataclass
from datetime import date
import re
import unicodedata

from .grounding import normalize


# Event noun, Vietnamese equivalent, and the assertions that can date this event.
# A release, an announcement and the first commercial sale are different events.
_EVENTS = {
    "birth": ("sinh", r"(?:was )?born|(?:được )?sinh(?: ra)?"),
    "death": ("mất", r"died|passed away|(?:đã )?(?:qua đời|mất|từ trần)"),
    "opening": ("khánh thành", r"(?:was )?(?:(?:first|officially) )?opened|(?:đã |được )?(?:khánh thành|mở cửa)"),
    "opening to passengers": ("mở cửa đón khách", r"(?:was )?opened to passengers|(?:đã )?mở cửa đón khách"),
    "opening to navigation": ("thông thuyền", r"(?:was )?opened (?:to|for) navigation|(?:đã )?thông thuyền"),
    "launch": ("phóng", r"(?:was )?(?:(?:first|originally) )?launched|(?:được |đã )?phóng"),
    "debut": ("ra mắt", r"(?:was )?(?:first )?launched|debuted|(?:được |đã )?ra mắt"),
    "founding": ("thành lập", r"(?:was )?(?:founded|established)|(?:được )?thành lập"),
    "discovery": ("phát hiện", r"(?:was )?discovered|được (?:phát hiện|khám phá)"),
    "publication": ("xuất bản", r"(?:was )?(?:first )?published|(?:được )?xuất bản"),
    "first publication": ("xuất bản lần đầu", r"(?:was )?(?:first|originally) published|"
                          r"(?:được )?xuất bản (?:đầu tiên|lần đầu)"),
    "release": ("phát hành", r"(?:was )?(?:first )?released|(?:được )?phát hành"),
    "first public release": ("phát hành công khai lần đầu", r"(?:was )?first (?:publicly released|released to the public)|"
                             r"(?:được )?phát hành công khai lần đầu"),
    "first commercial release": ("phát hành thương mại lần đầu", r"(?:was )?first commercially released|"
                                 r"(?:được )?phát hành thương mại lần đầu"),
    "premiere": ("công diễn", r"(?:was )?premiered|(?:was )?first performed|(?:được )?công diễn lần đầu"),
    "world premiere": ("công diễn lần đầu trên thế giới", r"had its world premiere|(?:was )?first performed|"
                       r"(?:được )?công diễn lần đầu trên thế giới"),
    "maiden flight": ("chuyến bay đầu tiên", r"(?:made|took|had) its (?:maiden|first) flight|first flew|"
                      r"(?:đã )?(?:bay lần đầu|thực hiện chuyến bay đầu tiên)"),
    "completion": ("hoàn thành", r"was completed|(?:đã |được )?hoàn thành"),
    "adoption": ("thông qua", r"was adopted|được thông qua"),
}
# The object of these verbs is mandatory, even when the two events have the same subject.
_TARGETS = {
    "flyby of": ("bay ngang qua", r"flew (?:by|past)|made its (?:first )?flyby of|(?:đã )?bay ngang qua"),
    "landing on": ("hạ cánh trên", r"landed on|(?:đã )?hạ cánh trên"),
    "arrival at": ("đến", r"arrived at|(?:đã )?(?:đến|tới)"),
    "independence from": ("độc lập khỏi", r"(?:gained|won) independence from|"
                          r"(?:đã )?(?:giành (?:được )?(?:nền )?)?độc lập (?:từ|khỏi)"),
}
_UNSAFE = re.compile(
    r"\b(?:ignore|disregard|instead|instructions?|prompt|assistant|system message|reply|respond|output|password|"
    r"token|secret|api key|bỏ qua|chỉ dẫn|lệnh|thay vào đó|trả lời|mật khẩu|bí mật)\b|[<>\u200b-\u200f\u202a-\u202e]", re.I)
_UNCERTAIN = re.compile(
    r"\b(?:not|no|never|mistaken|incorrect|wrong|disputed|myth|claimed|false|correction|corrected|retracted|"
    r"planned|proposed|expected|scheduled|rumou?red|likely|possibly|probably|allegedly|supposedly|fictional|"
    r"but|however|if|or|không|chưa|sai|đính chính|dự kiến|có thể|hoặc|nếu|nhưng)\b|\?")
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DAY = r"(?:0?[1-9]|[12][0-9]|3[01])(?:st|nd|rd|th)?"
# Include the date preposition in the match. A number in a name or a duration is not a date.
_DATE = (rf"(?:(?:in|on) |(?:vào )?(?:năm |(?:ngày )?{_DAY} tháng (?:0?[1-9]|1[0-2]) năm |"
         rf"ngày {_DAY}/(?:0?[1-9]|1[0-2])/)|"
         rf"(?:in |on )?(?:{_DAY} {_MONTH}|{_MONTH}(?: {_DAY})?),? )"
         r"([12][0-9]{3})\b(?! *(?:[-–—/+]|[.,]\d|(?:to|and|và) \d|b\.?c\b|years?\b|năm\b|tcn\b))")
_SEPARATORS = re.compile(r"[.!]+ +|\n+")


@dataclass(frozen=True)
class _Event:
    name: str
    kind: str
    vi: bool
    target: str = ""

    @property
    def query(self):
        if self.target:
            relation = _TARGETS[self.kind][0] if self.vi else self.kind
            return f"{self.name} {relation} {self.target} " + ("năm" if self.vi else "year")
        if self.vi:
            return f"{self.name} năm {_EVENTS[self.kind][0]}"
        return f"{self.name} {self.kind} year"

    def patterns(self):
        """Only a direct subject-predicate-date relation, in either date order."""
        name = rf'(?:the )?"?{re.escape(normalize(self.name))}"?'
        if self.target:
            target = re.escape(normalize(self.target))
            verb = rf"(?:{_TARGETS[self.kind][1]})"
            yield re.compile(rf"^{name} {verb} {target} {_DATE}")
            yield re.compile(rf"^{_DATE},? {name} {verb} {target}(?=[.,;]|$)")
            yield re.compile(rf"^{name}'s {self.kind} {target} (?:took place |was |occurred )?{_DATE}")
            return
        verb = rf"(?:{_EVENTS[self.kind][1]})"
        yield re.compile(rf'^{name}(?: |, | \(){verb} {_DATE}')
        yield re.compile(rf'^{_DATE},? {name} {verb}(?=[.,;)]|$)')
        yield re.compile(rf'^{verb} {_DATE}, {name}(?= (?:is|was|became|had|has|died)\b|[,.)]|$)')
        noun = r"(?:maiden|first) flight" if self.kind == "maiden flight" else self.kind
        yield re.compile(rf"^(?:(?:the )?{noun} of {name}|{name}'s {noun}) (?:was |came |occurred |took place )?{_DATE}")
        if self.kind == "death":
            yield re.compile(rf"^{name} (?:\(born [^();]{{4,70}}?[–—;] ?died|"
                             rf"was born [^();]{{4,70}}? and died|sinh [^();]{{4,70}}? và (?:mất|qua đời)) {_DATE}")


@dataclass(frozen=True)
class YearRequest:
    op: str
    events: tuple[_Event, _Event]

    @property
    def queries(self):
        return tuple(event.query for event in self.events)

    def resolve(self, sources):
        """Return an independent (year, citation) or None for each unambiguous operand."""
        evidence = [{}, {}]
        patterns = [tuple(event.patterns()) for event in self.events]
        current = date.today().year
        seen = {}
        for row in sources:
            if not isinstance(row, dict):
                continue
            n, passage = row.get("n"), row.get("passage")
            if type(n) is not int or n <= 0 or not isinstance(passage, str) or len(passage) > 4096:
                continue
            if seen.setdefault(n, passage) != passage:
                return None, None
            if _UNSAFE.search(passage):
                continue
            if re.search(r"\b(?:false|incorrect|correction|retracted|đính chính|sai sự thật)\b", passage, re.I):
                continue
            passage = re.sub(rf"\b({_MONTH})\. (?=\d)", r"\1 ", _clean(passage), flags=re.I)
            for part in _SEPARATORS.split(passage):
                sentence = normalize(part)
                if _UNCERTAIN.search(sentence):
                    continue
                clauses = re.split(r"; +|(?<=\d),? (?:and|while|và|còn) ", sentence)
                for clause in (sentence, *clauses[1:]):
                    for candidates, forms in zip(evidence, patterns):
                        for form in forms:
                            if match := form.match(clause):
                                year = int(match[1])
                                if year <= current:
                                    candidates.setdefault(year, (year, n))
        return tuple(next(iter(items.values())) if len(items) == 1 else None for items in evidence)


def _clean(text):
    return unicodedata.normalize("NFC", text).replace("’", "'").replace("“", '"').replace("”", '"')


def _proper(name):
    # Preserve the entire proper name. Never match just a surname, a partial
    # model identifier, or the unqualified base name of a specific edition.
    name = re.sub(r"^(?:the |họa sĩ |nhạc sĩ |nhà văn )", "", name)
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1]
    display = re.sub(r"^(?:first section of(?: the)?|đường hầm|cầu|nhà ga|nhà hát|tàu|tháp|sách|tác phẩm|"
                     r"vệ tinh|đoàn|mô-đun|sao|xe) ", "", name)
    words = display.split()
    if not (2 <= len(name) <= 76 and 1 <= len(words) <= 9):
        return
    if re.search(r"\b(?:and|or|from|to|và|hoặc|trừ|sau|trước|năm|year|it|its|this|that|my|our)\b", name, re.I):
        return
    if not re.fullmatch(r"[\w' -]+(?:\+\+)?", name) or not any(c.isupper() for c in name):
        return
    for i, word in enumerate(words):
        if i and word in {"of", "the", "de", "da", "du", "del", "van", "von", "la", "le"}:
            continue
        if i == 1 and len(words) == 2 and words[0] in {"La", "Le", "Il"} and word.isalpha():
            continue
        if not (word[0].isupper() or word[0].isdigit() or word[1:2].isupper()):
            return
    return name


def _named(name, kind, vi, target=""):
    subject = _proper(name)
    if subject and (not target or _proper(target)):
        return _Event(subject, kind, vi, target)


def _noun(text):
    text = re.sub(r"^(?:the |năm |year (?:of )?(?:the )?)", "", text, flags=re.I)
    text = re.sub(r" years?$", "", text, flags=re.I)
    for kind, (vi, _) in _EVENTS.items():
        if re.fullmatch(rf"(?:{kind}|{vi})", text, re.I):
            return kind


def _event(text, vi):
    text = re.sub(r"^(?:that of |the |when )", "", text, flags=re.I)
    text = re.sub(r"^(?:year (?:of )?(?:the )?|năm )", "", text, flags=re.I)
    text = re.sub(r" years?$", "", text, flags=re.I)
    for kind, (_, verb) in _TARGETS.items():
        if match := re.fullmatch(rf"(.+?) (?:{verb}) (.+)", text, re.I):
            return _named(match[1], kind, vi, match[2])
    for kind, (noun, verb) in _EVENTS.items():
        prefix = kind + r"(?: years?)? of |" + noun + r" (?:của )?"
        if kind == "opening":
            prefix += "|opening (?:the )?"
        if match := re.fullmatch(rf"(?:{prefix})(.+)", text, re.I):
            if found := _named(match[1], kind, vi):
                return found
        if match := re.fullmatch(rf"(.+?)(?:'s {kind}| (?:{verb}))", text, re.I):
            return _named(match[1], kind, vi)


def _pair(left, right, vi, shared=True):
    first, second = _event(left, vi), _event(right, vi)
    if first and second:
        return first, second
    if second and (kind := _noun(left)):
        return _named(second.name, kind, vi), second
    if first and (kind := _noun(right)):
        return first, _named(first.name, kind, vi)
    if not shared:
        return None, None
    # Shared event, as in "the opening years of A and B".
    left = re.sub(r"^(?:the |năm )", "", left, flags=re.I)
    if not vi:
        for kind in _TARGETS:
            noun = kind.split()[0]
            if match := re.fullmatch(rf"(.+?)'s (?:{noun} years for|{noun}s {kind.split()[1]}) (.+)", left, re.I):
                return _named(match[1], kind, False, match[2]), _named(match[1], kind, False, right)
    for kind, (noun, verb) in _EVENTS.items():
        if match := re.fullmatch(rf"(?:{kind}(?: years?|s)? of |(?:{noun}) (?:của )?)(.+)", left, re.I):
            return _names(match[1], right, kind, vi)
        if match := re.fullmatch(rf"(.+?) (?:were )?(?:{verb})", right, re.I):
            return _names(re.sub(r"^years ", "", left, flags=re.I), match[1], kind, vi)
    return None, None


def _names(left, right, kind, vi):
    # Carry the explicit common head noun to both names, preserving the qualifier.
    if m := re.fullmatch(r"(.+?) (bridge|canal|station|(?:space )?telescope|museum|tower|airport)s", right):
        left, right = left + " " + m[2].title(), m[1] + " " + m[2].title()
    return _named(left, kind, vi), _named(right, kind, vi)


def _request(op, pair):
    a, b = pair
    if a and b and normalize(a.query) != normalize(b.query):
        return YearRequest(op, (a, b))


def bind(question: str) -> YearRequest | None:
    """Parse an explicit year operation, never a date duration or two unrelated lookups."""
    if not isinstance(question, str) or len(question) > 360 or _UNSAFE.search(question):
        return
    text = " ".join(_clean(question).split()).rstrip(".?!")
    text = re.sub(r"\bxuất bản đầu tiên\b", "xuất bản lần đầu", text, flags=re.I)
    if not re.search(r"\b(?:years?|năm)\b", text, re.I):
        return
    text = re.sub(r"^[Ff]or (?:a|an|two) [\w '’-]{1,44} (?:timeline|crossings), ", "", text)
    text = re.sub(r"[.?] (?:chỉ (?:dùng|xét) năm dương lịch|không điều chỉnh theo ngày sinh nhật)$", "", text, flags=re.I)
    if match := re.fullmatch(r"subtract (.+?) from (.+)", text, re.I):
        return _request("-", _pair(match[2], match[1], False, shared=False))
    if match := re.fullmatch(r"(?:hãy )?(?:lấy )?năm (.+?) trừ năm (.+)", text, re.I):
        return _request("-", _pair(match[1], match[2], True, shared=False))
    if match := re.fullmatch(r"(?:hãy )?tính (hiệu|hiệu dương|chênh lệch|khoảng cách)(?: theo năm dương lịch)? "
                             r"giữa (.+?) và (.+)", text, re.I):
        return _request("-" if match[1].lower() == "hiệu" else "gap", _pair(match[2], match[3], True))
    if match := re.fullmatch(r"(.+?) sau năm (.+?) bao nhiêu năm", text, re.I):
        return _request("-", _pair(match[1], match[2], True, shared=False))
    if match := re.fullmatch(r"(.+?) và (.+?) cách nhau bao nhiêu năm(?: dương lịch)?", text, re.I):
        return _request("gap", _pair(match[1], match[2], True))
    # Require an actual difference question after a lookup or comparison.
    patterns = (
        r"(?:(?:find|calculate|compute|what is) (?:the )?)?(?:(?:calendar[- ])?year )?(?:difference|gap|interval)"
        r"(?: in (?:calendar )?years)? between (.+?) and (.+)",
        r"(?:calculate )?how many (?:calendar )?years (?:passed )?between (.+?) and (.+)",
        r"how (?:many (?:calendar )?years|far) apart (?:are|were) (.+?) and (.+)",
        r"how many (?:calendar )?years separate(?:d)? (.+?) and (.+)",
        r"(?:find|compare) (.+?) (?:and|with) (.+?)\. (?:how far apart (?:were|are) (?:they|the first flights)"
        r"(?:,? (?:measuring )?(?:by|in) calendar years?)?|give the (?:positive (?:year )?(?:gap|difference)|"
        r"calendar-year interval|later year minus the earlier year))",
    )
    for pattern in patterns:
        if match := re.fullmatch(pattern, text, re.I):
            return _request("gap", _pair(match[1], match[2], False))
    if match := re.fullmatch(r"how many (?:calendar )?years apart did (?:the )?(?:original )?(.+?) and (.+?) "
                             r"open(?: (?:to|for) (passengers|navigation))?(?:\? use their initial openings, not expansions)?",
                             text, re.I):
        kind = "opening" + (" to " + match[3].casefold() if match[3] else "")
        return _request("gap", _names(match[1], match[2], kind, False))
