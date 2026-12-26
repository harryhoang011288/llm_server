"""Small, composable spreadsheet operations. Derived tables are ordinary downloadable XLSX files."""

import csv
from collections import Counter, OrderedDict
from copy import copy
from datetime import date, time, timedelta
from threading import Lock
from time import monotonic
import io
import math
import operator
import re
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from functools import partial
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import Field

from llmserver.extract import _decode_text
from llmserver.office_mcp import OfficeError, tool
from office_tools import _details, _numbers, _order, _xlsx
from office_tools._mcp_files import FileId

Rows = Annotated[list[Annotated[list[str | int | float | bool | None], Field(min_length=1, max_length=100)]],
                 Field(min_length=1, max_length=500)]
MAX_CELLS = 250000
_ERRORS = ("#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!")


def require(condition, message):
    if not condition:
        raise OfficeError("INVALID_ARGUMENT", message)


class Day(str):
    """A date or time of an Excel cell. It reads as text, and a new workbook gets the real date in its own format."""
    value, format = None, "General"


@contextmanager
def workbook(store, file_id, edit=False, results=False):
    """`results`: formulas give the values that the file holds for them."""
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
    book = load_workbook(io.BytesIO(raw), read_only=not edit, keep_links=False, data_only=results)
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


def values(row):
    return [v if isinstance(v, (int, float, str, type(None))) else str(v).removesuffix(" 00:00:00") for v in row]


def saved_rows(book, ws, **bounds):
    """The rows of a range in a workbook opened with `results`, and the formats of their numbers. A formula without a
    result in the file becomes a text that knows its cell (`at`)."""
    from .analyze_table import Broken

    raw = book._archive.read(ws._worksheet_path)
    marks = _xlsx.markers(book._archive, ws._worksheet_path) if re.search(rb"<(?:\w+:)?f[ >/]", raw) else {}
    rows, formats = [], []
    for record in ws.iter_rows(**bounds):
        row, shown = [], []
        for cell in record:
            value, style = cell.value, None
            if value is None and marks.get(getattr(cell, "coordinate", "")) == _xlsx.UNKNOWN:
                value = Broken(_xlsx.UNKNOWN)
                value.at = cell.coordinate
            elif isinstance(value, (date, time, timedelta)):
                day = Day(*values([value]))
                day.value, day.format = value, cell.number_format
                value = day
            elif type(value) in (int, float) and len(rows) < 200:
                style = cell.number_format
            row.append(value)
            shown.append(style)
        rows.append(row)
        if len(rows) <= 200:
            formats.append(shown)
    return rows, formats


def missing(rows):
    """The cell of the first formula that the file has no result for."""
    return next((v.at for row in rows for v in row if v == _xlsx.UNKNOWN and hasattr(v, "at")), "")


NO_RESULT = "Formula in {} has no saved result. Open the file in Excel, save it and attach it again."


@tool
def excel_inspect(store, file_id: FileId, detail: dict | None = None):
    """Discover worksheet names, dimensions and first-row headers before reading or analyzing an XLSX."""
    from ._excel_navigation import inspect_sheets
    return inspect_sheets(store, file_id, detail)


@tool
def excel_read(store, file_id: FileId, cell_range: str, sheet: str = "", arithmetic: bool = False):
    """Read an XLSX A1 range like A1:D20, up to 100 rows and 30 columns. Formulas are text unless arithmetic is enabled."""
    from openpyxl.utils import range_boundaries

    require(re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d{0,6}(:[A-Za-z]{1,3}[1-9]\d{0,6})?", cell_range),
            "Use an A1 range, e.g. A1:F20.")
    a, b, c, d = range_boundaries(cell_range.upper())
    require(0 <= c-a < 30 and 0 <= d-b < 100 and c <= 16384 and d <= 1048576, "Use a smaller valid range.")
    with workbook(store, file_id) as book:
        ws = worksheet(book, sheet)
        if not arithmetic:
            return {"sheet": ws.title, "rows": [values(row) for row in ws.iter_rows(
                min_col=a, min_row=b, max_col=c, max_row=d, values_only=True)]}
    title, rows = calculated(store, file_id, sheet, dict(min_col=a, min_row=b, max_col=c, max_row=d))
    return {"sheet": title, "rows": rows}


def calculated(store, file_id, sheet, bounds, arithmetic=True):
    """(sheet name, the values of a range): the results of its formulas that the file holds. If it has none for one of
    them, `arithmetic` calculates simple ones on earlier cells of their row."""
    with workbook(store, file_id, results=True) as book:
        ws = worksheet(book, sheet)
        title, rows = ws.title, saved_rows(book, ws, **bounds)[0]
    if at := missing(rows):
        require(arithmetic, NO_RESULT.format(at))
        from ._excel_arithmetic import read_rows
        with workbook(store, file_id) as book:
            rows = list(read_rows(worksheet(book, sheet), **bounds))
    return title, rows


def put(ws, rows, start="A1"):
    from openpyxl.utils.cell import coordinate_to_tuple

    require(re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", start), "Use one start cell like B2.")
    r, c = coordinate_to_tuple(start.upper())
    require(r+len(rows)-1 <= 1048576 and c+max(map(len, rows))-1 <= 16384, "Outside Excel limits.")
    formats = getattr(rows[0], "formats", ())
    for i, row in enumerate(rows, r):
        for j, value in enumerate(row, c):
            cell = ws.cell(i, j)
            if isinstance(value, Day):
                cell.value, cell.number_format = value.value, value.format
                continue
            if isinstance(value, str):
                require(len(value) <= 32767, "Cell text exceeds the Excel limit.")
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"  # Including formulas supplied by the model or imported from CSV.
            elif formats and formats[j - c] and type(value) in (int, float):
                cell.number_format = formats[j - c]


def save_book(store, book, filename, results=None):
    buffer = io.BytesIO()
    book.save(buffer)
    return store.save(filename, "xlsx", _xlsx.with_results(buffer.getvalue(), [results]) if results else buffer.getvalue())


def total_row(rows):
    """(whether the first row holds data, what _details.sums finds) for the rows of a new workbook."""
    def read(_, v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    # 2025 can be a header. A model sometimes leaves the headers out.
    bare = any(read(0, v) is not None and not (isinstance(v, int) and 1900 <= v <= 2100) for v in rows[0])
    header, body = ([], rows) if bare else (rows[0], rows[1:])
    return bare, _details.sums(header, body, read, True)


def create(store, rows, filename, sheet="Data", totals=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    require(0 < len(sheet) <= 31 and not re.search(r"[\\/*?:\[\]]", sheet), "Invalid sheet name.")
    book = Workbook()
    ws = book.active
    ws.title = sheet
    put(ws, rows)
    bare, total = total_row(rows) if totals else (False, None)
    if not bare:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{total[0] + 1}" if total else ws.dimensions
    for i, cell in enumerate(ws[1], 1):
        if not bare:
            cell.fill = PatternFill("solid", fgColor="143858")
            cell.font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[get_column_letter(i)].width = min(42, max(16, len(str(cell.value))+4))
    results = _details.put_sums(ws, 1 if bare else 2, total) if total else {}
    return save_book(store, book, filename, results)


@tool(writes=True)
def excel_create(store, rows: Rows, filename: str = "Workbook.xlsx", sheet: str = "Data", totals: bool = False):
    """Create XLSX from a matrix of literal values. Include column headers as the first row. totals adds a row with real sums."""
    return create(store, rows, filename, sheet, totals)


@tool(writes=True)
def excel_write(store, file_id: FileId, rows: Rows, start_cell: str, sheet: str = "", filename: str = "Edited.xlsx"):
    """Write literal rows from start_cell (e.g. B2) to a new XLSX copy. Use for simple sheets, advanced features can be lost."""
    with workbook(store, file_id, edit=True) as book:
        put(worksheet(book, sheet), rows, start_cell)
        return save_book(store, book, filename)


@tool(writes=True)
def excel_batch(store, file_id: FileId, changes: Annotated[list[dict], Field(min_length=1, max_length=50)],
                sheet: str = "", filename: str = "Edited.xlsx"):
    """Apply explicit changes to one worksheet of a new copy. Use formula only for a requested formula."""
    from ._excel_edits import edit
    return edit(store, file_id, sheet, filename, changes)


@tool
def data_analyze(store, file_id: FileId, analysis: dict, sheet: str = ""):
    """Calculate statistics, inspect formulas or preview changes without saving any file."""
    if analysis["kind"] == "preview":
        from ._excel_edits import preview
        return preview(store, file_id, sheet, analysis["changes"])
    if analysis["kind"] == "formulas":
        from ._excel_edits import audit
        return audit(store, file_id, sheet, analysis.get("cell", ""))
    from ._excel_analysis import analyze
    return analyze(store, file_id, sheet, analysis)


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
    """Without a header row or a range, the table is found: below titles, above signatures, between empty columns."""
    from openpyxl.utils import get_column_letter
    from .analyze_table import Area, area
    from ._excel_navigation import table_bounds
    require(type(header_row) is int and 1 <= header_row <= 1048576, "Use a positive header row.")
    ext = store.get(file_id)["name"].lower().rsplit(".", 1)[-1]
    formats, merged, sign = [], (), ""
    if ext in ("csv", "tsv"):
        require(not sheet, "CSV and TSV files have no worksheets.")
        require(not cell_range, "Use header_row for a text table.")
        text = _decode_text(store.read(file_id, {ext}))
        sign = _numbers.separator(text) if ext == "csv" else "\t"
        rows, first = [], header_row
        for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=sign), 1):
            if i < header_row:
                continue
            require(len(row) <= 100 and (len(rows)+1)*max(1, len(row)) <= MAX_CELLS, "Table too large.")
            rows.append(row)
    else:
        with workbook(store, file_id, results=True) as book:
            ws = worksheet(book, sheet)
            sheet, bounds = ws.title, table_bounds(ws, header_row, cell_range)
            merged = _xlsx.merged(book._archive.read(ws._worksheet_path))
            rows, formats = saved_rows(book, ws, **bounds)
            first = bounds["min_row"]
        if arithmetic and missing(rows):
            from ._excel_arithmetic import read_rows
            with workbook(store, file_id) as book:
                rows = list(read_rows(worksheet(book, sheet), **bounds, header=True))
    require(rows, "Empty table.")
    if header_row > 1 or cell_range:
        width = len(rows[0])
        found = Area(0, ["" if v is None else str(v).strip() for v in rows[0]],
                     [i for i, row in enumerate(rows) if i and any(v not in (None, "") for v in row)], list(range(width)))
    else:
        found = area(rows, merged)
        require(found, "Empty table.")
        width = len(rows[found.top])
    names = found.names
    bad = next((i for i, name in enumerate(names) if not name or name in names[:i]), None)
    require(bad is None, f"First row must contain unique, nonblank headers. Row {found.top + first} is the header, and "
                         f"column {get_column_letter(found.columns[bad or 0] + 1)} "
                         f"{'has no name' if not names[bad or 0] else 'has the name of another one'}.")
    require(all(len(rows[i]) == width for i in found.rows), "Table rows must match header width.")
    data = [[rows[i][c] for c in found.columns] for i in found.rows]
    headers = _numbers.Header(names)
    headers.likely = ext == "csv" and sign == ";"
    if formats:
        headers.formats = [_usual_format([formats[i][c] for i in found.rows if i < len(formats)]) for c in found.columns]
    if at := missing(data):
        at = missing(details(headers, data)[0])  # a total row without results is left out anyway
        require(not at, NO_RESULT.format(at))
    return headers, data


def _usual_format(formats):
    """How most of the numbers in a column are shown, such as 0% or #,##0."""
    styles = Counter(style for style in formats if style)
    return styles.most_common(1)[0][0] if styles else None


def _plain(name):
    return " ".join(unicodedata.normalize("NFC", str(name)).casefold().split())


def _bare(name):
    """'Doanh thu (VNĐ)' -> 'doanh thu'"""
    return " ".join(re.sub(r"\(.*?\)|\[.*?\]", " ", _plain(name)).split())


def _no_accents(name):
    text = unicodedata.normalize("NFD", _bare(name)).replace("đ", "d")
    return "".join(c for c in text if not unicodedata.combining(c))


def index(headers, column):
    """The position of a column. The name may differ in case, spaces, a unit in brackets or accents if it fits only one."""
    if column in headers:
        return headers.index(column)
    for same in (_plain, _bare, _no_accents):
        hits = [i for i, name in enumerate(headers) if same(name) == same(column)]
        if len(hits) == 1:
            return hits[0]
    raise OfficeError("COLUMN_NOT_FOUND", f"Choose an exact column from {headers}.")


# The usual names of a column in English and Vietnamese, for steps that need a certain one.
_USUAL = {
    "task": "task, task name, activity, công việc, tên công việc, nội dung công việc, hạng mục, nhiệm vụ, đầu việc",
    "start": "start, start date, begin, bắt đầu, ngày bắt đầu, từ ngày",
    "end": "end, end date, finish, finish date, due, due date, deadline, kết thúc, ngày kết thúc, đến ngày, hạn, hạn chót, "
           "hạn hoàn thành, hoàn thành, ngày hoàn thành",
    "owner": "owner, assignee, assigned to, responsible, người phụ trách, phụ trách, người thực hiện, người chịu trách nhiệm",
    "reference": "invoice, invoice number, invoice no, invoice id, receipt, receipt number, receipt id, reference, hóa đơn, "
                 "số hóa đơn, mã hóa đơn, số chứng từ, mã chứng từ, chứng từ, số phiếu, biên lai, số biên lai, mã giao dịch",
    "amount": "total, amount, paid, payment, số tiền, tổng tiền, thành tiền, tổng cộng, thanh toán, đã thanh toán, đã trả",
    "currency": "currency, tiền tệ, loại tiền, đơn vị tiền tệ",
}


def usual(headers, meaning):
    """The positions of the columns that have one of the usual names for this."""
    names = {_no_accents(name) for name in _USUAL[meaning].split(", ")}
    return [i for i, header in enumerate(headers) if _no_accents(header).rstrip(".:") in names]


def details(headers, rows, *wanted):
    """(the rows without the table's own totals, a note about those). `wanted`: filter values, which may ask for one."""
    dots, thousands = _numbers.Dots(headers, rows), {}

    def read(i, v):
        if isinstance(v, str) and i not in thousands:
            thousands[i] = dots.column(i)[0]
        return None if type(v) is bool else number(v, thousands.get(i, False))

    data, totals = _details.split(rows, read)
    if any(_details.asked(v, totals) for v in wanted):
        return rows, ""
    return data, _details.note(totals, headers)


def number(value, thousands=False):
    """`thousands`: dots mark thousands in this column, as in 1.234,56."""
    if isinstance(value, str) and (thousands or _numbers.dong(value)):
        value = _numbers.plain(value, thousands)
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    if n.is_finite() and -100 <= n.adjusted() <= 100:
        return n


def reader(headers, rows, column):
    """(function that reads this column's values as numbers, a note if an amount like 25.000 was unclear)"""
    thousands, note = _numbers.Dots(headers, rows).column(index(headers, column))
    return partial(number, thousands=thousands), note


def noted(*notes):
    """The notes about unclear amounts and total rows, for the result of an operation."""
    notes = [n + "." for n in dict.fromkeys(notes) if n]
    return {"note": " ".join(notes)} if notes else {}


@tool
def data_profile(store, file_id: FileId, sheet: str = ""):
    """Profile an XLSX sheet or CSV/TSV with headers. Count missing and numeric values per column."""
    headers, rows = table(store, file_id, sheet)
    rows, note = details(headers, rows)
    dots = _numbers.Dots(headers, rows)
    thousands = [dots.column(i)[0] for i in range(len(headers))]
    return {"rows": len(rows), "columns": [
        {"name": name, "missing": sum(r[i] in (None, "") for r in rows),
         "numeric": sum(number(r[i], thousands[i]) is not None for r in rows)} for i, name in enumerate(headers)],
        **noted(note)}


@tool(writes=True)
def data_filter(store, file_id: FileId, column: str = "",
                operation: Literal["eq", "ne", "gt", "lt", "gte", "lte", "contains"] = "eq",
                value: str | int | float | None = None, sheet: str = "", filename: str = "Filtered.xlsx",
                sort_by: str = "", sort: Literal["ascending", "descending", "asc", "desc"] = "ascending",
                limit: Annotated[int, Field(ge=1, le=100)] | None = None,
                query: dict | None = None, other_file_id: FileId = ""):
    """Filter XLSX/CSV/TSV rows by one column. gt/lt/gte/lte compare numbers or dates. Return a new XLSX file_id."""
    if query is not None:
        from ._excel_analysis import transform
        return transform(store, file_id, sheet, filename, query, other_file_id)
    headers, rows = table(store, file_id, sheet)
    rows, note = details(headers, rows, value)
    notes = [note]
    if column or value is not None:
        require(column and value is not None, "Supply a filter column and value.")
        filtered, note = matching_rows(headers, rows, column, operation, value)
        notes.append(note)
    else:
        require(sort_by, "Specify a filter or a sort column.")
        filtered = rows
    matched = len(filtered)
    if sort_by:
        filtered, note = sorted_rows(headers, filtered, sort_by, sort in ("descending", "desc"))
        notes.append(note)
    if limit is not None:
        filtered = filtered[:limit]
    result = {**create(store, [headers, *filtered], filename), "matched_rows": matched, "saved_rows": len(filtered),
              **noted(*notes)}
    if len(str(headers)) <= 3000:
        result["columns"] = headers
    return result


def _dates(headers, rows, pos, *more):
    """(the date in each cell of a column or None, a note if 05/01/2026 could be 1 May). `more`: values to read like it."""
    from .analyze_table import _DMY, _date, _read_dates
    copies = []
    for row in rows:
        row, v = list(row), row[pos]
        row[pos] = v if isinstance(v, str) and _DMY.fullmatch(v.strip()) else _date(getattr(v, "value", None) or v)
        copies.append(row)
    for v in more:
        copies.append([v if i == pos else None for i in range(len(headers))])
    notes = _read_dates(headers, copies)
    return [_date(row[pos]) for row in copies], notes.get(pos, (False, ""))[1]


def matches(headers, rows, column, operation, value):
    """(for each row whether its cell fits, a note if an amount or a date could be read in two ways). Capitals and spaces
    do not matter. A cell without a number or date, such as "N/A", is neither above nor below anything."""
    pos = index(headers, column)
    cells = [row[pos] for row in rows]
    if operation == "contains":
        return [_plain(value) in _plain("" if v is None else v) for v in cells], ""
    (*days, day), unsure = _dates(headers, rows, pos, value)
    thousands, note = _numbers.Dots(headers, rows).column(pos, value)
    limit = number(value, isinstance(value, str) and _numbers.typed(value, thousands))
    numbers = [None if type(v) is bool or v in (None, "") else number(v, thousands) for v in cells]
    if day and any(days):
        note, limit, numbers = unsure, day, days
        if not (day.hour or day.minute or day.second):  # 5 January is the whole day
            limit, numbers = day.date(), [d and d.date() for d in days]
    if operation in ("eq", "ne"):
        def code(v):    # 007 is not 7
            return isinstance(v, str) and re.fullmatch(r"\s*0\d+\s*", v)

        same = [n == limit if None not in (n, limit) and not (code(v) or code(value)) else _plain(v) == _plain(value)
                for v, n in zip(cells, numbers)]
        return [hit == (operation == "eq") for hit in same], note if limit is not None else ""
    name = headers[pos]
    require(limit is not None, "Comparison needs numeric values or dates: compare with 1000 or 2026-02-28.")
    unread = next((v for v, n in zip(cells, numbers) if n is None and re.search(r"\d", str(v)) and v not in _ERRORS), None)
    require(unread is None, f'Comparison needs numeric values or dates, but {name} has "{str(unread)[:60]}".')
    require(any(n is not None for n in numbers), f"Comparison needs numeric values or dates, and {name} has none.")
    compare = {"gt": operator.gt, "lt": operator.lt, "gte": operator.ge, "lte": operator.le}[operation]
    return [n is not None and compare(n, limit) for n in numbers], note


def matching_rows(headers, rows, column, operation, value):
    """(the rows, a note if an amount or a date could be read in two ways)"""
    fits, note = matches(headers, rows, column, operation, value)
    return [row for row, fit in zip(rows, fits) if fit], note


def sort_keys(headers, rows, column, read=None):
    """(what to sort each row by, for _order.places: numbers, dates, words and None for an empty cell, a note as above).
    `read` reads numbers in the caller's way."""
    pos = index(headers, column)
    read, note = (read, "") if read else reader(headers, rows, column)
    days, unsure = _dates(headers, rows, pos)
    keys = []
    for row, day in zip(rows, days):
        v = row[pos]
        if v is None or isinstance(v, str) and not v.strip():
            keys.append(None)
        elif day:
            keys.append((1, day))
        else:
            n = None if type(v) is bool else read(v)
            keys.append((2, _order.letters(v)) if n is None else (0, n))
    return keys, note or unsure


def sorted_rows(headers, rows, column, descending=False):
    keys, note = sort_keys(headers, rows, column)
    return [rows[i] for i in _order.places(keys, descending)], note


@tool(writes=True)
def data_aggregate(store, file_id: FileId, group_by: str, column: str,
                   operation: Literal["sum", "mean", "min", "max", "count"] = "sum",
                   sheet: str = "", limit: Annotated[int, Field(ge=1, le=100)] = 100,
                   order: Literal["desc", "asc"] = "desc", filename: str = "Summary.xlsx", filter: dict | None = None):
    """Group XLSX/CSV/TSV by one header and rank numeric results. Set limit=5 for top five. Pass returned file_id to chart_create and word_create."""
    headers, rows = table(store, file_id, sheet)
    rows, left_out = details(headers, rows, (filter or {}).get("value"))
    group_by, column = headers[index(headers, group_by)], headers[index(headers, column)]
    read, note = reader(headers, rows, column) if operation != "count" else (number, "")
    notes = [note, left_out]
    if filter:
        require(set(filter) == {"column", "operator", "value"} and isinstance(filter["column"], str)
                and filter["operator"] in ("eq", "ne", "gt", "lt", "gte", "lte", "contains")
                and type(filter["value"]) in (str, int, float), "Use a column, operator and value for filter.")
        rows, note = matching_rows(headers, rows, filter["column"], filter["operator"], filter["value"])
        notes.append(note)
    key, metric = index(headers, group_by), index(headers, column)
    groups, labels = defaultdict(list), {}
    for row in rows:
        require(row[key] not in ("", None), "Missing group label. Filter blank labels first.")
        value = row[metric]
        if value in ("", None):
            continue
        n = 1 if operation == "count" else read(value)
        require(n is not None, f"Column {column} contains non-numeric values.")
        groups[str(row[key])].append(n)
        labels[str(row[key])] = row[key]
    require(groups, "No nonblank values to aggregate.")
    reduce = {"sum": sum, "min": min, "max": max, "mean": lambda a: sum(a)/len(a), "count": len}[operation]
    results = sorted(((label, reduce(v)) for label, v in groups.items()), key=lambda r: r[1], reverse=order == "desc")
    top = [[label, int(n) if n == int(n) else float(n)] for label, n in results[:limit]]
    columns = [group_by, operation.title() + " of " + column]
    require(len(str(columns)) < 500 and all(len(label) <= 200 for label, _ in top), "Shorten headers or group labels.")
    saved = _numbers.Header(columns)
    if headers.formats and operation != "count":
        saved.formats = [None, headers.formats[metric]]
    days = [[labels[label] if isinstance(labels[label], Day) else label, n] for label, n in top]
    return {**create(store, [saved, *days], filename), "sheet": "Data", "columns": columns, "rows": top[:10],
            "groups": len(groups), "saved_rows": len(top), "preview_truncated": len(top) > 10, **noted(*notes)}


@tool(writes=True)
def chart_create(store, file_id: FileId, title: str, label_column: str = "", value_column: str = "",
                 sheet: str = "", filename: str = "Chart.png"):
    """Make a PNG bar chart from an XLSX/CSV/TSV (1–20 rows). For data_aggregate output, pass only file_id and title."""
    from PIL import Image, ImageDraw, ImageFont
    from office_tools._mcp_reports import font_path

    headers, rows = table(store, file_id, sheet)
    rows, left_out = details(headers, rows)
    require(len(headers) >= 2 and 1 <= len(rows) <= 20, "Use query_data for 1–20 rows.")
    x, y = index(headers, label_column or headers[0]), index(headers, value_column or headers[1])
    read, note = reader(headers, rows, headers[y])
    nums = [read(row[y]) for row in rows]
    require(all(n is not None and math.isfinite(n) for n in nums), "Choose a numeric value_column.")
    lo, hi = min(0, min(nums)), max(0, max(nums))
    scale = (hi-lo) or 1
    image = Image.new("RGB", (1280, 140+70*len(rows)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(font_path(), 28)
    heading = ImageFont.truetype(font_path(), 38)
    require(len(title) < 150 and draw.textlength(title, font=heading) < 1200, "Use a shorter chart title.")
    draw.text((35, 25), title, font=heading, fill="#143858")
    zero = int(400 + 620*(-lo)/scale)
    draw.line((zero, 94, zero, image.height-30), fill="#657a8b", width=2)
    for i, (row, n) in enumerate(zip(rows, nums)):
        cy = 130 + 70*i
        label = str(row[x])
        require(len(label) < 100 and draw.textlength(label, font=font) < 355, "Use shorter chart labels.")
        draw.text((35, cy), label, anchor="lm", font=font, fill="#143858")
        end = int(400 + 620*(n-lo)/scale)
        if end != zero:
            draw.rectangle((min(zero, end), cy-18, max(zero, end), cy+18), "#007d79" if n > 0 else "#ae4529")
        amount = f"{n:,}"
        if len(amount) > 12:
            amount = f"{n:,.2f}"
        require(draw.textlength(amount, font=font) < 210, "Use smaller units or fewer decimal places.")
        draw.text((1245, cy), amount, anchor="rm", font=font, fill="#143858")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return {**store.save(filename, "png", buf.getvalue()), **noted(note, left_out)}
