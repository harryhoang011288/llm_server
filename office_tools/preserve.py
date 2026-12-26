"""Edit ordinary worksheet cells in a copy while keeping unrelated package parts intact."""

import io
import re
import zipfile
from xml.dom import minidom
from contextlib import closing
from office_tools import _xlsx as x, spreadsheets as ss, workbook as w

NAME = "preserve_workbook"
DESCRIPTION = "Preview or save a private XLSX copy. Edit local ranges, replace exact text, copy styles or fill ordinary formulas from source cell. Append using next row addresses. Structural operations only for simple sheets. Preview unless save=true."
ENABLED = False
TIMEOUT = 60
PARAMETERS = ss.schema(
    {
        "file": ss.STRING,
        "sheet": ss.STRING,
        "save": {"type": "boolean"},
        "changes": w.records(
            {
                "range": ss.STRING,
                "kind": {"type": "string", "enum": ["text", "number", "replace", "style", "fill", "clear"]},
                "value": ss.STRING,
                "source": ss.STRING,
            },
            ["range", "kind"],
        ),
        "structure": {
            "type": "string",
            "enum": ["rename", "duplicate", "add", "insert_row", "delete_row", "insert_column", "delete_column"],
        },
        "target": ss.STRING,
    },
    ["file", "sheet"],
)
NS = x.MAIN[1:-1]


def without_chain(parts):
    """Excel writes the order of its calculations into every file with formulas and makes it again if it is missing.
    An order that names a cell without a formula damages the file, so a copy goes without it."""
    if parts.pop("xl/calcChain.xml", None) is not None:
        for path, tag in (("[Content_Types].xml", b"Override"), ("xl/_rels/workbook.xml.rels", b"Relationship")):
            entry = rb"<(?:\w+:)?%s\b[^>]*calcChain[^>]*?(?:/>|>\s*</(?:\w+:)?%s>)" % (tag, tag)
            parts[path] = re.sub(entry, b"", parts[path])
    return parts


def safe_parts(data):
    parts = without_chain(x.package(data))
    for path, raw in parts.items():
        if re.search(
            r"vba|externalLinks|macrosheet|activeX|embeddings|signature|connections|queryTable|pivotCache|customUI|\.bin$|\.\.|\\",
            path,
            re.I,
        ) and not re.fullmatch(x.EXTRAS, path):
            raise ValueError("Unsupported active, signed, cached or linked package")
        if path.endswith(".rels"):
            for r in x.xml(raw):
                if (
                    r.get("TargetMode", "Internal") != "Internal"
                    or ":" in r.get("Target", "")
                    or r.get("Target", "").startswith("//")
                ):
                    raise ValueError("External relationships unsupported")
        if path.endswith(".xml"):
            if raw.count(b"<") > 300000 or len(raw) > 8_000_000:
                raise ValueError("Part too large to edit")
            for n in x.xml(raw).iter():
                tag = n.tag.split("}")[-1]
                if tag in ("sheetProtection", "externalReferences", "oleObjects", "controls") or (
                    tag == "workbookProtection" and n.attrib
                ):
                    raise ValueError("Protected or linked workbook")
                if tag in ("f", "definedName", "formula", "formula1", "formula2") and re.search(
                    r"[|]|(?:WEBSERVICE|DDE|RTD|HYPERLINK|CALL|REGISTER|EXEC|IMAGE|STOCKHISTORY)\s*\(",
                    n.text or "",
                    re.I,
                ):
                    raise ValueError("Active formula unsupported")
    if b"macroenabled" in parts["[Content_Types].xml"].lower():
        raise ValueError("Macro workbook unsupported")
    return parts


def pack(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, raw in parts.items():
            z.writestr(path, raw)
    if out.tell() > ss.analysis.MAX_BYTES:
        raise ValueError("Output too large")
    return out.getvalue()


def structural(data, args):
    import openpyxl

    w.inspect_package(data)
    if any(
        n.tag
        in {
            x.MAIN + t
            for t in (
                "columnBreaks",
                "rowBreaks",
                "colBreaks",
                "pane",
                "definedName",
                "autoFilter",
                "col",
                "printOptions",
                "customSheetViews",
            )
        }
        or (n.tag == x.MAIN + "row" and set(n.attrib) - {"r", "spans"})
        for p, b in x.package(data).items()
        if p.startswith("xl/worksheets/") or p == "xl/workbook.xml"
        for n in x.xml(b).iter()
    ):
        raise ValueError("Layout or references prevent structural changes")
    book = openpyxl.load_workbook(io.BytesIO(data), rich_text=True)
    ws = book[args["sheet"]]
    if ws.sheet_state != "visible" or ws.max_row * ws.max_column > w.MAX_CELLS:
        raise ValueError("Hidden or oversized worksheet")
    op, t = args["structure"], args["target"]
    if op in ("rename", "duplicate", "add"):
        if not t.strip() or len(t) > 31 or t.strip("'") != t or t.casefold() in {s.casefold() for s in book.sheetnames}:
            raise ValueError("Choose a unique sheet name")
        if op == "add":
            book.create_sheet(t)
        else:
            (ws if op == "rename" else book.copy_worksheet(ws)).title = t
    else:
        _, (col, row, _, _) = w.address(t, True)
        vertical = op.endswith("row")
        i, limit = (row, ws.max_row) if vertical else (col, ws.max_column)
        if i > limit or ws.max_row >= 100000 or ws.max_column >= 256:
            raise ValueError("Position outside supported range")
        {
            "insert_row": ws.insert_rows,
            "delete_row": ws.delete_rows,
            "insert_column": ws.insert_cols,
            "delete_column": ws.delete_cols,
        }[op](i)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue(), [op + " " + t]


def nodes(root, tag):
    return root.getElementsByTagNameNS(NS, tag)


def child(parent, tag):
    doc = parent.ownerDocument
    el = doc.createElementNS(NS, (parent.prefix + ":" if parent.prefix else "") + tag)
    parent.appendChild(el)
    return el


def put(cell, tag, value):
    el = child(cell, tag)
    el.appendChild(cell.ownerDocument.createTextNode(value))
    return el


def attrnum(el, key):
    return int(el.getAttribute(key))


def ordered(parent, el, items, num):
    for i, n in sorted(items.items()):
        if i > num:
            parent.insertBefore(el, n)
            return
    parent.appendChild(el)


def move_formula(source, dest, formula):
    from openpyxl.formula.translate import Translator
    from openpyxl.formula.tokenizer import Tokenizer

    if len(formula) > 512 or not re.fullmatch(r"[A-Za-z0-9$+*/:(),. ^%<>=-]+", formula):
        raise ValueError("Unsupported formula fill")
    for tok in Tokenizer("=" + formula).items:
        if tok.subtype == "RANGE":
            w.address(tok.value.replace("$", ""))
        if (
            tok.type == "FUNC"
            and tok.subtype == "OPEN"
            and tok.value[:-1].upper() not in w.FUNCTIONS + ["ROUND", "ABS", "IFERROR"]
        ):
            raise ValueError("Unsupported function")
    result = Translator("=" + formula, origin=source).translate_formula(dest)
    _, (dx, dy, _, _) = w.address(dest, True)
    for tok in Tokenizer(result).items:
        if tok.subtype == "RANGE":
            _, (a, b, c, d) = w.address(tok.value.replace("$", ""))
            if a <= dx <= c and b <= dy <= d:
                raise ValueError("Fill would reference itself")
    return result[1:]


def edit(doc, changes, values):
    from openpyxl.utils import get_column_letter as letter, column_index_from_string as index

    block = nodes(doc, "sheetData")[0]
    rows = {attrnum(r, "r"): r for r in nodes(block, "row")}
    cells = {c.getAttribute("r"): c for c in nodes(block, "c")}
    original = dict(cells)
    if len(cells) != len(nodes(block, "c")) or len(rows) != len(nodes(block, "row")):
        raise ValueError("Duplicate rows or cells")
    merged = [w.address(n.getAttribute("ref"))[1] for n in nodes(doc, "mergeCell")]
    if len(merged) > 500:
        raise ValueError("Too many merged ranges")
    seen = set()
    log = []
    for a in changes:
        kind = a["kind"]
        _, (left, top, right, bottom) = w.address(a["range"])
        src = a.get("source", "")
        val = a.get("value", "")
        if (kind in ("text", "number", "replace")) != ("value" in a) or (kind in ("replace", "style", "fill")) != (
            "source" in a
        ):
            raise ValueError("Check kind, source and value")
        if len(seen) + (right - left + 1) * (bottom - top + 1) > 2000:
            raise ValueError("Limit edits to 2000 cells")
        if kind in ("style", "fill"):
            src = w.address(src, True)[0]
            if src not in original or src in seen:
                raise ValueError("Use an unchanged source cell")
            donor = original[src]
        for y in range(top, bottom + 1):
            for col in range(left, right + 1):
                ref = letter(col) + str(y)
                if ref in seen or any(l <= col <= r and t <= y <= b for l, t, r, b in merged):
                    raise ValueError("Repeated target or merged cell")
                seen.add(ref)
                if kind == "replace" and values.get(ref) != src:
                    continue
                if y not in rows:
                    row = doc.createElementNS(NS, (block.prefix + ":" if block.prefix else "") + "row")
                    row.setAttribute("r", str(y))
                    ordered(block, row, rows, y)
                    rows[y] = row
                row = rows[y]
                if row.hasAttribute("spans"):
                    row.removeAttribute("spans")
                if ref not in cells:
                    c = doc.createElementNS(NS, (row.prefix + ":" if row.prefix else "") + "c")
                    c.setAttribute("r", ref)
                    ordered(row, c, {index(n.getAttribute("r").rstrip("0123456789")): n for n in nodes(row, "c")}, col)
                    cells[ref] = c
                c = cells[ref]
                if kind == "style":
                    c.setAttribute("s", donor.getAttribute("s") or "0")
                else:
                    if nodes(c, "f") or c.hasAttribute("cm") or c.hasAttribute("vm") or nodes(c, "extLst"):
                        raise ValueError("Cannot overwrite formulas or metadata")
                    for n in list(c.childNodes):
                        c.removeChild(n)
                    c.setAttribute("t", "n")
                    if kind in ("text", "replace"):
                        c.setAttribute("t", "inlineStr")
                        put(child(c, "is"), "t", val).setAttribute("xml:space", "preserve")
                    elif kind == "number":
                        put(c, "v", w.numeric(val))
                    elif kind == "fill":
                        fs = nodes(donor, "f")
                        if not fs or fs[0].hasAttributes() or not fs[0].firstChild:
                            raise ValueError("Fill requires ordinary formula")
                        put(c, "f", move_formula(src, ref, fs[0].firstChild.data))
                        c.setAttribute("s", donor.getAttribute("s") or "0")
                log.append(ref + " " + kind)
    if not log:
        raise ValueError("No matching cells")
    dims = nodes(doc, "dimension")
    if dims:
        from openpyxl.utils.cell import coordinate_to_tuple

        coords = [coordinate_to_tuple(s) for s in cells]
        ys, xs = zip(*coords)
        dims[0].setAttribute("ref", f"{letter(min(xs))}{min(ys)}:{letter(max(xs))}{max(ys)}")
    return log


def check_tables(parts, path, doc, changes):
    import posixpath

    folder, name = posixpath.split(path)
    rel = x.xml(parts[folder + "/_rels/" + name + ".rels"])
    targets = {r.get("Id"): posixpath.normpath(posixpath.join(folder, r.get("Target"))).lstrip("/") for r in rel}
    for entry in nodes(doc, "tablePart"):
        table = x.xml(
            parts[
                targets[
                    entry.getAttributeNS("http://schemas.openxmlformats.org/officeDocument/2006/relationships", "id")
                ]
            ]
        )
        _, (l, t, r, b) = w.address(table.get("ref"))
        for change in changes:
            _, (left, top, right, bottom) = w.address(change["range"])
            if right < l or left > r or bottom < t or top > b:
                continue
            if (
                top < t + int(table.get("headerRowCount", "1"))
                or bottom > b - int(table.get("totalsRowCount", "0"))
                or table.find(".//" + x.MAIN + "calculatedColumnFormula") is not None
            ):
                raise ValueError("Keep table headings, calculated columns and totals unchanged")


def patch(data, args):
    import openpyxl

    parts = safe_parts(data)
    if "structure" in args or "target" in args:
        if "changes" in args or not {"structure", "target"} <= args.keys():
            raise ValueError("Use structure with target separately")
        return structural(data, args)
    if "changes" not in args:
        raise ValueError("Specify changes")
    with closing(openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)) as book:
        sheet = book[args["sheet"]]
        if sheet.sheet_state != "visible":
            raise ValueError("Hidden sheet")
        selected = sheet._worksheet_path
        paths = [s._worksheet_path for s in book.worksheets]
        values = {}
        if any(a["kind"] == "replace" for a in args["changes"]):
            sheet.reset_dimensions()
            for i, row in enumerate(sheet.rows):
                if i >= 100000 or len(row) > 256 or (i + 1) * len(row) > 500000:
                    raise ValueError("Replace exceeds limits")
                for c in row:
                    if c.data_type == "s":
                        values[c.coordinate] = c.value
    for path in paths:
        with minidom.parseString(parts[path]) as doc:
            if path == selected:
                if nodes(doc, "tableParts"):
                    check_tables(parts, path, doc, args["changes"])
                log = edit(doc, args["changes"], values)
            fs = nodes(doc, "f")
            for f in fs:
                if f.getAttribute("t") not in ("", "normal"):
                    raise ValueError("Array or shared formulas unsupported")
                c = f.parentNode
                if not c.getAttribute("r"):
                    raise ValueError("Unsupported formula location")
                for v in nodes(c, "v"):
                    c.removeChild(v)
            if fs or path == selected:
                parts[path] = doc.toxml(encoding="UTF-8")
                x.xml(parts[path])
    with minidom.parseString(parts["xl/workbook.xml"]) as doc:
        calc = nodes(doc, "calcPr")
        if calc:
            calc[0].setAttribute("fullCalcOnLoad", "1")
            parts["xl/workbook.xml"] = doc.toxml(encoding="UTF-8")
    return pack(parts), log


def run(args, ctx):
    ss.validate_args(args, PARAMETERS)
    data, log = patch(x.workbook(ctx, args), args)
    x.package(data)
    prefix = "Preview only"
    if args.get("save"):
        prefix = ctx.save_file("Edited.xlsx", data, ss.XLSX, preserve_existing=True)["name"]
    return (
        f"{prefix} — {args['sheet']} ({len(log)} changes) "
        + ", ".join(log[:30])
        + (". More changes omitted." if len(log) > 30 else "")
        + " Recalculate and refresh Excel charts before use. Existing ranges do not expand. Review trusted inputs only."
    )
