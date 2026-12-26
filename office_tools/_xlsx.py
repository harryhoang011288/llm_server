"""Shared bounded, read-only spreadsheet inspection. Do not resolve external links."""

import io
import re
import zipfile
from xml.etree import ElementTree as ET
from collections import Counter

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
UNKNOWN = "[formula result unavailable]"
CACHED = "[saved formula result]"
ERROR = "[Excel error]"
# Excel, LibreOffice and WPS add these to most files. A copy is complete without them: Excel makes the order of its
# calculations again, the rest belongs to one printer or one document server.
EXTRAS = (r"xl/calcChain\.xml|xl/printerSettings/\w+\.bin|docProps/(?:custom\.xml|thumbnail\.\w+)|"
          r"customXml/(?:_rels/)?\w+\.xml(?:\.rels)?|xl/worksheets/_rels/sheet\d+\.xml\.rels")


def xml(data):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
        raise ValueError("Unsupported workbook XML")
    return ET.fromstring(data)


def package(data):
    from office_tools.analyze_table import _check_zip

    if len(data) > 30_000_000:
        raise ValueError("Workbook exceeds 30 MB")
    _check_zip("Workbook", data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if (
            len(archive.namelist()) != len(set(archive.namelist()))
            or sum(i.file_size for i in archive.infolist()) > 32_000_000
        ):
            raise ValueError("Duplicate entries or expanded workbook exceeds 32 MB")
        parts = {n: archive.read(n) for n in archive.namelist()}
    for n, raw in parts.items():
        if n.endswith((".xml", ".rels")) and (b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or b"\0" in raw):
            raise ValueError("Unsupported XML")
    return parts


def with_results(raw, sheets):
    """Save the results of formulas too: {cell: number} for each sheet. Excel calculates them again when it opens the
    file. Previews on a phone, Excel's Protected View and this server show what is saved."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            data = old.read(item)
            sheet = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", item.filename)
            for cell, number in (sheets[int(sheet[1]) - 1] if sheet else {}).items():
                data = re.sub(rb'(<c r="%s"[^>]*><f>[^<]*</f>)<v\s*(?:/>|></v>)' % cell.encode(),
                              rb"\g<1><v>%s</v>" % f"{number:.15g}".encode(), data, count=1)
            new.writestr(item, data)
    return out.getvalue()


def workbook(ctx, args):
    from office_tools.spreadsheets import source

    f = source(ctx, args.get("file"))
    if not f.name.lower().endswith(".xlsx"):
        raise ValueError("Select an exact .xlsx upload")
    return f.read()


def displayed(cell):
    v = cell.value
    if type(v) is int and v >= 0 and re.fullmatch("0{2,64}", cell.number_format or ""):
        return str(v).zfill(len(cell.number_format))
    return v


def merged(raw):
    """(left, top, right, bottom) of the merged cells of a sheet, counted from 1"""
    from openpyxl.utils import range_boundaries

    return [range_boundaries(ref.decode()) for ref in re.findall(rb'<(?:\w+:)?mergeCell\s[^>]*?ref="([A-Z\d:]+)"', raw)]


def size(raw):
    """The last row and column with something in a cell, not just a border. The size written in a sheet is optional, and
    some programs always write A1."""
    from openpyxl.utils.cell import coordinate_to_tuple

    row = rows = columns = 0
    for node in xml(raw).iter(MAIN + "row"):
        row = int(node.get("r") or row + 1)
        cells = node.findall(MAIN + "c")
        while cells and not len(cells[-1]):
            cells.pop()
        if cells:
            last = cells[-1].get("r")       # the address is optional too
            rows, columns = row, max(columns, coordinate_to_tuple(last)[1] if last else len(cells))
    return rows or None, columns or None


def _formula(node):
    """Whether a cell holds a formula that shows something. =IF(A9="","",...) in a prepared row shows nothing: that
    result is an empty text, not a missing one."""
    return node.find(MAIN + "f") is not None and (node.get("t") != "str" or bool(node.findtext(MAIN + "v")))


def markers(archive, path):
    """Read formula metadata even when the cached value is absent."""
    found = {}
    with archive.open(path) as src:
        for _, node in ET.iterparse(src):
            if node.tag == MAIN + "c":
                addr = node.get("r")
                if node.get("t") == "e":
                    found[addr] = ERROR
                elif _formula(node):
                    found[addr] = CACHED if node.findtext(MAIN + "v") else UNKNOWN
                if len(found) > 500_000 or None in found:
                    raise ValueError("Too many formula cells or missing address")
                node.clear()
            elif node.tag == MAIN + "row":
                node.clear()
    return found


def blocks(points):
    """Split occupied cells on blank rows, then on blank columns within each band."""
    from openpyxl.utils import get_column_letter as letter

    def runs(values):
        start = end = None
        for n in sorted(values):
            if end is not None and n != end + 1:
                yield start, end
                start = None
            if start is None:
                start = n
            end = n
        if start is not None:
            yield start, end

    result = []
    for top, bottom in runs(points):
        cols = set().union(*(points[i] for i in range(top, bottom + 1)))
        for left, right in runs(cols):
            result.append(f"{letter(left)}{top}:{letter(right)}{bottom}")
    return result


def describe(parts, *, max_cells=None):
    from openpyxl.utils import coordinate_to_tuple

    result = []
    for path, raw in parts.items():
        if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml", path):
            continue
        root = xml(raw)
        points = {}
        counts = Counter()
        for index, c in enumerate(root.iter(MAIN + "c"), 1):
            if max_cells is not None and index > max_cells:
                raise ValueError("Too many cells for region detection.")
            if not any(c.find(MAIN + t) is not None for t in ("f", "v", "is")):
                continue
            r, k = coordinate_to_tuple(c.get("r"))
            points.setdefault(r, set()).add(k)
            counts["populated"] += 1
            if c.find(MAIN + "f") is not None:
                counts["formulas"] += 1
                if _formula(c) and not c.findtext(MAIN + "v"):
                    counts["uncached"] += 1
            if c.get("t") == "e":
                counts["errors"] += 1
        for t in ("mergeCell", "conditionalFormatting", "dataValidation", "sheetProtection", "drawing"):
            counts[t] = sum(1 for _ in root.iter(MAIN + t))
        areas = blocks(points)
        result.append(
            dict(
                path=path,
                regions=areas[:20],
                region_count=len(areas),
                counts=dict(counts),
                hidden_rows=[n.get("r") for n in root.iter(MAIN + "row") if n.get("hidden") in ("1", "true")][:30],
                hidden_columns=[
                    [n.get("min"), n.get("max")] for n in root.iter(MAIN + "col") if n.get("hidden") in ("1", "true")
                ][:30],
                merges=[n.get("ref") for n in root.iter(MAIN + "mergeCell")][:20],
            )
        )
    return result
