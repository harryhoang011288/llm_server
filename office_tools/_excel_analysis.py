"""Bounded read-only table answers and verified workbook exports for Office MCP."""

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import json
import operator
import re
from statistics import median

from . import _excel_headers, _excel_quality, _numbers
from ._mcp_tables import MAX_CELLS, create, index, noted, number, require, table, workbook, worksheet
from ._mcp_tables import values as cell_values

_STATS = ("sum", "mean", "min", "max", "median", "count", "distinct")
_RANGE_UNITS = {"unique": "unique nonblank values", "count": "nonblank cells", "distinct": "distinct nonblank values",
                "duplicates": "nonblank value and occurrence count"}
_BINARY = ("join", "consolidate", "compare", "reconcile")
_COMPARISONS = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "lte": operator.le,
                "gt": operator.gt, "gte": operator.ge}
_BLANK = (None, "")
_AMOUNTS = {"en": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?"),
            "vi": re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:\.[0-9]{3})+)(?:,[0-9]+)?")}
_CURRENCY = re.compile(r"^(?:USD|VND|[$₫])\s*|\s*(?:USD|VND|[$₫đ])$", re.I)
_DOTS = "dots"  # no locale in the request, but this column's dots mark thousands
_MAX_TEXT = 10_000_000


class _Columns:
    """How each column of a table writes its numbers. A locale in the request wins. Without one, the column shows
    whether 25.000 is 25 thousand, and the result says so if that is a guess."""

    def __init__(self, headers, rows, locale):
        self.headers, self.locale, self.notes = headers, locale, []
        self.dots = _numbers.Dots(headers, rows)

    def style(self, column, *more):
        if self.locale:
            return self.locale
        thousands, note = self.dots.column(index(self.headers, column), *more)
        self.notes.append(note)
        return _DOTS if thousands else ""


def _numeric(value, locale):
    # Spreadsheet numbers already have a numeric type. Apply the locale only to text.
    if isinstance(value, Decimal):
        return value
    if type(value) not in (str, int, float) or type(value) is int and value.bit_length() > 336:
        return None
    if isinstance(value, str):
        if len(value) > 128:
            return None
        value = value.strip()
        if locale == _DOTS or not locale and _numbers.dong(value):
            value = _numbers.plain(value, bool(locale))
        elif locale:
            # A second currency marker must not disappear during normalization.
            value = _CURRENCY.sub("", value, count=1)
            if not _AMOUNTS[locale].fullmatch(value):
                return None
            value = value.replace(".", "").replace(",", ".") if locale == "vi" else value.replace(",", "")
        elif not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
            return None
    return number(value)


def _typed(value, kind, locale):
    if kind == "number":
        n = _numeric(value, locale)
        require(n is not None, "Expected a number. Check the selected locale and column.")
        return n
    if kind == "date":
        text = str(value).strip()
        # The workbook reader serializes Excel timestamps as YYYY-MM-DD HH:MM:SS.
        if locale and (m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)):
            month, day = (m[2], m[1]) if locale == "vi" else (m[1], m[2])
            text = f"{m[3]}-{month.zfill(2)}-{day.zfill(2)}"
        require(re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?)?", text),
                "Use an ISO date or a date matching the selected locale.")
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            require(False, "Invalid calendar date.")
    return str(value)


def _condition(clause, locale, columns=None):
    require(isinstance(clause, dict) and {"column", "operator"} <= clause.keys()
            and clause.keys() <= {"column", "operator", "value", "type"}
            and isinstance(clause["column"], str) and clause["column"].strip(),
            "Supply a filter column and operator.")
    op = clause["operator"]
    if op in ("blank", "nonblank"):
        require(len(clause) == 2, "Blank checks take only column and operator.")
        return lambda v: (v in _BLANK) == (op == "blank")
    literal = clause.get("value")
    require(type(literal) in (str, int, float) and literal != "" and isinstance(op, str)
            and (op in _COMPARISONS or op == "contains"), "Supply a supported operator and filter value.")
    if not isinstance(literal, str):
        require(_numeric(literal, None) is not None, "Filter value exceeds the numeric limits.")
    kind = clause.get("type", "text" if op in ("eq", "ne", "contains") else "number")
    require(kind in ("number", "date", "text") and (kind != "text" or op in ("eq", "ne", "contains")),
            "Use number or date for ordered comparisons.")
    if op == "contains":
        require(kind == "text", "Use contains with text.")
        needle = str(literal).casefold()
        return lambda v: v not in _BLANK and needle in str(v).casefold()
    wanted = locale
    if kind == "number" and not locale:
        text = [literal] if isinstance(literal, str) else []
        locale = columns.style(clause["column"], *text) if columns else ""
        # 1.200.000 and 12.5 mean the same with any file. 25.000 is read like this column.
        if text and _numbers.typed(literal, locale == _DOTS) and _numbers.plain(literal, True):
            wanted = _DOTS
    expected = _typed(literal, kind, wanted)
    return lambda v: v not in _BLANK and _COMPARISONS[op](_typed(v, kind, locale), expected)


def _validate(q, kinds):
    require(isinstance(q, dict) and q.get("kind") in kinds, "Choose a supported table operation.")
    kind = q["kind"]
    fields = {"kind", "header_row", "cell_range", "locale"}
    if kind in (*_STATS, "duplicates", "unique", "filter"):
        fields.add("arithmetic")
        require(type(q.get("arithmetic", False)) is bool, "Use true or false for arithmetic.")
    require(q.get("locale", "") in ("", "vi", "en"), "Choose locale en or vi.")
    if kind not in _BINARY:
        fields.update(("filters", "match"))
        require("match" not in q or ("filters" in q and q["match"] in ("all", "any")), "Choose all or any for filters.")
        if "filters" in q:
            require(isinstance(q["filters"], list) and 1 <= len(q["filters"]) <= 8, "Use one to eight filters.")
            for clause in q["filters"]:
                _condition(clause, q.get("locale"))
    if kind in (*_STATS, "growth", "percentage", "aggregate", "pivot"):
        fields.add("group_by")
        if "group_by" in q:
            keys = q["group_by"]
            require(isinstance(keys, list) and 1 <= len(keys) <= 4 and
                    all(isinstance(k, str) and k.strip() for k in keys) and len(keys) == len(set(keys)),
                    "Use one to four distinct grouping headers.")
        if "percent_change" in q:
            change = q["percent_change"]
            require("group_by" in q and (kind == "sum" or kind == "aggregate" and q.get("operation", "sum") == "sum")
                    and type(change) in (int, float) and -100 <= change <= 10000,
                    "Use a grouped sum and a percentage between -100 and 10000.")
            fields.add("percent_change")
    for prefix in ("", "other_"):
        header = q.get(prefix + "header_row", 1)
        area = q.get(prefix + "cell_range", "")
        require(type(header) is int and 1 <= header <= 1048576 and isinstance(area, str) and
                (not area or header == 1 and re.fullmatch(r"[a-zA-Z]{1,3}[1-9][0-9]{0,6}:[a-zA-Z]{1,3}[1-9][0-9]{0,6}", area)),
                "Supply a header row or a rectangular A1 table range.")
    return fields


def _check_fields(q, fields, required):
    require(required <= q.keys() <= fields, "Missing or unexpected options for this table operation.")
    for key in ("column", "total_column", "other_column", "key", "other_key", "sort_by", "pivot_by", "other_sheet"):
        if key in q:
            require(isinstance(q[key], str) and q[key].strip(), f"Supply a nonblank {key}.")


def _range_bounds(q):
    from openpyxl.utils import range_boundaries

    require(q.keys() <= {"kind", "range", "statistics", "locale", "arithmetic"} and q.get("locale", "") in ("", "en", "vi"),
            "Use range, statistics and an optional locale.")
    stats = q.get("statistics")
    require(isinstance(stats, list) and 1 <= len(stats) <= len(_STATS) + 2
            and all(name in (*_STATS, "duplicates", "unique") for name in stats) and len(stats) == len(set(stats)),
            "Choose distinct statistics: sum, mean, median, min, max, count, distinct, unique or duplicates.")
    area = q.get("range")
    require(isinstance(area, str) and re.fullmatch(r"[A-Za-z]{1,3}[1-9][0-9]{0,6}(?::[A-Za-z]{1,3}[1-9][0-9]{0,6})?", area),
            "Specify one A1 range, e.g. B2:D15.")
    a, b, c, d = range_boundaries(area.upper())
    arithmetic = q.get("arithmetic", False)
    require(type(arithmetic) is bool, "Use true or false for arithmetic.")
    limit = 1000 if arithmetic else 100
    require(0 <= c-a < 30 and 0 <= d-b < limit and c <= (100 if arithmetic else 16384) and d <= 1048576,
            f"Use a range up to {limit} rows by 30 columns.")
    return a, b, c, d


def _scenario_options(q):
    """One signed percentage change. Profit is adjusted sales less an explicit, unchanged cost column."""
    require(q.keys() <= {"kind", "range", "column", "percent", "locale", "cost_column", "arithmetic"} and
            type(q.get("arithmetic", False)) is bool and
            ("range" in q) != ("column" in q), "Choose one numeric range or column for a projection.")
    pct = q.get("percent")
    require(type(pct) in (float, int) and -100 <= pct <= 10000 and number(pct) is not None,
            "Specify a percentage change between -100 and 10000.")
    require(q.get("locale", "") in ("", "vi", "en"), "Choose locale en or vi.")
    if "range" in q:
        require("cost_column" not in q, "Use columns to project profit.")
        return _range_bounds(dict(range=q["range"], statistics=["sum"], arithmetic=q.get("arithmetic", False)))
    for name in ("column", "cost_column"):
        if name in q:
            require(isinstance(q[name], str) and q[name].strip(), "Specify exact column headers.")
    require(q.get("cost_column") != q["column"], "Choose a separate column for fixed costs.")


def validate_analysis(analysis):
    q = analysis
    if isinstance(q, dict) and q.get("kind") == "rows":
        validate_query({**q, "kind": "filter"})
        return
    if isinstance(q, dict) and q.get("kind") == "scenario":
        _scenario_options(q)
        return
    if isinstance(q, dict) and q.get("kind") == "range":
        _range_bounds(q)
        return
    fields = _validate(q, (*_STATS, "growth", "percentage", "profile", "duplicates", "unique", "lookup"))
    fields.add("column")
    required = set() if q["kind"] == "profile" else {"column"}
    if q["kind"] == "percentage":
        fields.add("total_column")
        required.add("total_column")
    if q["kind"] == "lookup":
        required.add("filters")
    _check_fields(q, fields, required)


def validate_query(query, other_file_id=""):
    require(isinstance(other_file_id, str) and (not other_file_id or 8 <= len(other_file_id) <= 64),
            "Supply a file ID from your uploads.")
    q = query
    if isinstance(q, dict) and q.get("kind") == "result":
        analysis = q.get("analysis")
        require(not other_file_id and set(q) == {"kind", "analysis"} and isinstance(analysis, dict)
                and analysis.get("kind") in (*_STATS, "range", "scenario") and "group_by" not in analysis,
                "Export one complete numerical result.")
        validate_analysis(analysis)
        require(not set(analysis.get("statistics", [])) & {"duplicates", "unique"}, "Choose scalar statistics.")
        return
    fields = _validate(q, ("filter", "aggregate", "pivot", "validate", "clean", *_BINARY))
    kind = q["kind"]
    if kind in ("validate", "clean") or kind == "consolidate" and "file_ids" in q:
        require(not other_file_id, "Use other_file_id only for two-source operations.")
        _excel_quality.validate(q)
        return
    required = set()
    if kind in _BINARY:
        fields.update(("other_sheet", "other_header_row", "other_cell_range"))
        require(other_file_id or q.get("other_sheet"), "Specify a second workbook or worksheet.")
        if kind != "consolidate":
            fields.update(("key", "other_key"))
            required.add("key")
        if kind == "reconcile":
            fields.update(("column", "other_column"))
            required.add("column")
        if kind == "join":
            fields.add("how")
            require(q.get("how", "inner") in ("inner", "left"), "Choose an inner or left join.")
    else:
        require(not other_file_id, "Only two-source operations accept a second file.")
        fields.update(("sort_by", "sort", "sort_type", "limit"))
        require("sort" not in q or ("sort_by" in q and q["sort"] in ("asc", "desc")), "Specify sort_by and asc or desc.")
        require("sort_type" not in q or ("sort_by" in q and q["sort_type"] in ("text", "number", "date")),
                "Specify sort_by and sort_type of text, number or date.")
        require("limit" not in q or type(q["limit"]) is int and 1 <= q["limit"] <= 1000, "Limit must be 1–1000.")
        if kind == "filter":
            require("filters" in q or "sort_by" in q, "Choose filters or sort_by.")
        else:
            fields.update(("column", "operation"))
            required.update(("group_by", "column"))
            require(q.get("operation", "sum") in _STATS, "Choose a supported aggregation.")
            if kind == "pivot":
                fields.add("pivot_by")
                required.add("pivot_by")
                require(q.get("pivot_by") not in q.get("group_by", []), "Choose a separate pivot column.")
    _check_fields(q, fields, required)


def _check_cells(rows, headers=()):
    # A shared string in an XLSX can expand to many references to a single large value.
    # Bound the expanded text before case folding, grouping or sorting can copy it.
    budget = _MAX_TEXT - sum(map(len, headers))
    for row in rows:
        for value in row:
            if isinstance(value, str):
                budget -= len(value)
            elif type(value) in (int, float):
                require(_numeric(value, None) is not None, "Table contains an unsupported numeric value.")
    require(budget >= 0, "Table text too large. Reduce the selected range.")


def _source(store, file_id, sheet, q, prefix=""):
    return _load_source(store, file_id, sheet, q, prefix)[:3]


def _load_source(store, file_id, sheet, q, prefix="", *, resolve_headers=False):
    options = {key: q[prefix + key] for key in ("header_row", "cell_range") if prefix + key in q}
    if q.get("arithmetic"):
        options["arithmetic"] = True
    headers, rows = table(store, file_id, sheet, **options)
    _check_cells(rows, headers)
    columns = _Columns(headers, rows, q.get("locale", ""))
    if resolve_headers:
        q = _excel_headers.resolve(headers, q, columns.notes)
    if "filters" in q:
        rules = [(index(headers, c["column"]), _condition(c, q.get("locale"), columns)) for c in q["filters"]]
        match = any if q.get("match") == "any" else all
        rows = [r for r in rows if match(test(r[pos]) for pos, test in rules)]
    return headers, rows, columns, q


def _plain(n):
    require(n.is_finite() and (not n or -300 <= n.adjusted() <= 300), "Result exceeds spreadsheet numeric limits.")
    return int(n) if n == int(n) else float(n)


def _identity(value):
    # Python treats True and 1 as equal. Excel distinguishes logical and numeric cells.
    return type(value) is bool, value


def _styles(q, op, columns):
    """How to read the value column and, for a percentage, the total column."""
    if op in ("count", "distinct"):
        return "", ""
    return columns.style(q["column"]), columns.style(q["total_column"]) if "total_column" in q else ""


def _stat(values, op, styles, totals=None, change=None):
    present = [v for v in values if v not in _BLANK]
    if op == "count":
        return len(present)
    if op == "distinct":
        return len(set(map(_identity, present)))
    require(present, "No nonblank values to analyze.")
    numbers = [_typed(v, "number", styles[0]) for v in present]
    if change is not None:
        return _plain(sum(numbers) * (1 + number(change) / 100))
    if op in ("growth", "percentage"):
        if op == "growth":
            require(len(numbers) >= 2, "Growth requires at least two values.")
            numerator, denominator = numbers[-1] - numbers[0], numbers[0]
        else:
            numerator = sum(numbers)
            denominator = sum(_typed(v, "number", styles[1]) for v in totals if v not in _BLANK)
        require(denominator, "Cannot divide by zero.")
        return _plain(100 * numerator / denominator)
    reduce = {"sum": sum, "mean": lambda ns: sum(ns) / len(ns), "min": min, "max": max, "median": median}
    return _plain(reduce[op](numbers))


def _group(headers, rows, q, op, columns):
    keys = q["group_by"]
    positions = [index(headers, k) for k in keys]
    pivot = index(headers, q["pivot_by"]) if "pivot_by" in q else None
    value = index(headers, q["column"])
    total = index(headers, q["total_column"]) if "total_column" in q else None
    styles = _styles(q, op, columns)
    groups = defaultdict(lambda: defaultdict(list))
    labels = {}
    default_label = f"{op.title()} of {q['column']}"
    if "percent_change" in q:
        default_label = f"Projected sum of {q['column']} ({q['percent_change']:+}%)"
    for row in rows:
        key = tuple(_identity(row[i]) for i in positions)
        label = row[pivot] if pivot is not None else default_label
        require(not any(v in _BLANK for _, v in key) and label not in _BLANK, "Filter out missing group labels first.")
        require(labels.setdefault(str(label), _identity(label)) == _identity(label),
                "Pivot headers must be unique after conversion to text.")
        groups[key][str(label)].append(row)
        require(len(keys) + len(labels) <= 100 and (len(groups) + 1) * (len(keys) + len(labels)) <= MAX_CELLS,
                "Too many output cells. Filter the input first.")
    require(groups, "No matching rows to group.")
    out = []
    for key, buckets in groups.items():
        result = [v for _, v in key]
        for label in labels:
            members = buckets.get(label)
            if members:
                result.append(_stat([r[value] for r in members], op, styles,
                                    [r[total] for r in members] if total is not None else None,
                                    q.get("percent_change")))
            else:
                result.append(None)
        out.append(result)
    return [*keys, *labels], out


def _preview(columns, rows):
    # Leave room for the surrounding MCP envelope and file metadata.
    require(len(json.dumps(columns, ensure_ascii=False)) <= 4000, "Use fewer or shorter headers.")
    size = 0
    preview = []
    for row in rows[:100]:
        size += len(json.dumps(row, ensure_ascii=False)) + 2
        if size > 8000:
            break
        preview.append(row)
    require(preview or not rows, "Use fewer columns or shorter cell values.")
    return {"columns": columns, "rows": preview, "preview_truncated": len(preview) != len(rows)}


def _unique(values):
    return [[v] for v in {_identity(v): v for v in values if v not in _BLANK}.values()]


def _duplicates(values):
    counts = Counter(_identity(v) for v in values if v not in _BLANK)
    return [[v, n] for (_, v), n in counts.items() if n > 1]


def _rectangle(store, file_id, sheet, bounds, arithmetic=False):
    """One headerless rectangle, flattened in row order. Never infer a table."""
    a, b, c, d = bounds
    cells = []
    with workbook(store, file_id) as book:
        ws = worksheet(book, sheet)
        if arithmetic:
            from ._excel_arithmetic import read_rectangle
            cells = read_rectangle(ws, bounds)
        else:
            for row in ws.iter_rows(min_col=a, min_row=b, max_col=c, max_row=d):
                require(all(cell.data_type not in ("f", "e") for cell in row), "Choose a range without formulas or errors.")
                cells.extend(cell_values(cell.value for cell in row))
        title = ws.title
    _check_cells([cells])
    return title, cells, (c-a+1)*(d-b+1)


def _rectangle_numbers(cells, bounds, locale):
    """The numbers in a flattened rectangle. Each column shows how it writes them."""
    from openpyxl.utils import get_column_letter

    a, b, c, d = bounds
    width = c-a+1
    names = [f"{get_column_letter(i)}{b}:{get_column_letter(i)}{d}" for i in range(a, c+1)]
    columns = _Columns(names, [cells[i:i+width] for i in range(0, len(cells), width)], locale)
    styles = [columns.style(name) for name in names]
    return [_typed(v, "number", styles[i % width]) for i, v in enumerate(cells)], columns.notes


def _range_analysis(store, file_id, sheet, q):
    bounds = _range_bounds(q)
    title, cells, expected = _rectangle(store, file_id, sheet, bounds, q.get("arithmetic"))
    numbers, notes = [], []
    # Read-only iterators may omit trailing empty rows, including an entirely empty selection.
    if any(name not in _RANGE_UNITS for name in q["statistics"]):
        require(len(cells) == expected and all(v not in _BLANK for v in cells),
                "Choose a range without blanks for numeric statistics.")
        numbers, notes = _rectangle_numbers(cells, bounds, q.get("locale"))
    statistics = {}
    for name in q["statistics"]:
        if name in ("duplicates", "unique"):
            preview = _preview([], _duplicates(cells) if name == "duplicates" else _unique(cells))
            require(not preview["preview_truncated"], "Too many values. Choose a smaller range.")
            statistics[name] = preview["rows"]
        else:
            statistics[name] = _stat(cells if name in _RANGE_UNITS else numbers, name, ("", ""))
    return {"kind": "range", "sheet": title, "cell_range": q["range"].upper(), "statistics": statistics,
            "units": {name: _RANGE_UNITS.get(name, "source cell values") for name in statistics}, **noted(*notes)}


def _scenario(store, file_id, sheet, q, resolve_headers):
    from openpyxl.utils import get_column_letter

    bounds = _scenario_options(q)
    if bounds:
        left, top, right, _ = bounds
        title, values, expected = _rectangle(store, file_id, sheet, bounds, q.get("arithmetic"))
        require(len(values) == expected, "Use a complete range of numbers.")
        amounts, notes = _rectangle_numbers(values, bounds, q.get("locale"))
        width = right-left+1
        labels = [f"{get_column_letter(left+i%width)}{top+i//width}" for i in range(expected)]
        costs = None
        source = {"sheet": title, "range": q["range"]}
    else:
        headers, rows, columns, q = _load_source(store, file_id, sheet, q, resolve_headers=resolve_headers)

        def read(name):
            pos, style = index(headers, name), columns.style(name)
            return [_typed(row[pos], "number", style) for row in rows]

        amounts = read(q["column"])
        costs = read(q["cost_column"]) if "cost_column" in q else None
        notes = columns.notes
        labels = list(range(1, len(rows)+1))
        source = {k: q[k] for k in ("column", "cost_column") if k in q}
    require(amounts, "Select at least one value.")
    factor = 1 + number(q["percent"])/100
    current = projected = 0
    minimum = maximum = None
    examples = []
    for i, amount in enumerate(amounts):
        cost = costs[i] if costs is not None else 0
        before, after = amount-cost, amount*factor-cost
        minimum = after if minimum is None else min(minimum, after)
        maximum = after if maximum is None else max(maximum, after)
        current += before
        projected += after
        if i < 100:
            examples.append([labels[i], _plain(before), _plain(after)])
    preview = _preview(["Cell" if bounds else "Record", "Current", "Projected"], examples)
    return {**source, **preview, "kind": "scenario", "percent": q["percent"], "count": len(amounts),
            "projected_mean": _plain(projected/len(amounts)), "projected_min": _plain(minimum),
            "projected_max": _plain(maximum), "current_mean": _plain(current/len(amounts)),
            "current_total": _plain(current), "projected_total": _plain(projected), "change": _plain(projected-current),
            "preview_truncated": len(preview["rows"]) < len(amounts), **noted(*notes)}


def analyze(store, file_id, sheet, analysis, *, resolve_headers=True):
    """Read only. Never calls save, even when the result is a grouped table."""
    q = analysis
    if isinstance(q, dict) and q.get("kind") == "rows":
        # Use the same validated limits and ordering as an export, without publishing a file.
        rows, meta = _export_rows(store, file_id, sheet, {**q, "kind": "filter"}, "", resolve_headers=resolve_headers)
        return {"kind": "rows", "matched_rows": meta["matched_rows"], **_preview(rows[0], rows[1:]),
                **({"note": meta["note"]} if "note" in meta else {})}
    if isinstance(q, dict) and q.get("kind") == "scenario":
        return _scenario(store, file_id, sheet, q, resolve_headers)
    if isinstance(q, dict) and q.get("kind") == "range":
        return _range_analysis(store, file_id, sheet, q)
    validate_analysis(q)
    headers, rows, columns, q = _load_source(store, file_id, sheet, q, resolve_headers=resolve_headers)
    result = _analysis(headers, rows, columns, q)
    return {**result, **noted(*columns.notes)}


def _analysis(headers, rows, columns, q):
    kind = q["kind"]
    result = {"kind": kind, "matched_rows": len(rows)}
    col = index(headers, q["column"]) if "column" in q else None
    if kind == "profile":
        report = []
        for i in [col] if col is not None else range(len(headers)):
            values = [r[i] for r in rows if r[i] not in _BLANK]
            style = columns.style(headers[i])
            nums = [x for v in values if (x := _numeric(v, style)) is not None]
            stats = [_plain(n) for n in (min(nums), max(nums), sum(nums)/len(nums), median(nums))] if nums else [None]*4
            report.append([headers[i], len(rows)-len(values), len(nums), len(set(map(_identity, values))), *stats])
        return {**result, **_preview(["Column", "Missing", "Numeric", "Distinct", "Min", "Max", "Mean", "Median"], report)}
    result["column"] = q["column"]
    if "group_by" in q:
        return {**result, **_preview(*_group(headers, rows, q, kind, columns)),
                **({"percent_change": q["percent_change"]} if "percent_change" in q else {})}
    values = [r[col] for r in rows]
    if kind == "lookup":
        preview = _preview([q["column"]], values)
        return {**result, "values": preview["rows"], "preview_truncated": preview["preview_truncated"]}
    if kind == "unique":
        data = _preview([q["column"]], _unique(values))
        require(not data["preview_truncated"], "Too many unique values. Choose a smaller range.")
        return {**result, **data}
    if kind == "duplicates":
        return {**result, **_preview([q["column"], "Frequency"], _duplicates(values))}
    totals = None
    if kind == "percentage":
        denominator = index(headers, q["total_column"])
        totals = [r[denominator] for r in rows]
    return {**result, "value": _stat(values, kind, _styles(q, kind, columns), totals)}


def _keyed(rows, pos):
    keyed = {}
    for row in rows:
        key = str(row[pos])
        require(row[pos] not in _BLANK and key.strip() and key not in keyed, "Choose a unique, nonblank key.")
        keyed[key] = row
    return keyed


def _combine(left, right, q):
    headers, rows, columns_left = left
    other, records, columns_right = right
    kind = q["kind"]
    if kind == "consolidate":
        require(set(headers) == set(other), "Consolidation requires the same set of column names.")
        order = [other.index(h) for h in headers]
        return headers, rows + [[r[i] for i in order] for r in records]
    key = index(headers, q["key"])
    foreign = index(other, q.get("other_key", q["key"]))
    right_rows = _keyed(records, foreign)
    out = []
    if kind == "join":
        positions = [i for i in range(len(other)) if i != foreign]
        columns = headers + [("Right." if other[i] in headers else "") + other[i] for i in positions]
        require(len(columns) <= 100, "Join exceeds 100 columns.")
        for row in rows:
            require(row[key] not in _BLANK and str(row[key]).strip(), "Join requires a nonblank key.")
            partner = right_rows.get(str(row[key]))
            if partner or q.get("how") == "left":
                require((len(out) + 2) * len(columns) <= MAX_CELLS, "Join has too many cells.")
                out.append(row + [partner[i] if partner else None for i in positions])
        return columns, out

    left_rows = _keyed(rows, key)
    if kind == "compare":
        names = [h for h in headers if h != q["key"]]
        require(set(names) == {h for i, h in enumerate(other) if i != foreign}, "Compare requires matching columns.")
        pairs = [(h, headers.index(h), other.index(h)) for h in names]
        columns = ["Key", "Status", "Column", "Before", "After"]
    else:
        a = index(headers, q["column"])
        b = index(other, q.get("other_column", q["column"]))
        styles = columns_left.style(headers[a]), columns_right.style(other[b])
        columns = ["Key", "Status", "Left", "Right", "Difference"]
    for label in dict.fromkeys((*left_rows, *right_rows)):
        before, after = left_rows.get(label), right_rows.get(label)
        status = "Added" if not before else "Removed" if not after else ""
        if kind == "compare":
            if status:
                out.append([label, status, None, None, None])
            else:
                for name, i, j in pairs:
                    if _identity(before[i]) != _identity(after[j]) and not (before[i] in _BLANK and after[j] in _BLANK):
                        out.append([label, "Changed", name, before[i], after[j]])
        else:
            x = _typed(before[a], "number", styles[0]) if before else None
            y = _typed(after[b], "number", styles[1]) if after else None
            out.append([label, status or ("Matched" if x == y else "Mismatch"), _plain(x) if before else None,
                        _plain(y) if after else None, None if status else _plain(x-y)])
        require((len(out) + 1) * len(columns) <= MAX_CELLS, "Too many differences to export.")
    return columns, out


def _distinct_sources(store, file_id, sheet, q):
    """An omitted sheet or range can still name the same table as the explicit second source."""
    from ._excel_navigation import table_bounds

    require(store.get(file_id)["name"].lower().endswith(".xlsx"), "Use two different files for text tables.")
    other_sheet = q.get("other_sheet", "")
    if sheet and other_sheet and sheet != other_sheet:
        return  # Each explicitly named sheet is checked by table().
    with workbook(store, file_id) as book:
        first, second = worksheet(book, sheet), worksheet(book, other_sheet)
        left = table_bounds(first, q.get("header_row", 1), q.get("cell_range", ""))
        right = table_bounds(second, q.get("other_header_row", 1), q.get("other_cell_range", ""))
        require(first.title != second.title or left != right, "Choose different source tables.")


def _export_result(store, file_id, sheet, analysis):
    """Recompute from the owned source. Never export assistant prose or truncated row previews."""
    data = analyze(store, file_id, sheet, analysis, resolve_headers=False)
    notes = [data.get("note", "").removesuffix(".")]
    if data["kind"] == "scenario":
        keys = ["percent", "count", "current_total", "projected_total", "change", "projected_mean",
                "projected_min", "projected_max"]
        return keys, [[data[k] for k in keys]], notes
    if data["kind"] == "range":
        return ["Range", *data["statistics"]], [[data["cell_range"], *data["statistics"].values()]], notes
    return ["Column", data["kind"]], [[data["column"], data["value"]]], notes


def _export_rows(store, file_id, sheet, query, other_file_id, *, resolve_headers=False):
    validate_query(query, other_file_id)
    q = query
    multiple = q["kind"] == "consolidate" and "file_ids" in q
    if q["kind"] in _BINARY and not multiple and (not other_file_id or file_id == other_file_id):
        _distinct_sources(store, file_id, sheet, q)
    if multiple:
        headers, rows = _excel_quality.consolidate(store, file_id, sheet, q)
        notes = []
    elif q["kind"] == "result":
        headers, rows, notes = _export_result(store, file_id, sheet, q["analysis"])
    else:
        headers, rows, columns, q = _load_source(store, file_id, sheet, q, resolve_headers=resolve_headers)
        notes = columns.notes
    if q["kind"] in ("clean", "validate"):
        export = _excel_quality.clean if q["kind"] == "clean" else _excel_quality.issues
        headers, rows = export(headers, rows, columns, q)
    elif q["kind"] in _BINARY and not multiple:
        other = _source(store, other_file_id or file_id, q.get("other_sheet", ""), q, "other_")
        headers, rows = _combine((headers, rows, columns), other, q)
        notes = notes + other[2].notes
    elif q["kind"] in ("aggregate", "pivot"):
        headers, rows = _group(headers, rows, q, q.get("operation", "sum"), columns)
        columns = _Columns(headers, rows, q.get("locale", ""))  # the results have columns of their own
    require(len(headers) == len(set(headers)), "Output labels conflict. Rename the source columns.")
    if "sort_by" in q:
        pos = index(headers, q["sort_by"])
        nonblank = [r for r in rows if r[pos] not in _BLANK]
        kind, locale = q.get("sort_type"), q.get("locale")
        if kind in (None, "number"):
            locale = columns.style(q["sort_by"])
        if kind is None:
            numbers = [_numeric(r[pos], locale) for r in nonblank]
            require(None not in numbers or all(v is None for v in numbers),
                    "Choose an explicit sort_type for a mixed column.")
            kind = "text" if None in numbers else "number"
        keys = ([str(r[pos]).casefold() for r in nonblank] if kind == "text" else
                [_typed(r[pos], kind, locale) for r in nonblank])
        order = sorted(range(len(keys)), key=keys.__getitem__, reverse=q.get("sort") == "desc")
        rows = [nonblank[i] for i in order] + [r for r in rows if r[pos] in _BLANK]
    matched = len(rows)
    rows = rows[:q.get("limit")]
    require(len(headers) <= 100 and (len(rows) + 1) * len(headers) <= MAX_CELLS,
            "Export must fit 100 columns and 250,000 cells.")
    # A many-to-one join may repeat a large string across many rows.
    require(sum(len(v) for r in rows for v in r if isinstance(v, str)) <= _MAX_TEXT,
            "Table text too large. Reduce the selected range.")
    result = {"sheet": "Data", "matched_rows": matched, "saved_rows": len(rows), **noted(*notes)}
    if len(json.dumps(headers, ensure_ascii=False)) <= 4000:
        result["columns"] = headers
        if len(json.dumps(shown := rows[:10], ensure_ascii=False)) <= 4000:
            result.update(rows=shown, preview_truncated=len(rows) > 10)
    return [headers, *rows], result


def transform(store, file_id, sheet, filename, query, other_file_id=""):
    rows, result = _export_rows(store, file_id, sheet, query, other_file_id)
    return {**create(store, rows, filename), **result}


def verify_transform(raw, store, args, result):
    """Replay the query against the scoped source IDs and check the actual saved cells."""
    from openpyxl import load_workbook
    from llmserver.office_verify import check, equal

    rows, metadata = _export_rows(store, args["file_id"], args.get("sheet", ""), args["query"],
                                  args.get("other_file_id", ""))
    check(all(type(result.get(k)) is type(v) and result[k] == v for k, v in metadata.items()), "export metadata")
    book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
    try:
        ws = book.active
        check(book.sheetnames == ["Data"] and ws.max_row == len(rows) and ws.max_column == len(rows[0]),
              "query dimensions")
        for actual, expected in zip(ws.iter_rows(), rows, strict=True):
            check(all(cell.data_type not in ("f", "e") and (type(cell.value) is bool) == (type(value) is bool)
                      and equal(cell.value, value)
                      for cell, value in zip(actual, expected, strict=True)), "exported values and order")
    finally:
        book.close()
    return "Query dimensions, rows, literal values and ordering"
