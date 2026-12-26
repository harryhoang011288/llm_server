"""Changes to whole rows, columns and sheets of a private workbook copy: remove, sort or add rows, mark cells, add a
calculated column, hide columns, rename the sheet. The table is found as its reader sees it: below titles, above totals
and signatures."""
from copy import copy
import re

from llmserver.office_mcp import OfficeError
from . import _numbers, _order
from ._excel_moves import Moves
from ._mcp_tables import (NO_RESULT, Day, _dates, _plain, details, index, matches, missing, number, require, sort_keys)
from .analyze_table import Broken, area

KINDS = {  # kind -> (required fields, optional fields), like _excel_edits._FIELDS
    "remove_rows": ({"rows"}, set()),
    "sort_rows": ({"column"}, {"descending"}),
    "add_row": ({"values"}, set()),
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
_COUNTER = re.compile(r"stt|tt|số tt|số thứ tự|thứ tự|no\.?|#|nr\.?", re.I)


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
    if kind == "add_row":
        require(isinstance(item["values"], list) and 1 <= len(item["values"]) <= 100
                and any(v not in (None, "") for v in item["values"]), "Give the values of the new row, one for each column.")
    if kind == "mark_cells":
        require(item["operator"] in COMPARE and item["color"] in COLORS
                and type(item["value"]) in (int, float, str) and str(item["value"]).strip() != "",
                f"Use one of {', '.join(COMPARE)}, a value and one of {', '.join(COLORS)}.")
    if kind == "add_column":
        require(item["operator"] in MATH, "Combine two columns with + - * or /.")
    if kind == "rename_sheet":
        require(1 <= len(item["name"].strip()) <= 31 and not re.search(r"[\\/*?:\[\]\x00-\x1f]", item["name"])
                and not item["name"].startswith("'") and not item["name"].endswith("'"),
                r"A sheet name has 1 to 31 characters and none of \ / * ? : [ ].")
    require(all(type(item[k]) is bool for k in ("descending", "show") if k in item), "Use true or false.")


class Table:
    """The table of a sheet. Its rows and columns have the numbers they have in Excel."""

    def __init__(self, ws, shown):
        """`shown`: the values of all rows of the sheet, from Results.rows"""
        from openpyxl.utils import get_column_letter
        self.ws, self.shown = ws, shown
        self.top, names, self.columns, self.rows, self.data, self.total, self.below = 1, [], [], [], [], None, False
        found = area(shown, [cells.bounds for cells in ws.merged_cells.ranges])
        if found:
            self.top, names, self.columns = found.top + 1, found.names, [c + 1 for c in found.columns]
            rows = {i + 1: [shown[i][c] for c in found.columns] for i in found.rows}
            data = {id(row) for row in details(_numbers.Header(names), list(rows.values()))[0]}
            self.rows, self.data = [r for r in rows if id(rows[r]) in data], [row for row in rows.values() if id(row) in data]
        # What to call the columns: a header can be missing or stand above two of them.
        self.names = _numbers.Header(name if name and names.count(name) == 1 else f"{name} ({get_column_letter(c)})".strip()
                                     for name, c in zip(names, self.columns))
        self.double = {name for name in names if names.count(name) > 1}
        if self.rows:
            filled = [r for r, row in enumerate(shown, 1) if any(v is not None for v in row)]
            self.last = self.rows[-1]
            self.first = 1 + max(r for r in filled if r < self.rows[0])     # a total can stand above the data too
            self.mixed = any(self.rows[0] < r < self.last and r not in self.rows for r in filled)
            self.below = filled[-1] > self.last
            self.total = next((r for r in filled if r > self.last and any(
                isinstance(v, (int, float, Broken)) for v in shown[r - 1])), None)

    def column(self, name):
        """The number of the column with this header, or with this letter if no header matches."""
        from openpyxl.utils import column_index_from_string
        want = name.strip()
        require(not any(_plain(want) == _plain(other) for other in self.double), "Two columns have that name. Use a letter.")
        if re.fullmatch(r"[A-Za-z]{1,2}", want) and not any(_plain(want) == _plain(other) for other in self.names):
            at = column_index_from_string(want.upper())
            if at <= max(self.ws.max_column, len(self.shown[0]) if self.shown else 0):
                return at
        return self.columns[index(self.names, want)]

    def name(self, at):
        return self.names[self.columns.index(at)] if at in self.columns else f"column {at}"

    def values(self, at):
        """The values of a column in the rows of data"""
        return [self.shown[r - 1][at - 1] if at <= len(self.shown[0]) else None for r in self.rows]

    def table(self, at):
        """(headers, rows, name of a column) for the functions of _mcp_tables, also for a column next to the table"""
        if at in self.columns:
            return self.names, self.data, self.name(at)
        return _numbers.Header([self.name(at)]), [[v] for v in self.values(at)], self.name(at)

    def beside(self):
        """A cell next to the table, between its first and last row"""
        from openpyxl.utils import get_column_letter
        return next((f"{get_column_letter(c)}{r}" for r in range(self.first, self.last + 1)
                     for c, v in enumerate(self.shown[r - 1], 1) if v is not None and c not in self.columns), "")

    def blank(self, r):
        """Whether a row shows nothing"""
        return r > len(self.shown) or all(v is None or isinstance(v, str) and not v.strip() for v in self.shown[r - 1])

    def counter(self):
        """The place of a column that only numbers the rows, such as STT"""
        for c, name in enumerate(self.names):
            numbers = [row[c] for row in self.data]
            if _COUNTER.fullmatch(name.strip()) or len(numbers) > 2 and numbers == list(range(1, len(numbers) + 1)):
                return c


def formula(cell):
    return cell.data_type == "f"


def _remove(table, item, results):
    ws, rows = table.ws, item["rows"]
    # Without a total or notes below, also the prepared empty rows further down.
    end = table.total - 1 if table.total else table.last if table.below else max(max(ws._cells)[0], table.last)
    if rows == "empty":
        gone = {r for r in range(table.first, end + 1) if table.blank(r) and not (
            r > table.last and any(formula(cell) for cell in ws[r]))}
        seen = {r for r in gone if r < table.last or any(cell.has_style for cell in ws[r])}
    else:
        cell = table.beside()
        require(not cell, f"{cell} is next to the table. Rows of the table can't be removed without it.")
        skip, known, seen = table.counter(), set(), set()
        for r, row in zip(table.rows, table.data):
            values = tuple(_plain(v) if isinstance(v, str) else (type(v), v) for c, v in enumerate(row) if c != skip)
            if values in known:
                seen.add(r)
            known.add(values)
        gone = seen
    require(seen, f"There are no {rows} rows.")
    Moves(ws, table.first, end, [r for r in range(table.first, end + 1) if r not in gone]).apply(results)
    return {"rows": len(seen), "note": f"Removed {len(seen)} {rows} row{'s' * (len(seen) != 1)}"}


def _sort(table, item, results):
    at, descending = table.column(item["column"]), item.get("descending", False)
    require(not table.mixed, "There are total rows between the rows of this table. Sorting would mix them up.")
    headers, rows, name = table.table(at)
    values = [[row[headers.index(name)]] for row in rows]
    require(not missing(values), NO_RESULT.format(missing(values)))
    keys, note = sort_keys(headers, rows, name)
    require(any(keys), "That column is empty.")
    order = [table.rows[i] for i in _order.places(keys, descending)]
    order += [r for r in range(table.first, table.last + 1) if r not in table.rows]
    Moves(table.ws, table.first, table.last, order, columns=set(table.columns) if table.beside() else None).apply(results)
    done = f"Sorted {len(keys)} rows by {name}, {'largest or newest' if descending else 'smallest or oldest'} first"
    return {"rows": len(keys), "note": ". ".join(filter(None, (done, note)))}


def _like(table, c, value):
    """A value for a new row, read as the numbers or dates in its column are"""
    column = [row[c] for row in table.data if row[c] is not None]
    if value in (None, "") or type(value) is bool:
        return None if value == "" else value, None
    if column and all(isinstance(v, Day) for v in column):
        (*_, day), _ = _dates(table.names, table.data, c, value)
        require(day, f'{table.names[c]} holds dates. Write "{value}" like 2026-02-28.')
        return day, column[-1].format
    numbers = sum(type(v) in (int, float) for v in column)
    if isinstance(value, str) and (numbers * 2 > len(column) or not column) and not re.fullmatch(r"0\d+", value.strip()):
        thousands = _numbers.Dots(table.names, table.data).column(c, value)[0]
        n = number(value, _numbers.typed(value, thousands or thousands is None and _numbers.dong(value)))
        if n is not None:
            return int(n) if n == int(n) else float(n), None
        if value.strip().endswith("%") and (n := number(value.strip()[:-1], _numbers.typed(value, False))) is not None:
            return float(n / 100), None
    if not isinstance(value, str) and column and not numbers:
        return str(value), None     # a phone number or a code among texts
    return value, None


def _add_row(table, item, results):
    from openpyxl.formula.translate import Translator
    from openpyxl.utils import get_column_letter
    ws, last, given = table.ws, table.last, item["values"]
    pattern = {at: ws.cell(last, at) for at in table.columns}
    typed = [c for c, at in enumerate(table.columns) if not formula(pattern[at])]
    counter = table.counter()
    for places in (range(len(table.columns)), typed, *(
            [c for c in some if c != counter] for some in (range(len(table.columns)), typed) if counter is not None)):
        if len(places) == len(given):
            break
    else:
        raise OfficeError("INVALID_ARGUMENT", f"Give {len(typed)} values, one for each of "
                                              f"{', '.join(table.names[c] for c in typed)[:1500]}. Use null for an empty cell.")
    values = {table.columns[c]: _like(table, c, v) for c, v in zip(places, given) if c in typed}
    if counter in typed and (counter not in places or given[list(places).index(counter)] in (None, "")):
        numbers = [row[counter] for row in table.data if type(row[counter]) is int]
        values[table.columns[counter]] = (numbers[-1] + 1 if numbers else None), None
    # Use a prepared row below the last one, but keep an empty row in front of a total or a signature.
    new = last + 1
    free = table.blank(new) and (not table.below or table.blank(new + 1))
    cell = table.beside()
    require(free or not cell, f"{cell} is next to the table. A row can't be added without moving it.")
    Moves(ws, table.first, last, [*range(table.first, last + 1), None], below=0 if free else 1).apply(results)
    if ws.row_dimensions[new].height is None:
        ws.row_dimensions[new].height = ws.row_dimensions[last].height
    for at, above in pattern.items():
        cell = ws.cell(new, at)
        if not cell.has_style:
            cell._style = copy(above._style)
        if formula(above):
            if not formula(cell):
                cell.value = Translator(above.value, origin=f"A{last}").translate_formula(f"A{new}")
            continue
        value, shown_as = values[at]
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
        elif shown_as:
            cell.number_format = shown_as
    results.forget(ws, [(new, at) for at in table.columns])
    note = f"Added row {new} below the last row of the table"
    total = table.total and table.total + (0 if free else 1)
    fixed = [table.name(at) for at in table.columns if total and values.get(at, "x")[0] not in (None, "x")
             and type(ws.cell(total, at).value) in (int, float)]
    if fixed:
        note += f". The total in row {total} is typed, not calculated, so {', '.join(fixed)} there is still the old one"
    return {"row": new, "cells": [f"{get_column_letter(table.columns[0])}{new}:{get_column_letter(table.columns[-1])}{new}"],
            "note": note}


def _mark(table, item, results):
    from openpyxl.styles import PatternFill
    columns = [table.column(item["column"])] if item["column"].strip() else table.columns
    cells, problem = [], None
    for at in columns:
        headers, rows, name = table.table(at)
        try:
            fits, _ = matches(headers, rows, name, item["operator"], item["value"])
        except OfficeError as e:    # the column holds no numbers or dates
            problem = problem or e
            continue
        problem = OfficeError("INVALID_ARGUMENT", "No cells match.")
        cells += [table.ws.cell(r, at) for r, fit, v in zip(table.rows, fits, table.values(at)) if fit and v is not None]
    if not cells:
        raise problem
    fill = PatternFill("solid", fgColor="FF" + COLORS[item["color"]])
    for cell in cells:
        cell.fill = fill
    return {"cells": len(cells), "note": f"Marked {len(cells)} cell{'s' * (len(cells) != 1)} "
                                         f"{COMPARE[item['operator']]} {item['value']} in {item['color']}"}


def _add_column(table, item, results):
    from openpyxl.utils import get_column_letter as letter
    ws, name, sign = table.ws, item["name"].strip(), item["operator"]
    left, right = table.column(item["left"]), table.column(item["right"])
    require(_plain(name) not in map(_plain, table.names), "That column exists already.")
    days = 0
    for at in (left, right):
        cells = [ws.cell(r, at) for r in table.rows]
        days += any(cell.is_date for cell in cells)
        require(all(cell.value is None or formula(cell) or cell.is_date or type(cell.value) in (int, float) for cell in cells),
                f"The column {table.name(at)} holds text. Turn it into numbers first.")
    require(not days or days == 2 and sign == "-", "Only the days between two dates can be calculated.")
    new, end = table.columns[-1] + 1, table.total or table.last
    require(new <= 256 and all(ws.cell(r, new).value is None for r in range(table.top, end + 1)), "The next column isn't free.")

    def put(r, value):
        cell = ws.cell(r, new, value)
        cell._style = copy(ws.cell(r, left)._style)
        if days:
            cell.number_format = "0"
        elif sign == "/" and "." not in cell.number_format:
            cell.number_format = "#,##0.00"
        return cell

    for r in range(table.top, table.first):
        ws.cell(r, new)._style = copy(ws.cell(r, left)._style)
    ws.cell(table.top, new, name)
    for r in table.rows:
        put(r, f"={letter(left)}{r}{sign}{letter(right)}{r}")
    if table.total and not days and any(table.shown[table.total - 1][at - 1] is not None for at in (left, right)):
        r = table.total
        put(r, f"={letter(left)}{r}/{letter(right)}{r}" if sign == "/" else
            f"=SUM({letter(new)}{table.first}:{letter(new)}{table.last})")
    return {"column": letter(new), "note": f"Added the column {name} with a formula in each row"}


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


def _hide(table, item, results):
    from openpyxl.utils import get_column_letter as letter
    ws, found, show = table.ws, {table.column(name) for name in item["columns"]}, item.get("show", False)
    _single_columns(ws)
    require(show or any(not ws.column_dimensions[letter(i)].hidden for i in range(1, ws.max_column + 1) if i not in found),
            "At least one column must stay visible.")
    for i in found:
        ws.column_dimensions[letter(i)].hidden = not show
    names = ", ".join(letter(i) for i in sorted(found))
    return {"columns": names, "note": f"{'Showed' if show else 'Hid'} column{'s' * (len(found) != 1)} {names}"}


def _rename(ws, item, results):
    from openpyxl.utils import quote_sheetname
    book, old, new = ws.parent, ws.title, item["name"].strip()
    require(new.casefold() not in {s.title.casefold() for s in book if s is not ws}, "Another sheet has that name.")
    # 'My Sheet'! or Sheet!, but neither another sheet that ends like it nor a text in quotes
    prefix = re.compile(rf"\"[^\"]*\"|(?<![\w.'])(?:{re.escape(quote_sheetname(old))}|'{re.escape(old)}'|{re.escape(old)})!", re.I)

    def renamed(text):
        return prefix.sub(lambda m: m[0] if m[0].startswith('"') else quote_sheetname(new) + "!", text)
    for sheet in book.worksheets:
        for cell in sheet._cells.values():
            if formula(cell) and isinstance(cell.value, str):
                cell.value = renamed(cell.value)
        for group in sheet.conditional_formatting:
            for rule in group.rules:
                rule.formula = [renamed(text) if isinstance(text, str) else text for text in rule.formula]
        for rule in sheet.data_validations.dataValidation:
            rule.formula1, rule.formula2 = (renamed(text) if isinstance(text, str) else text
                                            for text in (rule.formula1, rule.formula2))
    for names in (book.defined_names, *(sheet.defined_names for sheet in book.worksheets)):
        for name in names.values():
            name.attr_text = name.attr_text and renamed(name.attr_text)
    results.rename(old, new)
    ws.title = new
    return {"note": f"Renamed the sheet {old} to {new}"}


def apply(ws, item, results):
    """Make one change. Returns what it did, with a note for the reader."""
    kind = item["kind"]
    if kind == "rename_sheet":
        return _rename(ws, item, results)
    table = Table(ws, results.rows(ws))
    require(table.rows or kind == "hide_columns", "There are no rows below the header.")
    return {"remove_rows": _remove, "sort_rows": _sort, "add_row": _add_row, "mark_cells": _mark, "add_column": _add_column,
            "hide_columns": _hide}[kind](table, item, results)
