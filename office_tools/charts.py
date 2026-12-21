"""Target chart parts without round-tripping the rest of an uploaded workbook."""

from contextlib import closing
from xml.dom import minidom
from xml.etree import ElementTree as ET
import io
import posixpath
import re
import json
from office_tools import spreadsheets as ss, _xlsx as x, workbook as w, preserve as p


NAME = "workbook_charts"
DESCRIPTION = "Inspect charts or preview a new, restyled or explicitly rebuilt chart in a trusted XLSX copy. Supply part, sheet and last_row for resize (retain styling), chart part for style/rebuild, sheet and header range for add/rebuild, anchor for add. Rebuild replaces all selected chart settings. Save only with save=true."
ENABLED = False
TIMEOUT = 60
KINDS = ["column", "bar", "stacked", "line", "area", "pie", "doughnut", "radar", "scatter", "bubble", "histogram"]
PARAMETERS = ss.schema(
    {
        "file": ss.STRING,
        "action": {"type": "string", "enum": ["inspect", "style", "add", "rebuild", "resize"]},
        "kind": {"type": "string", "enum": KINDS},
        "save": ss.BOOL,
        "legend": {"type": "string", "enum": ["top", "bottom", "left", "right", "none"]},
        "labels": ss.BOOL,
        **{
            k: ss.STRING
            for k in ("part", "sheet", "last_row", "range", "anchor", "title", "color", "x_title", "y_title")
        },
    },
    ["file", "action"],
)
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
D = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PK = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
MIME = "application/vnd.openxmlformats-officedocument."
POSITIONS = {"top": "t", "left": "l", "right": "r", "bottom": "b"}


def inventory(parts):
    found = []
    for name, raw in parts.items():
        if re.fullmatch(r"xl/charts/chart[0-9]+\.xml", name):
            root = x.xml(raw)
            found.append(
                dict(
                    part=name,
                    types=[n.tag.split("}")[-1] for n in root.iter() if n.tag.endswith("Chart")],
                    sources=[n.text for n in root.iter("{" + C + "}f")][:20],
                    titles=["".join(t.itertext())[:120] for t in root.iter("{" + C + "}title")],
                )
            )
    return found


def style(raw, args):
    with minidom.parseString(raw) as doc:

        def replace_title(root, text):
            titles = [n for n in root.childNodes if n.localName == "title"]
            if len(titles) != 1:
                raise ValueError("Use rebuild to create a missing title")
            runs = titles[0].getElementsByTagNameNS(A, "t")
            if len(runs) != 1 or titles[0].getElementsByTagNameNS(C, "strRef"):
                raise ValueError("Linked or rich title requires explicit rebuild")
            while runs[0].firstChild:
                runs[0].removeChild(runs[0].firstChild)
            runs[0].appendChild(doc.createTextNode(text))

        for key, tag in [("title", "chart"), ("x_title", "catAx"), ("y_title", "valAx")]:
            if key in args:
                roots = doc.getElementsByTagNameNS(C, tag)
                if len(roots) != 1:
                    raise ValueError("Ambiguous or unsupported axes")
                replace_title(roots[0], args[key])
        if "legend" in args:
            legends = doc.getElementsByTagNameNS(C, "legend")
            if not legends:
                raise ValueError("Use rebuild to add legend")
            if args["legend"] == "none":
                legends[0].parentNode.removeChild(legends[0])
            else:
                pos = doc.getElementsByTagNameNS(C, "legendPos")
                if not pos:
                    raise ValueError("Missing legend position")
                pos[0].setAttribute("val", POSITIONS[args["legend"]])
        if "color" in args:
            series = doc.getElementsByTagNameNS(C, "ser")
            if not series:
                raise ValueError("No series")
            fills = series[0].getElementsByTagNameNS(A, "solidFill")
            rgb = [
                n
                for f in fills
                for n in f.getElementsByTagNameNS(A, "srgbClr")
                if f.parentNode.localName in ("spPr", "ln")
            ]
            if len(rgb) != 1:
                raise ValueError("Use rebuild for a new first-series color")
            rgb[0].setAttribute("val", args["color"])
        return doc.toxml(encoding="UTF-8")


def create(parts, args):
    import openpyxl
    from openpyxl.chart import (
        AreaChart,
        BarChart,
        LineChart,
        PieChart,
        DoughnutChart,
        RadarChart,
        ScatterChart,
        BubbleChart,
        Series,
        Reference,
    )
    from openpyxl.chart.label import DataLabelList

    kind = args["kind"]
    _, (left, top, right, bottom) = w.address(args["range"])
    if not 1 <= right - left <= 8 or not 1 <= bottom - top <= 5000:
        raise ValueError("Use one category and 1–8 series with headers and up to 5000 data rows")
    if kind in ("pie", "doughnut", "histogram") and right - left != 1 or kind == "bubble" and right - left != 2:
        raise ValueError("Use two columns, or three for X, Y and bubble size")
    sheet = args["sheet"]
    if re.search(r"[\[\]|!]", sheet):
        raise ValueError("Unsupported sheet reference")
    source = p.pack(parts)
    with closing(openpyxl.load_workbook(io.BytesIO(source), read_only=True, keep_links=False)) as book:
        ws = book[sheet]
        if ws.sheet_state != "visible":
            raise ValueError("Select visible worksheet")
        path = ws._worksheet_path
        rows = ws.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right)
        header = [c.value for c in next(rows)]
        ss.validate_header(header)
        count = 0
        for row in rows:
            count += 1
            if any(c.data_type == "e" or ss.blank(c.value) for c in row):
                raise ValueError("Blank or error in chart source")
            for c in row[0 if kind in ("scatter", "bubble") else 1 :]:
                if c.data_type not in ("n", "f"):
                    raise ValueError("Use numeric series")
            if kind in ("bubble", "histogram") and (row[-1].data_type != "n" or row[-1].value < 0):
                raise ValueError("Use nonnegative sizes or precomputed bin counts")
        if count != bottom - top:
            raise ValueError("Truncated chart range")
    temp = openpyxl.Workbook()
    dest = temp.active
    dest.title = sheet
    factory = {
        "line": LineChart,
        "area": AreaChart,
        "pie": PieChart,
        "doughnut": DoughnutChart,
        "radar": RadarChart,
        "bubble": BubbleChart,
        "scatter": ScatterChart,
    }
    chart = factory.get(kind, BarChart)()
    chart.title = args.get("title", header[1])
    if isinstance(chart, BarChart):
        chart.type = "bar" if kind == "bar" else "col"
        if kind == "stacked":
            chart.grouping = "stacked"
            chart.overlap = 100
        elif kind == "histogram":
            chart.gapWidth = 0
    if "x_title" in args or "y_title" in args:
        if kind in ("pie", "doughnut"):
            raise ValueError("No axes")
        if "x_title" in args:
            chart.x_axis.title = args["x_title"]
        if "y_title" in args:
            chart.y_axis.title = args["y_title"]

    def column(i):
        return Reference(dest, min_col=i, min_row=top + 1, max_row=bottom)

    if kind in ("scatter", "bubble"):
        for i in range(left + 1, right + 1 if kind == "scatter" else left + 2):
            chart.series.append(
                Series(column(i), column(left), column(right) if kind == "bubble" else None, title=header[i - left])
            )
    else:
        chart.add_data(
            Reference(dest, min_col=left + 1, max_col=right, min_row=top, max_row=bottom), titles_from_data=True
        )
        chart.set_categories(column(left))
    if "color" in args:
        prop = chart.series[0].graphicalProperties
        if kind in ("line", "scatter", "radar"):
            prop.line.solidFill = args["color"]
        else:
            prop.solidFill = args["color"]
    if args.get("legend") == "none":
        chart.legend = None
    else:
        chart.legend.position = POSITIONS[args.get("legend", "bottom")]
    if args.get("labels"):
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showVal = True
    anchor = w.address(args.get("anchor", "A1"), True)[0]
    dest.add_chart(chart, anchor)
    buf = io.BytesIO()
    temp.save(buf)
    made = x.package(buf.getvalue())
    return path, made["xl/charts/chart1.xml"], made["xl/drawings/drawing1.xml"]


def relate(parts, path, kind, target=None, existing=None):
    folder, name = posixpath.split(path)
    key = folder + "/_rels/" + name + ".rels"
    root = x.xml(parts[key]) if key in parts else ET.Element("{" + PK + "}Relationships")
    if existing:
        linked = [r.get("Target") for r in root if r.get("Id") == existing and r.get("Type") == R + "/" + kind]
        if len(linked) != 1:
            raise ValueError("Cannot locate drawing")
        return posixpath.normpath(posixpath.join(folder, linked[0])).lstrip("/")
    used = {r.get("Id") for r in root}
    rid = next("rId" + str(i) for i in range(1, len(used) + 2) if "rId" + str(i) not in used)
    ET.SubElement(root, "{" + PK + "}Relationship", Id=rid, Type=R + "/" + kind, Target="/" + target)
    parts[key] = ET.tostring(root, encoding="UTF-8")
    return rid


def allocate(parts, kind):
    types = x.xml(parts["[Content_Types].xml"])
    for i in range(1, 1001):
        key = f"xl/{kind}s/{kind}{i}.xml"
        if key not in parts and not any(n.get("PartName") == "/" + key for n in types):
            break
    else:
        raise ValueError("Too many drawing parts")
    content = "drawingml.chart" if kind == "chart" else "drawing"
    ET.SubElement(types, "{" + CT + "}Override", PartName="/" + key, ContentType=MIME + content + "+xml")
    parts["[Content_Types].xml"] = ET.tostring(types, encoding="UTF-8")
    return key


def insert(parts, sheet, raw, anchor):
    key = allocate(parts, "chart")
    parts[key] = raw
    with minidom.parseString(parts[sheet]) as doc:
        drawings = p.nodes(doc, "drawing")
        if drawings:
            drawing = relate(parts, sheet, "drawing", existing=drawings[0].getAttributeNS(R, "id"))
        else:
            drawing = allocate(parts, "drawing")
            rid = relate(parts, sheet, "drawing", drawing)
            el = p.child(doc.documentElement, "drawing")
            el.setAttribute("xmlns:r", R)
            el.setAttributeNS(R, "r:id", rid)
            for n in doc.documentElement.childNodes:
                if n.localName in (
                    "legacyDrawing",
                    "legacyDrawingHF",
                    "picture",
                    "oleObjects",
                    "controls",
                    "webPublishItems",
                    "tableParts",
                    "extLst",
                ):
                    doc.documentElement.insertBefore(el, n)
                    break
            parts[sheet] = doc.toxml(encoding="UTF-8")
    chart_id = relate(parts, drawing, "chart", key)
    with minidom.parseString(anchor) as src:
        src.getElementsByTagNameNS(C, "chart")[0].setAttributeNS(R, "r:id", chart_id)
        if drawings:
            with minidom.parseString(parts[drawing]) as dst:
                ids = [int(n.getAttribute("id")) for n in dst.getElementsByTagNameNS(D, "cNvPr")]
                prop = src.getElementsByTagNameNS(D, "cNvPr")[0]
                idx = max(ids, default=0) + 1
                prop.setAttribute("id", str(idx))
                prop.setAttribute("name", "Chart " + str(idx))
                obj = dst.importNode(src.getElementsByTagNameNS(D, "oneCellAnchor")[0], True)
                obj.setAttribute("xmlns", D)
                dst.documentElement.appendChild(obj)
                parts[drawing] = dst.toxml(encoding="UTF-8")
        else:
            parts[drawing] = src.toxml(encoding="UTF-8")
    return key


def resize(raw, args, data):
    """Update only the endpoint of equal-height vertical data vectors. Keep series titles."""
    from openpyxl.utils import quote_sheetname
    import openpyxl

    last = args["last_row"]
    if not re.fullmatch("[1-9][0-9]{0,4}", last):
        raise ValueError("Specify the last data row")
    with closing(openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)) as book:
        ws = book[args["sheet"]]
        if ws.sheet_state != "visible":
            raise ValueError("Hidden chart data")
        with minidom.parseString(raw) as doc:
            if doc.getElementsByTagNameNS(C, "pivotSource") or doc.getElementsByTagNameNS(C, "extLst"):
                raise ValueError("Pivot or extended chart")
            vectors = []
            spans = set()
            for node in doc.getElementsByTagNameNS(C, "f"):
                vector = node.parentNode
                tag = vector.parentNode.localName
                if tag == "tx":
                    continue
                if tag not in ("cat", "val", "xVal", "yVal", "bubbleSize") or vector.localName not in (
                    "numRef",
                    "strRef",
                ):
                    raise ValueError("Unsupported chart reference")
                text = node.firstChild.data
                name, _, area = text.rpartition("!")
                match = re.fullmatch(r"\$([A-Z]{1,3})\$([1-9][0-9]{0,4}):\$\1\$([1-9][0-9]{0,4})", area)
                if name not in (ws.title, quote_sheetname(ws.title)) or not match:
                    raise ValueError("Use a single sheet and absolute column vectors")
                col, start, end = match.groups()
                spans.add((start, end))
                _, (index, first, _, _) = w.address(f"{col}{start}:{col}{last}")
                vectors.append((index, tag))
                node.firstChild.data = text.rsplit("$", 1)[0] + "$" + last
                for cache in list(vector.childNodes):
                    if cache.localName in ("numCache", "strCache"):
                        vector.removeChild(cache)
            if len(spans) != 1 or not 1 <= len(vectors) <= 24:
                raise ValueError("Require equal chart data spans")
            if any(doc.getElementsByTagNameNS(C, tag) for tag in ("numLit", "strLit", "multiLvlStrRef")):
                raise ValueError("Mixed literal or nested series unsupported")
            low = min(i for i, _ in vectors)
            high = max(i for i, _ in vectors)
            if (high - low + 1) * (int(last) - first + 1) > 100000:
                raise ValueError("Chart data area too large")
            size = 0
            for row in ws.iter_rows(min_col=low, max_col=high, min_row=first, max_row=int(last)):
                size += 1
                for index, tag in vectors:
                    c = row[index - low]
                    if ss.blank(c.value) or c.data_type == "e" or (tag != "cat" and c.data_type not in ("n", "f")):
                        raise ValueError("Missing or invalid chart data")
            if size != int(last) - first + 1:
                raise ValueError("Range outside worksheet")
            return doc.toxml(encoding="UTF-8")


def run(args, ctx):
    ss.validate_args(args, PARAMETERS)
    action = args["action"]
    data = x.workbook(ctx, args)
    if action == "inspect":
        return json.dumps(inventory(x.package(data))[:30], ensure_ascii=False)
    parts = p.safe_parts(data)
    part = args.get("part")
    if "color" in args and not re.fullmatch("[0-9A-Fa-f]{6}", args["color"]):
        raise ValueError("Use six RGB digits")
    if action != "add":
        if part not in {item["part"] for item in inventory(parts)} or "anchor" in args:
            raise ValueError("Choose an exact existing chart part")
        if "xl/charts/_rels/" + posixpath.basename(part) + ".rels" in parts and action == "rebuild":
            raise ValueError("Linked chart cannot be rebuilt")
    if action == "resize":
        if set(args) - {"save"} != {"file", "sheet", "action", "last_row", "part"}:
            raise ValueError("Use part, sheet and last_row")
        parts[part] = resize(parts[part], args, data)
    elif action == "style":
        if set(args) & {"kind", "sheet", "range", "labels"} or not set(args) & {
            "title",
            "x_title",
            "y_title",
            "legend",
            "color",
        }:
            raise ValueError("Choose existing titles, legend or first series RGB")
        parts[part] = style(parts[part], args)
    else:
        if not {"sheet", "range", "kind"} <= args.keys() or (
            action == "add" and ("anchor" not in args or part is not None)
        ):
            raise ValueError("Specify sheet, range, chart kind and anchor for add")
        sheet, raw, anchor = create(parts, args)
        if action == "add":
            part = insert(parts, sheet, raw, anchor)
        else:
            parts[part] = raw
    info = next(v for v in inventory(parts) if v["part"] == part)
    result = p.pack(parts)
    x.package(result)
    warning = "Recalculate and refresh in Excel. Check placement for overlap. Use only trusted workbooks."
    if action == "rebuild":
        warning += " Rebuild replaces all styling and series in this chart."
    name = (
        ctx.save_file("Charts.xlsx", result, ss.XLSX, preserve_existing=True)["name"]
        if args.get("save")
        else "Preview only"
    )
    return json.dumps(dict(output=name, chart=info, warning=warning), ensure_ascii=False)
