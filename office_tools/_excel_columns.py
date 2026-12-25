"""A table read by its columns: how each one writes numbers and dates, and which rows a filter keeps."""
from datetime import datetime
from decimal import Decimal
import operator
import re

from llmserver.office_base import require
from . import _excel_headers, _numbers
from ._numbers import number
from ._tables import index, table

COMPARISONS = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "lte": operator.le,
               "gt": operator.gt, "gte": operator.ge}
BLANK = (None, "")
_AMOUNTS = {"en": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?"),
            "vi": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:\.[0-9]{3})+)(?:,[0-9]+)?")}
_CURRENCY = re.compile(r"^(?:USD|VND|[$₫])\s*|\s*(?:USD|VND|[$₫đ])$", re.I)
_DOTS = "dots"  # no locale in the request, but this column's dots mark thousands
MAX_TEXT = 10_000_000


class Columns:
    """How each column of a table writes its numbers. A locale in the request wins. Without one, the column shows
    whether 25.000 is 25 thousand, and the result says so if that is a guess."""

    def __init__(self, headers, rows, locale):
        self.headers, self.locale, self.notes = headers, locale, []
        self.dots = _numbers.Dots(headers, rows)

    def style(self, column, *more):
        if self.locale:
            return self.locale
        thousands, note = self.dots.column(index(self.headers, column), *more)
        self.notes.append(note)
        return _DOTS if thousands else ""


def numeric(value, locale):
    # Spreadsheet numbers already have a numeric type. Apply the locale only to text.
    if isinstance(value, Decimal):
        return value
    if type(value) not in (str, int, float) or type(value) is int and value.bit_length() > 336:
        return None
    if isinstance(value, str):
        if len(value) > 128:
            return None
        value = value.strip()
        if locale == _DOTS or not locale and _numbers.dong(value):
            value = _numbers.plain(value, bool(locale))
        elif locale:
            # A second currency marker must not disappear during normalization.
            value = _CURRENCY.sub("", value, count=1)
            if not _AMOUNTS[locale].fullmatch(value):
                return None
            value = value.replace(".", "").replace(",", ".") if locale == "vi" else value.replace(",", "")
        elif not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
            return None
    return number(value)


def typed(value, kind, locale):
    if kind == "number":
        n = numeric(value, locale)
        require(n is not None, "Expected a number. Check the selected locale and column.")
        return n
    if kind == "date":
        text = str(value).strip()
        # The workbook reader serializes Excel timestamps as YYYY-MM-DD HH:MM:SS.
        if locale and (m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)):
            month, day = (m[2], m[1]) if locale == "vi" else (m[1], m[2])
            text = f"{m[3]}-{month.zfill(2)}-{day.zfill(2)}"
        require(re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?)?", text),
                "Use an ISO date or a date matching the selected locale.")
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            require(False, "Invalid calendar date.")
    return str(value)


def plain(n):
    require(n.is_finite() and (not n or -300 <= n.adjusted() <= 300), "Result exceeds spreadsheet numeric limits.")
    return int(n) if n == int(n) else float(n)


def condition(clause, locale, columns=None):
    require(isinstance(clause, dict) and {"column", "operator"} <= clause.keys()
            and clause.keys() <= {"column", "operator", "value", "type"}
            and isinstance(clause["column"], str) and clause["column"].strip(),
            "Supply a filter column and operator.")
    op = clause["operator"]
    if op in ("blank", "nonblank"):
        require(len(clause) == 2, "Blank checks take only column and operator.")
        return lambda v: (v in BLANK) == (op == "blank")
    literal = clause.get("value")
    require(type(literal) in (str, int, float) and literal != "" and isinstance(op, str)
            and (op in COMPARISONS or op == "contains"), "Supply a supported operator and filter value.")
    if not isinstance(literal, str):
        require(numeric(literal, None) is not None, "Filter value exceeds the numeric limits.")
    kind = clause.get("type", "text" if op in ("eq", "ne", "contains") else "number")
    require(kind in ("number", "date", "text") and (kind != "text" or op in ("eq", "ne", "contains")),
            "Use number or date for ordered comparisons.")
    if op == "contains":
        require(kind == "text", "Use contains with text.")
        needle = str(literal).casefold()
        return lambda v: v not in BLANK and needle in str(v).casefold()
    wanted = locale
    if kind == "number" and not locale:
        text = [literal] if isinstance(literal, str) else []
        locale = columns.style(clause["column"], *text) if columns else ""
        # 1.200.000 and 12.5 mean the same with any file. 25.000 is read like this column.
        if text and _numbers.typed(literal, locale == _DOTS) and _numbers.plain(literal, True):
            wanted = _DOTS
    expected = typed(literal, kind, wanted)
    return lambda v: v not in BLANK and COMPARISONS[op](typed(v, kind, locale), expected)


def check_cells(rows, headers=()):
    # A shared string in an XLSX can expand to many references to a single large value.
    # Bound the expanded text before case folding, grouping or sorting can copy it.
    budget = MAX_TEXT - sum(map(len, headers))
    for row in rows:
        for value in row:
            if isinstance(value, str):
                budget -= len(value)
            elif type(value) in (int, float):
                require(numeric(value, None) is not None, "Table contains an unsupported numeric value.")
    require(budget >= 0, "Table text too large. Reduce the selected range.")


def load_source(store, file_id, sheet, q, prefix="", *, resolve_headers=False):
    options = {key: q[prefix + key] for key in ("header_row", "cell_range") if prefix + key in q}
    if q.get("arithmetic"):
        options["arithmetic"] = True
    headers, rows = table(store, file_id, sheet, **options)
    check_cells(rows, headers)
    columns = Columns(headers, rows, q.get("locale", ""))
    if resolve_headers:
        q = _excel_headers.resolve(headers, q, columns.notes)
    if "filters" in q:
        rules = [(index(headers, c["column"]), condition(c, q.get("locale"), columns)) for c in q["filters"]]
        match = any if q.get("match") == "any" else all
        rows = [r for r in rows if match(test(r[pos]) for pos, test in rules)]
    return headers, rows, columns, q
