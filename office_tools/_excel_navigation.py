"""Bounded worksheet discovery. Only cache summaries of immutable, owned uploads."""
from collections import OrderedDict
from copy import deepcopy
from threading import Lock
from time import monotonic
import json
import re

from llmserver.office_base import require
from . import _xlsx
from ._area import area
from ._tables import MAX_CELLS, workbook, worksheet

_summaries = OrderedDict()
_lock = Lock()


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


def first_headers(book, ws):
    """The first 30 headers from column A on, "" for a column without one, and their row: below titles if there are any."""
    first = headers(ws, 1, 0, 30)
    if ws.max_row and ws.max_column and not all(h.strip() for h in first):
        rows = [list(row) for row in ws.iter_rows(max_row=min(100, ws.max_row), max_col=min(100, ws.max_column), values_only=True)]
        found = area(rows, _xlsx.merged(book._archive.read(ws._worksheet_path)))
        if found and found.top and found.rows:
            names = dict(zip(found.columns, found.names))
            return [names.get(c, "") for c in range(min(30, ws.max_column))], found.top + 1
    return first, 1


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
    result.update(_xlsx.layout(book._archive.read(ws._worksheet_path), MAX_CELLS))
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
            result = {"sheets": []}
            for ws in book.worksheets:
                names, row = first_headers(book, ws)
                result["sheets"].append({"sheet": ws.title, "rows": ws.max_row, "columns": ws.max_column,
                                         "first_30_headers": [h[:100] for h in names], **({"header_row": row} if row > 1 else {})})
    if key and len(json.dumps(result)) <= 32000:
        with _lock:
            _summaries[key] = (monotonic() + 60, deepcopy(result))
            _summaries.move_to_end(key)
            while len(_summaries) > 32:
                _summaries.popitem(last=False)
    return result
