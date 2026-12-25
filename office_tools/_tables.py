"""Reads a table from a workbook or a CSV file, and writes one to a new workbook."""
import csv
import io
import re
from collections import OrderedDict
from contextlib import contextmanager
from copy import copy
from functools import partial
from threading import Lock
from time import monotonic

from llmserver.office_base import OfficeError, require
from llmserver.raw_files import decode_text
from . import _dates, _numbers, _xlsx
from ._excel_arithmetic import read_rows
from ._numbers import number
from ._xlsx import values

MAX_CELLS = 250000
MIXED = "Some dates in {} have the day first and others the month. Write them all alike first."
PERCENT = "This column has percentages. Write the limit with a percent sign, such as 5%."


@contextmanager
def workbook(store, file_id, edit=False):
    from openpyxl import load_workbook
    from openpyxl.utils import range_boundaries

    raw = store.read(file_id, {"xlsx"})
    parts = _xlsx.package(raw)
    if edit:
        # Normal mode expands merged ranges into cells, even if the XML is tiny.
        budget = MAX_CELLS
        for name, data in parts.items():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                root = _xlsx.xml(data)
                budget -= sum(1 for _ in root.iter(_xlsx.MAIN + "c"))
                for merge in root.iter(_xlsx.MAIN + "mergeCell"):
                    a, b, c, d = range_boundaries(merge.get("ref"))
                    budget -= (c-a+1) * (d-b+1)
                require(budget >= 0, "Workbook too large for editing.")
    book = load_workbook(io.BytesIO(raw), read_only=not edit, keep_links=False)
    try:
        if not edit:
            for ws in book.worksheets:
                ws._max_row, ws._max_column = _xlsx.size(parts[ws._worksheet_path])
        yield book
    finally:
        book.close()


def worksheet(book, sheet):
    if not sheet and len(book.worksheets) == 1:
        return book.worksheets[0]
    names = [s.title for s in book.worksheets]
    if sheet not in names:
        raise OfficeError("SHEET_NOT_FOUND", f"Specify one sheet from {names[:20]}.")
    return book[sheet]


# FileStore assigns a new immutable ID to every upload and export. Check
# ownership and expiry before every hit. Retain only small tables, never workbooks.
_tables = OrderedDict()
_table_lock = Lock()


def table(store, file_id, sheet="", *, header_row=1, cell_range="", arithmetic=False):
    require(type(arithmetic) is bool, "Specify arithmetic as true or false.")
    meta = store.get(file_id)
    if not getattr(store, "cache_tables", False):
        return _read_table(store, file_id, sheet, header_row, cell_range, arithmetic)
    key = (store.user, file_id, meta["created"], sheet, header_row, cell_range, arithmetic)
    with _table_lock:
        now = monotonic()
        while _tables and next(iter(_tables.values()))[0] <= now:
            _tables.popitem(last=False)
        cached = _tables.get(key)
    if cached:
        _, headers, rows = cached
        return copy(headers), [list(row) for row in rows]
    headers, rows = _read_table(store, file_id, sheet, header_row, cell_range, arithmetic)
    if (len(headers)*(len(rows)+1) <= 10000 and
            sum(len(str(v)) for row in [headers, *rows] for v in row) <= 100000):
        with _table_lock:
            _tables.pop(key, None)
            _tables[key] = monotonic()+60, copy(headers), tuple(map(tuple, rows))
            while len(_tables) > 16:
                _tables.popitem(last=False)
    return headers, rows


def _read_table(store, file_id, sheet, header_row=1, cell_range="", arithmetic=False):
    require(type(header_row) is int and 1 <= header_row <= 1048576, "Use a positive header row.")
    ext = store.get(file_id)["name"].lower().rsplit(".", 1)[-1]
    if ext in ("csv", "tsv"):
        require(not sheet, "CSV and TSV files have no worksheets.")
        require(not cell_range, "Use header_row for a text table.")
        text = decode_text(store.read(file_id, {ext}))
        sign = _numbers.separator(text) if ext == "csv" else "\t"
        reader = csv.reader(io.StringIO(text), delimiter=sign)
        rows = []
        for i, row in enumerate(reader, 1):
            if i < header_row:
                continue
            require(len(row) <= 100 and (len(rows)+1)*max(1, len(row)) <= MAX_CELLS, "Table too large.")
            if row:
                rows.append(row)
    else:
        with workbook(store, file_id) as book:
            ws = worksheet(book, sheet)
            bounds = table_bounds(ws, header_row, cell_range)
            if arithmetic:
                rows = list(read_rows(ws, **bounds, header=True))
            else:
                rows = []
                for row in ws.iter_rows(**bounds):
                    require(all(c.data_type not in ("f", "e") for c in row),
                            "Formula or error cells found. Export values before analysis.")
                    rows.append(values(c.value for c in row))
    require(rows, "Empty table.")
    headers = _numbers.Header(str(v).strip() if v is not None else "" for v in rows[0])
    headers.likely = ext == "csv" and sign == ";"
    require(all(headers) and len(set(headers)) == len(headers), "First row must contain unique, nonblank headers.")
    require(all(len(row) == len(headers) for row in rows), "Table rows must match header width.")
    return headers, [row for row in rows[1:] if any(v not in (None, "") for v in row)]


def index(headers, column):
    """The column with this header. "revenue" also finds "Revenue" if no other header fits."""
    if column in headers:
        return headers.index(column)
    near = [i for i, h in enumerate(headers) if h.casefold() == str(column).strip().casefold()]
    if len(near) != 1:
        raise OfficeError("COLUMN_NOT_FOUND", f"Choose an exact column from {headers}.")
    return near[0]


def reader(headers, rows, column):
    """(function that reads this column's values as numbers, a note if an amount like 25.000 was unclear)"""
    thousands, note = _numbers.Dots(headers, rows).column(column if type(column) is int else index(headers, column))
    return partial(number, thousands=thousands), note


def sort_keys(headers, rows, column, source=()):
    """(a comparable value for each row: a date, a number or else its text, None for a row that belongs at the end; a
    note about cells that were hard to read). `column`: its header or its position. `source`: all rows of the table, if
    these are only some of them."""
    i = column if type(column) is int else index(headers, column)
    cells = [row[i] for row in rows]
    filled = [v for v in cells if v is not None and str(v).strip()]
    day_first, day_note = _dates.Order(headers, source or rows).column(i)
    require(day_first is not None, MIXED.format(headers[i]))
    for read, note in ((partial(_dates.read, day_first=day_first), day_note),
                       reader(headers, source or rows, i)):
        odd = [v for v in filled if read(v) is None]
        if not odd or len(odd) * 2 < len(filled):
            if odd:
                last = f"Rows whose {headers[i]} is like {str(odd[0])[:30]!r} are at the end"
                note = f"{note}. {last}" if note else last
            return [read(v) for v in cells], note
    return [str(v).strip().casefold() if v is not None and str(v).strip() else None for v in cells], ""


def ordered(keys, descending=False):
    """The positions of the keys in order, with those that are None last."""
    filled = sorted((i for i, k in enumerate(keys) if k is not None), key=lambda i: keys[i], reverse=descending)
    return filled + [i for i, k in enumerate(keys) if k is None]


def in_order(headers, rows, column, descending=False, source=()):
    """(the rows sorted by a column, with its empty cells last; a note)"""
    keys, note = sort_keys(headers, rows, column, source)
    return [rows[i] for i in ordered(keys, descending)], note


def noted(*notes):
    """The notes about unclear amounts, for the result of an operation."""
    notes = [n + "." for n in dict.fromkeys(notes) if n]
    return {"note": " ".join(notes)} if notes else {}


def put(ws, rows, start="A1"):
    from openpyxl.utils.cell import coordinate_to_tuple

    require(re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", start), "Use one start cell like B2.")
    r, c = coordinate_to_tuple(start.upper())
    require(r+len(rows)-1 <= 1048576 and c+max(map(len, rows))-1 <= 16384, "Outside Excel limits.")
    for i, row in enumerate(rows, r):
        for j, value in enumerate(row, c):
            cell = ws.cell(i, j)
            if isinstance(value, str):
                require(len(value) <= 32767, "Cell text exceeds the Excel limit.")
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"  # Including formulas supplied by the model or imported from CSV.


def save_book(store, book, filename):
    buffer = io.BytesIO()
    book.save(buffer)
    return store.save(filename, "xlsx", buffer.getvalue())


def create(store, rows, filename, sheet="Data"):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    require(0 < len(sheet) <= 31 and not re.search(r"[\\/*?:\[\]]", sheet), "Invalid sheet name.")
    book = Workbook()
    ws = book.active
    ws.title = sheet
    put(ws, rows)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, cell in enumerate(ws[1], 1):
        cell.fill = PatternFill("solid", fgColor="143858")
        cell.font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[get_column_letter(i)].width = min(42, max(16, len(str(cell.value))+4))
    return save_book(store, book, filename)


def table_bounds(ws, header_row, cell_range):
    """Use an explicit rectangle for sheets containing titles, notes or several tables."""
    from openpyxl.utils import range_boundaries

    left, top, right, bottom = 1, header_row, ws.max_column, ws.max_row
    if cell_range:
        require(header_row == 1 and re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}:[A-Za-z]{1,3}[1-9]\d{0,6}", cell_range),
                "Use one rectangular range including the header, or header_row.")
        left, top, right, bottom = range_boundaries(cell_range.upper())
    require(right and bottom and ws.max_column and ws.max_row and
            left <= right <= min(16384, ws.max_column) and top <= bottom <= min(1048576, ws.max_row),
            "Choose a range within the worksheet.")
    require(right-left < 100 and (right-left+1)*(bottom-top+1) <= MAX_CELLS,
            "Use a table up to 100 columns and 250,000 cells.")
    return dict(min_row=top, min_col=left, max_row=bottom, max_col=right)
