"""Bounded worksheet discovery. Only cache summaries of immutable, owned uploads."""
from collections import OrderedDict
from copy import deepcopy
from threading import Lock
from time import monotonic
import json
import re

from . import _xlsx
from ._mcp_tables import MAX_CELLS, require, workbook, worksheet

_summaries = OrderedDict()
_lock = Lock()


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


def validate_detail(detail):
    require(isinstance(detail, dict) and not detail.keys() - {"sheet", "header_row", "offset", "limit"}
            and isinstance(detail.get("sheet", ""), str), "Specify sheet, header_row, offset and limit.")
    for name, minimum, maximum in (("offset", 0, 16383), ("limit", 1, 100), ("header_row", 1, 1048576)):
        if name in detail:
            require(type(detail[name]) is int and minimum <= detail[name] <= maximum, f"Invalid {name}.")


def headers(ws, n, offset, limit):
    row = next(ws.iter_rows(min_row=n, max_row=n, min_col=offset+1,
                            max_col=min(ws.max_column or limit, offset+limit), values_only=True), ())
    return [str(v if v is not None else "") for v in row]


def detailed(book, detail):
    """Return exact paged headers and suggestions only. Never apply guessed bounds to writes."""
    validate_detail(detail)
    sheet = detail.get("sheet", "")
    if sheet and sheet not in book.sheetnames:
        def alias(name):
            return re.sub(r"[ _-]+", " ", name.strip().casefold())
        hits = [s.title for s in book.worksheets if alias(s.title) == alias(sheet)]
        if len(hits) == 1:
            sheet = hits[0]
    ws = worksheet(book, sheet)
    row, offset = detail.get("header_row", 1), detail.get("offset", 0)
    require(row <= (ws.max_row or 1) and offset < (ws.max_column or 1), "Choose a header page inside the sheet.")
    result = {"sheet": ws.title, "rows": ws.max_row, "columns": ws.max_column,
              "header_row": row, "offset": offset, "headers": []}
    budget = 10000
    for h in headers(ws, row, offset, detail.get("limit", 30)):
        budget -= len(json.dumps(h, ensure_ascii=False)) + 2
        if budget < 0:
            require(result["headers"], "A header exceeds the response limit.")
            break
        result["headers"].append(h)
    end = offset + len(result["headers"])
    result["next_offset"] = end if end < (ws.max_column or 0) else None
    # openpyxl read-only worksheets omit merged ranges. Inspect only the selected
    # worksheet's validated XML, without materializing all workbook cells.
    raw = book._archive.read(ws._worksheet_path)
    layout, = _xlsx.describe({"xl/worksheets/sheet1.xml": raw}, max_cells=MAX_CELLS)
    result.update(regions=layout["regions"], region_count=layout["region_count"],
                  merges=layout["merges"], merge_count=layout["counts"]["mergeCell"])
    return result


def inspect_sheets(store, file_id, detail=None):
    key = None
    if getattr(store, "cache_tables", False):
        # Even a cache hit must check ownership and expiry with the current store.
        meta = store.get(file_id)
        if detail is not None:
            validate_detail(detail)
        key = (store.user, file_id, meta["created"], None if detail is None else tuple(sorted(detail.items())))
        with _lock:
            cached = _summaries.get(key)
        if cached and cached[0] > monotonic():
            return deepcopy(cached[1])
    with workbook(store, file_id) as book:
        require(len(book.worksheets) <= 50, "Inspect workbooks with at most 50 worksheets.")
        if detail is not None:
            result = detailed(book, detail)
        else:
            result = {"sheets": [
                {"sheet": ws.title, "rows": ws.max_row, "columns": ws.max_column,
                 "first_30_headers": [h[:100] for h in headers(ws, 1, 0, 30)]}
                for ws in book.worksheets]}
    if key and len(json.dumps(result)) <= 32000:
        with _lock:
            _summaries[key] = (monotonic() + 60, deepcopy(result))
            _summaries.move_to_end(key)
            while len(_summaries) > 32:
                _summaries.popitem(last=False)
    return result
