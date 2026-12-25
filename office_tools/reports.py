"""Opt-in Excel reports over retained uploads. Share the strict values-only reader and safe XLSX writer."""

import datetime
import time
from decimal import Inexact, localcontext

from office_tools import spreadsheets as ss


def key_for(row, indexes):
    key = tuple(ss.text(row[i]) for i in indexes)
    if any(not part.strip() for part in key):
        raise ValueError("Missing key value. Run validate_table first.")
    return key


def join(tables, keys, how):
    (left, first), (right, second) = tables
    li, ri = ss.columns(left, keys), ss.columns(right, keys)
    extra = [i for i in range(len(right)) if i not in ri]
    header = left + [("Right." if right[i] in left else "") + right[i] for i in extra]
    ss.validate_header(header)
    if (len(first) + len(second)) * len(header) > 2 * ss.MAX_CELLS:
        raise ValueError("Join could exceed the cell limit")
    lookup = {}
    for row in second:
        key = key_for(row, ri)
        if key in lookup:
            raise ValueError("Duplicate right key. Run validate_table first.")
        lookup[key] = row
    seen, rows = set(), []
    matches = 0
    for row in first:
        key = key_for(row, li)
        if key in seen:
            raise ValueError("Duplicate left key. Run validate_table first.")
        seen.add(key)
        other = lookup.pop(key, None)
        if other is not None:
            matches += 1
            rows.append(row + [other[i] for i in extra])
        elif how != "inner":
            rows.append(row + [None] * len(extra))
    if how == "full":
        for key, row in lookup.items():
            base = [None] * len(left)
            for i, j in zip(li, ri):
                base[i] = row[j]
            rows.append(base + [row[i] for i in extra])
    return header, rows, f"{matches} matched, {len(first) - matches} left-only, {len(lookup)} right-only"


def merge(args, ctx):
    deadline = time.monotonic() + 50
    ss.validate_args(args, MERGE)
    sources, mode = args["sources"], args["mode"]
    append = mode == "append"
    if not 2 <= len(sources) <= (20 if append else 2):
        raise ValueError("Append 2–20 sources or join exactly two")
    if (append and "keys" in args) or (not append and "keys" not in args):
        raise ValueError("Provide keys for joins only")
    tables, seen = [], set()
    cells = chars = count = 0
    for item in sources:
        file = ss.source(ctx, item["file"])
        identity = (file.name, item.get("sheet"))
        if identity in seen or any(n == file.name and (not sh or not identity[1]) for n, sh in seen):
            raise ValueError("Repeated source. Name distinct worksheets explicitly.")
        seen.add(identity)
        header, rows = ss.read(file, item.get("sheet"), item.get("delimiter"), deadline)
        cells += len(header) * len(rows)
        count += len(rows)
        chars += sum(len(v) for row in rows for v in row if isinstance(v, str))
        if cells > 2 * ss.MAX_CELLS or chars > 2 * ss.MAX_TEXT or count > 2 * ss.MAX_ROWS:
            raise ValueError("Combined sources exceed report limits")
        if append and tables:
            first, output = tables[0]
            if set(header) != set(first):
                raise ValueError("Append requires identical column names")
            order = ss.columns(header, first)
            output.extend([r[i] for i in order] for r in rows)
        else:
            tables.append((header, rows))
    if append:
        header, result = tables[0]
        stats = f"{len(sources)} sources in listed order"
    else:
        header, result, stats = join(tables, args["keys"], mode)
    name = ss.write(ctx, [("Merged", header, result)], "xlsx", "Merged", deadline)
    return f"Saved {name}: {len(result)} rows. {stats}."


def load(args, ctx, rule, deadline):
    ss.validate_args(args, rule)
    return ss.read(ss.source(ctx, args.get("file")), args.get("sheet"), args.get("delimiter"), deadline)


def pivot(args, ctx):
    with localcontext() as context:
        context.prec = 220
        context.traps[Inexact] = True
        return _pivot(args, ctx)


def _pivot(args, ctx):
    deadline = time.monotonic() + 50
    header, rows = load(args, ctx, PIVOT, deadline)
    rows, left_out = ss.details(header, rows, args.get("decimal_comma"))
    labels = args["rows"]
    indices = ss.columns(header, labels)
    across = header.index(args["across"])
    if across in indices or not rows:
        raise ValueError("Use distinct dimensions on a nonempty table")
    if (args["function"] == "sum") != ("value" in args):
        raise ValueError("Sum needs a value column. Count counts rows and takes no value.")
    value = header.index(args["value"]) if "value" in args else None
    groups, categories = {}, {}
    for line, row in enumerate(rows):
        if line % 512 == 0:
            ss.check_time(deadline)
        key = key_for(row, indices)
        category = key_for(row, [across])[0]
        categories.setdefault(category, None)
        if len(categories) + len(labels) + 2 > ss.MAX_COLUMNS:
            raise ValueError("Too many pivot columns")
        amount = 1 if value is None else ss.number(row[value], args.get("decimal_comma"))
        bucket = groups.setdefault(key, {})
        bucket[category] = bucket.get(category, 0) + amount
    names = list(categories)
    headings = ["Level", *labels, *names, "Total"]
    ss.validate_header(headings)
    # Sort once. Finalize each prefix subtotal as the next group leaves it.
    subtotal = args.get("subtotals", True)
    result = []
    totals = [[0] * len(names) for _ in labels]
    chars = 0

    def emit(level, key, values):
        nonlocal chars
        chars += sum(map(len, key))
        if (
            chars > 2 * ss.MAX_TEXT
            or (len(result) + 1) * len(headings) > 2 * ss.MAX_CELLS
            or len(result) >= 2 * ss.MAX_ROWS
        ):
            raise ValueError("Pivot exceeds report limits. Choose fewer dimensions.")
        result.append([level, *key, *([None] * (len(labels) - len(key))), *values, sum(values)])

    ordered = sorted(groups)
    for pos, key in enumerate(ordered):
        if pos % 512 == 0:
            ss.check_time(deadline)
        values = [groups[key].get(n, 0) for n in names]
        emit("Detail", key, values)
        next_key = ordered[pos + 1] if pos + 1 < len(ordered) else ()
        for depth in range(len(labels) - 1 if subtotal else 0, -1, -1):
            bucket = totals[depth]
            for i, v in enumerate(values):
                bucket[i] += v
            if depth and key[:depth] != next_key[:depth]:
                emit("Subtotal", key[:depth], bucket)
                totals[depth] = [0] * len(names)
    emit("Grand total", (), totals[0])
    name = ss.write(ctx, [("Pivot", headings, result)], "xlsx", "Pivot", deadline)
    return f"Saved {name}: {len(rows)} source rows, {len(groups)} groups, {len(names)} categories.{left_out}"


def validate(args, ctx):
    with localcontext() as context:
        context.prec = 220
        context.traps[Inexact] = True
        return _validate(args, ctx)


def _validate(args, ctx):
    deadline = time.monotonic() + 50
    header, rows = load(args, ctx, VALIDATE, deadline)
    keys = ss.columns(header, args["keys"]) if "keys" in args else []
    numbers = ss.columns(header, args["numbers"]) if "numbers" in args else []
    dates = ss.columns(header, args["dates"]) if "dates" in args else []
    if set(numbers) & set(dates):
        raise ValueError("Columns cannot be both dates and numbers")
    required = set(ss.columns(header, args.get("required", header))) | set(keys)
    comma = args.get("decimal_comma")
    total = args.get("total")
    if total:
        target = header.index(total["column"])
        parts = ss.columns(header, total["parts"])
        if target in parts or set([target, *parts]) & set(dates):
            raise ValueError("Use distinct numeric total and component columns")
        numbers = sorted(set(numbers) | {target, *parts})
        required.update([target, *parts])
    issues = []
    seen = {}
    chars = 0

    def report(line, column, reason, expected=None, actual=None):
        nonlocal chars
        chars += len(column) + len(ss.text(actual))
        if len(issues) >= ss.MAX_ROWS or chars > ss.MAX_TEXT:
            raise ValueError("Too many issues. Validate a smaller input.")
        issues.append([line, column, reason, expected, actual])

    for line, row in enumerate(rows, 2):
        if line % 512 == 0:
            ss.check_time(deadline)
        empty = {j for j, v in enumerate(row) if not ss.text(v).strip()}
        for j in sorted(required & empty):
            report(line, header[j], "Missing")
        if keys and not empty.intersection(keys):
            key = key_for(row, keys)
            if key in seen:
                report(line, ", ".join(args["keys"]), f"Duplicate of row {seen[key]}")
            else:
                seen[key] = line
        for j in dates:
            if j not in empty and not isinstance(row[j], datetime.date):
                fmt = args.get("date_format", "%Y-%m-%d")
                try:
                    parsed = datetime.datetime.strptime(ss.text(row[j]), fmt)
                    if parsed.strftime(fmt) != ss.text(row[j]):
                        raise ValueError
                except ValueError:
                    report(line, header[j], "Invalid date", fmt, row[j])
        parsed_numbers = {}
        for j in numbers:
            if j not in empty:
                try:
                    parsed_numbers[j] = ss.number(row[j], comma)
                except ss.Unclear:
                    raise
                except ValueError:
                    report(line, header[j], "Invalid number", None, row[j])
        if total and all(j in parsed_numbers for j in [target, *parts]):
            expected = sum(parsed_numbers[j] for j in parts)
            if expected != parsed_numbers[target]:
                report(line, header[target], "Incorrect total", expected, row[target])
    summary = [["Rows checked", len(rows)], ["Issues", len(issues)], ["Rows with issues", len({r[0] for r in issues})]]
    result = [
        ("Summary", ["Metric", "Count"], summary),
        ("Issues", ["Row", "Column", "Problem", "Expected", "Actual"], issues),
    ]
    name = ss.write(ctx, result, "xlsx", "Validation", deadline)
    return f"Saved {name}: checked {len(rows)} rows, found {len(issues)} issues. No corrections made."


SOURCE = {"file": ss.STRING, "sheet": ss.STRING, "delimiter": ss.STRING}
MERGE = ss.schema(
    {
        "mode": {"type": "string", "enum": ["append", "inner", "left", "full"]},
        "sources": {"type": "array", "items": ss.schema(SOURCE, ["file"])},
        "keys": ss.NAMES,
    },
    ["mode", "sources"],
)
PIVOT = ss.schema(
    {
        **SOURCE,
        "rows": ss.NAMES,
        "across": ss.STRING,
        "function": {"type": "string", "enum": ["sum", "count"]},
        "value": ss.STRING,
        "decimal_comma": ss.COMMA,
        "subtotals": ss.BOOL,
    },
    ["rows", "across", "function"],
)
VALIDATE = ss.schema(
    {
        **SOURCE,
        "keys": ss.NAMES,
        "required": ss.NAMES,
        "dates": ss.NAMES,
        "numbers": ss.NAMES,
        "decimal_comma": ss.COMMA,
        "date_format": ss.TRANSFORM["properties"]["date_format"],
        "total": ss.spec(column=ss.STRING, parts=ss.NAMES),
    }
)


def tool(name, function, parameters, description):
    return dict(name=name, enabled=False, timeout=60, run=function, parameters=parameters, description=description)


TOOLS = [
    tool(
        "merge_tables",
        merge,
        MERGE,
        "Append matching tables from 2–20 files or sheets, or join two on unique keys. Use exact filenames and sheet names. Export XLSX.",
    ),
    tool(
        "pivot_table",
        pivot,
        PIVOT,
        "Export a static Excel cross-tab with subtotals and grand total. Supply row columns, across column and value for sum. Count counts records.",
    ),
    tool(
        "validate_table",
        validate,
        VALIDATE,
        "Export Excel data issues by row. Check missing fields (default all), duplicate keys, date/number formats and a total column against its summed parts.",
    ),
]
