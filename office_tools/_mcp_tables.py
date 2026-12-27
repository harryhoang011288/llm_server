"""Small, composable spreadsheet operations. Derived tables are ordinary downloadable XLSX files."""

import io
import math
import re
from collections import defaultdict
from typing import Annotated, Literal

from pydantic import Field

from llmserver.office_base import require, tool
from office_tools import _numbers
from office_tools._excel_analysis import analyze, transform
from office_tools._excel_arithmetic import read_rows
from office_tools._excel_edits import audit, edit, preview
from office_tools._excel_navigation import inspect_sheets
from office_tools._fields import FileId
from office_tools._mcp_reports import font_path, office_font
from office_tools._numbers import number
from office_tools._tables import Day, create, data_rows, fits, in_order, index, noted, put, reader, save_book, workbook, worksheet
from office_tools._xlsx import values

Rows = Annotated[list[Annotated[list[str | int | float | bool | None], Field(min_length=1, max_length=100)]],
                 Field(min_length=1, max_length=500)]


@tool
def excel_inspect(store, file_id: FileId, detail: dict | None = None):
    """Discover worksheet names, dimensions and first-row headers before reading or analyzing an XLSX."""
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
        if arithmetic:
            rows = read_rows(ws, min_col=a, min_row=b, max_col=c, max_row=d)
            return {"sheet": ws.title, "rows": list(rows)}
        return {"sheet": ws.title, "rows": [values(row) for row in ws.iter_rows(
            min_col=a, min_row=b, max_col=c, max_row=d, values_only=True)]}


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
    return edit(store, file_id, sheet, filename, changes)


@tool
def data_analyze(store, file_id: FileId, analysis: dict, sheet: str = ""):
    """Calculate statistics, inspect formulas or preview changes without saving any file."""
    if analysis["kind"] == "preview":
        return preview(store, file_id, sheet, analysis["changes"])
    if analysis["kind"] == "formulas":
        return audit(store, file_id, sheet, analysis.get("cell", ""))
    return analyze(store, file_id, sheet, analysis)


@tool
def data_profile(store, file_id: FileId, sheet: str = ""):
    """Profile an XLSX sheet or CSV/TSV with headers. Count missing and numeric values per column."""
    headers, rows, left_out = data_rows(store, file_id, sheet)
    dots = _numbers.Dots(headers, rows)
    thousands = [dots.column(i)[0] for i in range(len(headers))]
    return {"rows": len(rows), "columns": [
        {"name": name, "missing": sum(r[i] in (None, "") for r in rows),
         "numeric": sum(number(r[i], thousands[i]) is not None for r in rows)} for i, name in enumerate(headers)],
        **noted(left_out)}


@tool(writes=True)
def data_filter(store, file_id: FileId, column: str = "",
                operation: Literal["eq", "ne", "gt", "lt", "gte", "lte", "contains"] = "eq",
                value: str | int | float | None = None, sheet: str = "", filename: str = "Filtered.xlsx",
                sort_by: str = "", sort: Literal["ascending", "descending", "asc", "desc"] = "ascending",
                limit: Annotated[int, Field(ge=1, le=100)] | None = None,
                query: dict | None = None, other_file_id: FileId = ""):
    """Filter XLSX/CSV/TSV rows by one column. gt/lt/gte/lte compare numbers or dates. Return a new XLSX file_id."""
    if query is not None:
        return transform(store, file_id, sheet, filename, query, other_file_id)
    headers, rows, left_out = data_rows(store, file_id, sheet, value)
    notes = [left_out]
    if column or value is not None:
        require(column and value is not None, "Supply a filter column and value.")
        filtered, note = matching_rows(headers, rows, column, operation, value)
        notes.append(note)
    else:
        require(sort_by, "Specify a filter or a sort column.")
        filtered = rows
    matched = len(filtered)
    if sort_by:
        filtered, note = in_order(headers, filtered, sort_by, sort in ("descending", "desc"), rows)
        notes.append(note)
    if limit is not None:
        filtered = filtered[:limit]
    result = {**create(store, [headers, *filtered], filename), "matched_rows": matched, "saved_rows": len(filtered),
              **noted(*notes)}
    if len(str(headers)) <= 3000:
        result["columns"] = headers
    return result


def matching_rows(headers, rows, column, operation, value):
    """(the rows, a note if an amount or a date could be read in two ways)"""
    hits, note = fits(headers, rows, column, operation, value)
    return [row for row, hit in zip(rows, hits) if hit], note


@tool(writes=True)
def data_aggregate(store, file_id: FileId, group_by: str, column: str,
                   operation: Literal["sum", "mean", "min", "max", "count"] = "sum",
                   sheet: str = "", limit: Annotated[int, Field(ge=1, le=100)] = 100,
                   order: Literal["desc", "asc"] = "desc", filename: str = "Summary.xlsx", filter: dict | None = None):
    """Group XLSX/CSV/TSV by one header and rank numeric results. Set limit=5 for top five. Pass returned file_id to chart_create and word_create."""
    headers, rows, left_out = data_rows(store, file_id, sheet, (filter or {}).get("value"))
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


def _write(draw, place, text, room, sizes, anchor="lm", two_lines=False):
    """Writes a line of a chart as large as there is room for it, or as two small ones, since many names begin alike. Shortens what still doesn't fit."""
    from PIL import ImageFont
    fits = lambda words: draw.textlength(words, font=font) <= room
    for size in sizes:
        font = ImageFont.truetype(font_path(), size)
        if fits(text):
            break
    words, lines = text.split(), [text]
    if two_lines and len(words) > 1 and not fits(text):
        cut = max((i for i in range(1, len(words)) if fits(" ".join(words[:i]))), default=1)
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    for i, line in enumerate(lines):
        while not fits(line):
            line = line[:-2].rstrip() + "…"
        draw.text((place[0], place[1] + (i - (len(lines)-1)/2) * size * 1.24), line, anchor=anchor, font=font, fill="#143858")


def _amount(n):
    """1,250,000,000 or 3.5, with two decimals at most unless all of it is behind them."""
    return f"{n:,.0f}" if n == int(n) else f"{n:.3g}" if abs(n) < .01 else f"{n:,.2f}".rstrip("0").rstrip(".")


@tool(writes=True)
def chart_create(store, file_id: FileId, title: str, label_column: str = "", value_column: str = "",
                 sheet: str = "", filename: str = "Chart.png"):
    """Make a PNG bar chart from an XLSX/CSV/TSV (1–20 rows). For data_aggregate output, pass only file_id and title."""
    from PIL import Image, ImageDraw

    headers, rows, left_out = data_rows(store, file_id, sheet)
    require(len(headers) >= 2 and rows, "A chart needs a column with names and one with numbers.")
    require(len(rows) <= 20, f"A chart has room for 20 rows, and this table has {len(rows)}. Ask for totals by one column, such as revenue by city, or save the 20 largest rows first.")
    x, y = index(headers, label_column or headers[0]), index(headers, value_column or headers[1])
    read, note = reader(headers, rows, headers[y])
    nums = [read(row[y]) for row in rows]
    require(all(n is not None and math.isfinite(n) for n in nums), "Choose a numeric value_column.")
    lo, hi = min(0, min(nums)), max(0, max(nums))
    scale = (hi-lo) or 1
    image = Image.new("RGB", (1280, 140+70*len(rows)), "white")
    draw = ImageDraw.Draw(image)
    title, labels = " ".join(title.split()), [" ".join(str(row[x]).split()) for row in rows]        # a line break in a cell
    office_font(title + "".join(labels))
    _write(draw, (35, 48), title, 1200, (38, 32, 26))
    zero = int(400 + 620*(-lo)/scale)
    draw.line((zero, 94, zero, image.height-30), fill="#657a8b", width=2)
    for i, (label, n) in enumerate(zip(labels, nums)):
        cy = 130 + 70*i
        _write(draw, (35, cy), label, 355, (28, 24, 20), two_lines=True)
        end = int(400 + 620*(n-lo)/scale)
        if end != zero:
            draw.rectangle((min(zero, end), cy-18, max(zero, end), cy+18), "#007d79" if n > 0 else "#ae4529")
        _write(draw, (1245, cy), _amount(n), 210, (28, 24, 20, 16, 12), "rm")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return {**store.save(filename, "png", buf.getvalue()), **noted(note, left_out)}
