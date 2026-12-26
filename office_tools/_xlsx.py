"""Shared bounded, read-only spreadsheet inspection. Do not resolve external links."""

import io
import re
import zipfile
from xml.etree import ElementTree as ET

from llmserver.raw_files import MAX_FILE_BYTES, MAX_FILE_MB, check_zip

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
UNKNOWN = "[formula result unavailable]"
CACHED = "[saved formula result]"
ERROR = "[Excel error]"
MAX_CELLS = 100_000


class Broken(str):
    """A formula that the file holds no result for."""

    def __new__(cls, cell, problem=""):
        self = super().__new__(cls, UNKNOWN)
        self.problem = problem or f"Formula in {cell} has no saved result. Open the file in Excel, save it and attach it again."
        return self


def xml(data):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
        raise ValueError("Unsupported workbook XML")
    return ET.fromstring(data)


def package(data):
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"Workbook exceeds {MAX_FILE_MB} MB")
    check_zip("Workbook", data)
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


def address(value, single=False):
    from openpyxl.utils import range_boundaries

    ref = value.upper()
    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,5}(:[A-Z]{1,3}[1-9][0-9]{0,5})?", ref) or (single and ":" in ref):
        raise ValueError("Use local A1 references only")
    x, y, u, v = range_boundaries(ref)
    if not (x <= u <= 256 and y <= v <= 100_000) or (u - x + 1) * (v - y + 1) > MAX_CELLS:
        raise ValueError("Range exceeds workbook limits")
    return ref, (x, y, u, v)


def displayed(cell):
    v = cell.value
    if type(v) is int and v >= 0 and re.fullmatch("0{2,64}", cell.number_format or ""):
        return str(v).zfill(len(cell.number_format))
    return v


def merged(raw):
    """(left, top, right, bottom) of the merged cells of a sheet, counted from 1"""
    from openpyxl.utils import range_boundaries

    return [range_boundaries(node.get("ref")) for node in xml(raw).iter(MAIN + "mergeCell")]


def size(raw):
    """The last row and column with a cell. The size written in a sheet is optional, and some programs always write A1."""
    from openpyxl.utils.cell import coordinate_to_tuple

    row = rows = columns = 0
    for node in xml(raw).iter(MAIN + "row"):
        row = int(node.get("r") or row + 1)
        cells = node.findall(MAIN + "c")
        if cells:
            last = cells[-1].get("r")       # the address is optional too
            rows, columns = row, max(columns, coordinate_to_tuple(last)[1] if last else len(cells))
    return rows or None, columns or None


def markers(archive, path):
    """Read formula metadata even when the cached value is absent."""
    found = {}
    with archive.open(path) as src:
        for _, node in ET.iterparse(src):
            if node.tag == MAIN + "c":
                addr = node.get("r")
                if node.get("t") == "e":
                    found[addr] = ERROR
                elif node.find(MAIN + "f") is not None:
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


_FORMULA = re.compile(rb'<c r="([A-Z]+\d+)"([^>]*)>(<f\b[^>]*>.*?</f>)<v\s*(?:/>|></v>)</c>', re.S)
_TYPE = re.compile(rb'\s+t="\w*"')


def saved_results(parts):
    """[{cell: (type, text)}] for each worksheet: the results of its formulas, as the file writes them."""
    paths = {r.get("Id"): r.get("Target", "") for r in xml(parts["xl/_rels/workbook.xml.rels"])}
    found = []
    for sheet in xml(parts["xl/workbook.xml"]).iter(MAIN + "sheet"):
        path = paths.get(sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "")
        raw = parts.get(path.lstrip("/") if path.startswith("/") else "xl/" + path, b"")
        found.append({c.get("r"): (c.get("t", "n"), c.findtext(MAIN + "v") or "") for c in (xml(raw).iter(MAIN + "c") if raw else ())
                      if c.find(MAIN + "f") is not None and (c.findtext(MAIN + "v") or c.get("t") == "str")})
    return found


def with_results(parts, sheets):
    """A package that openpyxl made, with the results of its formulas (see saved_results). It leaves them out, and then a
    phone, a mail preview or Excel's Protected View shows empty cells. Excel still calculates them again."""
    from xml.sax.saxutils import escape

    def filled(m):
        kind, text = results.get(m[1].decode(), (None, ""))
        if kind is None:
            return m[0]
        mark = b"" if kind == "n" else f' t="{kind}"'.encode()
        return b'<c r="%s"%s%s>%s<v>%s</v></c>' % (m[1], _TYPE.sub(b"", m[2]), mark, m[3], escape(text).encode())

    parts = dict(parts)
    for n, results in enumerate(sheets, 1):
        path = f"xl/worksheets/sheet{n}.xml"
        if results and path in parts:
            parts[path] = _FORMULA.sub(filled, parts[path])
    return parts


def kept(numbers):
    """{cell: number} as with_results takes it"""
    return {cell: ("n", f"{n:.15g}") for cell, n in numbers.items()}


def pack(parts):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, raw in parts.items():
            z.writestr(path, raw)
    if out.tell() > MAX_FILE_BYTES:
        raise ValueError("Output too large")
    return out.getvalue()


def layout(raw, max_cells):
    """The tables and merged cells of one sheet, from its XML: read-only worksheets don't show them."""
    from openpyxl.utils import coordinate_to_tuple

    root = xml(raw)
    points = {}
    for index, c in enumerate(root.iter(MAIN + "c"), 1):
        if index > max_cells:
            raise ValueError("Too many cells for region detection.")
        if any(c.find(MAIN + t) is not None for t in ("f", "v", "is")):
            r, k = coordinate_to_tuple(c.get("r"))
            points.setdefault(r, set()).add(k)
    areas = blocks(points)
    merges = [n.get("ref") for n in root.iter(MAIN + "mergeCell")]
    return dict(regions=areas[:20], region_count=len(areas), merges=merges[:20], merge_count=len(merges))


def values(row):
    """A row as an answer can hold it: dates and other types as text."""
    return [v if isinstance(v, (int, float, str, type(None))) else str(v).removesuffix(" 00:00:00") for v in row]
