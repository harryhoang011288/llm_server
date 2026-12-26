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


def _columns(name, text):
    """{header: texts below it}. Each of the first rows can be the header, since a title may stand above it."""
    found = {}
    for sheet in re.split(r"(?m)^## Sheet: .*$", text):
        lines = [line for line in sheet.splitlines() if line.strip()][:ROWS]
        if name.casefold().endswith((".csv", ".tsv")):
            try:
                rows = list(csv.reader(lines, delimiter=_numbers.separator(sheet) if name.casefold().endswith(".csv") else "\t"))
            except csv.Error:
                continue
        else:
            rows = [line.split("\t") for line in lines]
        rows = [[_plain(c) for c in row] for row in rows]
        for r, header in enumerate(rows[:5]):
            for i, title in enumerate(header):
                if 0 < len(title) <= LONGEST and re.search(r"[^\W\d_]", title) and "·" not in title:
                    below = {row[i] for row in rows[r+1:] if i < len(row) and 0 < len(row[i]) <= LONGEST and not re.search(r"[\"“”·]", row[i])}
                    found.setdefault(title.casefold(), set()).update(c for c in below if re.search(r"[^\W\d_]", c))
    return found


def _one_of(texts):
    return "|".join(re.sub(r"\\? ", r"\\s+", re.escape(t)) for t in sorted(texts, key=len, reverse=True))


def quoted(request, tables):
    """The request with these marks. `tables`: [(file name, its text in the chat)]."""
    columns = {}
    for name, text in tables:
        for title, values in _columns(name, text).items():
            columns.setdefault(title, set()).update(values)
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
