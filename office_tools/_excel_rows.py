"""Changes to whole rows, columns and sheets of a private workbook copy: remove or sort rows, mark cells, add a
calculated column, hide columns, rename the sheet. The first row holds the headers."""
from copy import copy
from datetime import date, datetime
import re

from llmserver.office_base import require
from . import _numbers
from ._numbers import number
from ._tables import reader

KINDS = {  # kind -> (required fields, optional fields), like _excel_edits._FIELDS
    "remove_rows": ({"rows"}, set()),
    "sort_rows": ({"column"}, {"descending"}),
    "mark_cells": ({"column", "operator", "value", "color"}, set()),
    "add_column": ({"name", "left", "operator", "right"}, set()),
    "hide_columns": ({"columns"}, {"show"}),
    "rename_sheet": ({"name"}, set()),
}
ROWS = ("empty", "duplicate")
COMPARE = {"eq": "=", "ne": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "contains": "contains"}
MATH = ("+", "-", "*", "/")
COLORS = {"red": "FF9C9C", "orange": "FFC48C", "yellow": "FFF59D", "green": "B5E6A2", "blue": "A9D0F5",
          "purple": "D9C3F0", "pink": "FFC7DE", "gray": "D9D9D9"}
_TOTAL = re.compile(r"\s*(?:(?:grand |sub)?totals?|sum|tổng(?: cộng| số)?|cộng)\b", re.I)
_REF = re.compile(r"(?<![\w.!'])(\$?[A-Z]{1,3}\$?)([1-9]\d*)(?![\w(])")
_DATE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})|(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})")


def validate(item):
    kind = item["kind"]
    names = [item[k] for k in ("column", "left", "right", "name") if k in item]
    if kind == "hide_columns":
        require(isinstance(item["columns"], list) and 1 <= len(item["columns"]) <= 50, "Name 1 to 50 columns.")
        names += item["columns"]
    require(all(isinstance(n, str) and len(n) <= 200 and (n.strip() or kind == "mark_cells") for n in names),
            "Use column headers or letters.")
    if kind == "remove_rows":
        require(item["rows"] in ROWS, "Choose empty or duplicate rows.")
    if kind == "mark_cells":
        require(item["operator"] in COMPARE and item["color"] in COLORS, "Choose a comparison and a color.")
        require(isinstance(item["value"], (str, int, float)) and str(item["value"]).strip() != "", "Give the value to compare with.")
    if kind == "add_column":
        require(item["operator"] in MATH, "Use + - * or / between two columns.")
    if kind == "rename_sheet":
        require(item["name"].strip() and len(item["name"]) <= 31 and not re.search(r"[\\/*?:\[\]]", item["name"])
                and not item["name"].startswith("'") and not item["name"].endswith("'"),
                r"A sheet name has 1 to 31 characters and none of \ / * ? : [ ].")
    require(all(type(item[k]) is bool for k in ("descending", "show") if k in item), "Use true or false.")


def column(ws, name):
    """The number of the column with this header, or with this letter if no header matches."""
    from openpyxl.utils import column_index_from_string
    want = name.strip().casefold()
    hits = [c.column for c in ws[1] if c.value is not None and str(c.value).strip().casefold() == want]
    if len(hits) != 1 and re.fullmatch(r"[a-z]{1,2}", want):
        at = column_index_from_string(want)
        if not hits and at <= ws.max_column:
            return at
    require(len(hits) == 1, "Choose one column from " + str([str(c.value) for c in ws[1] if c.value is not None][:30]) + ".")
    return hits[0]


class Table:
    """The rows below the header, without a total in the last row, which stays last."""

    def __init__(self, ws):
        require(not ws.merged_cells.ranges, "This needs a sheet without merged cells.")
        self.ws, self.width = ws, ws.max_column
        self.rows = [[(c.value, copy(c._style)) for c in row] for row in
                     ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=self.width)]
        self.heights = [ws.row_dimensions[i].height for i in range(2, ws.max_row + 1)]
        self.used = ws.max_row
        while self.rows and self.empty(self.rows[-1]):
            self.rows.pop()
        self.last = len(self.rows) + 1    # the sheet's last row with something in it
        first = next((v for v, _ in self.rows[-1] if v not in (None, "")), None) if self.rows else None
        self.total = self.rows.pop() if isinstance(first, str) and _TOTAL.match(first) else None
        require(self.rows, "There are no rows below the header.")
        self.end = len(self.rows) + 1     # the last row of data
        for other in ws.parent:
            for row in other.iter_rows():
                for cell in row:
                    if cell.data_type == "f" and other is not ws:
                        require(ws.title.casefold() not in str(cell.value).casefold(),
                                "A formula on another sheet uses this one. Its rows can't be moved safely.")
        for i, row in enumerate(self.rows, 2):
            for value, _ in row:
                if self.formula(value):
                    require("!" not in value and all(int(r[2]) == i and "$" not in r[1][1:] for r in _REF.finditer(value)),
                            "A formula uses other rows. The rows can't be moved safely.")

    @staticmethod
    def empty(row):
        return all(v is None or isinstance(v, str) and not v.strip() for v, _ in row)

    @staticmethod
    def formula(value):
        return isinstance(value, str) and value.startswith("=")

    def write(self, order):
        """Put the rows back in this order. Rows that aren't named are gone."""
        from openpyxl.formula.translate import Translator
        ws, new_end = self.ws, len(order) + 1
        rows = [(self.rows[i], i + 2) for i in order]
        if self.total:
            total = [(self._shorten(v, new_end) if self.formula(v) else v, s) for v, s in self.total]
            rows.append((total, None))
        for r, (row, was) in enumerate(rows, 2):
            for c, (value, style) in enumerate(row, 1):
                cell = ws.cell(r, c)
                if was and self.formula(value) and was != r:
                    value = Translator(value, origin=f"A{was}").translate_formula(f"A{r}")
                text = isinstance(value, str) and not self.formula(value)
                cell.value = value
                if text:
                    cell.data_type = "s"
                cell._style = copy(style)
            ws.row_dimensions[r].height = self.heights[was - 2] if was else self.heights[self.last - 2]
        last = len(rows) + 1
        if self.used > last:
            for r in range(last + 1, self.used + 1):
                ws.row_dimensions[r].height = None
            ws.delete_rows(last + 1, self.used - last)
        if ws.auto_filter.ref:
            left, _, right = ws.auto_filter.ref.partition(":")
            ws.auto_filter.ref = left + ":" + re.sub(r"\d+$", str(new_end), right)

    def _shorten(self, value, new_end):
        """A total over all the rows still covers all of them."""
        def moved(m):
            row = int(m[2])
            require(row in (1, 2, self.end, self.last), "The total uses only some rows. They can't be moved safely.")
            return m[1] + str({self.end: new_end, self.last: new_end + 1}.get(row, row))
        require("!" not in value, "The total uses another sheet. The rows can't be moved safely.")
        return _REF.sub(moved, value)


def _day(value):
    m = _DATE.fullmatch(value.strip()) if isinstance(value, str) else None
    if m:
        y, mo, d = (m[1], m[2], m[3]) if m[1] else (m[6], m[5], m[4])
        try:
            return date(int(y), int(mo), int(d))
        except ValueError:
            return None


def _sort_keys(values, header):
    """One comparable value for each cell: dates, numbers, or else text. None for an empty cell."""
    require(not any(Table.formula(v) for v in values), "Sort by a column without formulas.")
    filled = [v for v in values if v is not None and str(v).strip()]
    require(filled, "That column is empty.")
    if all(isinstance(v, (date, datetime)) for v in filled):
        def key(v): return v.isoformat()
    elif all(_day(v) for v in filled):
        def key(v): return _day(v).isoformat()
    else:
        read, _ = reader([header], [[v] for v in values], header)
        if all(not isinstance(v, (date, datetime)) and read(v) is not None for v in filled):
            key = read
        else:
            def key(v): return str(v).strip().casefold()
    return [key(v) if v is not None and str(v).strip() else None for v in values]


def _matches(ws, at, item):
    header = str(ws.cell(1, at).value or at)
    cells = [ws.cell(r, at) for r in range(2, ws.max_row + 1)]
    values = [None if Table.formula(c.value) else c.value for c in cells]
    want, op = item["value"], item["operator"]
    if op == "contains":
        return [c for c, v in zip(cells, values) if v is not None and str(want).strip().casefold() in str(v).casefold()]
    read, _ = reader([header], [[v] for v in values], header)
    target = number(want, isinstance(want, str) and _numbers.typed(want, True))
    if target is None:
        require(op in ("eq", "ne"), "Compare with a number.")
        text = str(want).strip().casefold()
        return [c for c, v in zip(cells, values) if v not in (None, "") and (str(v).strip().casefold() == text) == (op == "eq")]
    test = {"eq": lambda n: n == target, "ne": lambda n: n != target, "gt": lambda n: n > target,
            "gte": lambda n: n >= target, "lt": lambda n: n < target, "lte": lambda n: n <= target}[op]
    return [c for c, v in zip(cells, values) if not isinstance(v, bool) and (n := read(v)) is not None and test(n)]


def _single_columns(ws):
    """One entry for each column: a file can keep one entry for several columns of the same width."""
    from openpyxl.utils import get_column_letter as letter
    for key, col in list(ws.column_dimensions.items()):
        first, last = col.min, col.max
        if first and last and last > first:
            for i in range(first, min(last, 256) + 1):
                new = copy(col)
                new.index, new.min, new.max = letter(i), i, i
                ws.column_dimensions[letter(i)] = new


def apply(ws, item):
    """Make one change. Returns what it did, with a note for the reader."""
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter as letter, quote_sheetname
    kind = item["kind"]
    if kind == "remove_rows":
        table, seen, keep = Table(ws), set(), []
        for i, row in enumerate(table.rows):
            if item["rows"] == "empty":
                gone = table.empty(row)
            else:
                values = tuple(v.strip() if isinstance(v, str) else v for v, _ in row if not table.formula(v))
                gone = not table.empty(row) and values in seen
                seen.add(values)
            if not gone:
                keep.append(i)
        count = len(table.rows) - len(keep)
        require(count, f"There are no {item['rows']} rows.")
        table.write(keep)
        return {"rows": count, "note": f"Removed {count} {item['rows']} row{'s' * (count != 1)}"}
    if kind == "sort_rows":
        table, at = Table(ws), column(ws, item["column"])
        header = str(ws.cell(1, at).value or letter(at))
        keys = _sort_keys([row[at - 1][0] for row in table.rows], header)
        filled = sorted((i for i, k in enumerate(keys) if k is not None), key=lambda i: keys[i],
                        reverse=item.get("descending", False))
        table.write(filled + [i for i, k in enumerate(keys) if k is None])
        return {"rows": len(keys), "note": f"Sorted {len(keys)} rows by {header}, "
                                           f"{'largest or newest' if item.get('descending') else 'smallest or oldest'} first"}
    if kind == "mark_cells":
        columns = [column(ws, item["column"])] if item["column"].strip() else range(1, ws.max_column + 1)
        cells = [c for at in columns for c in _matches(ws, at, item)]
        require(cells, "No cells match.")
        fill = PatternFill("solid", fgColor="FF" + COLORS[item["color"]])
        for cell in cells:
            cell.fill = fill
        return {"cells": len(cells), "note": f"Marked {len(cells)} cell{'s' * (len(cells) != 1)} "
                                             f"{COMPARE[item['operator']]} {item['value']} in {item['color']}"}
    if kind == "add_column":
        table, left, right = Table(ws), column(ws, item["left"]), column(ws, item["right"])
        require(item["name"].strip().casefold() not in {str(c.value).strip().casefold() for c in ws[1]}, "That column exists already.")
        for at in (left, right):
            require(all(v is None or table.formula(v) or type(v) in (int, float) for v in (row[at - 1][0] for row in table.rows)),
                    f"The column {ws.cell(1, at).value} holds text. Turn it into numbers first.")
        new = max(c.column for c in ws[1] if c.value is not None) + 1
        require(all(ws.cell(r, new).value is None for r in range(1, ws.max_row + 1)) and new <= 256, "The next column isn't free.")
        ws.cell(1, new, item["name"].strip())._style = copy(ws.cell(1, left)._style)
        for r, row in enumerate(table.rows, 2):
            if not table.empty(row):
                cell = ws.cell(r, new, f"={letter(left)}{r}{item['operator']}{letter(right)}{r}")
                cell._style = copy(ws.cell(r, left)._style)
        return {"column": letter(new), "note": f"Added the column {item['name'].strip()} with a formula in each row"}
    if kind == "hide_columns":
        found = {column(ws, name) for name in item["columns"]}
        show = item.get("show", False)
        _single_columns(ws)
        require(show or any(not ws.column_dimensions[letter(i)].hidden for i in range(1, ws.max_column + 1) if i not in found),
                "At least one column must stay visible.")
        for i in found:
            ws.column_dimensions[letter(i)].hidden = not show
        names = ", ".join(letter(i) for i in sorted(found))
        return {"columns": names, "note": f"{'Showed' if show else 'Hid'} column{'s' * (len(found) != 1)} {names}"}
    old, new = ws.title, item["name"].strip()
    require(new.casefold() not in {s.title.casefold() for s in ws.parent if s is not ws}, "Another sheet has that name.")
    refs = [quote_sheetname(old) + "!", old + "!"]
    for other in ws.parent:
        for row in other.iter_rows():
            for cell in row:
                if cell.data_type == "f" and isinstance(cell.value, str):
                    for ref in refs:
                        cell.value = cell.value.replace(ref, quote_sheetname(new) + "!")
    ws.title = new
    return {"note": f"Renamed the sheet {old} to {new}"}
