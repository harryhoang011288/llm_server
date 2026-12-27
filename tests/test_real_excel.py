"""Edits of files as Excel and LibreOffice save them. They hold parts that openpyxl never writes, and the edit refused each one."""
from io import BytesIO
import re

import openpyxl
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
import pytest

from office_tools import _xlsx
from test_excel_edits import Store

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'


def as_excel(book, sheet_ext=""):
    """The package with what Excel adds: the order of calculation, printer settings, its own lists, results of formulas."""
    out = BytesIO()
    book.save(out)
    parts = _xlsx.package(out.getvalue())

    def change(path, old, new):
        assert old in parts[path], path
        parts[path] = parts[path].replace(old, new, 1)

    change("xl/workbook.xml", b"</workbook>", b'<extLst><ext uri="{140A7094-0E35-4892-8432-C4D2E57EDEB5}"/></extLst></workbook>')
    parts["xl/calcChain.xml"] = b'<calcChain xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><c r="D2" i="1"/></calcChain>'
    change("xl/_rels/workbook.xml.rels", b"</Relationships>",
           f'<Relationship Id="rId90" Type="{REL}/calcChain" Target="calcChain.xml"/></Relationships>'.encode())
    parts["xl/printerSettings/printerSettings1.bin"] = b"\0\1"
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = RELS.format(
        f'<Relationship Id="rId1" Type="{REL}/printerSettings" Target="../printerSettings/printerSettings1.bin"/>').encode()
    change("[Content_Types].xml", b"<Override", b'<Default Extension="bin" ContentType="application/vnd.openxmlformats-'
           b'officedocument.spreadsheetml.printerSettings"/><Override PartName="/xl/calcChain.xml" ContentType="application/'
           b'vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml"/><Override')
    sheet = "xl/worksheets/sheet1.xml"
    # Excel writes a formula once and lets the cells below share it.
    change(sheet, b"<f>B2*C2</f><v></v>", b'<f t="shared" ref="D2:D3" si="0">B2*C2</f><v>50000</v>')
    change(sheet, b"<f>B3*C3</f><v></v>", b'<f t="shared" si="0"/><v>48000</v>')
    change(sheet, b"<f>SUM(D2:D3)</f><v></v>", b"<f>SUM(D2:D3)</f><v>98000</v>")
    parts[sheet] = parts[sheet].replace(b"</worksheet>", sheet_ext.encode() + b"</worksheet>")
    return _xlsx.pack(parts)


@pytest.fixture
def book():
    data = openpyxl.Workbook()
    ws = data.active
    ws.title = "Sales"
    for row in (["Hàng", "SL", "Giá", "Tiền"], ["Bút", 10, 5000, "=B2*C2"], ["Vở", 4, 12000, "=B3*C3"], ["Tổng", None, None, "=SUM(D2:D3)"]):
        ws.append(row)
    ws["A6"] = CellRichText("Giá ", TextBlock(InlineFont(b=True), "chưa"), " có thuế")
    ws.print_area = "A1:D4"
    return data


def edit(raw, **change):
    store = Store(openpyxl.Workbook())
    store.raw = raw
    reply = store.run([change])
    return reply, store.outputs[0] if store.outputs else None


@pytest.mark.parametrize("change", [
    dict(kind="set", cell="B2", value=11), dict(kind="set", cell="H30", value="x"), dict(kind="style", range="A1:D1", bold=True),
    dict(kind="sort_rows", column="Tiền"), dict(kind="add_row", values=["Thước", "2", "7.000"]),
])
def test_files_saved_by_excel_can_be_edited(book, change):
    reply, raw = edit(as_excel(book), **change)
    assert reply["success"] and reply["verification"], reply
    ws = openpyxl.load_workbook(BytesIO(raw), rich_text=True).active
    note = next(c.value for row in ws for c in row if isinstance(c.value, CellRichText))
    assert str(note) == "Giá chưa có thuế" and note[1].font.b      # one bold word in a cell
    assert [ws["D2"].value, ws["D3"].value] == ["=B2*C2", "=B3*C3"]
    if change["kind"] == "add_row":
        assert [c.value for c in ws[4]] == ["Thước", 2, 7000, "=B4*C4"] and ws["D5"].value == "=SUM(D2:D4)"
        assert ws.print_area.endswith("$A$1:$D$5")


def test_a_column_is_removed_from_a_file_of_excel(book):
    ws = openpyxl.load_workbook(BytesIO(edit(as_excel(book), kind="remove_columns", columns=["Hàng"])[1])).active
    assert [c.value for c in ws["C"]][:4] == ["Tiền", "=A2*B2", "=A3*B3", "=SUM(C2:C3)"] and ws.print_area.endswith("$A$1:$C$4")


def test_a_change_of_the_looks_keeps_the_results(book):
    """A phone or a mail preview shows only saved results."""
    for change in (dict(kind="style", range="A1:D1", bold=True), dict(kind="mark_cells", column="Tiền", operator="gt", value=49000, color="red"),
                   dict(kind="hide_columns", columns=["Giá"])):
        _, raw = edit(as_excel(book), **change)
        ws = openpyxl.load_workbook(BytesIO(raw), data_only=True).active
        assert [ws[c].value for c in ("D2", "D3", "D4")] == [50000, 48000, 98000], change
    assert [c.coordinate for row in openpyxl.load_workbook(BytesIO(edit(as_excel(book), kind="mark_cells", column="Tiền", operator="gt",
            value=49000, color="red")[1])).active for c in row if c.fill.patternType] == ["D2"]
    _, raw = edit(as_excel(book), kind="set", cell="B2", value=11)
    assert openpyxl.load_workbook(BytesIO(raw), data_only=True).active["D2"].value is None      # 50000 would be wrong now


def test_what_a_copy_would_lose_is_named(book):
    raw = as_excel(book, '<extLst><ext uri="{05C60535-1F16-4fd2-B633-F4F36F0B64E0}"/></extLst>')
    reply, _ = edit(raw, kind="set", cell="B2", value=11)
    assert "sparklines" in reply["error"]["message"]
    view = '<extLst><ext uri="http://schemas.microsoft.com/office/mac/excel/2008/main"/></extLst>'     # Excel for Mac
    assert edit(as_excel(book, view), kind="set", cell="B2", value=11)[0]["success"]
    book.active["A3"].hyperlink = "https://example.com"
    out = BytesIO()
    book.save(out)
    assert "links to web pages" in edit(out.getvalue(), kind="set", cell="B2", value=11)[0]["error"]["message"]


def test_results_are_written_beside_their_formulas(book):
    out = BytesIO()
    book.save(out)
    parts = _xlsx.with_results(_xlsx.package(out.getvalue()), [{"D2": ("n", "5"), "D3": ("str", "a<b"), "D4": ("e", "#N/A")}])
    ws = openpyxl.load_workbook(BytesIO(_xlsx.pack(parts)), data_only=True).active
    assert [ws[c].value for c in ("D2", "D3", "D4")] == [5, "a<b", "#N/A"]
    assert _xlsx.saved_results(parts) == [{"D2": ("n", "5"), "D3": ("str", "a<b"), "D4": ("e", "#N/A")}]
    assert not re.search(rb'<c [^>]*t="[^"]*"[^>]* t=', parts["xl/worksheets/sheet1.xml"])
