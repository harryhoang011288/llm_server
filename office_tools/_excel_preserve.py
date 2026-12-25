"""Keep chart, drawing and table XML intact during non-structural edits."""

from hashlib import sha256
from io import BytesIO
import posixpath
import re
import zipfile

from llmserver.office_base import require
from llmserver.raw_files import MAX_FILE_BYTES
from . import _xlsx

RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
PART = re.compile(r"xl/(?:drawings/(?:drawing\d+\.xml|_rels/drawing\d+\.xml\.rels)|"
                  r"charts/chart\d+\.xml|tables/table\d+\.xml)")
SHEET_RELS = re.compile(r"xl/worksheets/_rels/sheet\d+\.xml\.rels")


def _targets(parts, source, types):
    folder, name = posixpath.split(source)
    rels = parts.get(f"{folder}/_rels/{name}.rels")
    result = {}
    if rels is not None:
        for node in _xlsx.xml(rels):
            kind, rid = node.get("Type", "").rsplit("/", 1)[-1], node.get("Id")
            if kind not in types and source == "xl/workbook.xml":
                continue
            target = posixpath.normpath(posixpath.join(folder, node.get("Target", ""))).lstrip("/")
            require(kind in types and target in parts and rid and rid not in result and
                    target.startswith("xl/" + kind + "s/"), "Unsupported drawing, table or worksheet relationship.")
            result[rid] = target
    return result


def _links(parts):
    """A sheet's relationship numbers may change. A drawing or table must still belong to the same sheet."""
    root = "xl/workbook.xml"
    files = _targets(parts, root, ("worksheet",))
    result = {}
    for sheet in _xlsx.xml(parts[root]).iter(_xlsx.MAIN + "sheet"):
        path = files.get(sheet.get(RID))
        require(path, "Unresolved worksheet.")
        rels = _targets(parts, path, ("drawing", "table"))
        if not rels:
            continue
        targets = [node.get(RID) for node in _xlsx.xml(parts[path]).iter()
                   if node.tag in (_xlsx.MAIN + "drawing", _xlsx.MAIN + "tablePart")]
        require(set(targets) == rels.keys() and len(targets) == len(rels), "Unexpected drawing or table references.")
        result[sheet.get("name")] = [rels[key] for key in targets]
    return result


def _objects(parts):
    return {k: v for k, v in parts.items() if PART.fullmatch(k)}


def signature(parts):
    return _links(parts), {k: sha256(v).digest() for k, v in _objects(parts).items()}


def inspect(parts, changes):
    objects = _objects(parts)
    if not objects:
        require(not any(SHEET_RELS.fullmatch(k) for k in parts), "Unsupported worksheet links.")
        return None
    require(len(objects) <= 200, "Too many drawing or table parts.")
    require(all(c["kind"] not in ("remove_rows", "sort_rows", "rename_sheet", "add_column", "chart", "dashboard")
                for c in changes), "Keep existing drawings, chart sources and table ranges fixed.")
    for name, raw in objects.items():
        if name.startswith("xl/drawings/drawing"):
            _targets(parts, name, ("chart",))
        if name.startswith("xl/tables/"):
            _xlsx.address(_xlsx.xml(raw).get("ref", ""))
        if name.endswith(".xml"):
            require(not any(n.tag.rsplit("}", 1)[-1] in {
                "externalData", "alternateContent", "AlternateContent", "pic", "sp", "grpSp", "cxnSp",
                "extLst", "calculatedColumnFormula", "totalsRowFormula",
            } for n in _xlsx.xml(raw).iter()), "Use ordinary charts and tables without custom objects or formulas.")
    return signature(parts)


def restore(book, source, expected):
    """openpyxl can rewrite chart styling. Keep the source objects if the package still points to them."""
    buf = BytesIO()
    book.save(buf)
    parts = _xlsx.package(buf.getvalue())
    require(_links(parts) == expected[0] and _objects(parts).keys() == expected[1].keys(),
            "The drawing or table layout changed. Use a simpler workbook.")
    parts.update(_objects(source))
    return pack(parts)


def guard_tables(ws, changes):
    """The table XML is kept byte-for-byte, so its column names and totals cannot change."""
    if not ws.tables:
        return []
    require(not any(c["kind"] == "append" or c.get("filter") for c in changes),
            "Do not append or change filters on a sheet with a table.")
    protected = []
    for table in ws.tables.values():
        _, (left, top, right, bottom) = _xlsx.address(table.ref)
        if table.headerRowCount:
            protected.append((left, top, right, top + table.headerRowCount - 1))
        if table.totalsRowCount or table.totalsRowShown:
            protected.append((left, bottom - (table.totalsRowCount or 1) + 1, right, bottom))
    return protected


def safe_parts(data):
    parts = _xlsx.package(data)
    for path, raw in parts.items():
        if re.search(
            r"vba|externalLinks|macrosheet|activeX|embeddings|signature|connections|queryTable|calcChain|pivotCache|customUI|\.bin$|\.\.|\\",
            path,
            re.I,
        ):
            raise ValueError("Unsupported active, signed, cached or linked package")
        if path.endswith(".rels"):
            for r in _xlsx.xml(raw):
                if (
                    r.get("TargetMode", "Internal") != "Internal"
                    or ":" in r.get("Target", "")
                    or r.get("Target", "").startswith("//")
                ):
                    raise ValueError("External relationships unsupported")
        if path.endswith(".xml"):
            if raw.count(b"<") > 300000 or len(raw) > 8_000_000:
                raise ValueError("Part too large to edit")
            for n in _xlsx.xml(raw).iter():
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
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, raw in parts.items():
            z.writestr(path, raw)
    if out.tell() > MAX_FILE_BYTES:
        raise ValueError("Output too large")
    return out.getvalue()
