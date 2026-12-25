"""Native Excel dashboards and fill-in templates. No user-supplied formulas or remote data."""

import time
from decimal import Decimal, localcontext

from office_tools import spreadsheets as ss
from office_tools.workbook import FORMATS, save

NAVY = "15334D"
TEAL = "006F72"
PALE = "E8F5F2"
WHITE = "FFFFFF"
MAX_POINTS = 500
MAX_DATA = 100_000


def put(cell, value, fmt=None, bg=None, fg=NAVY, size=11, bold=False):
    from openpyxl.styles import Alignment, Font, PatternFill

    if isinstance(value, str):
        if len(value) > 32767:
            raise ValueError("Excel text too long")
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = value
    if fmt:
        cell.number_format = fmt
    cell.font = Font(name="Calibri", size=size, bold=bold, color="FF" + fg)
    cell.alignment = Alignment(vertical="center", indent=1)
    if bg:
        cell.fill = PatternFill("solid", fgColor="FF" + bg)
    return cell


def banner(ws, area, label, bg=NAVY, fg=WHITE, size=15):
    ws.merge_cells(area)
    put(ws[area.split(":")[0]], label, bg=bg, fg=fg, size=size, bold=True)


def sheet_setup(ws):
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_format.defaultRowHeight = 19


def amount(value, comma):
    n = ss.number(value, comma)
    # Keep data exported as numbers within Excel's reliable precision.
    if len(n.as_tuple().digits) > 15 or abs(n) >= 10**15 or (n and abs(n) < Decimal("1e-100")):
        raise ValueError("Number exceeds spreadsheet precision")
    return n


def excel(n):
    if n is None:
        return None
    if abs(n) >= 10**15 or (n and abs(n) < Decimal("1e-100")):
        raise ValueError("Result exceeds spreadsheet precision")
    return float(n)


def aggregate(header, rows, args):
    """Preserve first-seen order, including chronological labels provided by the user."""
    label = header.index(args["category"])
    financial = "finance" in args
    if financial == ("values" in args):
        raise ValueError("Choose values or finance")
    if financial:
        spec = args["finance"]
        if ("cash_in" in spec) != ("cash_out" in spec):
            raise ValueError("Supply both cash_in and cash_out")
        fields = [spec[k] for k in ("revenue", "cost", "budget", "cash_in", "cash_out") if k in spec]
        labels = (
            ["Revenue", "Cost"]
            + (["Revenue budget"] if "budget" in spec else [])
            + (["Cash in", "Cash out"] if "cash_in" in spec else [])
        )
    else:
        fields = labels = args["values"]
    indices = ss.columns(header, fields)
    if label in indices or len(indices) > 6:
        raise ValueError("Select a separate category and one to six values")
    kind = args.get("chart", "bar")
    if kind == "pie" and (financial or len(indices) != 1):
        raise ValueError("Pie charts need one nonnegative value field")
    if kind == "combo" and len(indices) < 2:
        raise ValueError("Combination charts need at least two measures")
    groups = {}
    comma = args.get("decimal_comma")
    for row in rows:
        key = ss.text(row[label])
        if not key.strip() or len(key) > 120:
            raise ValueError("Missing or oversized category")
        if kind == "scatter":
            if financial:
                raise ValueError("Use numeric values for scatter plots")
            key = amount(row[label], comma)
            if key in groups:
                raise ValueError("Scatter needs unique numeric X coordinates")
        bucket = groups.setdefault(key, [Decimal(0)] * len(indices))
        if len(groups) > MAX_POINTS:
            raise ValueError("Too many chart points. Group the data first.")
        for i, col in enumerate(indices):
            val = amount(row[col], comma)
            if kind == "pie" and val < 0:
                raise ValueError("Pie values cannot be negative")
            bucket[i] += val
    if not groups or (kind == "pie" and not any(v[0] for v in groups.values())):
        raise ValueError("No chartable data")
    totals = [sum(col) for col in zip(*groups.values())]
    metrics = list(zip(labels, totals))
    headings = [header[label], *labels]
    if financial:
        headings += ["Profit", "Margin", "Revenue growth"]
        profit = totals[0] - totals[1]
        metrics += [("Profit", profit), ("Margin", profit / totals[0] if totals[0] else None)]
        if "budget" in spec:
            headings.append("Revenue variance")
            metrics.append(("Revenue variance", totals[0] - totals[2]))
        if "cash_in" in spec:
            headings.append("Net cash flow")
            metrics.append(("Net cash flow", totals[-2] - totals[-1]))
    ss.validate_header(headings)
    result = []
    previous = None
    for key, vals in groups.items():
        record = [excel(key) if isinstance(key, Decimal) else key, *map(excel, vals)]
        if financial:
            revenue, cost = vals[:2]
            profit = revenue - cost
            record += [
                excel(profit),
                excel(profit / revenue) if revenue else None,
                excel((revenue - previous) / previous) if previous else None,
            ]
            previous = revenue
            if "budget" in spec:
                record.append(excel(revenue - vals[2]))
            if "cash_in" in spec:
                record.append(excel(vals[-2] - vals[-1]))
        result.append(record)
    return headings, result, metrics, len(indices)


def chart(data, kind, n, measures, title):
    from openpyxl.chart import BarChart, LineChart, PieChart, ScatterChart, Reference, Series

    factory = {"bar": BarChart, "line": LineChart, "scatter": ScatterChart, "pie": PieChart, "combo": BarChart}
    graph = factory[kind]()
    graph.title = title
    graph.width = 26
    graph.height = 12
    graph.style = 10
    cats = Reference(data, min_col=1, min_row=2, max_row=n + 1)
    if kind == "scatter":
        for j in range(2, measures + 2):
            graph.series.append(
                Series(Reference(data, min_col=j, min_row=2, max_row=n + 1), cats, title=data.cell(1, j).value)
            )
    else:
        stop = measures if kind == "combo" else measures + 1
        graph.add_data(Reference(data, min_col=2, max_col=stop, min_row=1, max_row=n + 1), titles_from_data=True)
        graph.set_categories(cats)
        if kind == "combo":
            line = LineChart()
            line.add_data(Reference(data, min_col=stop + 1, min_row=1, max_row=n + 1), titles_from_data=True)
            line.set_categories(cats)
            graph += line
        if kind in ("bar", "combo"):
            graph.type = "col"
            graph.series[0].graphicalProperties.solidFill = TEAL
    graph.legend.position = "b"
    return graph


def dashboard(args, ctx):
    import openpyxl
    from openpyxl.utils import get_column_letter

    deadline = time.monotonic() + 50
    ss.validate_args(args, DASH)
    header, rows = ss.read(ss.source(ctx, args.get("file")), args.get("sheet"), args.get("delimiter"), deadline)
    if len(rows) * len(header) > MAX_DATA:
        raise ValueError("Dashboard input exceeds 100,000 cells")
    rows, left_out = ss.details(header, rows, args.get("decimal_comma"))
    with localcontext() as calc:
        calc.prec = 150
        headings, records, metrics, count = aggregate(header, rows, args)
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = "Dashboard"
    data = book.create_sheet("Summary")
    sheet_setup(ws)
    sheet_setup(data)
    fmt = FORMATS[args.get("format", "decimal")]
    financial = "finance" in args
    title = args.get("title") or ("Financial overview" if financial else "Business overview")
    for col in "ABCDEFGHIJKL":
        ws.column_dimensions[col].width = 12
    ws.row_dimensions[1].height = 36
    banner(ws, "A1:L1", title)
    banner(
        ws, "A2:L2", f"{len(rows):,} records   /   {len(records)} groups   /   Snapshot in source order", PALE, TEAL, 11
    )
    for i, (name, value) in enumerate(metrics):
        col = 1 + 3 * (i % 4)
        row = 4 + (i // 4) * 3
        start = get_column_letter(col)
        end = get_column_letter(col + 2)
        banner(ws, f"{start}{row}:{end}{row}", name, TEAL, WHITE, 10)
        ws.merge_cells(f"{start}{row + 1}:{end}{row + 1}")
        ws.row_dimensions[row + 1].height = 30
        put(
            ws.cell(row + 1, col),
            excel(value) if value is not None else "N/A",
            FORMATS["percent"] if financial and name == "Margin" else fmt,
            PALE,
            NAVY,
            15,
            True,
        )
    for j, h in enumerate(headings, 1):
        data.column_dimensions[get_column_letter(j)].width = min(48, max(23, len(h) + 6))
        put(data.cell(1, j), h, bg=NAVY, fg=WHITE, bold=True)
    data.freeze_panes = "B2"
    data.row_dimensions[1].height = 28
    for i, row in enumerate(records, 2):
        for j, value in enumerate(row, 1):
            mask = FORMATS["percent"] if financial and headings[j - 1] in ("Margin", "Revenue growth") else fmt
            put(data.cell(i, j), value, mask if j > 1 else None, PALE if i % 2 == 0 else WHITE)
    ws.add_chart(
        chart(
            data,
            args.get("chart", "bar"),
            len(records),
            2 if financial else count,
            "Revenue and cost" if financial else title,
        ),
        "A14" if len(metrics) > 8 else "A11",
    )
    name = save(ctx, book, "Dashboard", deadline)
    return f"Saved {name} with {len(records)} groups. Summary values and KPIs are a snapshot in first-seen order.{left_out}"


TEMPLATES = {
    "invoice": (["Item", "Quantity", "Unit price", "Amount"], ["Mặt hàng", "Số lượng", "Đơn giá", "Thành tiền"]),
    "inventory": (
        ["SKU", "Item", "Opening", "Received", "Issued", "Closing"],
        ["Mã hàng", "Mặt hàng", "Đầu kỳ", "Nhập", "Xuất", "Cuối kỳ"],
    ),
    "attendance": (
        ["Date", "Employee", "Status", "Hours", "Notes"],
        ["Ngày", "Nhân viên", "Trạng thái", "Số giờ", "Ghi chú"],
    ),
    "expenses": (
        ["Date", "Category", "Description", "Amount", "Receipt"],
        ["Ngày", "Danh mục", "Nội dung", "Số tiền", "Hóa đơn"],
    ),
}


def template(args, ctx):
    import openpyxl
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    deadline = time.monotonic() + 50
    ss.validate_args(args, TEMPLATE)
    kind = args["kind"]
    vi = args.get("language", "en") == "vi"
    headers = TEMPLATES[kind][vi]
    labels = {"invoice": "Hóa đơn", "inventory": "Tồn kho", "attendance": "Chấm công", "expenses": "Chi phí"}
    title = labels[kind] if vi else kind.title()
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = title
    sheet_setup(ws)
    last = get_column_letter(len(headers))
    banner(ws, f"A1:{last}1", title)
    ws.row_dimensions[1].height = 35
    if kind == "invoice":
        for i, label in enumerate(["Khách hàng", "Số hóa đơn", "Ngày"] if vi else ["Customer", "Invoice #", "Date"], 2):
            put(ws.cell(i, 1), label, fg=TEAL, bold=True)
            ws.merge_cells(f"B{i}:D{i}")
            put(ws.cell(i, 2), None, "yyyy-mm-dd" if i == 4 else "@", PALE)
    else:
        put(ws["A2"], "Kỳ báo cáo" if vi else "Reporting period", fg=TEAL, bold=True)
        ws.merge_cells(f"B2:{last}2")
        put(ws["B2"], None, "@", PALE)
    for j, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(j)].width = 30 if j <= 2 or (j == 3 and kind == "expenses") else 21
        put(ws.cell(5, j), h, bg=TEAL, fg=WHITE, bold=True)
    ws.freeze_panes = "A6"
    ws.print_title_rows = "1:5"
    currency = FORMATS[args.get("format", "vnd" if vi else "decimal")]
    for i in range(6, 56):
        for j in range(1, len(headers) + 1):
            fmt = None
            if (kind == "invoice" and j >= 3) or (kind == "expenses" and j == 4):
                fmt = currency
            elif j == 1:
                fmt = "yyyy-mm-dd" if kind in ("attendance", "expenses") else "@"
            cell = put(ws.cell(i, j), None, fmt, PALE if i % 2 == 0 else WHITE)
            if kind == "invoice" and j == 4:
                cell.value = f'=IF(COUNT(B{i}:C{i})=2,B{i}*C{i},"")'
            elif kind == "inventory" and j == 6:
                cell.value = f'=IF(COUNT(C{i}:E{i})=3,C{i}+D{i}-E{i},"")'
    if kind == "attendance":
        choices = "Có mặt,Vắng,Nghỉ phép" if vi else "Present,Absent,Leave"
        validation = DataValidation(type="list", formula1=f'"{choices}"', allow_blank=True, showErrorMessage=True)
        ws.add_data_validation(validation)
        validation.add("C6:C55")
    if kind != "inventory":
        put(ws["A56"], "Tổng" if vi else "Total", bg=NAVY, fg=WHITE, bold=True)
        put(
            ws["D56"], None, "0.00" if kind == "attendance" else currency, NAVY, WHITE, bold=True
        ).value = "=SUM(D6:D55)"
    name = save(ctx, book, kind.title(), deadline)
    return f"Saved {name}. Fill the 50 input rows in Excel. Calculations update on open."


FORMAT = {"type": "string", "enum": ["decimal", "usd", "vnd", "integer"]}
DASH = ss.schema(
    {
        "file": ss.STRING,
        "sheet": ss.STRING,
        "delimiter": ss.STRING,
        "title": ss.STRING,
        "category": ss.STRING,
        "values": ss.NAMES,
        "finance": ss.schema(
            {k: ss.STRING for k in ("revenue", "cost", "budget", "cash_in", "cash_out")}, ["revenue", "cost"]
        ),
        "chart": {"type": "string", "enum": ["bar", "line", "pie", "scatter", "combo"]},
        "decimal_comma": ss.COMMA,
        "format": FORMAT,
    },
    ["category"],
)
TEMPLATE = ss.schema(
    {
        "kind": {"type": "string", "enum": list(TEMPLATES)},
        "language": {"type": "string", "enum": ["en", "vi"]},
        "format": FORMAT,
    },
    ["kind"],
)
TOOLS = [
    dict(
        name="excel_dashboard",
        enabled=False,
        timeout=60,
        run=dashboard,
        parameters=DASH,
        description="Create a native Excel chart and KPI dashboard from an attached table. Supply category and either values or finance column names. Finance uses first-seen periods and optional revenue budget and cash flows.",
    ),
    dict(
        name="excel_template",
        enabled=False,
        timeout=60,
        run=template,
        parameters=TEMPLATE,
        description="Create a blank English or Vietnamese invoice, inventory, attendance or expenses Excel template. No source file needed.",
    ),
]
