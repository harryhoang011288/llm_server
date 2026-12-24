"""Bounded layout changes and native, workbook-local charts for Excel copies."""

from . import dashboard as dash, workbook as w
from ._mcp_tables import require

OPTIONS = {"header", "light_blue_header", "borders", "conditional", "autofit", "filter", "freeze", "bands"}
FORMATS = {name: name for name in w.FORMATS} | {"currency": "usd", "percentage": "percent"}


def style(ws, item):
    from copy import copy
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter as letter

    area, (x, y, u, v) = w.address(item["range"])
    header = item.get("header", False) or item.get("light_blue_header", False)
    first = y + int(header)
    if item.get("borders"):
        w.style_area(ws, area, "borders")
    if item.get("light_blue_header"):
        fill = PatternFill("solid", fgColor="FFADD8E6")
        for i in range(x, u+1):
            cell = ws.cell(y, i)
            font = copy(cell.font)
            font.bold, font.color = True, "FF173653"
            cell.font, cell.fill = font, fill
    elif header:
        w.style_area(ws, f"{letter(x)}{y}:{letter(u)}{y}", "header")
    if any(item.get(k) for k in ("bands", "conditional", "format")):
        require(first <= v, "Include at least one data row.")
        data = f"{letter(x)}{first}:{letter(u)}{v}"
        if item.get("bands"):
            w.style_area(ws, data, "bands")
        if item.get("conditional"):
            w.style_area(ws, data, "negative")
        if "format" in item:
            w.style_area(ws, data, FORMATS[item["format"]])
    if item.get("autofit"):
        for i in range(x, u+1):
            size = max(len(str(ws.cell(j, i).value or "")) for j in range(y, v+1))
            ws.column_dimensions[letter(i)].width = min(48, max(12, size+4))
    if item.get("filter"):
        require(not ws.auto_filter.ref or ws.auto_filter.ref == area, "Existing filters cover another range.")
        ws.auto_filter.ref = area
    if item.get("freeze"):
        ws.freeze_panes = f"A{y+1}"


def _summary(ws, title, numbers):
    from openpyxl.utils import get_column_letter as letter

    require("dashboard" not in {s.casefold() for s in ws.parent.sheetnames}, "Dashboard already exists.")
    out = ws.parent.create_sheet("Dashboard")
    dash.sheet_setup(out)
    for col in "ABCDEFGHIJKL":
        out.column_dimensions[col].width = 12
    out.row_dimensions[1].height = 34
    out.row_dimensions[5].height = 28
    dash.banner(out, "A1:L1", title)
    dash.banner(out, "A2:L2", f"{ws.title}   /   {len(numbers)} records   /   Snapshot at export",
                dash.PALE, dash.TEAL, 11)
    metrics = [("Total", sum(numbers)), ("Average", sum(numbers)/len(numbers)),
               ("Minimum", min(numbers)), ("Maximum", max(numbers))]
    for col, (caption, value) in zip((1, 4, 7, 10), metrics):
        left, right = letter(col), letter(col+2)
        dash.banner(out, f"{left}4:{right}4", caption, dash.TEAL, dash.WHITE, 11)
        out.merge_cells(f"{left}5:{right}5")
        dash.put(out.cell(5, col), dash.excel(value), w.FORMATS["decimal"], dash.PALE, dash.NAVY, 15, True)
    return out


def chart(ws, item):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.chart.data_source import AxDataSource, StrRef
    from openpyxl.utils import get_column_letter

    _, (x, y, u, v) = w.address(item["range"])
    require(u == x+1 and 1 <= v-y <= dash.MAX_POINTS, "Supply a header and 1–500 rows of labels and numbers.")
    require(all(isinstance(ws.cell(y, i).value, str) and ws.cell(y, i).data_type == "s" for i in (x, u)),
            "The chart needs text headers.")
    if "headers" in item:
        require(item["headers"] == [ws.cell(y, i).value for i in (x, u)],
                "Chart headers do not match the requested label and metric.")
    numbers = []
    text_labels = False
    for row in range(y+1, v+1):
        label, value = ws.cell(row, x), ws.cell(row, u)
        require(label.data_type in ("s", "n") and label.value not in ("", None) and
                type(value.value) in (int, float), "Use labels and literal numeric values.")
        text_labels |= label.data_type == "s"
        numbers.append(dash.amount(value.value, False))
    title = item.get("title", ws.cell(y, u).value)
    require(0 < len(title.strip()) <= 120, "Use a chart title with 1–120 characters.")
    kind = item.get("type", "bar")
    if kind == "pie":
        require(min(numbers) >= 0 and any(numbers), "Pie charts need nonnegative values and a positive total.")
    graph = {"bar": BarChart, "column": BarChart, "line": LineChart, "pie": PieChart}[kind]()
    if kind in ("bar", "column"):
        graph.type = "bar" if kind == "bar" else "col"
    graph.title = title
    graph.style = 10
    graph.width, graph.height = 24, 12
    graph.add_data(Reference(ws, min_col=u, min_row=y, max_row=v), titles_from_data=True)
    labels = Reference(ws, min_col=x, min_row=y+1, max_row=v)
    if text_labels:
        # Preserve identifiers such as "0047" as text on the native chart axis.
        graph.series[0].cat = AxDataSource(strRef=StrRef(f=str(labels)))
    else:
        graph.set_categories(labels)
    if kind == "bar":
        graph.series[0].graphicalProperties.solidFill = dash.TEAL
    if kind != "pie":
        graph.legend = None
    if item["kind"] == "dashboard":
        out = _summary(ws, title, numbers)
        anchor = "A7"
    else:
        out = ws
        anchor = item.get("anchor") or get_column_letter(u+2)+str(y)
    out.add_chart(graph, anchor.upper())
