"""Changes to whole rows, columns and sheets of a private workbook copy: remove, sort or add rows, mark
cells, add or remove columns, hide them, rename the sheet. The table is found below titles and above signatures."""
from copy import copy
from datetime import date
import re

from llmserver.office_base import OfficeError, require
from . import _dates, _numbers, _xlsx
from ._area import area
from ._numbers import number
from ._tables import details, fits, missing, ordered, sort_keys

KINDS = {  # kind -> (required fields, optional fields), like _excel_edits._FIELDS
    "remove_rows": ({"rows"}, set()),
    "sort_rows": ({"column"}, {"descending"}),
    "add_row": ({"values"}, set()),
    "mark_cells": ({"column", "operator", "value", "color"}, set()),
    "add_column": ({"name"}, {"left", "operator", "right"}),    # an empty one without the three
    "remove_columns": ({"columns"}, set()),
    "hide_columns": ({"columns"}, {"show"}),
    "rename_sheet": ({"name"}, set()),
}
ROWS = ("empty", "duplicate")
COMPARE = {"eq": "=", "ne": "≠", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "contains": "contains"}
MATH = ("+", "-", "*", "/")
COLORS = {"red": "FF9C9C", "orange": "FFC48C", "yellow": "FFF59D", "green": "B5E6A2", "blue": "A9D0F5",
          "purple": "D9C3F0", "pink": "FFC7DE", "gray": "D9D9D9"}
_REF = re.compile(r"(?<![\w.!'])(\$?[A-Z]{1,3}\$?)([1-9]\d*)(?![\w(])")
_CELLS = re.compile(r"\$?[A-Z]{1,3}\$?[1-9]\d*(?::\$?[A-Z]{1,3}\$?[1-9]\d*)?")
_AREA = re.compile(_REF.pattern.removesuffix(r"(?![\w(])") + r"(?::(\$?[A-Z]{1,3}\$?)([1-9]\d*))?(?![\w(])")


def validate(item):
    kind = item["kind"]
    names = [item[k] for k in ("column", "left", "right", "name") if k in item and not (k == "right" and type(item[k]) in (int, float))]
    if kind in ("hide_columns", "remove_columns"):
        require(isinstance(item["columns"], list) and 1 <= len(item["columns"]) <= 50, "Name 1 to 50 columns.")
        names += item["columns"]
    require(all(isinstance(n, str) and len(n) <= 200 and (n.strip() or kind == "mark_cells") for n in names),
            "Use column headers or letters.")
    if kind == "remove_rows":
        require(item["rows"] in ROWS, "Choose empty or duplicate rows.")
    if kind == "add_row":
        require(isinstance(item["values"], list) and 1 <= len(item["values"]) <= 100 and all(
            v is None or type(v) in (int, float, bool) or isinstance(v, str) and len(v) <= 32000 for v in item["values"])
            and any(v not in (None, "") for v in item["values"]), "Give the values of the new row, one for each column.")
    if kind == "mark_cells":
        require(item["operator"] in COMPARE and item["color"] in COLORS, "Choose a comparison and a color.")
        require(isinstance(item["value"], (str, int, float)) and str(item["value"]).strip() != "", "Give the value to compare with.")
    if kind == "add_column" and len(item) > 2:
        require({"left", "operator", "right"} <= item.keys(), "Give left, operator and right, or none of them for an empty column.")
        require(item["operator"] in MATH, "Use + - * or / between two columns, or a column and a number.")
        require(isinstance(item["right"], str) or 0 < abs(item["right"]) < 1e12, "Use a number other than 0.")
    if kind == "rename_sheet":
        require(item["name"].strip() and len(item["name"]) <= 31 and not re.search(r"[\\/*?:\[\]]", item["name"])
                and not item["name"].startswith("'") and not item["name"].endswith("'"),
                r"A sheet name has 1 to 31 characters and none of \ / * ? : [ ].")
    require(all(type(item[k]) is bool for k in ("descending", "show") if k in item), "Use true or false.")


def formula(value):
    return isinstance(value, str) and value.startswith("=")


def _blank(v):
    return v is None or isinstance(v, str) and not v.strip()


def find(ws, results=None):
    """Where the table of a sheet is, and the values of all rows. `results`: {(row, column): the saved result of a formula}"""
    grid = [[(results or {}).get((c.row, c.column), _xlsx.Broken(c.coordinate)) if c.data_type == "f" else
             str(c.value) if isinstance(c.value, list) else c.value for c in row]
            for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=ws.max_column)]
    return area(grid, [m.bounds for m in ws.merged_cells.ranges]), grid


class Table:
    """The table of a sheet: its rows below any titles, above its total row and signatures."""

    def __init__(self, ws, results=None):
        found, self.grid = find(ws, results)
        require(found, "The sheet is empty.")
        self.ws, self.width = ws, ws.max_column
        self.columns, self.names = [c + 1 for c in found.columns], found.names
        self.top = (found.rows[0] if found.rows else found.top + 1)     # the last row of the header
        while self.top > found.top + 1 and all(map(_blank, self.grid[self.top - 1])):
            self.top -= 1
        rows = [[self.grid[i][c] for c in found.columns] for i in found.rows]
        data = {id(row) for row in details(_numbers.Header(self.names), rows)[0]}
        self.data = [i + 1 for i, row in zip(found.rows, rows) if id(row) in data]     # their numbers in Excel
        self.last = self.data[-1] if self.data else self.top

    def column(self, name):
        """The number of the column with this header, or with this letter if no header matches."""
        from openpyxl.utils import column_index_from_string
        want = name.strip().casefold()
        hits = [c for c, header in zip(self.columns, self.names) if header and header.casefold() == want]
        if len(hits) != 1 and re.fullmatch(r"[a-z]{1,2}", want):
            at = column_index_from_string(want)
            if not hits and at <= self.width:
                return at
        require(len(hits) == 1, f"Choose one column from {[n for n in self.names if n][:30]}.")
        return hits[0]

    def name(self, at):
        from openpyxl.utils import get_column_letter
        return dict(zip(self.columns, self.names)).get(at) or get_column_letter(at)

    def values(self, at):
        return [self.grid[r - 1][at - 1] for r in self.data]

    def empty(self, r):
        return all(map(_blank, self.grid[r - 1]))

    def movable(self):
        """Take the rows out, after checking that no formula would then use other cells than now."""
        ws = self.ws
        require(self.data, "There are no rows below the header.")
        self.first = self.top + 1
        require(all(self.empty(r) or r in self.data for r in range(self.first, self.last + 1)),
                "There are total rows between the rows of this table. They can't be moved safely.")
        for m in ws.merged_cells.ranges:
            require(m.max_row <= self.top or m.min_row > self.last, "This needs a table without merged cells in its rows.")
        for other in ws.parent:
            if other is not ws:
                for row in other.iter_rows():
                    for cell in row:
                        require(cell.data_type != "f" or ws.title.casefold() not in str(cell.value).casefold(),
                                "A formula on another sheet uses this one. Its rows can't be moved safely.")
        self.used = max((r for r in range(self.last, len(self.grid) + 1) if not self.empty(r)), default=self.last)
        self.rows = {r: [(c.value, copy(c._style)) for c in row] for r, row in enumerate(
            ws.iter_rows(min_row=self.first, max_row=self.used, max_col=self.width), self.first)}
        self.heights = {r: ws.row_dimensions[r].height for r in self.rows}
        for i in range(self.first, self.last + 1):
            for value, _ in self.rows[i]:
                if formula(value):
                    require("!" not in value and all(
                        int(r[2]) == i if "$" not in r[1][1:] else int(r[2]) <= self.top for r in _REF.finditer(value)),
                            "A formula uses other rows. The rows can't be moved safely.")
        return self

    def write(self, order, new=None):
        """Put the rows back in this order, then a `new` one: [(value, style)]. Rows that aren't named are gone."""
        from openpyxl.formula.translate import Translator
        ws, end = self.ws, self.top + len(order) + bool(new)
        by = end - self.last
        rows = [(self.rows[r], r) for r in order] + ([(new, self.last)] if new else [])
        below = range(self.last + 1, self.used + 1)
        rows += [([(self._follow(v, end) if formula(v) else v, s) for v, s in self.rows[r]], r) for r in below]
        merged = [m.bounds for m in ws.merged_cells.ranges if m.min_row > self.last]
        for left, top, right, bottom in merged:
            ws.unmerge_cells(None, top, left, bottom, right)
        above = {cell: self._follow(cell.value, end) for row in ws.iter_rows(max_row=self.top) for cell in row
                 if cell.data_type == "f"}
        for cell, value in above.items():
            cell.value = value
        for r, (row, was) in enumerate(rows, self.first):
            for c, (value, style) in enumerate(row, 1):
                cell = ws.cell(r, c)
                if r <= end and formula(value) and was != r:
                    value = Translator(value, origin=f"A{was}").translate_formula(f"A{r}")
                cell.value = value
                if isinstance(value, str) and not formula(value):
                    cell.data_type = "s"
                cell._style = copy(style)
            ws.row_dimensions[r].height = self.heights[was]
        last = self.top + len(rows)
        if ws.max_row > last:
            for r in range(last + 1, ws.max_row + 1):
                ws.row_dimensions[r].height = None
            ws.delete_rows(last + 1, ws.max_row - last)
        for left, top, right, bottom in merged:
            ws.merge_cells(None, top + by, left, bottom + by, right)
        for cells in [a for rule in ws.data_validations.dataValidation for a in rule.sqref.ranges] + [
                a for group in ws.conditional_formatting for a in group.sqref.ranges]:
            if cells.max_row >= self.last:      # only with a new row, see _excel_edits._load
                require(cells.min_row <= self.last, "A rule below the table would no longer fit its cells.")
                cells.expand(down=by)
        if ws.print_area:
            ws.print_area = re.sub(r"(?<=[A-Z$])\d+", lambda m: str(int(m[0]) + by * (int(m[0]) >= self.last)),
                                   ws.print_area.replace("$", "").rpartition("!")[2])
        if ws.auto_filter.ref:
            left, _, right = ws.auto_filter.ref.partition(":")
            ws.auto_filter.ref = left + ":" + re.sub(r"\d+$", str(end), right)

    def _follow(self, value, end):
        """A formula outside of the rows: a total over all of them still covers all of them."""
        def moved(m):
            a, b = int(m[2]), int(m[4] or m[2])
            whole = m[4] and a <= self.first and b >= self.last     # first to last row, or more
            require(whole or b <= self.top or a > self.last,
                    "The total uses only some rows. They can't be moved safely.")
            by = end - self.last
            a, b = a + by if a > self.last else a, b + by if b >= self.last else b
            return m[1] + str(a) + (":" + m[3] + str(b) if m[4] else "")
        require("!" not in value, "The total uses another sheet. The rows can't be moved safely.")
        return _AREA.sub(moved, value)


def _remove(table, item):
    table.movable()
    seen, keep = set(), []
    for r in range(table.first, table.last + 1):
        if item["rows"] == "empty":
            gone = table.empty(r)
        else:
            values = tuple(v.strip() if isinstance(v, str) else v for v, _ in table.rows[r] if not formula(v))
            gone = not table.empty(r) and values in seen
            seen.add(values)
        if not gone:
            keep.append(r)
    count = table.last - table.first + 1 - len(keep)
    require(count, f"There are no {item['rows']} rows.")
    table.write(keep)
    return {"rows": count, "note": f"Removed {count} {item['rows']} row{'s' * (count != 1)}"}


def _sort(table, item):
    at = table.column(item["column"])
    table.movable()
    order = list(range(table.first, table.last + 1))
    names = [table.name(c) for c in range(1, table.width + 1)]
    problem = missing([[v] for v in table.values(at)])
    require(not problem, problem)
    keys, unclear = sort_keys(names, [table.grid[r - 1] for r in order], at - 1)
    require(any(k is not None for k in keys), "That column is empty.")
    table.write([order[i] for i in ordered(keys, item.get("descending", False))])
    name = names[at - 1]
    note = (f"Sorted {len(keys)} rows by {name}, "
            f"{'largest or newest' if item.get('descending') else 'smallest or oldest'} first")
    return {"rows": len(keys), "note": f"{note}. {unclear}" if unclear else note}


def _like(table, at, value):
    """(a value for a new row, read as the numbers or dates in its column are, a note if it was unclear)"""
    if not isinstance(value, str):
        return value, ""
    if not value.strip():
        return None, ""
    column = [v for v in table.values(at) if not _blank(v)]
    if column and all(isinstance(v, date) for v in column):
        day = _dates.read(value, not str(table.ws.cell(table.last, at).number_format).lower().startswith("m"))
        require(day, f"{table.name(at)} holds dates. Write {value!r} like 2026-01-31.")
        return day, ""
    amounts = sum(type(v) in (int, float) for v in column)
    if re.fullmatch(r"\s*0\d+\s*", value) or column and amounts * 2 <= len(column):
        return value, ""    # a code, or a column of texts
    rows = [[table.grid[r - 1][c - 1] for c in table.columns] for r in table.data]
    thousands, note = _numbers.Dots(table.names, rows).column(table.columns.index(at), value)
    n = number(value, _numbers.typed(value, thousands))
    return (value, "") if n is None else (int(n) if n == int(n) else float(n), note)


def _add(table, item):
    """Below the last row of data and above a total, which then counts the new row too."""
    given = item["values"]
    table.movable()
    pattern = table.rows[table.last]
    typed = [c for c in table.columns if not formula(pattern[c - 1][0])]
    places = table.columns if len(given) == len(table.columns) else typed
    require(len(given) == len(places), f"Give {len(typed)} values, one for each of {[table.name(c) for c in typed]}. "
                                       "Use null for an empty cell.")
    read = {c: _like(table, c, v) for c, v in zip(places, given) if c in typed}
    values = {c: v for c, (v, _) in read.items()}
    new = [(value if formula(value) else values.get(c), style) for c, (value, style) in enumerate(pattern, 1)]
    order, row = list(range(table.first, table.last + 1)), table.last + 1
    left_typed = [table.name(c) for c in typed if type(values.get(c)) in (int, float) for r in range(row, table.used + 1)
                  if type(table.rows[r][c - 1][0]) in (int, float)]
    table.write(order, new)
    note = ". ".join([f"Added row {row} below the last row of the table", *filter(None, (note for _, note in read.values()))])
    if left_typed:
        note += f". The total below is typed, not calculated, so it doesn't count the new {', '.join(dict.fromkeys(left_typed))}"
    return {"row": row, "note": note}


def _matches(table, at, item):
    cells = [(r, v) for r, v in zip(table.data, table.values(at))]
    hits, _ = fits([table.name(at)], [[v] for _, v in cells], table.name(at), item["operator"], item["value"])
    return [table.ws.cell(r, at) for (r, v), hit in zip(cells, hits) if hit and not _blank(v)]


def _column(ref):
    from openpyxl.utils import column_index_from_string
    return column_index_from_string(re.match(r"\$?([A-Z]{1,3})", ref)[1])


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


def _remove_columns(table, item):
    """Close the gap as Excel does. Whatever would then use other cells than now is refused."""
    from openpyxl.formula import Tokenizer
    from openpyxl.utils import get_column_letter as letter, range_boundaries
    ws, gone = table.ws, {table.column(name) for name in item["columns"]}
    names = ", ".join(table.name(c) for c in sorted(gone))
    require(set(table.columns) - gone, "At least one column must stay.")

    def closed(left, right):
        """Where these columns are afterwards, or None if none of them stays."""
        kept = [c - sum(g < c for g in gone) for c in range(left, right + 1) if c not in gone]
        return (kept[0], kept[-1]) if kept else None

    def cells(ref):
        """A2:F20 afterwards, or None."""
        left, top, right, bottom = range_boundaries(ref.replace("$", ""))
        at = closed(left, right)
        return at and f"{letter(at[0])}{top}:{letter(at[1])}{bottom}"

    def moved(ref):
        ends = [_column(end) for end in ref.split(":")]
        require(not gone & set(range(min(ends), max(ends) + 1)), f"A formula uses the column {names}. Change that formula first, or hide the column.")
        return re.sub(r"[A-Z]+", lambda c: letter(_column(c[0]) - sum(g < _column(c[0]) for g in gone)), ref)
    for other in ws.parent:
        for cell in [c for row in other.iter_rows() for c in row if c.data_type == "f"]:
            if other is not ws:
                require(ws.title.casefold() not in str(cell.value).casefold(), "A formula on another sheet uses this one. Its columns can't be moved safely.")
            elif cell.column not in gone:
                tokens = Tokenizer(cell.value)
                for token in tokens.items:
                    if token.type == token.OPERAND and token.subtype == token.RANGE:
                        require(_CELLS.fullmatch(token.value), "A formula uses more than single cells and areas of this sheet. The columns can't be moved safely.")
                        token.value = moved(token.value)
                cell.value = tokens.render()
    require(not any(f.colId + _column(ws.auto_filter.ref) in gone for f in ws.auto_filter.filterColumn), f"The rows are filtered by {names}. Clear the filter first.")
    merged = [m.bounds for m in ws.merged_cells.ranges]
    for left, top, right, bottom in merged:
        ws.unmerge_cells(None, top, left, bottom, right)
        if left in gone and (stay := next((c for c in range(left, right + 1) if c not in gone), None)):     # a title over the table
            ws.cell(top, stay).value, ws.cell(top, stay)._style = ws.cell(top, left).value, copy(ws.cell(top, left)._style)
    _single_columns(ws)
    looks = {c: ws.column_dimensions.pop(letter(c)) for c in range(1, 257) if letter(c) in ws.column_dimensions}
    for c, look in looks.items():
        if c not in gone:
            to, _ = closed(c, c)
            look.index, look.min, look.max = letter(to), to, to
            ws.column_dimensions[letter(to)] = look
    if ws.auto_filter.ref:
        first = _column(ws.auto_filter.ref)
        for f in ws.auto_filter.filterColumn:
            f.colId -= sum(first <= g < first + f.colId for g in gone)
        ws.auto_filter.ref = cells(ws.auto_filter.ref)
    if ws.print_area:
        ws.print_area = [a for ref in re.findall(r"\$[A-Z]+\$\d+:\$[A-Z]+\$\d+", ws.print_area) if (a := cells(ref))] or None
    if ws.print_title_cols:
        at = closed(*range_boundaries(ws.print_title_cols.replace("$", ""))[::2])
        ws._print_cols = None
        ws.print_title_cols = at and f"{letter(at[0])}:{letter(at[1])}"
    if pane := ws.sheet_view.pane:
        left, down = int(pane.xSplit or 0), int(pane.ySplit or 0)
        left -= sum(g <= left for g in gone)
        ws.freeze_panes = f"{letter(left + 1)}{down + 1}" if left or down else None
    for c in sorted(gone, reverse=True):
        ws.delete_cols(c)
    for left, top, right, bottom in merged:
        if (at := closed(left, right)) and (at[0] < at[1] or top < bottom):
            ws.merge_cells(None, top, at[0], bottom, at[1])
    return {"columns": names, "note": f"Removed the column{'s' * (len(gone) != 1)} {names}"}


def apply(ws, item, results=None):
    """Make one change. Returns what it did, with a note for the reader. `results`: see find()."""
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter as letter, quote_sheetname
    kind, table = item["kind"], None if item["kind"] == "rename_sheet" else Table(ws, results)
    if kind in ("remove_rows", "sort_rows", "add_row"):
        return {"remove_rows": _remove, "sort_rows": _sort, "add_row": _add}[kind](table, item)
    if kind == "remove_columns":
        return _remove_columns(table, item)
    if kind == "mark_cells":
        cells = []
        if item["column"].strip():
            cells = _matches(table, table.column(item["column"]), item)
        for at in () if item["column"].strip() else table.columns:
            try:
                cells += _matches(table, at, item)
            except OfficeError:     # a column of texts has nothing above 1000
                pass
        require(cells, "No cells match.")
        fill = PatternFill("solid", fgColor="FF" + COLORS[item["color"]])
        for cell in cells:
            cell.fill = fill
        return {"cells": len(cells), "note": f"Marked {len(cells)} cell{'s' * (len(cells) != 1)} "
                                             f"{COMPARE[item['operator']]} {item['value']} in {item['color']}"}
    if kind == "add_column":
        name, empty = item["name"].strip(), "left" not in item
        left, fixed = table.columns[-1] if empty else table.column(item["left"]), item["right"] if isinstance(item.get("right"), (int, float)) else None
        right = left if empty or fixed is not None else table.column(item["right"])
        require(name.casefold() not in {n.casefold() for n in table.names}, "That column exists already.")
        for at in () if empty else (left, right):
            require(all(v is None or isinstance(v, _xlsx.Broken) or type(v) in (int, float) for v in table.values(at)),
                    f"The column {table.name(at)} holds text. Turn it into numbers first.")
        new = table.columns[-1] + 1
        require(all(ws.cell(r, new).value is None for r in range(1, ws.max_row + 1)) and new <= 256, "The next column isn't free.")
        ws.cell(table.top, new, name)._style = copy(ws.cell(table.top, left)._style)
        for r in () if empty else table.data:
            cell = ws.cell(r, new, f"={letter(left)}{r}{item['operator']}" + (f"{letter(right)}{r}" if fixed is None else f"{fixed:.10g}" if fixed > 0 else f"({fixed:.10g})"))
            cell._style = copy(ws.cell(r, left)._style)
        return {"column": letter(new), "note": f"Added the {'empty ' * empty}column {name}{'' if empty else ' with a formula in each row'}"}
    if kind == "hide_columns":
        found = {table.column(name) for name in item["columns"]}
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
    refs = re.compile(rf"(?<![\w.'!])(?:{re.escape(quote_sheetname(old))}|{re.escape(old)})!")
    for other in ws.parent:
        for row in other.iter_rows():
            for cell in row:
                if cell.data_type == "f" and isinstance(cell.value, str):
                    cell.value = refs.sub(lambda _: quote_sheetname(new) + "!", cell.value)
    ws.title = new
    return {"note": f"Renamed the sheet {old} to {new}"}
