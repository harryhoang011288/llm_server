"""Bounded XLSX copy editing with structured, local-only formulas."""

import io
import re
import time
import zipfile
from copy import copy
from xml.etree import ElementTree

from office_tools import _numbers, spreadsheets as ss
from office_tools._xlsx import EXTRAS

FORMATS = {
    "integer": "#,##0",
    "decimal": "#,##0.00",
    "percent": "0.00%",
    "date": "yyyy-mm-dd",
    "vnd": '#,##0" ₫"',
    "usd": '"$"#,##0.00',
    "accounting": '#,##0.00;[Red](#,##0.00);"-"',
}
STYLES = ["header", "total", "negative", "bands", "borders", *FORMATS]
FUNCTIONS = ["SUM", "AVERAGE", "MIN", "MAX", "COUNT", "SUMIF", "COUNTIF", "IF", "VLOOKUP", "XLOOKUP", "INDEX_MATCH"]

# Each symbol describes one typed argument. C = cell, R = range, N = decimal,
# T = literal text, V = cell or decimal. No raw expressions or URLs.
SIGNATURES = {
    "IFS": "CTCT",
    "IFERROR": "CT",
    "AND": "R",
    "OR": "R",
    "SUMIFS": "RRT",
    "COUNTIFS": "RT",
    "AVERAGEIFS": "RRT",
    "SUBTOTAL": "NR",
    "MATCH": "CR",
    "XMATCH": "CR",
    "INDEX": "RNN",
    "LEFT": "CN",
    "RIGHT": "CN",
    "MID": "CNN",
    "TRIM": "C",
    "SUBSTITUTE": "CTT",
    "TEXTJOIN": "TR",
    "TODAY": "",
    "EDATE": "CV",
    "EOMONTH": "CV",
    "WORKDAY": "CV",
    "NETWORKDAYS": "CC",
    "FILTER": "RR",
    "SORT": "R",
    "UNIQUE": "R",
    "PMT": "VVV",
    "NPV": "VR",
    "IRR": "R",
    "ROUND": "VN",
    "ROUNDUP": "VN",
    "ROUNDDOWN": "VN",
    "ABS": "V",
}
FUNCTIONS.extend(SIGNATURES)


def extended(fn, values, target):
    spec = SIGNATURES[fn]
    if len(values) != len(spec):
        raise ValueError(f"{fn} needs {spec}")
    result = []
    shapes = []
    _, (cx, cy, _, _) = address(target, True)
    for kind, value in zip(spec, values):
        if kind == "T":
            if len(value) > 120 or any(ord(c) < 32 for c in value):
                raise ValueError("Invalid text")
            result.append('"' + value.replace('"', '""') + '"')
        elif kind == "N" or (kind == "V" and not value[:1].isalpha()):
            result.append(numeric(value))
        else:
            ref, (a, b, c, d) = address(value, kind != "R")
            if a <= cx <= c and b <= cy <= d:
                raise ValueError("Formula would reference itself")
            result.append(ref)
            if kind == "R":
                shapes.append((c - a + 1, d - b + 1))
    if fn in ("SUMIFS", "AVERAGEIFS") and shapes[0] != shapes[1]:
        raise ValueError("Criteria and result ranges must match")
    if fn == "FILTER" and shapes[1] != (1, shapes[0][1]):
        raise ValueError("FILTER needs a matching flag column")
    if fn == "SUBTOTAL" and result[0] not in {str(i + j) for i in (0, 100) for j in range(1, 12)}:
        raise ValueError("Invalid subtotal operation")
    if fn == "INDEX" and any(
        not s.isdigit() or not 1 <= int(s) <= limit for s, limit in zip(result[1:], shapes[0][::-1])
    ):
        raise ValueError("INDEX outside range")
    if fn in ("MATCH", "XMATCH"):
        if min(shapes[0]) != 1:
            raise ValueError("Use a single vector")
        result.append("0")
    if fn == "TEXTJOIN":
        result.insert(1, "TRUE")
    prefix = (
        "_xlfn._xlws."
        if fn in ("FILTER", "SORT")
        else "_xlfn."
        if fn in ("IFS", "TEXTJOIN", "XMATCH", "UNIQUE")
        else ""
    )
    return prefix + fn + "(" + ",".join(result) + ")"


MAX_CELLS = 100_000
MAX_AREA = 200_000


def address(value, single=False):
    from openpyxl.utils import range_boundaries

    ref = value.upper()
    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,5}(:[A-Z]{1,3}[1-9][0-9]{0,5})?", ref) or (single and ":" in ref):
        raise ValueError("Use local A1 references only")
    x, y, u, v = range_boundaries(ref)
    if not (x <= u <= 256 and y <= v <= 100_000) or (u - x + 1) * (v - y + 1) > MAX_CELLS:
        raise ValueError("Range exceeds workbook limits")
    return ref, (x, y, u, v)


def numeric(raw):
    if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw):
        raise ValueError("Expected a plain dot-decimal number")
    if _numbers.UNCLEAR.fullmatch(raw) and raw.endswith("00"):
        raise ValueError(f"{raw} is unclear. Write {raw.replace('.', '')} or {float(raw):g}")
    n = ss.number(raw)
    if len(n.as_tuple().digits) > 15 or (n and abs(n) < ss.Decimal("1e-100")):
        raise ValueError("Keep high precision values as text")
    return raw


def formula(item):
    """All arguments are typed separately. No expression supplied by the caller is executable."""
    fn = item["function"]
    target, (cx, cy, _, _) = address(item["cell"], True)
    used = {"function", "cell"}

    def arg(key):
        used.add(key)
        if key not in item:
            raise ValueError(f"{fn} requires {key}")
        return item[key]

    def ref(key, single=False):
        code, (x, y, u, v) = address(arg(key), single)
        if x <= cx <= u and y <= cy <= v:
            raise ValueError("Formula would reference itself")
        return code, (u - x + 1, v - y + 1)

    def literal(key):
        val = arg(key)
        if len(val) > 120 or any(ord(c) < 32 for c in val):
            raise ValueError("Invalid formula literal")
        return '"' + val.replace('"', '""') + '"'

    if fn in SIGNATURES:
        expr = extended(fn, arg("arguments") if SIGNATURES[fn] else [], target)
    elif fn in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT"):
        expr = f"{fn}({ref('range')[0]})"
    elif fn in ("SUMIF", "COUNTIF"):
        area, shape = ref("range")
        expr = f"{fn}({area},{literal('criterion')}"
        if fn == "SUMIF" and "result" in item:
            result, size = ref("result")
            if size != shape:
                raise ValueError("SUMIF ranges must match")
            expr += "," + result
        expr += ")"
    elif fn == "IF":
        op = arg("operator")
        if op not in ("=", "<>", ">", ">=", "<", "<="):
            raise ValueError("Invalid comparison")
        expr = f"IF({ref('lookup', True)[0]}{op}{numeric(arg('threshold'))},{literal('yes')},{literal('no')})"
    else:
        lookup = ref("lookup", True)[0]
        area, (width, height) = ref("range")
        if fn == "VLOOKUP":
            n = arg("index")
            if not re.fullmatch("[1-9][0-9]{0,2}", n) or int(n) > width:
                raise ValueError("Invalid VLOOKUP column")
            expr = f"VLOOKUP({lookup},{area},{n},FALSE)"
        elif fn in ("INDEX_MATCH", "XLOOKUP"):
            result, size = ref("result")
            if width != 1 or size != (1, height):
                raise ValueError("Supply equal-height single columns")
            expr = (
                f"INDEX({result},MATCH({lookup},{area},0))"
                if fn == "INDEX_MATCH"
                else f"_xlfn.XLOOKUP({lookup},{area},{result})"
            )
        else:
            raise ValueError("Unknown function")
    if set(item) != used:
        raise ValueError(f"Unexpected {fn} arguments")
    return "=" + expr


def inspect_package(data):
    """Reject active content and features that cannot safely round-trip as a simple table workbook."""
    if len(data) > ss.analysis.MAX_BYTES:
        raise ValueError("Workbook too large")
    ss.analysis._check_zip("Workbook", data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or sum(i.file_size for i in archive.infolist()) > 24_000_000:
            raise ValueError("Duplicate parts or expanded workbook too large")
        count = 0
        for name in names:
            if not re.fullmatch(
                r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(app|core)\.xml|xl/(workbook\.xml|_rels/workbook\.xml\.rels|styles\.xml|sharedStrings\.xml|theme/theme[0-9]+\.xml|worksheets/sheet[0-9]+\.xml))",
                name,
            ):
                if re.fullmatch(EXTRAS, name):
                    continue
                raise ValueError("Use a simple XLSX without macros, links, charts or embedded objects")
            part = archive.read(name)
            if b"<!DOCTYPE" in part or b"<!ENTITY" in part or b"\0" in part:
                raise ValueError("Unsupported XML content")
            if name.endswith(".rels"):
                for rel in ElementTree.fromstring(part):
                    if rel.get("TargetMode", "Internal") != "Internal" or ":" in rel.get("Target", ""):
                        raise ValueError("External links not supported")
            if name.startswith("xl/worksheets/") or name == "xl/workbook.xml":
                for _, node in ElementTree.iterparse(io.BytesIO(part)):
                    tag = node.tag.split("}")[-1]
                    if tag == "workbookProtection" and node.attrib:
                        raise ValueError("Protected workbook")
                    if tag == "definedName" and node.get("name") != "_xlnm._FilterDatabase":
                        raise ValueError("Named expressions not supported")
                    if tag in {
                        "f",
                        "extLst",
                        "conditionalFormatting",
                        "dataValidation",
                        "sheetProtection",
                        "oleObjects",
                        "hyperlinks",
                        "mergeCell",
                        "externalReferences",
                    } and not (tag == "extLst" and name == "xl/workbook.xml"):  # only the version that saved the file
                        raise ValueError("Use unprotected values-only worksheets without advanced features")
                    if tag == "c":
                        count += 1
                        if count > MAX_CELLS:
                            raise ValueError("Too many input cells")
                    node.clear()


def style_area(ws, area, style):
    from openpyxl.styles import PatternFill, Side, Border
    from openpyxl.formatting.rule import CellIsRule

    ref, (x, y, u, v) = address(area)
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


def save(ctx, book, name, deadline):
    output = io.BytesIO()
    book.save(output)
    ss.check_time(deadline)
    if output.tell() > ss.analysis.MAX_BYTES:
        raise ValueError("Workbook too large")
    return ctx.save_file(name + ".xlsx", output.getvalue(), ss.XLSX, preserve_existing=True)["name"]


def run(args, ctx):
    import openpyxl

    deadline = time.monotonic() + 50
    ss.validate_args(args, PARAMETERS)
    if not any(args.get(k) for k in ("updates", "formulas", "styles", "freeze_header", "filter", "autofit")):
        raise ValueError("Specify an edit or format")
    src = ss.source(ctx, args["file"])
    if not src.name.lower().endswith(".xlsx"):
        raise ValueError("Choose an XLSX upload")
    data = src.read()
    inspect_package(data)
    book = openpyxl.load_workbook(io.BytesIO(data), keep_links=False, rich_text=True)
    if args["sheet"] not in book.sheetnames:
        raise ValueError("Select an exact worksheet name")
    ws = book[args["sheet"]]
    if ws.sheet_state != "visible":
        raise ValueError("Choose a visible worksheet")
    if any(s.max_row > 100_000 or s.max_column > 256 for s in book):
        raise ValueError("Sheet dimensions exceed limits")
    seen = set()
    for kind in ("updates", "formulas"):
        for item in args.get(kind, []):
            addr = address(item["cell"], True)[0]
            if addr in seen:
                raise ValueError("Duplicate target")
            seen.add(addr)
            cell = ws[addr]
            if kind == "formulas":
                cell.value = formula(item)
            elif item["type"] == "number":
                cell.value = float(numeric(item["value"]))
            else:
                cell.value = item["value"]
                cell.data_type = "s"
    # Reject indirect cycles between the requested formula cells as well.
    from graphlib import TopologicalSorter, CycleError

    formulas = args.get("formulas", [])
    targets = {f["cell"].upper(): address(f["cell"], True)[1][:2] for f in formulas}
    graph = TopologicalSorter()
    for f in formulas:
        refs = [f[k] for k in ("lookup", "range", "result") if k in f]
        for kind, value in zip(SIGNATURES.get(f["function"], ""), f.get("arguments", [])):
            if kind in "CR" or (kind == "V" and value[:1].isalpha()):
                refs.append(value)
        for field in refs:
            _, (x, y, u, v) = address(field)
            graph.add(
                f["cell"].upper(),
                *(addr for addr, (col, row) in targets.items() if x <= col <= u and y <= row <= v),
            )
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("Circular formulas") from exc
    work = 0
    for spec in args.get("styles", []):
        _, (x, y, u, v) = address(spec["range"])
        work += (u - x + 1) * (v - y + 1)
        if work > MAX_AREA:
            raise ValueError("Too many formatting operations")
        style_area(ws, spec["range"], spec["style"])
        ss.check_time(deadline)
    if args.get("freeze_header"):
        ws.freeze_panes = "A2"
    if "filter" in args:
        ws.auto_filter.ref = address(args["filter"])[0]
    if args.get("autofit"):
        from openpyxl.utils import get_column_letter

        if ws.max_row * ws.max_column > MAX_CELLS:
            raise ValueError("Sheet too sparse for auto-fit")
        for i, col in enumerate(ws.iter_cols(), 1):
            size = max((len(ss.text(c.value)) for c in col if c.data_type != "f"), default=0)
            ws.column_dimensions[get_column_letter(i)].width = min(48, max(12, size + 3))
    from openpyxl.workbook.properties import CalcProperties

    book.calculation = book.calculation or CalcProperties()
    book.calculation.fullCalcOnLoad = True
    book.calculation.calcMode = "auto"
    name = save(ctx, book, "Edited", deadline)
    return f"Saved {name}. {len(seen)} cells updated. Open in Excel to recalculate any formulas."


def records(props, required):
    return {"type": "array", "items": ss.schema(props, required)}


NAME = "edit_workbook"
DESCRIPTION = (
    "For extended templates use arguments in function order (C cell, V number/cell, N number, T text, R range): "
    + str(SIGNATURES)
    + ". "
    "Edit a copy of a simple values-only XLSX sheet. Use local A1 references. Text and number values are strings. "
    "Conditional sums use criterion and optional result range. Lookups use lookup cell, range and result column or VLOOKUP index. IF uses lookup cell, operator, threshold, yes and no text."
)
PARAMETERS = ss.schema(
    {
        "file": ss.STRING,
        "sheet": ss.STRING,
        "updates": records(
            {"cell": ss.STRING, "type": {"type": "string", "enum": ["text", "number"]}, "value": ss.STRING},
            ["cell", "type", "value"],
        ),
        "formulas": records(
            {
                "arguments": {"type": "array", "items": ss.STRING},
                "function": {"type": "string", "enum": FUNCTIONS},
                **{
                    k: ss.STRING
                    for k in (
                        "cell",
                        "range",
                        "criterion",
                        "lookup",
                        "result",
                        "index",
                        "operator",
                        "threshold",
                        "yes",
                        "no",
                    )
                },
            },
            ["cell", "function"],
        ),
        "styles": records({"range": ss.STRING, "style": {"type": "string", "enum": STYLES}}, ["range", "style"]),
        "freeze_header": ss.BOOL,
        "filter": ss.STRING,
        "autofit": ss.BOOL,
    },
    ["file", "sheet"],
)
ENABLED = False
TIMEOUT = 60
