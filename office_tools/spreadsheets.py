"""Opt-in exports from retained attachments. Never use model text or a preview as data."""

import csv
import datetime as dt
import io
import re
import time
from contextlib import closing
from decimal import Decimal, Inexact, localcontext

from llmserver.extract import _decode_text
from office_tools import analyze_table as analysis, _details, _numbers

MAX_ROWS = 100_000
MAX_CELLS = 500_000
MAX_COLUMNS = 256
MAX_TEXT = 12_000_000
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def check_time(deadline):
    if time.monotonic() >= deadline:
        raise ValueError("Spreadsheet processing timed out. Try a smaller file.")


def validate_header(header):
    if not header or len(header) > MAX_COLUMNS or any(not isinstance(h, str) or not h.strip() for h in header):
        raise ValueError("Use a header row with 1–256 named columns")
    if len({h.strip().casefold() for h in header}) != len(header):
        raise ValueError("Duplicate column names")


def source(ctx, name):
    files = [
        f for f in ctx.files if analysis._ext(f.name) in ("xlsx", "csv", "tsv") and (name is None or name == f.name)
    ]
    if len(files) != 1:
        raise ValueError("Select one original CSV, TSV or XLSX upload by exact filename. Reattach if expired.")
    return files[0]


def excel_rows(data, sheet):
    import openpyxl

    analysis._check_zip("Workbook", data)
    with closing(openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)) as book:
        if sheet is None and len(book.worksheets) == 1:
            sheet = book.worksheets[0].title
        if sheet not in [s.title for s in book.worksheets]:
            raise ValueError("Specify the exact worksheet name")
        ws = book[sheet]
        ws.reset_dimensions()  # don't trust cached dimensions
        for cells in ws.iter_rows():
            row = []
            for cell in cells:
                if cell.data_type in ("f", "e"):
                    raise ValueError("Formula or error cell. Upload a values-only copy.")
                v = cell.value
                if type(v) is int and v >= 0 and re.fullmatch(r"0{2,64}", cell.number_format or ""):
                    v = str(v).zfill(len(cell.number_format))
                row.append(v)
            yield row


def csv_rows(data, ext, delimiter):
    text = _decode_text(data)
    if delimiter is None:
        delimiter = "\t" if ext == "tsv" else ","
        if ext == "csv":
            try:
                delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;\t").delimiter
            except csv.Error:
                pass
    if delimiter not in (",", ";", "\t"):
        raise ValueError("Use comma, semicolon or tab")
    yield from csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)


def read(file, sheet, delimiter, deadline):
    data = file.read()
    if len(data) > analysis.MAX_BYTES:
        raise ValueError("Input exceeds 30 MB")
    ext = analysis._ext(file.name)
    if ext != "xlsx" and sheet is not None:
        raise ValueError("Only Excel files have sheets")
    stream = excel_rows(data, sheet) if ext == "xlsx" else csv_rows(data, ext, delimiter)
    header, rows, chars = None, [], 0
    with closing(stream):
        for i, row in enumerate(stream):
            if i % 512 == 0:
                check_time(deadline)
            if i > MAX_ROWS or len(row) > MAX_COLUMNS:
                raise ValueError("Too many rows or columns")
            chars += sum(len(v) for v in row if isinstance(v, str))
            if chars > MAX_TEXT:
                raise ValueError("Too much text")
            if header is None:
                header = [v.strip() if isinstance(v, str) else v for v in row]
                validate_header(header)
                continue
            if len(row) > len(header):
                raise ValueError(f"Row {i + 1} extends past the header")
            if i * len(header) > MAX_CELLS:
                raise ValueError("Too many cells")
            rows.append(row + [None] * (len(header) - len(row)))
    if not header:
        raise ValueError("Empty file")
    return header, rows


class Unclear(ValueError):
    """An amount like 25.000 in a call that doesn't say what its dot marks."""


def number(value, comma=False):
    """`comma`: 1.234,5 instead of 1,234.5. None if the call didn't say."""
    if isinstance(value, Decimal):
        return value
    raw = str(value).strip()
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        result = Decimal(raw)
        if not result.is_finite():
            raise ValueError("Expected a finite number")
        return result
    if comma is None and _numbers.UNCLEAR.fullmatch(raw):
        raise Unclear(
            f"{raw} is unclear. Set decimal_comma to true if it means {raw.replace('.', ',')} (usual for ₫), "
            f"or to false if it means {raw.split('.')[0]} with decimals"
        )
    english = raw.translate(_numbers.SWAP) if comma else raw
    if len(raw) > 100 or not _numbers.ENGLISH.fullmatch(english):
        raise ValueError("Expected a plain number. Check the decimal separator.")
    return Decimal(re.sub(r"[\s,]", "", english))


def details(header, rows, comma):
    """(the rows without the table's own totals, a sentence about those for the reply)"""
    def read(_, value):
        try:
            return number(value, comma)
        except ValueError:
            return None

    rows, totals = _details.split(rows, read)
    return rows, " " + _details.note(totals, header) + "." if totals else ""


def columns(header, names):
    if not isinstance(names, list) or not names or len(names) != len(set(names)):
        raise ValueError("Specify distinct columns")
    return [header.index(n) for n in names]


def blank(v):
    return v is None or v == ""


def text(v):
    return "" if blank(v) else str(v)


def write(ctx, sheets, fmt, name, deadline):
    """Check the complete output before saving. Never cut off rows or Excel strings."""
    check_time(deadline)
    if fmt not in ("csv", "xlsx"):
        raise ValueError("Use xlsx or csv")
    total = chars = 0
    for title, header, rows in sheets:
        validate_header(header)
        total += len(header) * len(rows)
        if total > 2 * MAX_CELLS or len(rows) > 2 * MAX_ROWS:
            raise ValueError("Output too large")
        for i, row in enumerate([header, *rows]):
            if i % 512 == 0:
                check_time(deadline)
            for v in row:
                if isinstance(v, str):
                    chars += len(v)
                    if (
                        len(v) > 32767
                        or chars > 2 * MAX_TEXT
                        or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", v)
                    ):
                        raise ValueError("Text exceeds export limits")
                    if fmt == "csv" and v.replace("\ufeff", "").lstrip().startswith(
                        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
                    ):
                        if not re.fullmatch(r"[+-]\d+(\.\d+)?", v):
                            raise ValueError("Potential spreadsheet formula. Export to XLSX instead.")
    if fmt == "csv":
        if len(sheets) != 1:
            raise ValueError("CSV supports only one table")
        out = io.StringIO(newline="")
        writer = csv.writer(out, quoting=csv.QUOTE_ALL)
        writer.writerow(header)
        writer.writerows(rows)
        data, mime = out.getvalue().encode("utf-8-sig"), "text/csv"
    else:
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell

        book = Workbook(write_only=True)
        for title, header, rows in sheets:
            ws = book.create_sheet(title)
            ws.freeze_panes = "A2"
            for row in [header, *rows]:
                cells = []
                for v in row:
                    if isinstance(v, Decimal) and len(v.as_tuple().digits) <= 15 and abs(v) < 10**15:
                        v = float(v)
                    if isinstance(v, Decimal) or (type(v) is int and abs(v) >= 10**15):
                        v = str(v)
                    cell = WriteOnlyCell(ws, value=v)
                    if isinstance(v, str):
                        cell.data_type = "s"
                    cells.append(cell)
                ws.append(cells)
        output = io.BytesIO()
        book.save(output)
        data, mime = output.getvalue(), XLSX
    check_time(deadline)
    if len(data) > analysis.MAX_BYTES:
        raise ValueError("Output exceeds 30 MB")
    return ctx.save_file(name + "." + fmt, data, mime, preserve_existing=True)["name"]


def filter_rows(header, rows, where, comma):
    for part in re.split(r"\s+and\s+", where, flags=re.I):
        match = re.fullmatch(r"(.+?)\s*(>=|<=|!=|=|>|<| contains )\s*(.+)", part.strip())
        if not match or re.search(r"\s+or\s+", part, re.I):
            raise ValueError("Use Column = text or Amount > 100, joined by and")
        key, op, val = match.groups()
        idx = header.index(key.strip())
        val = val.strip().strip('"')
        if op in ("=", "!=", " contains "):

            def accept(v):
                if op == " contains ":
                    return val.casefold() in text(v).casefold()
                return (text(v) == val) == (op == "=")
        else:
            limit = number(val, comma)

            def accept(v):
                if blank(v):
                    return False
                n = number(v, comma)
                return {">": n > limit, ">=": n >= limit, "<": n < limit, "<=": n <= limit}[op]

        rows = [r for r in rows if accept(r[idx])]
    return rows


def transform(args, ctx):
    with localcontext() as context:
        context.prec = 220
        context.traps[Inexact] = True
        return _transform(args, ctx)


def _transform(args, ctx):
    deadline = time.monotonic() + 50
    validate_args(args, TRANSFORM)
    header, rows = read(source(ctx, args.get("file")), args.get("sheet"), args.get("delimiter"), deadline)
    original = len(rows)
    comma = args.get("decimal_comma")
    if args.get("drop_empty"):
        rows = [r for r in rows if not all(map(blank, r))]
        keep = [i for i in range(len(header)) if any(not blank(r[i]) for r in rows)]
        header = [header[i] for i in keep]
        rows = [[r[i] for i in keep] for r in rows]
    if args.get("where"):
        rows = filter_rows(header, rows, args["where"], comma)
    if "replace" in args:
        spec = args["replace"]
        i = header.index(spec["column"])
        for r in rows:
            if text(r[i]) == spec["find"]:
                r[i] = spec["value"]
    if "split" in args:
        spec = args["split"]
        i = header.index(spec["column"])
        names = spec["names"]
        header[i : i + 1] = names
        validate_header(header)
        if len(rows) * len(header) > MAX_CELLS:
            raise ValueError("Too many cells")
        for r in rows:
            parts = text(r[i]).split(spec["separator"], len(names) - 1)
            r[i : i + 1] = parts + [""] * (len(names) - len(parts))
    if "combine" in args:
        spec = args["combine"]
        indexes = columns(header, spec["columns"])
        header.append(spec["name"])
        validate_header(header)
        chars = 0
        for r in rows:
            combined = spec["separator"].join(text(r[i]) for i in indexes)
            chars += len(combined)
            if chars > MAX_TEXT:
                raise ValueError("Combined column too large")
            r.append(combined)
    for key in args.get("numbers", []):
        i = header.index(key)
        for r in rows:
            if not blank(r[i]):
                n = number(r[i], comma)
                if len(n.as_tuple().digits) > 15:
                    raise ValueError("Excel precision exceeded. Keep this column as text.")
                r[i] = float(n)
    for key in args.get("dates", []):
        i = header.index(key)
        for r in rows:
            if not blank(r[i]) and not isinstance(r[i], dt.date):
                r[i] = dt.datetime.strptime(r[i], args.get("date_format", "%Y-%m-%d")).date()
    if "unique_by" in args:
        keys = columns(header, args["unique_by"])
        seen = set()
        unique = []
        for r in rows:
            key = tuple(text(r[i]) for i in keys)
            if any(not k.strip() for k in key):
                raise ValueError("Empty deduplication key")
            if key not in seen:
                seen.add(key)
                unique.append(r)
        rows = unique
    if "group_by" in args:
        keys = columns(header, args["group_by"])
        sums = columns(header, args["sum"]) if "sum" in args else []
        grouped = {}
        for r in rows:
            key = tuple(r[i] for i in keys)
            values = grouped.setdefault(key, [0] + [Decimal(0)] * len(sums))
            values[0] += 1
            for j, i in enumerate(sums, 1):
                values[j] += number(r[i], comma)
        header = args["group_by"] + ["Count"] + ["Sum " + header[i] for i in sums]
        validate_header(header)
        rows = [list(k) + v for k, v in grouped.items()]
    elif "sum" in args:
        raise ValueError("Specify group_by for sums")
    if "sort_by" not in args and ("descending" in args or "numeric_sort" in args):
        raise ValueError("Specify sort_by")
    if "sort_by" in args:
        i = header.index(args["sort_by"])
        numeric = args.get(
            "numeric_sort", args["sort_by"] in args.get("numbers", []) or args["sort_by"].startswith("Sum ")
        )
        if "numeric_sort" not in args and all(type(r[i]) in (int, float, Decimal) for r in rows):
            numeric = True
        rows.sort(
            key=lambda r: number(r[i], comma) if numeric else text(r[i]).casefold(),
            reverse=args.get("descending", False),
        )
    if "columns" in args:
        indexes = columns(header, args["columns"])
        header = args["columns"]
        rows = [[r[i] for i in indexes] for r in rows]
    rename = args.get("rename", {})
    if not rename.keys() <= set(header):
        raise ValueError("Unknown column to rename")
    header = [rename.get(h, h) for h in header]
    name = write(ctx, [("Results", header, rows)], args.get("format", "xlsx"), "Results", deadline)
    return f"Saved {name}: {original} input rows, {len(rows)} output rows, {len(header)} columns."


def compare(args, ctx):
    with localcontext() as context:
        context.prec = 220
        context.traps[Inexact] = True
        return _compare(args, ctx)


def _compare(args, ctx):
    deadline = time.monotonic() + 50
    validate_args(args, COMPARE)
    if args["before"] == args["after"]:
        raise ValueError("Choose two different files")
    tables = [
        read(source(ctx, args[k]), args.get(k + "_sheet"), args.get("delimiter"), deadline) for k in ("before", "after")
    ]
    header = tables[0][0]
    keys = args["keys"]
    fields = args.get("columns", [h for h in header if h not in keys])
    if set(fields) & set(keys) or ("columns" not in args and set(header) != set(tables[1][0])):
        raise ValueError("Specify matching non-key columns for comparison")
    amounts = args.get("amounts", [])
    if amounts:
        columns(fields, amounts)
    elif "tolerance" in args or "decimal_comma" in args:
        raise ValueError("Select amount columns first")
    tolerance = number(args.get("tolerance", "0"))
    if tolerance < 0:
        raise ValueError("Tolerance must be nonnegative")
    comma = args.get("decimal_comma")
    balances, differences = [], []
    for col in amounts:
        totals = []
        for names, rows in tables:
            idx = names.index(col)
            totals.append(sum((number(r[idx], comma) for r in rows), Decimal(0)))
        balances.append([col, *totals, totals[1] - totals[0], tolerance])
    amount_fields = set(amounts)
    indexes, duplicates = [], []
    for names, rows in tables:
        key_cols = columns(names, keys)
        value_cols = columns(names, fields) if fields else []
        index = {}
        for row in rows:
            key = tuple(text(row[i]) for i in key_cols)
            if any(not k.strip() for k in key):
                raise ValueError("Empty comparison key")
            index.setdefault(key, []).append([row[i] for i in value_cols])
        indexes.append(index)
    old, new = indexes
    added, removed, changes = [], [], []
    repeated_chars = 0
    for key in dict.fromkeys([*old, *new]):
        left, right = old.get(key, []), new.get(key, [])
        if max(len(left), len(right)) > 1:
            for side, records in (("Before", left), ("After", right)):
                duplicates.extend([side, *key, *record] for record in records)
        elif not left:
            added.append([*key, *right[0]])
        elif not right:
            removed.append([*key, *left[0]])
        else:
            for col, a, b in zip(fields, left[0], right[0]):
                changed = text(a) != text(b)
                if col in amount_fields:
                    delta = number(b, comma) - number(a, comma)
                    changed = abs(delta) > tolerance
                    if delta:
                        differences.append([*key, col, a, b, delta, "Outside" if changed else "Within"])
                        repeated_chars += sum(map(len, key)) + len(col)
                        if len(differences) * (len(keys) + 5) > MAX_CELLS or repeated_chars > MAX_TEXT:
                            raise ValueError("Too many differences. Select fewer columns.")
                if changed:
                    repeated_chars += sum(map(len, key)) + len(col)
                    if repeated_chars > MAX_TEXT:
                        raise ValueError("Change report too large")
                    changes.append([*key, col, a, b])
                    if len(changes) * (len(keys) + 3) > MAX_CELLS:
                        raise ValueError("Too many changes. Select fewer columns.")
    sheets = [
        ("Added", keys + fields, added),
        ("Removed", keys + fields, removed),
        ("Changes", keys + ["Field", "Before", "After"], changes),
        ("Duplicates", ["Source"] + keys + fields, duplicates),
    ]
    if amounts:
        matched = {col: Decimal(0) for col in amounts}
        for row in differences:
            matched[row[-5]] += row[-2]
        bridge = [[col, net, matched[col], net - matched[col]] for col, _, _, net, _ in balances]
        sheets.extend(
            [
                ("Balance bridge", ["Field", "Net delta", "Matched delta", "Unmatched and ambiguous delta"], bridge),
                (
                    "Balances",
                    ["Field", "All before", "All after", "After minus before", "Per-cell tolerance"],
                    balances,
                ),
                ("Variances", keys + ["Field", "Before", "After", "Delta", "Tolerance status"], differences),
            ]
        )
    name = write(ctx, sheets, "xlsx", "Reconciliation", deadline)
    summary = ""
    if amounts:
        within = sum(row[-1] == "Within" for row in differences)
        summary = (
            f" {within} nonzero differences within tolerance appear only in Variances. "
            "Balances include all rows, including duplicates and unmatched keys."
        )
    return (
        f"Saved {name}: {len(added)} added, {len(removed)} removed, {len(changes)} changed cells, "
        f"{len(duplicates)} rows with ambiguous keys excluded from matching.{summary}"
    )


STRING = {"type": "string"}
BOOL = {"type": "boolean"}
COMMA = {**BOOL, "description": "true if 25.000 means 25 thousand (1.234,5), false if the dot marks decimals"}
NAMES = {"type": "array", "items": STRING}


def schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def spec(**props):
    return schema(props, props)


TRANSFORM = schema(
    {
        "file": STRING,
        "sheet": STRING,
        "delimiter": STRING,
        "format": {"type": "string", "enum": ["xlsx", "csv"]},
        "drop_empty": BOOL,
        "where": {"type": "string", "description": "Region = North and Amount > 100"},
        "replace": spec(column=STRING, find=STRING, value=STRING),
        "split": spec(column=STRING, separator=STRING, names=NAMES),
        "combine": spec(columns=NAMES, separator=STRING, name=STRING),
        "numbers": NAMES,
        "decimal_comma": COMMA,
        "dates": NAMES,
        "date_format": {"type": "string", "enum": ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"]},
        "unique_by": NAMES,
        "group_by": NAMES,
        "sum": NAMES,
        "sort_by": STRING,
        "numeric_sort": BOOL,
        "descending": BOOL,
        "columns": NAMES,
        "rename": {"type": "object", "additionalProperties": STRING},
    }
)
COMPARE = schema(
    {
        "before": STRING,
        "after": STRING,
        "keys": NAMES,
        "columns": NAMES,
        "before_sheet": STRING,
        "after_sheet": STRING,
        "amounts": NAMES,
        "tolerance": {
            "type": "string",
            "description": "Absolute per-cell tolerance for amounts only, e.g. 0.01 (dot decimal)",
        },
        "decimal_comma": COMMA,
        "delimiter": STRING,
    },
    ("before", "after", "keys"),
)


def validate_args(value, rule):
    kind = rule["type"]
    if kind == "object":
        if not isinstance(value, dict) or not set(rule.get("required", [])) <= value.keys():
            raise ValueError("Missing required spreadsheet arguments")
        for key, item in value.items():
            child = rule.get("properties", {}).get(key, rule.get("additionalProperties"))
            if not child:
                raise ValueError(f"Unsupported option: {key}")
            validate_args(item, child)
    elif kind == "array":
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_COLUMNS:
            raise ValueError("Expected 1–256 column names")
        for item in value:
            validate_args(item, rule["items"])
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError("Expected true or false")
    elif not isinstance(value, str) or len(value) > 256 or ("enum" in rule and value not in rule["enum"]):
        raise ValueError("Invalid spreadsheet option")


TOOLS = [
    dict(
        name="transform_table",
        enabled=False,
        timeout=60,
        run=transform,
        parameters=TRANSFORM,
        description="Export all matching rows from an attached XLSX or CSV to a new XLSX or CSV. "
        "Clean, filter, split, combine, deduplicate (unique_by keeps first), group, sum, sort, select or rename. "
        "Use exact names. For numeric sorting set numeric_sort.",
    ),
    dict(
        name="compare_tables",
        enabled=False,
        timeout=60,
        run=compare,
        parameters=COMPARE,
        description="Reconcile two attached spreadsheets by key columns. Export added, removed, changed and "
        "duplicate records to Excel. Set amounts for balances and numeric differences. Use exact names.",
    ),
]
