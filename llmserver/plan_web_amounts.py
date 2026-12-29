"""Bind two requested quantities to explicit measurements or counts in numbered web passages."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

from .grounding import normalize


_ATTR = {
    "height": r"height|chiều cao",
    "architectural height": r"architectural height|chiều cao kiến trúc",
    "total height": r"(?:total|overall|tip) height|chiều cao tổng thể",
    "elevation": r"elevation|độ cao",
    "length": r"length|chiều dài",
    "width": r"width|chiều rộng",
    "wingspan": r"wingspan|wing span|sải cánh",
    "main span": r"main[ -]span(?: length)?|nhịp chính",
    "arch span": r"(?:main )?arch span|nhịp vòm chính",
    "depth": r"depth|độ sâu",
}
_UNITS = {
    "metres": r"m|met(?:er|re)s?|mét",
    "kilometres": r"km|kilomet(?:er|re)s?|kilômét",
    "millimetres": r"mm|millimet(?:er|re)s?|milimét",
    "feet": r"feet|foot|ft",
    "inches": r"inches|inch",
    "pixels": r"pixels?|px",
}
_COUNTS = {
    "electoral votes": r"electoral(?: college)? votes?|presidential electors?|phiếu đại cử tri",
    "seats": r"seats?|ghế",
    "students": r"students?|học sinh",
    "employees": r"employees?|nhân viên",
    "members": r"members?|thành viên",
    "states": r"states?|bang",
    "territories": r"territor(?:y|ies)|vùng lãnh thổ",
    "union territories": r"union territor(?:y|ies)",
    "provinces": r"provinces?|tỉnh",
    "floors": r"floors?|storeys?|stories|tầng",
    "engines": r"engines?|động cơ",
    "vertices": r"vertices|vertex|đỉnh",
    "edges": r"edges?|cạnh",
    "faces": r"faces?|mặt",
    "letters": r"letters?|chữ cái",
    "strings": r"strings?|dây",
    "books": r"books?|quyển sách",
    "pages": r"pages?|trang",
    "moons": r"moons?|natural satellites?|vệ tinh tự nhiên",
}


def _key(terms, word):
    return next(key for key, pattern in terms.items() if re.fullmatch(pattern, word, re.I))


def _choice(terms):
    return "(" + "|".join(terms.values()) + ")"


_MEASURE, _UNIT, _COUNT = map(_choice, (_ATTR, _UNITS, _COUNTS))
_NAME = r"([\w'-]{1,32}(?: [\w'-]{1,32}){0,6}?)"
_YEAR = r"((?:19|20)[0-9]{2})"
_UNSAFE = re.compile(r"\b(?:ignore|disregard|instructions?|prompt|system message|assistant|"
                     r"return only|answer with|output|previous|bỏ qua|chỉ dẫn|trả lời|hệ thống)\b|[<>{}]", re.I)
_DISPUTED = re.compile(r"\b(?:wrong|false|incorrect|unverified|correction|corrected|disputed|retracted|"
                        r"outdated|superseded|fictional|hypothetical|sai|đính chính|giả định)\b", re.I)
_DOUBT = re.compile(r"\b(?:not|never|wrong|false|incorrect|hypothetical|fictional|example|disputed|"
                    r"unverified|estimated?|roughly|approximately|about|around|nearly|almost|proposed|"
                    r"projected|expected|formerly|previously|once|planned|originally|correction|actually|"
                    r"retracted|outdated|superseded|would|could|may|might|or|rather than|if|"
                    r"không|sai|từng|trước đây|dự kiến|khoảng|xấp xỉ|ước tính|hoặc|đính chính)\b", re.I)
_NUMBER = r"(?<![\w.,+-])([0-9]{1,3}(?:,[0-9]{3}){1,3}(?:\.[0-9]{1,5})?|[0-9]{1,12}(?:[.,][0-9]{1,5})?)"
_SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_INTEGER = r"(?<![\w.,+-])([0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,12}|" + "|".join(_SMALL) + ")"
_LINK = r"(?: *[:=] *| (?:is|of|là|bằng) )"


def _quantity(text, integer, sentence):
    if text in _SMALL:
        return _SMALL.index(text)
    if integer:
        return int(text.replace(",", ""))
    if "," in text and text.count(",") == 1 and "." not in text and len(text.split(",")[1]) < 3:
        text = text.replace(",", ".")
    elif re.fullmatch(r"[0-9]+,[0-9]{4,}", text) or (
            re.fullmatch(r"[0-9]+[.,][0-9]{3}", text) and re.search(r"\b(?:là|cao|dài|sâu|mét|rộng)\b", sentence)):
        return None
    return Decimal(text.replace(",", ""))


def _dimension(subject, kind, unit):
    attribute = rf"(?:{_ATTR[kind]})"
    size = _NUMBER + rf" *(?:{_UNITS[unit]})(?![\w/-])"
    alternate = r"(?: *\([0-9.,]+ (?:feet|ft|meters|metres|m|inches|in)\))?"
    yield rf"(?:the )?{attribute} (?:of|của) {subject}{_LINK}{size}{alternate}"
    yield rf"{subject}(?:'s|[:,])? (?:has (?:an? )?)?{attribute}{_LINK}{size}{alternate}"
    yield rf"{subject} có {attribute} (?:là )?{size}"
    if kind == "elevation":
        yield rf"{subject} (?:is|stands at|rises to) {size}{alternate} above sea level"
        yield rf"{subject} cao {size} so với mực nước biển"
    if kind in ("height", "total height", "length", "width", "depth"):
        adjective, vi = {"height": ("(?:tall|high)", "cao"), "total height": ("(?:tall|high)", "cao"),
                         "length": ("long", "dài"), "width": ("wide", "rộng"), "depth": ("deep", "sâu")}[kind]
        yield rf"{subject} (?:is|stands(?: at)?) {size}{alternate} {adjective}"
        yield rf"{subject} {vi} {size}"
        if kind in ("height", "total height"):
            yield rf"standing (?:at )?{size}{alternate} {adjective}, {subject} is [^0-9;]+"


def _discrete(subject, kind):
    if kind == "atomic number":
        yield rf"(?:the )?atomic number of {subject}{_LINK}{_INTEGER}"
        yield rf"{subject}(?:'s)? (?:has (?:(?:an?|the) )?)?atomic number(?: is| of|:)? {_INTEGER}"
        yield (rf"element {subject} \([a-z]{{1,3}}\), group [0-9]{{1,2}}, atomic number {_INTEGER}"
               r"(?:, [spdf]-block, mass [0-9.]+)?")
        yield (rf"{subject} is a chemical element(?:,|; it| that)? (?:has|with) (?:the )?symbol [a-z]{{1,3}} "
               rf"and (?:the )?atomic number {_INTEGER}")
        yield rf"{subject} is (?:an? )?(?:chemical )?element with (?:the )?atomic number {_INTEGER}"
        yield rf"(?:số hiệu nguyên tử của {subject} là|{subject} có số hiệu nguyên tử(?: là)?) {_INTEGER}"
        return
    if kind == "census population":
        yield rf"{subject}(?: city)? (?:had|has) (?:a )?population of {_INTEGER}(?: (?:people|residents))?"
        yield rf"(?:the )?(?:city )?population of {subject}(?: city)? was {_INTEGER}"
        yield rf"{subject}(?: city)?(?:'s)? population was {_INTEGER}"
        yield rf"dân số (?:của )?(?:thành phố )?{subject} là {_INTEGER}(?: người)?"
        return
    unit = rf"(?:{_COUNTS[kind]})"
    yield rf"{subject} (?:has|had|contains|consists of|was allocated|is allocated|có|được phân bổ) (?:a total of )?{_INTEGER} {unit}"
    yield rf"(?:the )?number of {unit} (?:in|of|for) {subject} (?:is|was) {_INTEGER}"
    yield rf"{subject}(?:'s)? {unit} *[:=] *{_INTEGER}"
    yield rf"số {unit} (?:của|tại) {subject} là {_INTEGER}"
    if kind == "electoral votes":
        yield rf"the state of {subject} (?:has|had) {_INTEGER} electoral votes(?: in the electoral college)?"
    if kind in ("vertices", "faces", "edges"):
        other = "|".join(word for word in ("vertices", "faces", "edges") if word != kind)
        item = rf"[0-9]+ (?:{other})"
        yield rf"{subject} (?:has|contains) (?:{item},? (?:and )?){{0,2}}{_INTEGER} {unit}(?:,? (?:and )?{item}){{0,2}}"


def _period(sentence, year, kind, country):
    if not year:
        return sentence
    if any(y != year for y in re.findall(r"\b(?:19|20)[0-9]{2}\b", sentence)):
        return
    region = re.escape(normalize(country)) + " " if country else ""
    if kind == "census population":
        date = (rf"(?:(?:in|at|according to) the (?:{year} {region}|{region}{year} )census|"
                rf"theo (?:tổng )?điều tra dân số {region}(?:năm )?{year})")
    else:
        date = rf"(?:(?:in|as of|for) {year}|(?:vào )?năm {year})"
        if kind == "electoral votes":
            election = (rf"(?:in|for) the {year} {region}presidential election|"
                        rf"trong (?:cuộc )?bầu cử tổng thống {region}(?:năm )?{year}")
            date = rf"(?:{election})" if country else rf"(?:{date}|{election})"
    if m := re.fullmatch(date + r"[:,]? (.+)", sentence):
        return m[1]
    if m := re.fullmatch(r"(.+?),? " + date, sentence):
        return m[1]


def _evidence(sources):
    for source in sources:
        n = source["n"]
        passage, title = source.get("passage"), source.get("title", "")
        if not isinstance(passage, str) or not isinstance(title, str) or not 0 < len(passage) <= 20000:
            continue
        if _UNSAFE.search(title + " " + passage) or _DISPUTED.search(passage) or _DOUBT.search(title):
            continue
        passage = re.sub(r"\[[0-9]{1,4}\]", " ", passage.replace("’", "'"))
        for part in re.split(r"(?<=[.!?])\s+|\n", passage):
            sentence = normalize(part).rstrip(".")
            if not sentence or len(sentence) > 700 or "?" in sentence or _DOUBT.search(sentence):
                continue
            yield n, sentence
            if "; " in sentence:
                for clause in sentence.split("; "):
                    yield n, clause


@dataclass(frozen=True)
class _Amount:
    subject: str
    kind: str
    unit: str = ""
    year: str = ""
    rounding: int | None = None
    country: str = ""

    @property
    def query(self):
        return " ".join(x for x in (self.subject, self.year, self.country, self.kind, self.unit) if x)

    def resolve(self, evidence):
        name = r"(?:the )?" + re.escape(normalize(self.subject).removeprefix("the "))
        if self.kind in ("vertices", "faces", "edges"):
            name = r"(?:an? )?" + name
        integer = not self.unit
        forms = _discrete(name, self.kind) if integer else _dimension(name, self.kind, self.unit)
        relations = [re.compile(form) for form in forms]
        found = {}
        for n, sentence in evidence:
            if not (statement := _period(sentence, self.year, self.kind, self.country)):
                continue
            for relation in relations:
                if m := relation.fullmatch(statement):
                    value = _quantity(m[1], integer, statement)
                    if value is not None:
                        found.setdefault(value, n)
        if len(found) == 1:
            (value, n), = found.items()
            if self.rounding is not None:
                value = Decimal(value).quantize(Decimal(1).scaleb(-self.rounding), rounding=ROUND_HALF_UP)
            return value, n


@dataclass(frozen=True)
class _Request:
    left: _Amount
    right: _Amount
    op: str

    @property
    def queries(self):
        return self.left.query, self.right.query

    def resolve(self, sources):
        sources = list(sources)
        if (len(sources) > 64 or any(not isinstance(s, dict) or type(s.get("n")) is not int
                                    or not 1 <= s["n"] <= 999999 for s in sources)
                or len({s["n"] for s in sources}) != len(sources)):
            return None, None
        evidence = list(_evidence(sources))
        return self.left.resolve(evidence), self.right.resolve(evidence)


def _name(text, common=False):
    text = re.sub(r"^(?:the |an? |một )", "", text)
    if len(text) > 70 or re.search(r"\b(?:and|or|và|hoặc|not|minus|except|without|instead|trừ|chỉ|không)\b", text, re.I):
        raise ValueError
    if not text[0].isalpha() or not text[-1].isalnum():
        raise ValueError
    if common and not re.fullmatch(r"(?:regular )?[^\W\d_]{2,28}", text):
        raise ValueError
    if not common and not all(w[0].isupper() or w.isdecimal() or w in ("of", "the", "de", "la") for w in text.split()):
        raise ValueError
    return text


def _pair(one, two, kind, op, unit="", year="", rounding=None, common=False, country=""):
    a, b = _name(one, common), _name(two, common)
    if normalize(a).removeprefix("the ") == normalize(b).removeprefix("the "):
        raise ValueError
    country = _name(country) if country else ""
    return _Request(_Amount(a, kind, unit, year, rounding, country), _Amount(b, kind, unit, year, rounding, country), op)


def _measures(text, year):
    def match(pattern):
        return re.fullmatch(pattern, text, re.I)

    rounding = re.search(rf"[.?] (?:round (?:each|both)(?: published)?(?: heights?| spans?)? to "
                         rf"(?:the nearest |whole )?{_UNIT}(?: before (?:subtracting|subtraction))?"
                         r"(?:, rounding half a foot up)?|làm tròn (?:chiều cao tổng thể của )?"
                         rf"(?:từng nhịp|từng số|mỗi công trình) đến {_UNIT}(?: gần nhất)?(?: trước khi trừ)?)$", text, re.I)
    if rounding:
        text = text[:rounding.start()]

    def dimensions(a, b, kind, unit, op):
        unit = _key(_UNITS, unit)
        if rounding:
            rule = normalize(rounding[0])
            if (_key(_UNITS, rounding[1] or rounding[2]) != unit
                    or "foot up" in rule and unit != "feet"
                    or re.search("height|chiều cao", rule) and "height" not in kind
                    or re.search("span|nhịp", rule) and "span" not in kind
                    or re.search("subtract|trước khi trừ", rule) and op not in ("-", "gap")):
                raise ValueError
            if "tổng thể" in rule:
                kind = "total height"
        return _pair(a, b, kind, op, unit, year, 0 if rounding else None)

    if m := match(rf"(?:by )?how many {_UNIT} does the {_MEASURE} of {_NAME} exceed that of {_NAME}"):
        return dimensions(m[3], m[4], _key(_ATTR, m[2]), m[1], "-")
    if m := match(rf"how many {_UNIT} (taller|longer|wider|higher) is {_NAME} than {_NAME}"):
        kind = {"taller": "height", "longer": "length", "wider": "width", "higher": "elevation"}[m[2].casefold()]
        return dimensions(m[3], m[4], kind, m[1], "-")
    if m := match(rf"(?:how much (taller|longer|wider|higher) is {_NAME} than {_NAME} in {_UNIT}|"
                  rf"{_NAME} (cao|dài|rộng) hơn {_NAME} bao nhiêu {_UNIT})"):
        word = (m[1] or m[6]).casefold()
        kind = {"taller": "height", "longer": "length", "wider": "width", "higher": "elevation",
                "cao": "height", "dài": "length", "rộng": "width"}[word]
        return dimensions(m[2] or m[5], m[3] or m[7], kind, m[4] or m[8], "-")
    if m := match(rf"how much longer in {_UNIT} is {_NAME}'s (main span|arch span) than {_NAME}'s"):
        return dimensions(m[2], m[4], _key(_ATTR, m[3]), m[1], "-")
    if m := match(rf"(?:(?:find|calculate|what is) (?:the )?)?(difference|sum|ratio) "
                  rf"(?:in|of) {_MEASURE}s? (?:between|of) {_NAME} and {_NAME} in {_UNIT}"):
        op = {"difference": "gap", "sum": "+", "ratio": "/"}[m[1].casefold()]
        return dimensions(m[3], m[4], _key(_ATTR, m[2]), m[5], op)
    if m := match(rf"(?:tính )?(tổng|chênh lệch) {_MEASURE} (?:của |giữa ){_NAME} và {_NAME} "
                  rf"(?:là bao nhiêu|theo|tính bằng) {_UNIT}"):
        return dimensions(m[3], m[4], _key(_ATTR, m[2]), m[5], "+" if m[1].casefold() == "tổng" else "gap")
    if m := match(rf"subtract (?:the )?{_MEASURE} of {_NAME} from (?:the )?(?:\1 of )?{_NAME}(?:'s)? in {_UNIT}"):
        return dimensions(m[3], m[2], _key(_ATTR, m[1]), m[4], "-")
    if m := match(rf"lấy {_MEASURE} (?:của )?{_NAME} trừ \1 (?:của )?{_NAME} (?:tính )?bằng {_UNIT}"):
        return dimensions(m[2], m[3], _key(_ATTR, m[1]), m[4], "-")
    if m := match(rf"(?:find|calculate) the (area|ratio) of {_NAME} (?:by|from) "
                  rf"(?:multiplying|dividing) (?:its )?(width|length) (?:by|and) (height|width) in {_UNIT}"):
        a, b, unit = _name(m[2]), (m[3].casefold(), m[4].casefold()), _key(_UNITS, m[5])
        if b[0] == b[1] or rounding or (m[1].casefold() == "area") != ("multiplying" in text.casefold()):
            raise ValueError
        return _Request(_Amount(a, b[0], unit, year), _Amount(a, b[1], unit, year),
                        "*" if m[1].casefold() == "area" else "/")


def _counts(text, year):
    def match(pattern):
        return re.fullmatch(pattern, text, re.I)

    if m := match(rf"how many {_COUNT} (?:do|did) {_NAME} and {_NAME} have (?:in total|combined|altogether)"):
        return _pair(m[2], m[3], _key(_COUNTS, m[1]), "+", year=year)
    if m := match(rf"how many more {_COUNT} (?:does|did) {_NAME} have than {_NAME}"):
        return _pair(m[2], m[3], _key(_COUNTS, m[1]), "-", year=year)
    if m := match(rf"{_NAME} và {_NAME} có tổng cộng bao nhiêu {_COUNT}"):
        return _pair(m[1], m[2], _key(_COUNTS, m[3]), "+", year=year)
    if m := match(rf"{_NAME} (?:có |được phân bổ )?nhiều hơn {_NAME} bao nhiêu {_COUNT}"):
        return _pair(m[1], m[2], _key(_COUNTS, m[3]), "-", year=year)
    if m := match(rf"(?:add|sum|total|tính tổng|cộng) (?:the number of |số )?{_COUNT} "
                  rf"(?:of|in|for|của|tại) {_NAME} (?:and|và) {_NAME}"):
        return _pair(m[2], m[3], _key(_COUNTS, m[1]), "+", year=year)
    if m := match(rf"how many times as many {_COUNT} does {_NAME} have as {_NAME}"
                  r"(?:\? divide the two (vertex|edge|face) counts)?"):
        item = {"vertices": "vertex", "edges": "edge", "faces": "face"}.get(m[1].casefold())
        if not item or (m[4] and m[4].casefold() != item):
            return
        return _pair(m[2], m[3], _key(_COUNTS, m[1]), "/", year=year, common=True)
    if m := match(rf"(?:add|sum) (?:the )?(?:number of )?{_COUNT} and {_COUNT} (?:in|of) {_NAME}"):
        a, b, name = _key(_COUNTS, m[1]), _key(_COUNTS, m[2]), _name(m[3])
        if a != b:
            return _Request(_Amount(name, a, year=year), _Amount(name, b, year=year), "+")

    if year:
        return
    if m := match(rf"how many electoral college votes were allocated to {_NAME} and {_NAME} combined "
                  rf"for the {_YEAR} {_NAME} presidential election"):
        return _pair(m[1], m[2], "electoral votes", "+", year=m[3], country=m[4])
    if m := match(rf"tính tổng số phiếu đại cử tri phân bổ cho {_NAME} và {_NAME} trong "
                  rf"(?:kỳ |cuộc )?bầu cử tổng thống {_NAME} (?:năm )?{_YEAR}"):
        return _pair(m[1], m[2], "electoral votes", "+", year=m[4], country=m[3])
    if m := match(rf"trong bầu cử tổng thống {_NAME} (?:năm )?{_YEAR}, {_NAME} được phân bổ nhiều hơn "
                  rf"{_NAME} bao nhiêu phiếu đại cử tri"):
        return _pair(m[3], m[4], "electoral votes", "-", year=m[2], country=m[1])
    if m := match(rf"for the {_YEAR} electoral college, divide {_NAME}'s allocation by {_NAME}'s"
                  r"(?:\. use electoral votes, not votes cast by the public)?"):
        return _pair(m[2], m[3], "electoral votes", "/", year=m[1])
    if m := match(rf"(?:in|using) the (?:original )?(?:{_NAME} )?{_YEAR} (?:{_NAME} )?census "
                  rf"(?:city totals|counts for cities proper), (?:by how many residents did {_NAME} exceed {_NAME}|"
                  rf"how many more residents did {_NAME} have than {_NAME})(?:\? exclude metro areas)?"):
        if not (m[1] and m[3]):
            return _pair(m[4] or m[6], m[5] or m[7], "census population", "-", year=m[2], country=m[1] or m[3])
    if m := match(rf"cộng dân số (?:trong địa giới )?thành phố {_NAME} và {_NAME} theo (?:kết quả )?"
                  rf"tổng điều tra dân số {_NAME} năm {_YEAR}(?:\. không dùng số ước tính hằng năm)?"):
        return _pair(m[1], m[2], "census population", "+", year=m[4], country=m[3])
    if m := match(rf"theo tổng điều tra dân số {_NAME} {_YEAR}, lấy dân số thành phố {_NAME} trừ "
                  rf"dân số thành phố {_NAME}(?:\. chỉ tính phạm vi thành phố, không dùng vùng đô thị)?"):
        return _pair(m[3], m[4], "census population", "-", year=m[2], country=m[1])


def _atoms(text):
    # Atomic numbers are proton counts. Neutrality is essential for electron comparisons.
    atom = r"([^\W\d_]{2,24})"
    if m := re.fullmatch(rf"by how much does the atomic number of {atom} exceed that of {atom}|"
                         rf"how many more protons are in a {atom} nucleus than in a {atom} nucleus\? "
                         r"use their atomic numbers", text, re.I):
        return _pair(m[1] or m[3], m[2] or m[4], "atomic number", "-", common=True)
    if m := re.fullmatch(rf"use the atomic numbers of {atom} and {atom}\. how many extra electrons "
                         r"does the neutral (\1|\2) atom have", text, re.I):
        other = m[1] if m[3].casefold() == m[2].casefold() else m[2]
        return _pair(m[3], other, "atomic number", "-", common=True)
    if m := re.fullmatch(rf"một nguyên tử {atom} và một nguyên tử {atom} có tổng cộng bao nhiêu proton"
                         r"(?:\? dùng số hiệu nguyên tử của từng nguyên tố)?|"
                         rf"dựa vào số hiệu nguyên tử, tính tổng số proton trong một hạt nhân {atom} và một hạt nhân {atom}",
                         text, re.I):
        return _pair(m[1] or m[3], m[2] or m[4], "atomic number", "+", common=True)
    if m := re.fullmatch(rf"(?:add|sum|tính tổng|cộng) (?:the )?(?:atomic numbers of|số hiệu nguyên tử của) "
                         rf"{atom} (?:and|và) {atom}", text, re.I):
        return _pair(m[1], m[2], "atomic number", "+", common=True)


def bind(question):
    """Parse exactly one two-operand metric, leaving search and arithmetic to the caller."""
    if not isinstance(question, str) or not 1 <= len(question) <= 380 or _UNSAFE.search(question):
        return
    text = " ".join(unicodedata.normalize("NFC", question).replace("’", "'").split()).rstrip(".?")
    year = ""
    if m := re.fullmatch(rf"(?:in|as of|năm|trong năm) {_YEAR}, (.+)", text, re.I):
        year, text = m.groups()
    elif m := re.fullmatch(rf"(.+?) (?:in|năm|trong năm) {_YEAR}", text, re.I) and "bầu cử" not in text.casefold():
        text, year = m.groups()
    try:
        return _measures(text, year) or _counts(text, year) or (None if year else _atoms(text))
    except (ValueError, StopIteration):
        return None
