"""Fully bind an explicit request to export a subset of a worksheet.

Consume the whole request, including every comparison and connector. Match folded
words at the original offsets so that data, column names and tab names stay literal.
"""
from calendar import monthrange
import re
import unicodedata

from office_tools import _dates
from . import office_comparisons
from .office_excel_language import fold
from .office_intent import LITERAL


_LABEL = r"(?:·+|[\w-]+)"
_NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d+)?"
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "(?:" + "|".join(_MONTHS) + ")"
_DATE = rf"(?:\d{{4}}-\d\d-\d\d|\d{{1,2}}/\d{{1,2}}/\d{{4}}|\d{{1,2}} {_MONTH} \d{{4}})"
_VALUE = rf"(?:{_DATE}|{_NUMBER}|{_LABEL})"
# An output name must be attached to an output clause. Do not consume input filenames.
_FILENAME = re.compile(r"(?<![\w.])[\w-]+\.xlsx\b")
_FILE = (r"(?:(?:a|an|one|the|mot|their own) )?(?:(?:new|separate|different|another|second|fresh|filtered|standalone) ){0,2}"
         r"(?:(?:excel |\.?xlsx )?(?:file|workbook|spreadsheet|copy)|(?:tep|file|ban sao|ban|so tinh|bang tinh)"
         r"(?: (?:excel|\.?xlsx))?|excel|\.?xlsx|@)(?: \(\.?xlsx\)| in xlsx format)?(?: (?:moi|rieng|khac|thu hai)){0,2}"
         r"(?:(?: (?:called|named|as|ten|co ten la)|,)? @)?")
_CUE = re.compile(r"\b(?:export|save|send back|write|put|extract|give|get|filter|keep|copy|select|split|pull|create|make|generate|"
                  r"need|want|like|xuat|luu|loc|tach|trich|cho|chon|tao|lay|can|muon|xin|chep)\b")
_START = re.compile(
    r"(?:(?:please|can you|could you|would you|please help me|ban|hay|vui long|co the|nho ban|only|chi) ){0,3}"
    r"(export|save|write|put|extract|copy|select|split out|pull|send back|filter(?: and (?:save|export))?|keep|create|generate|"
    r"make|give me|get me|(?:can|could) i (?:get|have)|(?:i|we) (?:need|want|would like)|i['’]d like|"
    r"xuat|luu|loc|tach|trich(?: xuat)?|tao|lay|chep|chon|cho (?:toi|minh)(?: xin)?|(?:toi|minh) (?:muon|can|xin)) "
    r"(?:(?:me|for me|giup (?:toi|minh)|cho (?:toi|minh)|rieng|ra|thanh|sang|them|het|co|dung) ){0,3}")
_FILE_FIRST = re.compile(rf"{_FILE} (?:with|containing|that contains|that includes|of|for|including|"
                         r"(?:chi )?(?:gom|co|chua|lay|giu lai|bao gom|cho|liet ke|tu ket qua loc)) ")
_FILE_LAST = re.compile(
    r"[,.;]? (?:(?:and then |then |and |roi |va |sau do )?(?:save|export|copy|put|xuat|luu|ghi|tach|tao|gop) "
    r"(?:(?:cho (?:minh|toi)|(?:the |those )?(?:matches|matching (?:rows|records)|filtered rows|rows|results?|it|them)|"
    r"(?:cac |nhung )?(?:dong|hang|ket qua|ban ghi|chuyen|don|lop)(?: (?:do|phu hop|nay|dat ca hai dieu kien))?) )?"
    r"(?:(?:separately|rieng) )?)?"
    rf"(?:(?:in|as|to|into|sang|thanh|vao|ra|ra thanh) |(?:use|roi cho (?:minh|toi)) ){_FILE}$")
_END = re.compile(r"[,.;]? (?:please|thanks|giup (?:minh|toi)(?: nhe)?|nhe|nha|duoc khong|for review|de (?:toi|minh) xem lai|"
                  r"(?:include|keep) (?:the headers?|all (?:their |the )?columns)|leaving the source file unchanged|"
                  r"(?:va )?giu (?:lai )?(?:(?:hang )?tieu de|du cot|nguyen (?:file|tep) (?:nguon|goc)))$")
_SHEET = re.compile(
    rf"\b(?:on|in|from|of|tu|trong|o|tren|tai|cua|ben) (?:the )?"
    rf"(?:(?:sheet|worksheet|tab|trang tinh|trang) ({_LABEL})|({_LABEL}) (?:sheet|worksheet|tab))")
_SHORT_TAB = re.compile(rf"\b(?:on|in|from|tu|ben) ({_LABEL})(?= (?:where|with|whose|co|ma|khi|loc)\b|, )")
_ROWS = re.compile(
    r"(?:(?:only|just|all|the|matching|filtered|chi|giu|lay|cac|nhung|tat ca|toan bo) ){0,5}"
    r"(?:upcoming )?"
    rf"(?:({_LABEL}) (?=rows |records |entries ))?"
    r"(?:(?:rows?|records?|entries|items|orders|trips|classes|products|transactions|sales|"
    r"dong|hang|ban ghi|don hang|don|chuyen|lop|san pham|giao dich) )?"
    r"(?:sap mo )?"
    r"(?:(?:where|with|whose|for which|in which|that have|when|ma|co|khi|thoa dieu kien|voi|voi dieu kien|vua co|"
    r"for(?: either)?|handled by|except those with) )?"
    r"(?:so (?:gio|luong|tien) (?:o|trong) )?")
# Dates have words of their own.
_OPS = {op: fold(pattern) for op, pattern in office_comparisons.patterns({
    "gte": "on or after|từ ngày", "lte": "on or before|no later than|muộn nhất(?: là)?|đến hết ngày",
    "gt": "(?:strictly )?after|sau(?: ngày)?", "lt": "before|precedes|trước(?: ngày)?", "eq": "vào ngày"}).items()}
_COLUMN = rf"(?:(?:the )?column |cot )?({_LABEL})(?: column)?"
_RULE = re.compile(rf"{_COLUMN} *(?:{office_comparisons.groups(_OPS)}) *({_VALUE})(?=$| )")
_INTERVAL = re.compile(rf"{_COLUMN} (?:(?:is|falls) )?(?:between|from|tu|trong khoang(?: tu)?) (?:ngay )?({_DATE}|{_NUMBER}) "
                       rf"(?:and|through|to|den|toi) (?:het )?(?:ngay )?({_DATE}|{_NUMBER})"
                       r"(?: (?:inclusive|ke ca hai moc|tinh ca hai dau))?(?=$| )")
_AT_LEAST = re.compile(rf"{_COLUMN} tu (?:ngay )?({_DATE}|{_NUMBER}) tro (?:len|di)(?:, tinh ca ngay do)?(?=$| )")
_CALENDAR = re.compile(rf"{_COLUMN} (?:during|in|trong thang) ({_MONTH}|1[0-2]|0?[1-9]) (?:nam )?([1-9]\d{{3}})(?=$| )")
_SIGN = re.compile(rf"(?:(?:a )?(positive|negative) ({_LABEL})|"
                   rf"{_COLUMN} (?:is )?(positive|negative|zero or lower|duong|am))(?=$| )")
_PAIR = re.compile(rf"({_LABEL}) ({_LABEL})(?=$| )")
_ALT = re.compile(rf"({_LABEL})(?=$| )")
_JOIN = re.compile(r" (and|or|va|hoac|vua co|dong thoi|o|at) ")


def _original(text, match, group):
    value = text[slice(*match.span(group))]
    return value[1:-1] if LITERAL.fullmatch(value) else value


def _predicate(name, operator, literal, token, vi):
    if not name or not literal:
        return
    item = dict(column=name, operator=operator, value=literal)
    if token.startswith("·") or operator == "contains":
        return item if operator in ("eq", "ne", "contains") else None
    if re.fullmatch(_DATE, token):
        if "/" in token and not vi:
            return  # A slash date in an English request can be ambiguous.
        if " " in token:
            day, month, year = token.split()
            item["value"] = f"{year}-{_MONTHS.index(month)+1:02d}-{int(day):02d}"
        else:
            item["value"] = _dates.iso(token, day_first=True)
        item["type"] = "date"
    elif re.fullmatch(_NUMBER, token):
        if operator in ("eq", "ne") and re.match(r"0\d", token):
            return item
        if vi:
            if re.search(r"[.,]\d{3}$", token) or ("," in token and "." in token) or token.count(",") > 1:
                return  # Clarify thousands and mixed decimal conventions.
            item["value"] = token.replace(",", ".")
        elif re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", token):
            item["value"] = token.replace(",", "")
        else:
            return
        item["type"] = "number"
    elif operator not in ("eq", "ne") or token in ("not", "null", "blank", "empty", "missing", "zero", "trong", "rong"):
        return
    return item


def _clause(text, words, vi, pos, implicit, alternative):
    """Return a fully consumed clause and its predicates, with two for an inclusive interval."""
    if match := _CALENDAR.match(words, pos):
        col, year = _original(text, match, 1), int(match[3])
        month = int(match[2]) if match[2].isdigit() else _MONTHS.index(match[2])+1
        return match.end(), [dict(column=col, operator=op, value=f"{year}-{month:02d}-{day:02d}", type="date")
                             for op, day in [("gte", 1), ("lte", monthrange(year, month)[1])]]
    if match := _SIGN.match(words, pos):
        col = _original(text, match, 2 if match[1] else 3)
        sign = match[1] or match[4]
        op = {"positive": "gt", "negative": "lt", "duong": "gt", "am": "lt", "zero or lower": "lte"}[sign]
        return match.end(), [dict(column=col, operator=op, value="0", type="number")]
    if match := _INTERVAL.match(words, pos):
        if bool(re.fullmatch(_DATE, match[2])) != bool(re.fullmatch(_DATE, match[3])):
            return
        pairs = [("gte", 2), ("lte", 3)]
    elif match := _AT_LEAST.match(words, pos):
        pairs = [("gte", 2)]
    elif match := _RULE.match(words, pos):
        op = next(k for k in _OPS if match[k])
        # Without its accents "chưa" (not yet) reads like "chứa" (contains), and the unpaid rows would be the paid ones.
        if op == "contains" and re.search("(?:chưa|chua)", unicodedata.normalize("NFC", text[slice(*match.span(op))]).casefold()):
            return
        pairs = [(op, match.lastindex)]
    elif implicit and (match := _PAIR.match(words, pos)):
        if match[1] in ("if", "when", "unless", "not", "without", "only", "neu", "khong", "dung", "no"):
            return
        pairs = [("eq", 2)]
    elif alternative and (match := _ALT.match(words, pos)):
        # An equality list can reuse its preceding column, e.g. Level = Blue or Green.
        return match.end(), [_predicate(alternative, "eq", _original(text, match, 1), match[1], vi)]
    else:
        return
    column = _original(text, match, 1)
    return match.end(), [_predicate(column, op, _original(text, match, group), match[group], vi)
                         for op, group in pairs]


def predicates(text, vi):
    """Reuse the same complete, typed comparison grammar for inline calculations."""
    if "·" in text:
        return
    words = fold(LITERAL.sub(lambda m: "·"*len(m[0]), text))
    if query := _conditions(text, words, vi, ""):
        query.pop("kind")
        return query


def _conditions(text, words, vi, intro):
    result, logic = [], set()
    implicit = intro.endswith(("for ", "for either ", "handled by "))
    alternative = None
    pos = 0
    while len(result) < 8:
        clause = _clause(text, words, vi, pos, implicit, alternative)
        if not clause:
            return
        end, rules = clause
        if not all(rules):
            return
        if len(rules) == 2:
            logic.add("all")
        result.extend(rules)
        if end == len(words):
            if len(result) > 8 or len(logic) > 1:
                return
            if intro.endswith("except those with "):
                if len(result) != 1 or result[0]["operator"] != "eq":
                    return
                result[0]["operator"] = "ne"
            query = dict(kind="filter", filters=result, match=next(iter(logic), "all"))
            if vi and any(rule.get("type") for rule in result):
                query["vietnamese"] = True
            return query
        if not (join := _JOIN.match(words, end)):
            return
        pos = join.end()
        disjunction = join[1] in ("or", "hoac")
        logic.add("any" if disjunction else "all")
        alternative = result[-1]["column"] if disjunction and result[-1]["operator"] == "eq" else None
        implicit = implicit or join[1] in ("at", "o")


_UNIT_NAMES = {
    "km": ("km", "kilometers", "kilometres"), "minutes": ("min", "minutes"), "phut": ("min", "phut"),
    "hours": ("hours", "hrs"), "gio": ("hours", "hrs", "gio"),
}
_UNITS = re.compile(rf"(?P<n>{_NUMBER}) (?P<unit>{'|'.join(_UNIT_NAMES)})(?=$| (?:inclusive|tinh ca hai dau)$)")
_POST_COLUMN = re.compile(rf"(?: (?:using|in)|\. (?:filter using|loc theo)) ({_LABEL})$")
_NAME_VALUE = re.compile(rf"({_LABEL} {_LABEL}) (?:rows|orders|trips|records|classes) (?:handled|driven|managed) by "
                         rf"({_LABEL} {_LABEL})$")


def _restatement(text, intro):
    """Resolve a trailing column name, explicit definition or redundant calendar qualifier."""
    words = fold(LITERAL.sub(lambda m: "·"*len(m[0]), text))
    if match := _NAME_VALUE.fullmatch(words):
        return _original(text, match, 1) + " and " + _original(text, match, 2), "for "
    # Use an explicit zero-count definition, e.g. 'no bookings, meaning SeatsSold = 0'.
    if match := re.fullmatch(rf"(?:no \w+|chua ai \w+(?: \w+)?), (?:meaning|tuc) ({_LABEL} (?:=|equals|bang) 0)", words):
        return text[match.start(1):], intro
    if match := re.fullmatch(rf"({_LABEL} (?:sau ngay|tu(?: ngay)?) (\d{{1,2}})/\d{{1,2}}/\d{{4}}(?: tro di)?), "
                             r"(khong lay|lay ca) ngay \2", words):
        if (" sau ngay " in match[1]) != (match[3] == "khong lay"):
            return "", intro
        return text[:match.end(1)], intro
    if match := _POST_COLUMN.search(words):
        column = text[slice(*match.span(1))]
        body = words[:match.start()]
        if body.startswith("dated "):
            return column + text[5:match.start()], intro
        if _UNITS.search(body):
            text = column + " " + re.sub(r"^(?:delayed|tre) ", "", body)
            words = fold(text)
    # Never infer a conversion. An explicit unit must agree with the header.
    if unit := _UNITS.search(words):
        if not words.split(" ")[0].endswith(_UNIT_NAMES[unit["unit"]]):
            return "", intro
        text = text[:unit.end("n")] + text[unit.end():]
    return text, intro


def _members(text, words):
    """Treat a list as alternatives only if the exclusion names the same column."""
    listed = re.fullmatch(rf"(?:(?:rows|records|trips|orders|classes|items|entries|transactions) )?(?:on|with|for) ([\w-]+)s ({_LABEL}) (?:and|or) ({_LABEL})(?: together)? "
                          rf"(?:in|into|to) {_FILE}, excluding all other (\1) values", words)
    if listed:
        column = _original(text, listed, 4)
        return _conditions(f"{column} = {_original(text, listed, 2)} or {_original(text, listed, 3)}",
                           f"{listed[4]} = {listed[2]} or {listed[3]}", False, "")


# "in the file" can specify a source. Require explicit output wording instead.
_SOURCE_FILE = re.compile(r"\bin (?:the |this |my )?(?:@|(?:excel )?(?:file|workbook|spreadsheet))(?=[.?! ]|$)")


def parse(question):
    """Require an explicit export or requested output file. A filter alone may be a chat question."""
    if found := _parse(question):
        return found
    # "Everything except the rows where" names the rows that go.
    kept = office_comparisons.leave_out(question, LITERAL.sub(lambda m: "·"*len(m[0]), question))
    if kept and (found := _parse(kept)) and "query" in found[1]:
        found[1]["query"]["exclude"] = True
        return found


def _parse(question):
    if len(question) > 1600 or "·" in question or "@" in question:
        return
    text = question.strip().rstrip(".!?").strip()
    words = fold(LITERAL.sub(lambda m: "·"*len(m[0]), text))
    if not _CUE.search(words) or re.search(r"\b(?:đừng|dừng)\b", LITERAL.sub(" ", text), re.I):
        return
    for _ in range(2):
        if end := _END.search(words):
            words, text = words[:end.start()], text[:end.start()]
    output = {}
    if name := _FILENAME.search(words):
        output["filename"] = text[slice(*name.span())]
        text = text[:name.start()] + "@" + text[name.end():]
        words = words[:name.start()] + "@" + words[name.end():]
    if _SOURCE_FILE.search(words):
        return
    vi = bool(re.search(r"\b(?:xuat|luu|loc|tep|dong|cot|ban ghi|minh|toi|tach|tao|giu lai)\b", words))
    sheet = ""
    if tab := _SHEET.search(words) or _SHORT_TAB.search(words):
        sheet = _original(text, tab, tab.lastindex)
        if not sheet or tab[tab.lastindex] in ("the", "a", "sheet", "tab", "worksheet", "trang", "this", "that"):
            return
        words = (words[:tab.start()] + words[tab.end():].lstrip(", ")).lstrip()
        text = (text[:tab.start()] + text[tab.end():].lstrip(", ")).lstrip()
    front = _START.match(words)
    if not front:
        return
    words, text = words[front.end():], text[front.end():]
    if query := _members(text, words):
        return "data_filter", dict(sheet=sheet, query=query, **output), ()
    if exclusion := re.search(r", bo (?:cac |nhung )?(\w+) khac$", words):
        # Refuse an unrelated exclusion. Require an exact local or bilingual column name.
        label = words.split(" ", 1)[0]
        if exclusion[1] != label and (label, exclusion[1]) not in (
                ("route", "tuyen"), ("region", "vung"), ("class", "lop"), ("group", "nhom")):
            return
        words = words[:exclusion.start()]
    if file := _FILE_FIRST.match(words):
        words, text = words[file.end():], text[file.end():]
    elif file := _FILE_LAST.search(words):
        if (front[1] in ("select", "lay", "chon", "pull", "filter", "loc")
                and not re.search(r"@|\b(?:save|export|xuat|luu|ghi|tach|tao|new|fresh|separate|different|another|moi|rieng|khac)\b", file[0])):
            return
        words = words[:file.start()]
    elif front[1] not in ("export", "save", "filter and export", "filter and save", "xuat", "luu", "trich xuat"):
        return
    if "@" in words:
        return
    rows = _ROWS.match(words)
    if rows[1]:
        if sheet or rows[1] in ("except", "excluding", "exclude", "without", "not", "out", "all", "top", "bottom", "no", "if", "when", "unless"):
            return
        sheet = _original(text, rows, 1)
    condition, intro = _restatement(text[rows.end():len(words)], rows[0])
    masked = fold(LITERAL.sub(lambda m: "·"*len(m[0]), condition))
    if query := _conditions(condition, masked, vi, intro):
        # A future qualifier needs an explicit starting date, never an inferred wall clock.
        if "upcoming " in intro or "sap mo " in intro:
            if not any(rule.get("type") == "date" and rule["operator"] in ("gt", "gte") for rule in query["filters"]):
                return
        return "data_filter", dict(sheet=sheet, query=query, **output), ()


def unsupported(question):
    """Do not hand ambiguous compound or dated exports to a legacy single-comparison writer."""
    words = fold(LITERAL.sub(lambda m: "·"*len(m[0]), question))
    if not (_CUE.search(words) and re.search(r"\b(?:rows?|records?|orders|dong|hang|ban ghi|where|filter|loc)\b", words)
            and re.search(r"\b(?:xlsx|excel|workbook|spreadsheet|tep|file|export|save|xuat|luu)\b", words)):
        return False
    if _SOURCE_FILE.search(_FILENAME.sub("@", words)):
        return True
    complex_clause = re.search(
        rf"\b{_DATE}\b|\b(?:between|except|loai tru|ngoai tru|if|unless|neu|blank|missing|null|empty|zero|email|send|gui|"
        r"(?:as|to|into|ra|thanh) (?:a |an )?(?:csv|tsv|pdf))\b", words)
    return bool((complex_clause or len(list(_RULE.finditer(words))) > 1) and not parse(question))
