"""Puts the names and values of an attached table into quotation marks where a request compares them, as in Thành phố là Hà Nội.
Every reader of a request takes a quoted text whole. Without the marks, they refused a value of two words."""
import csv
import re
import unicodedata

from office_tools import _numbers
from . import office_comparisons
from .office_intent import LITERAL

ROWS, LONGEST = 3000, 60
_OPS = office_comparisons.patterns()
_SAME = re.compile(rf"\s*(?:{_OPS['ne']}|{_OPS['contains']}|{_OPS['eq']})\s*", re.I)
_OR = re.compile(r"(?:\s*,\s*|\s+)(?:(?:or|and|hoặc|hay|và)\s+)?", re.I)
# What can follow a whole value. In "Thành phố là Hà Nội Mới", Hà Nội is only a part of one.
_AFTER = re.compile(r"\s*(?:[,.;!?)]|$)|\s+(?:and|or|then|in|into|as|to|from|please|sort(?:ed)?|with|for|và|hoặc|hay|rồi|sau đó|"
                    r"ra|sang|vào|thành|trong|để|theo|giúp|nhé|thì)\b", re.I)


def _plain(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def _sheets(name, text):
    """The rows of each sheet, as lists of texts."""
    for sheet in re.split(r"(?m)^## Sheet: .*$", text):
        lines = [line for line in sheet.splitlines() if line.strip()][:ROWS]
        if name.casefold().endswith((".csv", ".tsv")):
            try:
                rows = list(csv.reader(lines, delimiter=_numbers.separator(sheet) if name.casefold().endswith(".csv") else "\t"))
            except csv.Error:
                continue
        else:
            rows = [line.split("\t") for line in lines]
        if rows:
            yield [[_plain(c) for c in row] for row in rows]


def _columns(name, text):
    """{header: texts below it}. Each of the first rows can be the header, since a title may stand above it."""
    found = {}
    for rows in _sheets(name, text):
        for r, header in enumerate(rows[:5]):
            for i, title in enumerate(header):
                if 0 < len(title) <= LONGEST and re.search(r"[^\W\d_]", title) and "·" not in title:
                    below = {row[i] for row in rows[r+1:] if i < len(row) and 0 < len(row[i]) <= LONGEST and not re.search(r"[\"“”·]", row[i])}
                    found.setdefault(title.casefold(), set()).update(c for c in below if re.search(r"[^\W\d_]", c))
    return found


def _one_of(texts):
    return "|".join(re.sub(r"\\? ", r"\\s+", re.escape(t)) for t in sorted(texts, key=len, reverse=True))


_MORE_OR_LESS = {op: words for op, words in _OPS.items() if op in ("gte", "lte", "gt", "lt")}
_WHOLE = r"\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3}){2,}|\d+"
_ZEROS = [("nghìn|ngàn|k|thousand", 3), ("triệu|tr|million", 6), ("tỷ|tỉ|bn|billion", 9)]
_SCALES = re.compile(r"\b(?:nghìn|ngàn|triệu|tỷ|tỉ|thousands?|millions?|billions?)\b", re.I)
_NO_AMOUNT = re.compile(r"\b(?:id|code|no|number|year|phone|mã|stt|số (?:hđ|điện thoại|hóa đơn|thứ tự)|năm|sđt)\b", re.I)
_AFTER = re.compile(r"\s*(?:$|[.,;:!?)]|(?:and|or|to|in|into|from|of|for|by|as|with|but|then|ra|và|hoặc|rồi|lưu|xuất|vào|của|ở|tại|từ|thành|sang|trong|chưa|đã|cho|nhưng)(?!\w))", re.I)
_OUTPUT = re.compile(r"\b(?:excel|xlsx|workbook|spreadsheet|file|tệp|bảng tính|save|export|lưu|xuất)\b", re.I)
_NEW_FILE = r"(?:give me|make|create|tạo|cho (?:tôi|mình)|lập) (?:[\w-]+ ){0,8}?(?:orders|rows|records|products|customers|transactions|invoices|đơn|dòng|khách|hóa đơn|giao dịch|sản phẩm)"
# Words around the values that say nothing about which rows are meant. "Not", "except" and numbers do.
_FILLER = re.compile(
    r"(?<!\w)(?:please|can|could|you|the|an?|all|any|only|just|these|those|my|our|and|then|to|into|in|as|from|of|for|with|at|that|which|who|are|is|were|was|have|has|where|new|"
    r"excel|xlsx|files?|workbook|spreadsheet|sheet|table|copy|save|export|keep|extract|pull|filter|out|remove|delete|drop|exclude|leave|skip|take|get|rid|others?|rest|"
    r"remaining|ones?|them|it|results?|containing|give|me|put|create|make|rows?|records?|orders?|entries|lines?|items?|transactions?|sales|trips?|products?|customers?|invoices?|bills?|people|"
    r"xuất|lưu|lọc|giữ|lấy|tách|trích|bỏ|xóa|xoá|loại|ra|đi|lại|chỉ|các|những|tất|cả|mọi|dòng|hàng|đơn|hóa|hoá|khách|sản|phẩm|giao|dịch|bản|ghi|của|ở|tại|từ|trong|thuộc|có|là|đang|"
    r"bị|đã|được|và|rồi|sau|đó|vào|sang|thành|tệp|bảng|tính|mới|một|giúp|cho|tôi|mình|nhé|hãy|vui|lòng|bạn|phần|số|còn|danh|sách|người|tạo|lập|gồm|chứa|đính|kèm|này)(?!\w)|[^\w]+", re.I)


def named(request, tables, headers, used=()):
    """[(header, value)] for the values of the table that the request names, and the words that are left without them:
    "Export the unpaid orders from Huế" -> [(Status, Unpaid), (City, Huế)], ""."""
    columns, asked = {h: {} for h in headers if h.strip()}, _plain(request).casefold()
    heads = {_plain(h).casefold() for h in columns}     # "Total" in front of the last row is no value where a column has that name
    for name, text in tables:
        found = _columns(name, text)
        for h in columns:
            columns[h].update((v.casefold(), v) for v in found.get(_plain(h).casefold(), ()) if v.casefold() in asked and len(v) > 1 and _FILLER.sub("", v)
                              and _plain(v).casefold() not in heads)
    masked, pairs = unicodedata.normalize("NFC", LITERAL.sub(lambda m: " " + m[0][1:-1] + " ", request)), []
    every = {v for values in columns.values() for v in values.values()}

    def take(m):
        homes = [(h, values[key]) for h, values in columns.items() if (key := _plain(m[0]).casefold()) in values]
        if len(homes) != 1:
            return m[0]
        pairs.extend(p for p in homes if p not in pairs)
        return " "
    rest = re.sub(rf"(?<!\w)(?:{_one_of(every)})(?!\w)", take, masked, flags=re.I) if every else masked
    used = {h for h, _ in pairs} | {h for h in used if h}
    return pairs, " ".join(_FILLER.sub(" ", re.sub(rf"(?<!\w)(?:{_one_of(used)})(?!\w)", " ", rest, flags=re.I) if used else rest).split())


def _header(rows):
    return next((row for row in rows[:5] if len(row) > 1 and all(row)), [])


def _measured(request, header, below):
    """(conditions, the request without them) for the likes of "over 5000000", with the column in front of it or the only one that
    holds amounts. None in place of a column that nobody can tell."""
    numbers = [h for i, h in enumerate(header) if (cells := [row[i] for row in below if i < len(row) and row[i]])
               and all(re.fullmatch(r"[-+$€£₫]?\s*\d[\d.,]*\s*(?:₫|đ|%)?", c) for c in cells)]
    amounts = [h for h in numbers if not _NO_AMOUNT.search(h)]
    found = []

    def take(m):
        column = next((h for h in numbers if m["column"] and _plain(m["column"]).casefold() == h.casefold()), None)
        if not m["column"] and len(amounts) == 1 and (m["money"] or _AFTER.match(request, m.end())):     # not "more than 3 orders" or "trên 30 ngày"
            column = amounts[0]
        found.append(dict(column=column, operator=next(op for op in _MORE_OR_LESS if m[op]), value=re.sub(r"[.,]", "", m["n"]), type="number"))
        return " "
    names = _one_of(header) or "(?!)"
    pattern = rf"(?:(?<!\w)(?P<column>{names})\s+(?:is\s+|are\s+|có\s+|là\s+)?)?(?:{office_comparisons.groups(_MORE_OR_LESS)})\s*(?P<n>{_WHOLE})(?![\w%]|[.,]\d| \d)(?P<money>\s*(?:đồng|đ|vnd|vnđ|₫|dollars?|usd)(?!\w))?"
    return found, re.sub(pattern, take, request, flags=re.I)


def conditions(request, tables):
    """(the filters that a request names, the words that are left without them): values of the attached table, and amounts."""
    sheets = [sheet for name, body in tables for sheet in _sheets(name, body)]
    if len(sheets) != 1 or not (header := _header(sheets[0])) or len(set(header)) != len(header):
        return [], ""
    measured, rest = _measured(unicodedata.normalize("NFC", request), header, sheets[0][sheets[0].index(header)+1:])
    pairs, rest = named(rest, tables, header, [f["column"] for f in measured])
    return [dict(column=h, operator="eq", value=v) for h, v in pairs] + measured, rest


_EITHER = re.compile(r"(?<!\w)(?:or|hoặc)(?!\w)", re.I)
_BOTH_KINDS = re.compile(rf"(?<!\w)(?:and|và)\s+(?:also\s+|cả\s+)?(?:(?:the|those|all|any|các|những)\s+)*(?:ones|{office_comparisons.ROW_WORDS.pattern})(?!\w)", re.I)


def together(filters, text):
    """"all" or "any" for several conditions, None if only a mix of both says what the text means: paid, and from one of two cities."""
    columns = [f["column"] for f in filters]
    same = [f["column"] for f in filters if f["operator"] == "eq"]
    text = re.sub("|".join(_OPS.values()), " ", text, flags=re.I)       # "greater than or equal to"
    several, either = len(set(same)) < len(same), len(_EITHER.findall(text)) + len(_BOTH_KINDS.findall(text))
    amount = lambda f: float(re.sub(r"[^\d.-]|\.(?=\d{3}(?:\.|$))", "", str(f["value"])) or 0)
    apart = any(low["column"] == high["column"] and low["operator"] in ("lt", "lte") and high["operator"] in ("gt", "gte") and amount(low) <= amount(high)
                for low in filters for high in filters)       # under 1 and over 9 is never both
    if several and len(same) == len(filters) and len(set(same)) == 1 or not several and (either == len(filters) - 1 > 0 or apart and len(filters) == 2):
        return "any"
    return None if several or either or apart or len(columns) != len(set(zip(columns, (f["operator"] for f in filters)))) else "all"


def leaves_out(text):
    return bool(re.search(rf"\b(?:{office_comparisons.TAKES_OUT})\b", text, re.I))


def rows(request, tables):
    """The step for a request that names the rows of a new file by values of the attached table, by amounts, and by nothing else: "Export the
    unpaid orders from Huế". The model isn't asked, since a small one types the rows again, or saves those that should go. None for any other,
    and what to say if no filter can do it."""
    text = LITERAL.sub(" ", request).casefold()
    drop, keep = leaves_out(text), re.search(rf"\b(?:{office_comparisons.PICKS_ROWS}|{_NEW_FILE})\b", text)
    if drop and re.search(r"\b(?:only|just|keep|chỉ|giữ|filter(?! out)|lọc(?! bỏ))\b", text) or not (       # "filter ... and remove ..." are two
            keep and _OUTPUT.search(request) or drop and (_OUTPUT.search(request) or office_comparisons.ROW_WORDS.search(text))):
        return None
    filters, rest = conditions(request, tables)
    if not filters or _EITHER.sub("", rest).strip() or any(f["column"] is None for f in filters):
        return None
    match = together(filters, text)
    if not match:
        return "Ask for this in two steps: first save the rows that fit one part, then ask for the other part with that file."
    query = dict(kind="filter", filters=filters, match=match)
    query |= {"exclude": True} if drop else {}
    query |= {"arithmetic": True} if tables[0][0].casefold().endswith(".xlsx") else {}
    query |= {"vietnamese": True} if any(f["operator"] != "eq" for f in filters) and _numbers.VIETNAMESE.search(request) else {}
    return "data_filter", dict(sheet="", query=query), ()


def said(filters, match="all", exclude=False, **_):
    """What was understood without the model, for the message with the file."""
    signs = dict(eq="is", ne="is not", gt="is over", gte="is at least", lt="is under", lte="is at most")
    names = [f"{f['column']} {signs[f['operator']]} {f['value']}" for f in filters]
    return f"{'Left out' if exclude else 'Kept'} the rows where {(' or ' if match == 'any' else ' and ').join(names)}."


def only_rows(request, tables):
    """Whether a request names rows by the table's values or by amounts, and no other column, as "with only Code and Amount" would."""
    found, rest = conditions(request, tables)
    return bool(found) and not any(re.search(rf"(?<!\w){re.escape(h)}(?!\w)", rest, re.I) for name, body in tables for h in _columns(name, body))


def amounts(request, tables):
    """The numbers behind "over", "at least" and the like, as digits."""
    found = re.finditer(rf"(?:{'|'.join(_MORE_OR_LESS.values())})\s*({_WHOLE})(?![\w%]|[.,]\d)", scaled(request, tables), re.I)
    return [re.sub(r"[.,]", "", m[1]) for m in found]


def scaled(request, tables):
    """5000000 for 5 triệu or 5 million behind "over". Not for a table that counts in millions itself."""
    if not tables or any(_SCALES.search(cell) for name, body in tables for sheet in _sheets(name, body) for row in sheet[:5] for cell in row):
        return request
    if LITERAL.search(request):
        return request
    request = unicodedata.normalize("NFC", request)
    amount = rf"(\d[\d.,]*\s*(?:{'|'.join(words for words, _ in _ZEROS)})?)"
    request = re.sub(rf"(?i)(?<!\w)từ\s+{amount}\s+trở\s+lên(?!\w)", r"≥ \1", request)
    request = re.sub(rf"(?i)(?<!\w)(?:từ\s+)?{amount}\s+trở\s+xuống(?!\w)", r"≤ \1", request)

    def whole(m):
        zeros = next(n for words, n in _ZEROS if re.fullmatch(words, m["scale"], re.I))
        return m["before"] + m["n"] + (m["part"] or "").ljust(zeros, "0")
    pattern = rf"(?P<before>(?:{'|'.join(_MORE_OR_LESS.values())})\s*)(?P<n>\d{{1,4}})(?:[.,](?P<part>\d{{1,2}}))?\s*(?P<scale>{'|'.join(words for words, _ in _ZEROS)})(?!\w)"
    return re.sub(pattern, whole, request, flags=re.I)


def quoted(request, tables):
    """The request with these marks. `tables`: [(file name, its text in the chat)]."""
    columns, asked = {}, _plain(request).casefold()
    for name, text in tables:
        for title, values in _columns(name, text).items():
            if title in asked:
                columns.setdefault(title, set()).update(v for v in values if v.casefold() in asked)
    if not columns:
        return request
    request = unicodedata.normalize("NFC", request)
    masked, marks = LITERAL.sub(lambda m: "·" * len(m[0]), request), []

    def value(at, values):
        match = values.match(masked, at)
        return match if match and _AFTER.match(masked, match.end()) else None
    for m in re.finditer(rf"(?<![\w·])(?:{_one_of(columns)})(?![\w·])", masked, re.I):
        values = re.compile(rf"(?:{_one_of(columns[_plain(m[0]).casefold()]) or '(?!)'})(?![\w·])", re.I)
        compared = _SAME.match(masked, m.end())
        found = value(compared.end() if compared else m.end() + 1, values)
        if not found:
            continue
        several = " " in m[0]
        if not compared and not (several or " " in found[0]):
            continue
        marks += [(m.start(), '"')] if several else []
        marks += [(m.end(), '"' * several + ("" if compared else " ="))]
        while found:
            marks += [(found.start(), '"'), (found.end(), '"')] if " " in found[0] else []
            found = value(_OR.match(masked, found.end()).end(), values) if _OR.match(masked, found.end()) else None
    for at, mark in sorted(marks, key=lambda x: x[0], reverse=True):
        request = request[:at] + mark + request[at:]
    return request
