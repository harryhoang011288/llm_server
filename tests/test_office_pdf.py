"""PDF forms with Vietnamese values, and what a redacted PDF really hides (office_tools/_mcp_pdf.py)."""
import io
import unicodedata

import pytest

from llmserver.office_base import OfficeError
from llmserver.tool_files import FileStore
from office_tools import _mcp_reports
from office_tools._mcp_files import Store
from office_tools._mcp_pdf import pdf_fill_form, pdf_redact


@pytest.fixture
def store(tmp_path):
    return Store(FileStore(str(tmp_path)), "owner")


def drawn(store, name, draw):
    from reportlab.pdfgen.canvas import Canvas
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(400, 300))
    canvas.setFont(_mcp_reports.office_font(), 12)
    draw(canvas)
    canvas.showPage()
    canvas.save()
    return store.files.save("owner", name, out.getvalue(), kind="upload")["id"]


def picture(store, saved):
    import pypdfium2
    with pypdfium2.PdfDocument(store.read(saved["file_id"], {"pdf"})) as pdf:
        pdf.init_forms()
        return pdf[0].render(scale=2, may_draw_forms=True).to_pil().convert("L")


def ink(image, x1, y1, x2, y2):
    """How many dark dots an area of the page has, in points from the bottom left."""
    return sum(image.crop((2*x1, 2*(300-y2), 2*x2, 2*(300-y1))).histogram()[:100])


def shown(store, saved, name):
    """The text that a box of the form shows."""
    from pypdf import PdfReader
    for box in PdfReader(io.BytesIO(store.read(saved["file_id"], {"pdf"}))).pages[0]["/Annots"]:
        box = box.get_object()
        if box["/T"] == name:
            look = box["/AP"]["/N"].get_object()
            fonts = {k: f.get_object() for k, f in look["/Resources"]["/Font"].items()}
            return look, any("/ToUnicode" in f for f in fonts.values())


def test_a_form_shows_vietnamese(store):
    """"Nguyễn Văn Ấn" was saved in the form but shown and printed as "Nguy?n V?n ?n"."""
    def form(canvas):
        canvas.acroForm.textfield(name="Name", x=100, y=240, width=200, height=20)
        canvas.acroForm.textfield(name="Note", x=100, y=180, width=200, height=40, fieldFlags="multiline")
        canvas.acroForm.textfield(name="Code", x=100, y=140, width=200, height=20, maxlen=10, fieldFlags="comb")
        canvas.acroForm.textfield(name="Tiny", x=100, y=110, width=60, height=12, fontSize=0)
        canvas.acroForm.textfield(name="Plain", x=100, y=60, width=200, height=20)
    file_id = drawn(store, "Form.pdf", form)
    saved = pdf_fill_form(store, file_id, {"Name": "Nguyễn Văn Ấn", "Note": "Dòng một\nDòng hai đủ dài để phải xuống dòng", "Code": "HỘ CHIẾU", "Tiny": "Phường Bến Nghé, Quận Một", "Plain": "Ana"})
    from pypdf import PdfReader
    fields = PdfReader(io.BytesIO(store.read(saved["file_id"], {"pdf"}))).get_fields()
    assert fields["Name"]["/V"] == "Nguyễn Văn Ấn" and fields["Plain"]["/V"] == "Ana"
    assert all(shown(store, saved, name)[1] for name in ("Name", "Note", "Code", "Tiny")) and not shown(store, saved, "Plain")[1]
    image = picture(store, saved)
    assert ink(image, 104, 242, 200, 258) > 300 and not ink(image, 210, 242, 296, 258)      # the name, and nothing behind it
    assert ink(image, 104, 206, 290, 218) > 100 < ink(image, 104, 191, 290, 204) and ink(image, 101, 142, 119, 158) > 20 < ink(image, 241, 142, 259, 158)       # a letter in each box
    assert 20 < ink(image, 102, 112, 158, 120)


def test_letters_that_no_font_has(store, monkeypatch):
    import reportlab
    from pathlib import Path
    from reportlab.pdfbase import pdfmetrics
    monkeypatch.setattr(_mcp_reports, "font_path", lambda: str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"))
    monkeypatch.setattr(pdfmetrics, "_fonts", {k: v for k, v in pdfmetrics._fonts.items() if k != "OfficeSans"})
    assert _mcp_reports.office_font("Café 😀") == "OfficeSans"
    with pytest.raises(OfficeError, match="fonts-dejavu-core"):
        _mcp_reports.office_font("Nguyễn")


LINES = [(250, "Hợp đồng với Nguyễn Văn An ký ngày 5."), (230, "Người đại diện là ông Nguyễn Văn"), (210, "An, sinh năm 1980. Số TK 0123-"), (190, "456 và 0123-456. Phuong Nguy-"),
         (170, "en va 0123"), (150, "456"), (130, unicodedata.normalize("NFD", "Nguyễn Văn An"))]


@pytest.mark.parametrize("term, matches, hidden, visible", [
    ("Nguyễn Văn An", 3, [(105, 246, 195, 262), (150, 226, 224, 242), (21, 206, 34, 222), (21, 126, 110, 142)], [(21, 246, 95, 262), (21, 186, 60, 202)]),
    ("0123-456", 2, [(180, 206, 212, 222), (21, 186, 44, 202), (64, 186, 122, 202)], [(21, 246, 95, 262), (21, 146, 44, 162)]),
    ("0123456", 2, [(180, 206, 212, 222), (21, 186, 44, 202), (57, 166, 88, 182), (21, 146, 44, 162)], [(64, 186, 122, 202)]),
    ("nguyen", 1, [(180, 186, 214, 202), (21, 166, 36, 182)], [(105, 246, 195, 262)])])
def test_a_redacted_text_that_goes_on_in_the_next_line(store, term, matches, hidden, visible):
    """The copy still showed a number or a word that a hyphen divides, and names with accents as separate letters."""
    file_id = drawn(store, "Contract.pdf", lambda canvas: [canvas.drawString(20, y, text) for y, text in LINES])
    saved = pdf_redact(store, file_id, [term])
    assert saved["matches"] == matches
    image = picture(store, saved)
    for area in hidden:
        assert ink(image, *area) > .6 * 4 * (area[2]-area[0]) * (area[3]-area[1]), area
    for area in visible:
        assert 0 < ink(image, *area) < .4 * 4 * (area[2]-area[0]) * (area[3]-area[1]), area
