"""How the Excel steps make a sheet look: number formats, colors, headers, bands and borders."""

from copy import copy

from . import _xlsx

FORMATS = {
    "integer": "#,##0",
    "decimal": "#,##0.00",
    "percent": "0.00%",
    "date": "yyyy-mm-dd",
    "vnd": '#,##0" ₫"',
    "usd": '"$"#,##0.00',
    "accounting": '#,##0.00;[Red](#,##0.00);"-"',
}
NAVY = "15334D"
TEAL = "006F72"
PALE = "E8F5F2"
WHITE = "FFFFFF"


def style_area(ws, area, style):
    from openpyxl.styles import PatternFill, Side, Border
    from openpyxl.formatting.rule import CellIsRule

    ref, (x, y, u, v) = _xlsx.address(area)
    if style == "negative":
        ws.conditional_formatting.add(
            ref, CellIsRule(operator="lessThan", formula=["0"], fill=PatternFill("solid", fgColor="FFFFD7D7"))
        )
        return
    line = Side(style="thin", color="FFBDCFDB")
    border = Border(left=line, right=line, top=line, bottom=line)
    for cells in ws.iter_rows(min_row=y, max_row=v, min_col=x, max_col=u):
        for cell in cells:
            if style in FORMATS:
                cell.number_format = FORMATS[style]
            elif style == "borders":
                cell.border = border
            elif style == "bands":
                if (cell.row - y) % 2:
                    cell.fill = PatternFill("solid", fgColor="FFEAF2F8")
            else:
                font = copy(cell.font)
                font.bold = True
                font.color = "FFFFFFFF" if style == "header" else "FF173653"
                cell.font = font
                cell.fill = PatternFill("solid", fgColor="FF173653" if style == "header" else "FFD4EDE8")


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
