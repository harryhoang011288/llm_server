"""Generated workbook regression cases with independent expected records."""

import io
import zipfile
from types import SimpleNamespace
import openpyxl

from office_tools import analyze_table, inspection

COUNTS = dict(structure=50, formula_cache=80, regions=60)


class Upload:
    def __init__(self, data):
        self.files = [SimpleNamespace(name="test.xlsx", read=lambda: data)]
        self.data = None

    def save_file(self, name, data, mime, *, preserve_existing):
        if not preserve_existing:
            raise AssertionError("No quota protection")
        self.data = data
        return dict(name=name)


def binary(book):
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def modify(data, path, replace):
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            raw = src.read(name)
            dst.writestr(name, replace(raw) if name == path else raw)
    return buf.getvalue()


def check(group, i, rng):
    book = openpyxl.Workbook()
    ws = book.active
    n = rng.randint(2, 99)
    if group == "structure":
        ws.title = f"Tháng {i}"
        ws.merge_cells("B1:D1")
        ws["B1"] = "Report"
        ws.row_dimensions[i + 3].hidden = True
        ws.column_dimensions["D"].hidden = True
        ws.cell(i + 3, 2, n)
        book.create_sheet("Settings").sheet_state = "hidden"
        a, b = inspection.inspect(binary(book))["sheets"]
        return (
            a["sheet"] == ws.title
            and a["merges"] == ["B1:D1"]
            and a["hidden_rows"] == [str(i + 3)]
            and a["hidden_columns"] == [["4", "4"]]
            and b["visibility"] == "hidden"
        )
    if group == "formula_cache":
        ws.append(["ID", "Amount"])
        ws.append(["001", n])
        ws.append(["002", f"={i}+1"])
        raw = binary(book)
        if i % 2:
            raw = modify(raw, "xl/worksheets/sheet1.xml", lambda s: s.replace(b"<v></v>", f"<v>{i + 1}</v>".encode()))
        out = analyze_table.run(dict(operation="total", column="Amount"), Upload(raw))
        return (
            ("stale" in out and f"**{n + i + 1}**" in out)
            if i % 2
            else ("INCOMPLETE" in out and "B3" in out and "**" not in out)
        )
    if group == "regions":
        ws.append(["Title"])
        start = i + 3
        for j, v in enumerate(["ID", "Amount"], 2):
            ws.cell(start, j, v)
            ws.cell(start + 1, j, "001" if j == 2 else n)
        ws.cell(start + 3, 2, "Total")
        ws.cell(start + 3, 3, n)
        raw = binary(book)
        area = f"B{start}:C{start + 1}"
        out = analyze_table.run(dict(operation="total", column="Amount", range=area), Upload(raw))
        return area in inspection.inspect(raw)["sheets"][0]["regions"] and f"**{n}**" in out
    raise ValueError(group)
