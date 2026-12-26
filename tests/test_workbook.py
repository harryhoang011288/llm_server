"""Real workbooks: formula results and table regions in analyze_table, the formula check, and files the Excel steps refuse."""
import io
import zipfile
from types import SimpleNamespace

import openpyxl
import pytest

from office_tools import _excel_audit as audit, _excel_preserve as keep, analyze_table as at


class Upload:
    def __init__(self, data):
        self.files = [SimpleNamespace(name="test.xlsx", read=lambda: data)]


def sample(rows):
    book, raw = openpyxl.Workbook(), io.BytesIO()
    for r in rows:
        book.active.append(r)
    book.save(raw)
    return raw.getvalue()


def modify(data, path, replace):
    """The same package with one part changed, or added when it isn't there yet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in dict.fromkeys([*src.namelist(), path]):
            raw = src.read(name) if name in src.namelist() else b""
            dst.writestr(name, replace(raw) if name == path else raw)
    return buf.getvalue()


def test_formula_status():
    raw = sample([["ID", "Amount"], ["001", 10], ["002", "=20+5"]])
    args = dict(operation="total", column="Amount")
    out = at.run(args, Upload(raw))
    assert "B3" in out and "INCOMPLETE" in out and "**10**" not in out
    raw = modify(raw, "xl/worksheets/sheet1.xml", lambda b: b.replace(b"<v></v>", b"<v>25</v>"))
    out = at.run(args, Upload(raw))
    assert "**35**" in out and "stale" in out and "exact" not in out
    assert "001" in at.run(dict(operation="rows", where="ID = 001"), Upload(raw))


def test_selected_region():
    raw = sample([["Region", "Units"], ["N", 2], ["Region", "Units"], ["S", 3], ["Grand Total", 5]])
    args = dict(operation="total", column="Units")
    out = at.run(args, Upload(raw))
    assert "**5**" in out and "Left out the total row" in out
    assert "**5**" in at.run(dict(**args, range="A1:B4"), Upload(raw))
    raw = sample([["Order", "Q1", None], ["ID", "Net", "Tax"], ["001", 15, 3]])
    assert "**15**" in at.run(dict(operation="total", column="Q1 / Net", range="A1:C3", header_rows=2), Upload(raw))


def test_regions_and_errors():
    raw = sample([["ID", "Net"], ["001", 12], [], ["ID", "Net"], ["002", 6]])
    assert "INCOMPLETE" in at.run(dict(operation="total", column="Net"), Upload(raw))
    raw = sample([["ID", "Net"], ["001", "#DIV/0!"]])
    assert "INCOMPLETE" in at.run(dict(operation="describe"), Upload(raw))
    with pytest.raises(ValueError):
        at.run(dict(operation="describe", range="1:100"), Upload(raw))


def test_formula_audit():
    raw = sample([[2, "=(A1+1)*4", "=B1/2", "=1/0", "=#REF!", "=Absent!A1", "=VLOOKUP(A1,A1:B1,3,FALSE)"]])
    raw = modify(raw, "xl/worksheets/sheet1.xml", lambda b: b.replace(b"<v></v>", b"<v>4</v>", 1))
    r = audit.review(raw, "Sheet")
    assert r["details"][0]["decimal_check"] == "12" and "decimal_check" not in r["details"][1]
    assert ["B1", "possible stale result"] in r["findings"]
    assert ["D1", "division by zero"] in r["findings"]
    assert ["E1", "formula error literal", "#REF!"] in r["findings"]
    assert ["F1", "missing sheet or external dependency"] in r["findings"]
    assert ["G1", "lookup index outside range"] in r["findings"]


SHEET, LINK = "xl/worksheets/sheet1.xml", b'<Relationships><Relationship TargetMode="External" Target="https://x.example"/></Relationships>'


@pytest.mark.parametrize("path,replace,error", [
    ("xl/vbaProject.bin", lambda b: b"macro", "macros, links to other files"),
    ("xl/externalLinks/externalLink1.xml", lambda b: b"<a/>", "macros, links to other files"),
    ("xl/worksheets/_rels/sheet1.xml.rels", lambda b: LINK, "links to web pages"),
    (SHEET, lambda b: b"<!DOCTYPE sheet>" + b, "Unsupported XML"),
    (SHEET, lambda b: b.replace(b"</sheetData>", b"</sheetData><sheetProtection/>"), "is protected"),
    (SHEET, lambda b: b.replace(b"<f>1+1</f>", b'<f>WEBSERVICE("https://x.example")</f>'), "Active formula"),
])
def test_unsafe_workbooks_are_not_edited(path, replace, error):
    raw = sample([["=1+1"]])
    assert keep.safe_parts(raw)
    with pytest.raises(ValueError, match=error):
        keep.safe_parts(modify(raw, path, replace))
