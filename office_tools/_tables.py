"""Reads a table from a workbook or a CSV file, and writes one to a new workbook."""
import csv
import io
import operator
import re
from collections import Counter, OrderedDict
from contextlib import contextmanager
from copy import copy
from datetime import date, time, timedelta
from functools import partial
from threading import Lock
from time import monotonic

from llmserver.office_base import OfficeError, require
from llmserver.raw_files import decode_text
from . import _dates, _details, _numbers, _xlsx
from ._area import Area, area
from ._excel_arithmetic import read_rows
from ._numbers import number
from ._order import letters, one_name

MAX_CELLS = 250000
MIXED = "Some dates in {} have the day first and others the month. Write them all alike first."
PERCENT = "This column has percentages. Write the limit with a percent sign, such as 5%."


class Day(str):
    """A date or time of an Excel cell. It reads as text, and a new workbook gets the real date in its own format."""
    moment, format = None, "General"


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


def saved_rows(book, ws, bounds):
    """The rows of a range in a workbook opened with `results`, and the number formats of the first ones."""
    raw = book._archive.read(ws._worksheet_path)
    marks = _xlsx.markers(book._archive, ws._worksheet_path) if re.search(rb"<(?:\w+:)?f[ >/]", raw) else {}
    rows, formats = [], []
    for record in ws.iter_rows(**bounds):
        row, shown = [], []
        for cell in record:
            value, style = cell.value, None
            if value is None and marks.get(getattr(cell, "coordinate", "")) == _xlsx.UNKNOWN:
                value = _xlsx.Broken(cell.coordinate)
            elif isinstance(value, (date, time, timedelta)):
                day = Day(str(value).removesuffix(" 00:00:00"))
                day.moment, day.format = value, cell.number_format
                value = day
            elif type(value) in (int, float) and len(rows) < 200:
                style = cell.number_format
            else:
                require(getattr(cell, "data_type", "") != "e",
                        f"Formula or error cells found: {getattr(cell, 'coordinate', '')} holds {value}. Choose a range without formulas or errors.")
            row.append(value)
            shown.append(style)
        rows.append(row)
        if len(rows) <= 200:
            formats.append(shown)
    return rows, formats


def missing(rows):
    """What to do about the first formula that the file has no result for, "" if there is none."""
    return next((v.problem for row in rows for v in row if isinstance(v, _xlsx.Broken)), "")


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

    require(type(header_row) is int and 1 <= header_row <= 1048576, "Use a positive header row.")
    ext = store.get(file_id)["name"].lower().rsplit(".", 1)[-1]
    formats, merged, sign, first, left = [], (), "", header_row, 1
    if ext in ("csv", "tsv"):
        require(not sheet, "CSV and TSV files have no worksheets.")
        require(not cell_range, "Use header_row for a text table.")
        text = decode_text(store.read(file_id, {ext}))
        sign = _numbers.separator(text) if ext == "csv" else "\t"
        rows = []
        for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=sign), 1):
            if i < header_row:
                continue
            require(len(row) <= 100 and (len(rows)+1)*max(1, len(row)) <= MAX_CELLS, "Table too large.")
            rows.append(row)
    else:
        with workbook(store, file_id, results=True) as book:
            ws = worksheet(book, sheet)
            sheet, bounds = ws.title, table_bounds(ws, header_row, cell_range)
            first, left = bounds["min_row"], bounds["min_col"]
            rows, formats = saved_rows(book, ws, bounds)
            merged = _xlsx.merged(book._archive.read(ws._worksheet_path))
        if arithmetic and missing(rows):
            with workbook(store, file_id) as book:
                rows = list(read_rows(worksheet(book, sheet), **bounds, header=True))
    if header_row > 1 or cell_range:
        rows = [row for row in rows if row] if ext in ("csv", "tsv") else rows
        found = rows and Area(0, ["" if v is None else str(v).strip() for v in rows[0]],
                              [i for i, row in enumerate(rows) if i and any(v not in (None, "") for v in row)],
                              list(range(len(rows[0]))))
    else:
        found = area(rows, merged)
    require(found, "Empty table.")
    names, width = found.names, len(rows[found.top])
    bad = next((i for i, name in enumerate(names) if not name or name in names[:i]), None)
    require(bad is None, f"First row must contain unique, nonblank headers. Row {found.top + first} is the header, and column "
                         f"{get_column_letter(found.columns[bad or 0] + left)} "
                         f"{'has no name' if not names[bad or 0] else 'has the name of another one'}.")
    require(all(len(rows[i]) == width for i in found.rows), "Table rows must match header width.")
    data = [[rows[i][c] for c in found.columns] for i in found.rows]
    headers = _numbers.Header(names)
    headers.likely, headers.note = ext == "csv" and sign == ";", found.note
    if formats:
        headers.formats = [_usual([formats[i][c] for i in found.rows if i < len(formats)]) for c in found.columns]
    if missing(data):
        problem = missing(details(headers, data)[0])  # a total row without a result is left out anyway
        require(not problem, problem)
    return headers, data


def _usual(formats):
    """How most of the numbers in a column are shown, such as 0% or #,##0."""
    styles = Counter(style for style in formats if style)
    return styles.most_common(1)[0][0] if styles else None


def details(headers, rows, *wanted):
    """(the rows without the table's own totals, a note about those). `wanted`: filter values, which may ask for one."""
    dots, thousands = _numbers.Dots(headers, rows), {}

    def read(i, v):
        if isinstance(v, str) and i not in thousands:
            thousands[i] = dots.column(i)[0]
        return None if type(v) is bool else number(v, thousands.get(i, False))

    note = getattr(headers, "note", "")
    data, totals = _details.split(rows, read)
    if any(_details.asked(v, totals) for v in wanted):
        return rows, note
    return data, ". ".join(filter(None, (_details.note(totals, headers), note)))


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
    return [letters(v) if v is not None and str(v).strip() else None for v in cells], ""


def ordered(keys, descending=False):
    """The positions of the keys in order, with those that are None last."""
    filled = sorted((i for i, k in enumerate(keys) if k is not None), key=lambda i: keys[i], reverse=descending)
    return filled + [i for i, k in enumerate(keys) if k is None]


def in_order(headers, rows, column, descending=False, source=()):
    """(the rows sorted by a column, with its empty cells last; a note)"""
    keys, note = sort_keys(headers, rows, column, source)
    return [rows[i] for i in ordered(keys, descending)], note


def data_rows(store, file_id, sheet="", *wanted):
    """(headers, rows, a note) of a table to calculate with: without its own total rows, unless `wanted` asks for one."""
    headers, rows = table(store, file_id, sheet)
    return headers, *details(headers, rows, *wanted)


def _code(value):
    return isinstance(value, str) and re.fullmatch(r"\s*0\d+\s*", value)   # 007 is not 7


def fits(headers, rows, column, operation, value):
    """(for each row whether its cell fits, a note if an amount or a date could be read in two ways). An empty cell or one
    without any digit, such as "N/A", is neither above nor below anything."""
    pos = index(headers, column)
    cells = [row[pos] for row in rows]
    if operation == "contains":
        return [one_name(value) in one_name(v) for v in cells], ""
    day_first, note = _dates.Order(headers, rows).column(pos)
    limit, days = _dates.read(value, day_first), [_dates.read(v, day_first) for v in cells]
    if limit is not None and any(days):
        found = days
        if limit == limit.replace(hour=0, minute=0, second=0):      # 5 January is the whole day
            limit, found = limit.date(), [d and d.date() for d in days]
    else:
        thousands, note = _numbers.Dots(headers, rows).column(pos, value)
        limit = number(value, isinstance(value, str) and _numbers.typed(value, thousands))
        found = [None if type(v) is bool or v in (None, "") else number(v, thousands) for v in cells]
    if operation in ("eq", "ne"):
        same = [n == limit if None not in (n, limit) and not (_code(v) or _code(value)) else one_name(v) == one_name(value)
                for v, n in zip(cells, found)]
        return [hit == (operation == "eq") for hit in same], note if limit is not None else ""
    name = " ".join(str(headers[pos]).split())[:60]
    require(any(days) or not _numbers.unclear_percent(cells, value), PERCENT)
    require(limit is not None, "Compare with a number or a date, such as 1000 or 2026-01-31.")
    unread = next((v for v, n in zip(cells, found) if n is None and re.search(r"\d", str(v or ""))), None)
    require(unread is None, f'Comparison needs numeric values or dates, but {name} has "{str(unread)[:60]}".')
    require(not cells or any(n is not None for n in found), f"Comparison needs numeric values or dates, and {name} has none.")
    compare = {"gt": operator.gt, "lt": operator.lt, "gte": operator.ge, "lte": operator.le}[operation]
    return [n is not None and compare(n, limit) for n in found], note


def noted(*notes):
    """The notes about unclear amounts, for the result of an operation."""
    notes = [n + "." for n in dict.fromkeys(notes) if n]
    return {"note": " ".join(notes)} if notes else {}


def put(ws, rows, start="A1"):
    from openpyxl.utils.cell import coordinate_to_tuple

    require(re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", start), "Use one start cell like B2.")
    r, c = coordinate_to_tuple(start.upper())
    require(r+len(rows)-1 <= 1048576 and c+max(map(len, rows))-1 <= 16384, "Outside Excel limits.")
    formats = getattr(rows[0], "formats", ())
    for i, row in enumerate(rows, r):
        for j, value in enumerate(row, c):
            cell = ws.cell(i, j)
            if type(cell).__name__ == "MergedCell":
                block = next(m for m in ws.merged_cells.ranges if cell.coordinate in m)
                require(value in (None, ""), f"{cell.coordinate} is a part of the merged cells {block}, which hold one value. Write it to {block.start_cell.coordinate}.")
                continue
            if isinstance(value, Day):
                cell.value, cell.number_format = value.moment, value.format
                continue
            if isinstance(value, str):
                require(len(value) <= 32767, "Cell text exceeds the Excel limit.")
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"  # Including formulas supplied by the model or imported from CSV.
            elif formats and formats[j - c] and type(value) in (int, float):
                cell.number_format = formats[j - c]


def save_book(store, book, filename, results=()):
    """`results`: what its formulas show, see _xlsx.with_results."""
    buffer = io.BytesIO()
    book.save(buffer)
    raw = buffer.getvalue()
    if any(results):
        raw = _xlsx.pack(_xlsx.with_results(_xlsx.package(raw), results))
    return store.save(filename, "xlsx", raw)


def first_data_row(rows):
    """The sheet row where the data of a new table begins: 2 below headers, or 1 when the model left them out. Years and
    1, 2, 3 can be headers."""
    numbers = [v for v in rows[0] if type(v) in (int, float)]
    counted = len(numbers) > 1 and all(b - a == 1 for a, b in zip(numbers, numbers[1:]))
    return 2 if counted or all(type(v) is int and 1900 <= v <= 2100 for v in numbers) else 1


def total_row(rows):
    """The sums for the last row of a new table, see _details.sums. A row is added if the table has none."""
    start = first_data_row(rows) - 1
    header, data = rows[0] if start else [None] * len(rows[0]), [list(row) for row in rows[start:]]
    dots = _numbers.Dots([str(v or "") for v in header], [row + [None] * (len(header) - len(row)) for row in data])
    styles = [dots.column(i)[0] for i in range(len(header))]
    return _details.sums(header, data, lambda i, v: None if type(v) is bool or i >= len(styles) else number(v, styles[i]), True)


def create(store, rows, filename, sheet="Data", totals=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    require(0 < len(sheet) <= 31 and not re.search(r"[\\/*?:\[\]]", sheet), "Invalid sheet name.")
    book = Workbook()
    ws = book.active
    ws.title = sheet
    put(ws, rows)
    first = first_data_row(rows)
    results, found = {}, total_row(rows) if totals else None
    if first == 2:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        if found and found[0] == len(rows) - 2:
            ws.auto_filter.ref = re.sub(r"\d+$", str(len(rows) - 1), ws.dimensions)
    if found:
        results = _details.put_sums(ws, first, found)
    for i, cell in enumerate(ws[1], 1):
        if first == 2:
            cell.fill = PatternFill("solid", fgColor="143858")
            cell.font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[get_column_letter(i)].width = min(42, max(16, len(str(cell.value))+4))
    return save_book(store, book, filename, [_xlsx.kept(results)])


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
