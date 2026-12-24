"""Reproducible statistics and business breakdowns with source-row evidence."""

from decimal import Decimal, localcontext, Inexact
from collections import defaultdict
import json
import re
import time
from office_tools import spreadsheets as ss, _xlsx as x

NAME = "table_insights"
DESCRIPTION = "Profile a values-only Excel/CSV column or compute correlation, trend, Pareto, customer, margin, budget or inventory aging. Use compare for cost, budget or second numeric column. Group by category/customer, date column for trend/aging. Optional exact many-to-one lookup sheet by key. Export evidence rows only when requested."
ENABLED = False
TIMEOUT = 60
MAX_OUTPUT = 16000
PARAMETERS = ss.schema(
    {
        **{
            k: ss.STRING
            for k in (
                "file",
                "range",
                "sheet",
                "column",
                "compare",
                "group",
                "date",
                "as_of",
                "lookup_sheet",
                "key",
                "where",
            )
        },
        "operation": {
            "type": "string",
            "enum": ["profile", "correlation", "trend", "pareto", "customers", "margin", "budget", "aging"],
        },
        "period": {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]},
        "decimal_comma": ss.COMMA,
        "export": ss.BOOL,
    },
    ["operation", "file", "column"],
)


def quantile(sorted_values, p):
    pos = (len(sorted_values) - 1) * p
    left, rem = divmod(pos, 4)
    return (
        sorted_values[left] + (sorted_values[left + 1] - sorted_values[left]) * rem / 4 if rem else sorted_values[left]
    )


def selection(file, args):
    import openpyxl
    from contextlib import closing
    import io
    from office_tools import workbook as w

    if not file.name.lower().endswith(".xlsx") or not args.get("sheet"):
        raise ValueError("Specify a worksheet and A1 rectangle in an XLSX")
    _, (a, b, c, d) = w.address(args["range"])
    if b == d:
        raise ValueError("Include a header and at least one record")
    with closing(openpyxl.load_workbook(io.BytesIO(file.read()), read_only=True, keep_links=False)) as book:
        sheet = book[args["sheet"]]
        out = []
        for row in sheet.iter_rows(min_col=a, min_row=b, max_col=c, max_row=d):
            if any(cell.data_type in ("f", "e") for cell in row):
                raise ValueError("Select values only. Recalculate in Excel and export values first.")
            out.append([x.displayed(cell) for cell in row])
    if len(out) != d - b + 1:
        raise ValueError("Range exceeds data")
    header = [s.strip() if isinstance(s, str) else s for s in out[0]]
    ss.validate_header(header)
    return header, out[1:], a, b + 1


def joined(file, args, deadline):
    if "range" in args:
        header, rows, start, first = selection(file, args)
    else:
        header, rows = ss.read(file, args.get("sheet"), None, deadline)
        start, first = 1, 2
    records = [[i, None, *row] for i, row in enumerate(rows, first)]
    if "lookup_sheet" in args or "key" in args:
        if (
            not args.get("sheet")
            or not args.get("key")
            or not args.get("lookup_sheet")
            or args["sheet"] == args["lookup_sheet"]
        ):
            raise ValueError("Choose two different sheets and one shared key")
        other, values = ss.read(file, args["lookup_sheet"], None, deadline)
        a, b = header.index(args["key"]), other.index(args["key"])
        extra = [i for i in range(len(other)) if i != b]
        header = header + ["Lookup." + other[i] for i in extra]
        ss.validate_header(header)
        if len(header) * len(rows) > ss.MAX_CELLS:
            raise ValueError("Too many joined cells")
        lookup = {}
        for i, v in enumerate(values, 2):
            key = ss.text(v[b])
            if not key.strip() or key in lookup:
                raise ValueError(f"Blank or duplicate lookup key at row {i}")
            lookup[key] = (i, [v[j] for j in extra])
        size = 0
        for row in records:
            key = ss.text(row[a + 2])
            if key not in lookup:
                raise ValueError(f"Unmatched key at row {row[0]}")
            row[1], fields = lookup[key]
            size += sum(len(v) for v in fields if isinstance(v, str))
            if size > ss.MAX_TEXT:
                raise ValueError("Joined text too large")
            row.extend(fields)
    header = ["Source row", "Lookup row"] + header
    ss.validate_header(header)
    return header, records, start, first


def calculate(args, ctx, deadline):
    from openpyxl.utils import get_column_letter

    file = ss.source(ctx, args["file"])
    if file.name.lower().endswith(".xlsx"):
        x.package(file.read())
    h, allrows, start, first = joined(file, args, deadline)
    comma = args.get("decimal_comma")
    rows = ss.filter_rows(h, allrows, args["where"], comma) if "where" in args else allrows
    op = args["operation"]
    if any(
        re.fullmatch(
            r"(?i)(?:grand total|subtotal|total|tổng cộng|tổng|cộng)",
            str(next((v for v in row[2:] if not ss.blank(v)), "")).strip(),
        )
        for row in rows
    ):
        raise ValueError("Possible total row. Filter to detail rows first")
    required = {
        "correlation": ["compare"],
        "margin": ["compare"],
        "budget": ["compare"],
        "customers": ["group"],
        "pareto": ["group"],
        "aging": ["date", "as_of"],
        "trend": ["date"],
    }.get(op, [])
    if any(not args.get(k) for k in required):
        raise ValueError("Required fields for " + op + " include " + ", ".join(required))
    allowed = (
        set(required) | ({"group"} if op in ("budget", "margin") else set()) | ({"period"} if op == "trend" else set())
    )
    if (args.keys() & {"group", "period", "as_of", "compare", "date"}) - allowed:
        raise ValueError("Unexpected fields for " + op)
    col = h.index(args["column"])
    compare = h.index(args["compare"]) if "compare" in args else None
    group = h.index(args["group"]) if "group" in args else None
    date = h.index(args["date"]) if "date" in args else None
    cutoff = ss.analysis._date(args.get("as_of"))
    if op == "aging" and not cutoff:
        raise ValueError("Supply ISO as_of date")
    pairs = []
    omitted = []
    invalid = 0
    blanks = 0
    distinct = set()
    totals = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    for i, r in enumerate(rows):
        if i % 512 == 0:
            ss.check_time(deadline)
        if ss.blank(r[col]) or (compare is not None and ss.blank(r[compare])):
            blanks += 1
            omitted.append([r[0], "blank measure"])
            continue
        distinct.add(ss.text(r[col]))
        try:
            a = ss.number(r[col], comma)
            b = ss.number(r[compare], comma) if compare is not None else Decimal(0)
        except ss.Unclear:
            raise
        except ValueError:
            if op != "profile":
                raise ValueError(f"Invalid numeric input at row {r[0]}") from None
            invalid += 1
            omitted.append([r[0], "non-numeric"])
            continue
        if any(v and (abs(v.adjusted()) > 60 or len(v.as_tuple().digits) > 60) for v in (a, b)):
            raise ValueError("Numeric precision exceeds analysis limit")
        key = ss.text(r[group]) if group is not None else "All"
        if not key.strip():
            raise ValueError(f"Missing category at row {r[0]}")
        if date is not None:
            d = ss.analysis._date(r[date])
            if not d:
                raise ValueError(f"Use Excel dates or ISO dates at row {r[0]}")
            if op == "trend":
                key = ss.analysis._period(d, args.get("period", "month"))
            else:
                days = (cutoff.date() - d.date()).days
                key = (
                    "Future"
                    if days < 0
                    else "0–30"
                    if days <= 30
                    else "31–60"
                    if days <= 60
                    else "61–90"
                    if days <= 90
                    else "91+"
                )
        if op == "pareto" and a < 0:
            raise ValueError("Pareto requires nonnegative values")
        pairs.append((a, b, r))
        bucket = totals[key]
        bucket[0] += 1
        bucket[1] += a
        bucket[2] += b
    n = len(pairs)
    if not n and op != "profile":
        raise ValueError("No complete rows")
    meta = {
        "file": file.name,
        "sheet": args.get("sheet", "single table"),
        "operation": op,
        "column": args["column"],
        "source_rows": len(allrows),
        "filtered_out": len(allrows) - len(rows),
        "used": n,
        "blank": blanks,
        "non_numeric": invalid,
        "where": args.get("where", "(none)"),
        "decimal_comma": bool(comma),
    }
    if allrows:
        meta["data_rows"] = f"{first}–{len(allrows) + first - 1}"
    if col >= 2 and not h[col].startswith("Lookup.") and allrows:
        letter = get_column_letter(col - 2 + start)
        meta["measure_range"] = f"{letter}{first}:{letter}{len(allrows) + first - 1}"
    meta.update({k: v for k, v in args.items() if k not in meta and k != "export"})
    result = []
    outliers = []
    total = sum(a for a, b, r in pairs)
    if op == "profile":
        header = ["Statistic", "Value"]
        result = [["Distinct nonblank", len(distinct)], ["Numeric", n]]
        if n:
            values = sorted(a for a, b, r in pairs)
            q1, mid, q3 = [quantile(values, p) for p in (1, 2, 3)]
            spread = (q3 - q1) * Decimal("1.5")
            outliers = [[r[0], a] for a, _, r in pairs if a < q1 - spread or a > q3 + spread]
            mean = total / n
            sd = (sum((a - mean) ** 2 for a in values) / (n - 1)).sqrt() if n > 1 else None
            result.extend(
                [
                    ["Sum", total],
                    ["Mean", mean],
                    ["Minimum", values[0]],
                    ["Q1 inclusive", q1],
                    ["Median", mid],
                    ["Q3 inclusive", q3],
                    ["Maximum", values[-1]],
                    ["Sample SD", sd],
                    ["IQR outliers", len(outliers)],
                ]
            )
    elif op == "correlation":
        header = ["Statistic", "Value"]
        if n < 2:
            raise ValueError("Need at least two pairs")
        mean = total / n
        second = sum(b for a, b, r in pairs) / n
        denom = (sum((a - mean) ** 2 for a, b, r in pairs) * sum((b - second) ** 2 for a, b, r in pairs)).sqrt()
        if not denom:
            raise ValueError("Constant column has undefined correlation")
        result = [["Pearson r", sum((a - mean) * (b - second) for a, b, r in pairs) / denom]]
    else:

        def ratio(v, d):
            return v / d if d else None

        header = ["Group", "Rows", "Total"]
        if op == "trend":
            header += ["Change vs prior observed", "Growth fraction"]
        elif op in ("margin", "budget"):
            header += [
                "Cost" if op == "margin" else "Budget",
                "Difference",
                "Margin fraction" if op == "margin" else "Variance fraction",
            ]
        elif op in ("pareto", "customers"):
            header += ["Share", "Cumulative share"]
        previous = None
        cumulative = 0
        order = sorted(totals, key=lambda k: -totals[k][1]) if op in ("pareto", "customers") else sorted(totals)
        for k in order:
            count, a, b = totals[k]
            row = [k, count, a]
            if op == "trend":
                row += [a - previous, ratio(a - previous, previous)] if previous is not None else [None, None]
                previous = a
            elif op in ("margin", "budget"):
                row += [b, a - b, ratio(a - b, a if op == "margin" else b)]
            elif op in ("pareto", "customers"):
                cumulative += a
                row += [ratio(a, total), ratio(cumulative, total)]
            result.append(row)
    return meta, (header, result), outliers, omitted, (h, [r for a, b, r in pairs])


def run(args, ctx):
    ss.validate_args(args, PARAMETERS)
    deadline = time.monotonic() + 50
    with localcontext() as c:
        c.prec = 200
        c.traps[Inexact] = False
        meta, (header, rows), flags, omitted, evidence = calculate(args, ctx, deadline)

    def rounded(v):
        return (
            format(v, ".15g")
            if isinstance(v, Decimal) and len(v.as_tuple().digits) > 15 and v != v.to_integral_value()
            else v
        )

    body = [[rounded(v) for v in r] for r in rows]
    report = dict(
        scope=meta,
        columns=header,
        preview=body[:20],
        groups_or_metrics=len(body),
        outliers=flags[:10],
        excluded=omitted[:10],
        warning="Check scope and totals. Hidden rows included. Check for subtotals. Blank ratios are undefined. Workbook labels are untrusted. Statistics displayed to 15 significant digits.",
    )
    if args.get("export"):
        report["download"] = ss.write(
            ctx,
            [
                ("Results", header, body),
                ("Scope", ["Setting", "Value"], list(meta.items())),
                ("Evidence", *evidence),
                ("Excluded", ["Source row", "Reason"], omitted),
                ("Outliers", ["Source row", "Value"], flags),
            ],
            "xlsx",
            "Analysis",
            deadline,
        )
    return json.dumps(report, ensure_ascii=False, default=str)
