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


_OUTPUT = re.compile(r"\b(?:excel|xlsx|workbook|spreadsheet|file|tệp|bảng tính|save|export|lưu|xuất)\b", re.I)
_NEW_FILE = r"(?:give me|make|create|tạo|cho (?:tôi|mình)|lập) (?:[\w-]+ ){0,8}?(?:orders|rows|records|products|customers|transactions|invoices|đơn|dòng|khách|hóa đơn|giao dịch|sản phẩm)"
# Words around the values that say nothing about which rows are meant. "Not", "except" and numbers do.
_FILLER = re.compile(
    r"(?<!\w)(?:please|can|could|you|the|an?|all|any|only|just|these|those|my|our|and|then|to|into|in|as|from|of|for|with|at|that|which|who|are|is|were|was|have|has|where|new|"
    r"excel|xlsx|files?|workbook|spreadsheet|sheet|table|copy|save|export|keep|extract|pull|filter|out|remove|delete|drop|exclude|leave|skip|take|get|rid|others?|rest|"
    r"remaining|ones?|them|it|results?|containing|give|me|put|create|make|rows?|records?|orders?|entries|lines?|items?|transactions?|sales|trips?|products?|customers?|invoices?|bills?|people|"
    r"xuất|lưu|lọc|giữ|lấy|tách|trích|bỏ|xóa|xoá|loại|ra|đi|lại|chỉ|các|những|tất|cả|mọi|dòng|hàng|đơn|hóa|hoá|khách|sản|phẩm|giao|dịch|bản|ghi|của|ở|tại|từ|trong|thuộc|có|là|đang|"
    r"bị|đã|được|và|rồi|sau|đó|vào|sang|thành|tệp|bảng|tính|mới|một|giúp|cho|tôi|mình|nhé|hãy|vui|lòng|bạn|phần|số|còn|danh|sách|người|tạo|lập|gồm|chứa|đính|kèm|này)(?!\w)|[^\w]+", re.I)


def named(request, tables, headers):
    """[(header, value)] for the values of the table that the request names, and the words that are left without them:
    "Export the unpaid orders from Huế" -> [(Status, Unpaid), (City, Huế)], ""."""
    columns, asked = {h: {} for h in headers if h.strip()}, _plain(request).casefold()
    for name, text in tables:
        found = _columns(name, text)
        for h in columns:
            columns[h].update((v.casefold(), v) for v in found.get(_plain(h).casefold(), ()) if v.casefold() in asked and len(v) > 1 and _FILLER.sub("", v))
    masked, pairs = unicodedata.normalize("NFC", LITERAL.sub(lambda m: " " + m[0][1:-1] + " ", request)), []
    every = {v for values in columns.values() for v in values.values()}

    def take(m):
        homes = [(h, values[key]) for h, values in columns.items() if (key := _plain(m[0]).casefold()) in values]
        if len(homes) != 1:
            return m[0]
        pairs.extend(p for p in homes if p not in pairs)
        return " "
    rest = re.sub(rf"(?<!\w)(?:{_one_of(every)})(?!\w)", take, masked, flags=re.I) if every else masked
    return pairs, " ".join(_FILLER.sub(" ", re.sub(rf"(?<!\w)(?:{_one_of(columns)})(?!\w)", " ", rest, flags=re.I) if columns else rest).split())


def rows(request, tables):
    """The step for a request that names the rows of a new file by values of the attached table and by nothing else: "Export the unpaid
    orders from Huế". The model isn't asked, since a small one types the rows again, or saves those that should go. None for any other."""
    text = LITERAL.sub(" ", request).casefold()
    drop, keep = (re.search(rf"\b(?:{words})\b", text) for words in (office_comparisons.TAKES_OUT, rf"{office_comparisons.PICKS_ROWS}|{_NEW_FILE}"))
    if drop and re.search(r"\b(?:only|just|keep|chỉ|giữ)\b", text) or not (
            keep and _OUTPUT.search(request) or drop and (_OUTPUT.search(request) or office_comparisons.ROW_WORDS.search(text))):
        return None
    sheets = [sheet for name, body in tables for sheet in _sheets(name, body)]
    if len(sheets) != 1:
        return None
    header = next((row for row in sheets[0][:5] if len(row) > 1 and all(row)), [])
    pairs, rest = named(request, tables, header)
    if not pairs or rest or len(set(header)) != len(header):
        return None
    columns = [h for h, _ in pairs]
    if 1 < len(set(columns)) < len(columns):        # one of two cities, and also paid: no filter says that
        return None
    filters = [dict(column=h, operator="eq", value=v) for h, v in pairs]
    return "data_filter", dict(sheet="", query=dict(kind="filter", filters=filters, match="any" if len(columns) > len(set(columns)) else "all",
                                                    **({"exclude": True} if drop else {}), **({"arithmetic": True} if tables[0][0].casefold().endswith(".xlsx") else {}))), ()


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
