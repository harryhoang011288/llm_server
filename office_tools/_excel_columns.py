"""A table read by its columns: how each one writes numbers and dates, and which rows a filter keeps."""
from decimal import Decimal
import operator
import re

from llmserver.office_base import require
from . import _dates, _excel_headers, _numbers
from ._numbers import number
from ._tables import MIXED, PERCENT, details, fits, index, table

COMPARISONS = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "lte": operator.le,
               "gt": operator.gt, "gte": operator.ge}
BLANK = (None, "")
_AMOUNTS = {"en": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?"),
            "vi": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:\.[0-9]{3})+)(?:,[0-9]+)?")}
_CURRENCY = re.compile(r"^(?:USD|VND|[$₫])\s*|\s*(?:USD|VND|[$₫đ])$", re.I)
_DOTS = "dots"  # no locale in the request, but this column's dots mark thousands
MAX_TEXT = 10_000_000


class Columns:
    """How each column of a table writes its numbers and dates. A locale in the request wins. Without one, the column
    shows whether 25.000 is 25 thousand and 5/1/2026 is in January, and the result says so if that is a guess.
    `vietnamese`: the request is in Vietnamese, which settles the guess."""

    def __init__(self, headers, rows, locale, vietnamese=False):
        self.headers, self.locale, self.notes = headers, locale, []
        self.dots = _numbers.Dots(headers, rows, vietnamese=vietnamese)
        self.days = _dates.Order(headers, rows, vietnamese)

    def style(self, column, *more):
        if self.locale:
            return self.locale
        thousands, note = self.dots.column(index(self.headers, column), *more)
        self.notes.append(note)
        return _DOTS if thousands else ""

    def dates(self, column, mixed=False):
        """The locale that this column's dates follow: vi has the day first, en the month. `mixed`: accept both."""
        if self.locale:
            return self.locale
        day_first, note = self.days.column(index(self.headers, column))
        require(mixed or day_first is not None, MIXED.format(column))
        self.notes.append(note)
        return "en" if day_first is False else "vi"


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
        if locale in _AMOUNTS:
            # A second currency marker must not disappear during normalization.
            value = _CURRENCY.sub("", value, count=1)
            if not _AMOUNTS[locale].fullmatch(value):
                return None
            value = value.replace(".", "").replace(",", ".") if locale == "vi" else value.replace(",", "")
    return number(value, locale == _DOTS)


def typed(value, kind, locale):
    if kind == "number":
        n = numeric(value, locale)
        require(n is not None, "Expected a number. Check the selected locale and column.")
        return n
    if kind == "date":
        day = _dates.read(str(value), locale == "vi" if locale in _AMOUNTS else None)
        require(day, "Use dates like 2026-01-31, or dates that are all written alike in the selected locale.")
        return day.date()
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
    if op in ("in", "not_in"):
        require(isinstance(literal, list) and 1 <= len(literal) <= 50 and "type" not in clause, "Use in or not_in with a list of one to fifty values.")
        tests = [condition({**clause, "operator": "eq", "value": v}, locale, columns) for v in literal]
        return lambda v: any(test(v) for test in tests) == (op == "in")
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
        require(not re.fullmatch(r"\s*[+-]?\d{1,3},\d{3}\s*", str(literal)), "Write the number without a separator, such as 1000.")
        locale = columns.style(clause["column"], *text) if columns else ""
        # 1.200.000 and 12.5 mean the same with any file. 25.000 is read like this column.
        if text and _numbers.typed(literal, locale == _DOTS) and _numbers.plain(_numbers.parts(literal)[0], True):
            wanted = _DOTS
        require(not columns or not _numbers.unclear_percent(columns.dots.values(index(columns.headers, clause["column"])), literal),
                PERCENT)
    expected = typed(literal, kind, wanted)
    if kind == "date" and columns:
        locale = columns.dates(clause["column"])

    def test(v):
        # "N/A" among amounts or dates is neither above nor below anything.
        if v in BLANK or kind != "text" and isinstance(v, str) and not re.search(r"\d", v):
            return False
        return COMPARISONS[op](typed(v, kind, locale), expected)
    return test


def _hits(clause, q, columns, rows):
    """For each row whether it meets the clause."""
    if clause["operator"] in ("in", "not_in"):      # without its status, an order isn't a cancelled one
        found = [_hits({**clause, "operator": "eq", "value": v}, q, columns, rows) for v in clause["value"]]
        return [any(hits) == (clause["operator"] == "in") for hits in zip(*found)]
    test, pos = condition(clause, q.get("locale"), columns), index(columns.headers, clause["column"])
    if clause["operator"] in ("eq", "ne") and "type" not in clause and not q.get("locale"):
        # Without a type or a locale, the column shows how to read it.
        same, note = fits(columns.headers, rows, clause["column"], clause["operator"], clause["value"])
        columns.notes.append(note)
        return [hit and row[pos] not in BLANK for hit, row in zip(same, rows)]
    return [test(row[pos]) for row in rows]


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
    rows, left_out = details(headers, rows, *(v for c in q.get("filters", ()) for v in (c["value"] if isinstance(c.get("value"), list) else [c.get("value")])))
    columns = Columns(headers, rows, q.get("locale", ""), q.get("vietnamese", False))
    columns.notes.append(left_out)
    if resolve_headers:
        q = _excel_headers.resolve(headers, q, columns.notes)
    if "filters" in q:
        rules = [_hits(clause, q, columns, rows) for clause in q["filters"]]
        match = any if q.get("match") == "any" else all
        rows = [row for row, *hits in zip(rows, *rules) if match(hits) != q.get("exclude", False)]
    return headers, rows, columns, q
