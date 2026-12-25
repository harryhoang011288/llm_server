"""Shared bounded, read-only spreadsheet inspection. Do not resolve external links."""

import io
import re
import zipfile
from xml.etree import ElementTree as ET

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
UNKNOWN = "[formula result unavailable]"
CACHED = "[saved formula result]"
ERROR = "[Excel error]"
MAX_CELLS = 100_000
MAX_UNZIPPED = 200 * 1024 * 1024  # an .xlsx is a zip: refuse ones that unpack to more (zip bombs)
MAX_XML_PART = 50 * 1024 * 1024   # parts openpyxl reads whole (shared strings, styles); sheets are streamed


def xml(data):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
        raise ValueError("Unsupported workbook XML")
    return ET.fromstring(data)


def check_zip(name, data):
    """Refuses a workbook that would unpack to more than MAX_UNZIPPED (checked before unpacking)."""
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        raise ValueError(f"Could not read {name}: {e}")
    if (len(infos) > 10_000 or sum(i.file_size for i in infos) > MAX_UNZIPPED
            or any(i.file_size > MAX_XML_PART and not i.filename.startswith("xl/worksheets/") for i in infos)):
        raise ValueError(f"{name} unpacks to more than {MAX_UNZIPPED // 1048576} MB; it can't be analyzed here")


def package(data):
    if len(data) > 30_000_000:
        raise ValueError("Workbook exceeds 30 MB")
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
