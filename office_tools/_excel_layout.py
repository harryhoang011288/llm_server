"""Bounded layout changes and native, workbook-local charts for Excel copies."""

import re
from decimal import Decimal

from llmserver.office_base import require
from . import _excel_style as look, _xlsx
from ._excel_rows import find

OPTIONS = {"header", "light_blue_header", "borders", "conditional", "autofit", "filter", "freeze", "bands"}
FORMATS = {name: name for name in look.FORMATS} | {"currency": "usd", "percentage": "percent"}
EXTRA_FORMATS = {
    "dmy": "dd/mm/yyyy", "mdy": "mm/dd/yyyy", "date_short_month": "dd-mmm-yyyy",
    "negative_integer": '#,##0;[Red](#,##0);0', "accounting_usd": '"$"#,##0;[Red]("$"#,##0);"-"',
    "eur": '"€"#,##0.00',
}


TARGETS = {"range", "row", "columns", "column", "used"}
FONT = {"bold", "italic", "underline", "font_name", "font_size", "font_color"}
COLORS = {"font_color", "fill_color", "negative_fill", "negative_font", "border_color"}
ALIGN = {"alignment": "horizontal", "vertical": "vertical", "wrap": "wrap_text", "rotation": "text_rotation", "indent": "indent"}
BORDER = {"border_mode", "border_style", "border_color"}
OPTIONS |= {"bold", "italic", "underline", "wrap"}
FIELDS = OPTIONS | FONT | COLORS | BORDER | set(ALIGN) | {
    "width", "height", "format", "decimals", "freeze_at", "unit",
}


def validate_style(item):
    from openpyxl.utils import column_index_from_string

    if "freeze_at" in item:
        name = item["freeze_at"]
        require(not item.get("freeze") and isinstance(name, str) and name.upper() != "A1"
                and re.fullmatch(r"[a-zA-Z]{1,2}[1-9][0-9]{0,5}", name)
                and column_index_from_string(re.match("[a-zA-Z]+", name)[0]) <= 256
                and int(re.search("[0-9]+", name)[0]) <= 100000, "Use a local freeze pane address after A1.")
    require(len(item.keys() & TARGETS) == 1, "Choose exactly one style target.")
    if "row" in item:
        require(type(item["row"]) is int and 1 <= item["row"] <= 100000, "Choose a row between 1 and 100,000.")
    if "columns" in item:
        cols = item["columns"]
        require(isinstance(cols, str) and re.fullmatch(r"[a-zA-Z]{1,2}(?::[a-zA-Z]{1,2})?", cols),
                "Choose a column or column span such as C or C:D.")
        bounds = [column_index_from_string(key) for key in cols.split(":")]
        require(bounds[0] <= bounds[-1] <= 256, "Choose columns A through IV in ascending order.")
    if "column" in item:
        name = item["column"]
        require(isinstance(name, str) and name.strip() and len(name) <= 200, "Specify a first-row header name.")
    require(item.get("used", True) is True, "Use true for the entire used range.")
    require(all(type(item[k]) is bool for k in item.keys() & OPTIONS)
            and not (item.get("header") and item.get("light_blue_header"))
            and not ("width" in item and item.get("autofit"))
            and not (item.get("conditional") and item.keys() & {"negative_fill", "negative_font"})
            and (item.keys() & (FIELDS - OPTIONS | FONT | {"wrap"}) or any(item.get(k) for k in OPTIONS)),
            "Specify compatible style settings.")
    require(item.get("border_style", "thin") in ("thin", "medium", "thick", "double", "dotted")
            and item.get("border_mode", "grid") in ("grid", "outline", "inside", "rows", "top", "bottom", "left", "right")
            and not (item.get("borders") and item.keys() & BORDER), "Choose a border type and line style.")
    require(item.get("unit", "km") in ("km", "kg", "m", "h")
            and ("unit" not in item or item.get("format") == "decimal"), "Use a supported decimal unit.")
    if "font_name" in item:
        name = item["font_name"]
        require(isinstance(name, str) and re.fullmatch(r"[\w ](?:[\w. -]{0,29}\w)?", name) and name.strip(),
                "Use a font name of 1–31 characters.")
    for key in item.keys() & COLORS:
        require(isinstance(item[key], str) and re.fullmatch(r"[a-fA-F0-9]{6}", item[key]),
                "Use six RGB digits, for example ADD8E6.")
    for key, low, high in (("font_size", 1, 100), ("width", 1, 255), ("height", 1, 409)):
        if key in item:
            require(type(item[key]) in (float, int) and low <= item[key] <= high, f"Use {key} of {low}–{high}.")
    for key, high in (("rotation", 90), ("indent", 15)):
        if key in item:
            require(type(item[key]) is int and 0 <= item[key] <= high, f"Use {key} of 0–{high}.")
    require(item.get("alignment", "left") in ("left", "center", "right", "justify")
            and item.get("vertical", "top") in ("top", "center", "bottom"), "Unsupported cell alignment.")
    if "format" in item:
        require(isinstance(item["format"], str) and item["format"] in FORMATS.keys() | EXTRA_FORMATS.keys(), "Choose a supported number format.")
    if "decimals" in item:
        require(item.get("format") in ("decimal", "percent", "percentage", "usd", "currency", "vnd")
                and type(item["decimals"]) is int and 0 <= item["decimals"] <= 8,
                "Choose 0–8 decimal places with a decimal, currency or percentage format.")


def target(ws, item):
    """Resolve shorthand only against the user's workbook, after any data edits."""
    if "range" in item:
        return item["range"]
    if "column" in item or "columns" in item:
        from openpyxl.utils import column_index_from_string, get_column_letter

        name = item.get("column")
        if "columns" in item:
            cols = item["columns"].upper().split(":")
            available = column_index_from_string(cols[-1]) <= ws.max_column
            if len(cols) > 1 or len(cols[0]) == 1:
                require(available, "Choose a column span within the used range.")
                return f"{cols[0]}1:{cols[-1]}{ws.max_row}"
            # Short labels such as ID can also be valid column letters.
            # Resolve an out-of-range pair as a header only if unique.
            name = cols[0]
        found, _ = find(ws)
        hits = [get_column_letter(c+1) for c, header in zip(found.columns, found.names)
                if header.casefold() == name.strip().casefold()] if found else []
        if "columns" in item and available:
            require(not hits, "Ambiguous column. Quote the header name or give an explicit A1 range.")
            return f"{cols[0]}1:{cols[0]}{ws.max_row}"
        require(len(hits) == 1 and ws.max_row > 1, "Choose a unique header with rows below it.")
        return f"{hits[0]}{(found.rows or [found.top+1])[0]+1}:{hits[0]}{ws.max_row}"
    if "row" in item:
        row = item["row"]
        require(row <= ws.max_row, "Choose a row within the used range.")
        cells = [c.column_letter for c in ws[row] if c.value is not None]
        require(cells, "Choose a nonempty row.")
        return f"{cells[0]}{row}:{cells[-1]}{row}"
    area = ws.calculate_dimension()
    if any(item.get(k) for k in ("header", "light_blue_header", "freeze", "filter", "bands")):
        found, _ = find(ws)     # the header can stand below titles
        if found and found.top:
            return re.sub(r"\d+", str(found.top+1), area, count=1)
    return area


def _direct(ws, item, bounds):
    from copy import copy
    from openpyxl.styles import PatternFill

    x, y, u, v = bounds
    fill = PatternFill("solid", fgColor="FF"+item["fill_color"].upper()) if "fill_color" in item else None
    for row in ws.iter_rows(min_row=y, max_row=v, min_col=x, max_col=u):
        for cell in row:
            if item.keys() & FONT:
                font = copy(cell.font)
                for key in ("bold", "italic", "font_size", "font_name"):
                    if key in item:
                        setattr(font, key.removeprefix("font_"), item[key])
                if "underline" in item:
                    font.underline = "single" if item["underline"] else None
                if "font_color" in item:
                    font.color = "FF" + item["font_color"].upper()
                cell.font = font
            if fill:
                cell.fill = fill
            if item.keys() & ALIGN.keys():
                align = copy(cell.alignment)
                for key, attr in ALIGN.items():
                    if key in item:
                        setattr(align, attr, item[key])
                cell.alignment = align


def _border(ws, item, bounds):
    from copy import copy
    from openpyxl.styles import Side

    x, y, u, v = bounds
    side = Side(style=item.get("border_style", "thin"), color="FF" + item.get("border_color", "000000").upper())
    mode = item.get("border_mode", "grid")
    require(mode != "inside" or x < u or y < v, "Use more than one cell for inside borders.")
    for row in ws.iter_rows(min_row=y, max_row=v, min_col=x, max_col=u):
        for cell in row:
            edge = dict(left=cell.column == x, right=cell.column == u, top=cell.row == y, bottom=cell.row == v)
            border = copy(cell.border)
            for name, outer in edge.items():
                if (mode == "grid" or (mode == "rows" and name == "bottom")
                        or (outer and mode in ("outline", name)) or (mode == "inside" and not outer)):
                    setattr(border, name, side)
            cell.border = border


def style(ws, item):
    from copy import copy
    from openpyxl.styles import Font, PatternFill
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.utils import get_column_letter as letter

    area, (x, y, u, v) = _xlsx.address(item["range"])
    header = item.get("header", False) or item.get("light_blue_header", False)
    first = y + int(header)
    if item.keys() & BORDER:
        _border(ws, item, (x, y, u, v))
    if item.get("borders"):
        look.style_area(ws, area, "borders")
    if item.get("light_blue_header"):
        fill = PatternFill("solid", fgColor="FFADD8E6")
        for i in range(x, u+1):
            cell = ws.cell(y, i)
            font = copy(cell.font)
            font.bold, font.color = True, "FF173653"
            cell.font, cell.fill = font, fill
    elif header:
        look.style_area(ws, f"{letter(x)}{y}:{letter(u)}{y}", "header")
    if item.keys() & (FONT | {"fill_color"} | ALIGN.keys()):
        _direct(ws, item, (x, y, u, v))
    if any(item.get(k) for k in ("bands", "conditional", "negative_fill", "negative_font", "format")):
        require(first <= v, "Include at least one data row.")
        data = f"{letter(x)}{first}:{letter(u)}{v}"
        if item.get("bands"):
            look.style_area(ws, data, "bands")
        if item.get("conditional"):
            look.style_area(ws, data, "negative")
        if "negative_fill" in item or "negative_font" in item:
            options = {}
            if "negative_fill" in item:
                options["fill"] = PatternFill("solid", fgColor="FF" + item["negative_fill"].upper())
            if "negative_font" in item:
                options["font"] = Font(color="FF" + item["negative_font"].upper())
            ws.conditional_formatting.add(data, CellIsRule(operator="lessThan", formula=["0"], **options))
        if "decimals" in item or "unit" in item:
            decimals = item.get("decimals", 2)
            precision = "." + "0"*decimals if decimals else ""
            fmt = FORMATS[item["format"]]
            pattern = {"percent": "0.00%", "usd": '"$"#,##0.00', "vnd": '#,##0.00" ₫"'}.get(fmt, "#,##0.00")
            if "unit" in item:
                pattern += f'" {item["unit"]}"'
            for row in ws.iter_rows(min_row=first, max_row=v, min_col=x, max_col=u):
                for cell in row:
                    cell.number_format = pattern.replace(".00", precision)
        elif item.get("format") in EXTRA_FORMATS:
            for row in ws.iter_rows(min_row=first, max_row=v, min_col=x, max_col=u):
                for cell in row:
                    cell.number_format = EXTRA_FORMATS[item["format"]]
        elif "format" in item:
            look.style_area(ws, data, FORMATS[item["format"]])
    if "height" in item:
        for j in range(y, v+1):
            ws.row_dimensions[j].height = item["height"]
    if "freeze_at" in item:
        ws.freeze_panes = item["freeze_at"].upper()
    if "width" in item:
        for i in range(x, u+1):
            ws.column_dimensions[letter(i)].width = item["width"]
    if item.get("autofit"):
        for i in range(x, u+1):
            size = max(len(str(ws.cell(j, i).value or "")) for j in range(y, v+1))
            ws.column_dimensions[letter(i)].width = min(48, max(12, size+4))
    if item.get("filter"):
        require(not ws.auto_filter.ref or ws.auto_filter.ref == area, "Existing filters cover another range.")
        ws.auto_filter.ref = area
    if item.get("freeze"):
        ws.freeze_panes = f"A{y+1}"


def _amount(value):
    """A number from a cell, within Excel's reliable precision."""
    n = Decimal(str(value))
    if not n.is_finite() or len(n.as_tuple().digits) > 15 or abs(n) >= 10**15 or (n and abs(n) < Decimal("1e-100")):
        raise ValueError("Number exceeds spreadsheet precision")
    return n


def _shown(n):
    if abs(n) >= 10**15 or (n and abs(n) < Decimal("1e-100")):
        raise ValueError("Result exceeds spreadsheet precision")
    return float(n)


def _summary(ws, title, numbers):
    from openpyxl.utils import get_column_letter as letter

    require("dashboard" not in {s.casefold() for s in ws.parent.sheetnames}, "Dashboard already exists.")
    out = ws.parent.create_sheet("Dashboard")
    look.sheet_setup(out)
    for col in "ABCDEFGHIJKL":
        out.column_dimensions[col].width = 12
    out.row_dimensions[1].height = 34
    out.row_dimensions[5].height = 28
    look.banner(out, "A1:L1", title)
    look.banner(out, "A2:L2", f"{ws.title}   /   {len(numbers)} records   /   Snapshot at export",
                look.PALE, look.TEAL, 11)
    metrics = [("Total", sum(numbers)), ("Average", sum(numbers)/len(numbers)),
               ("Minimum", min(numbers)), ("Maximum", max(numbers))]
    for col, (caption, value) in zip((1, 4, 7, 10), metrics):
        left, right = letter(col), letter(col+2)
        look.banner(out, f"{left}4:{right}4", caption, look.TEAL, look.WHITE, 11)
        out.merge_cells(f"{left}5:{right}5")
        look.put(out.cell(5, col), _shown(value), look.FORMATS["decimal"], look.PALE, look.NAVY, 15, True)
    return out


def chart(ws, item):
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.chart.data_source import AxDataSource, StrRef
    from openpyxl.utils import get_column_letter

    _, (x, y, u, v) = _xlsx.address(item["range"])
    require(u == x+1 and 1 <= v-y <= 500, "Supply a header and 1–500 rows of labels and numbers.")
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
        numbers.append(_amount(value.value))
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
        graph.series[0].graphicalProperties.solidFill = look.TEAL
    if kind != "pie":
        graph.legend = None
    if item["kind"] == "dashboard":
        out = _summary(ws, title, numbers)
        anchor = "A7"
    else:
        out = ws
        anchor = item.get("anchor") or get_column_letter(u+2)+str(y)
    out.add_chart(graph, anchor.upper())
