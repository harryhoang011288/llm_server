"""PDF forms with Vietnamese values, and what a redacted PDF really hides (office_tools/_mcp_pdf.py)."""
import io
import re
import unicodedata

import pytest

from llmserver.office_actions import readout
from llmserver.office_base import OfficeError
from llmserver.tool_files import FileStore
from office_tools import _mcp_reports
from office_tools._mcp_files import Store
from office_tools._mcp_pdf import pdf_extract_tables, pdf_fill_form, pdf_redact, pdf_split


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


def pages(store, count, tables=(), name="Report.pdf"):
    """A PDF whose pages say their number. `tables`: the pages with a table that has lines."""
    from reportlab.pdfgen.canvas import Canvas
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(400, 300))
    for n in range(1, count+1):
        canvas.drawString(20, 280, f"This is page {n}")
        if n in tables:
            canvas.grid([30, 150, 270], [100, 130, 160])
            for x, y, text in ((40, 140, "Item"), (160, 140, "Qty"), (40, 110, f"Pens {n}"), (160, 110, "12")):
                canvas.drawString(x, y, text)
        canvas.showPage()
    canvas.save()
    return store.files.save("owner", name, out.getvalue(), kind="upload")["id"]


def test_a_table_is_found_without_its_page(store):
    """"Extract the table from this PDF" looked at the first page only."""
    from openpyxl import load_workbook
    file_id = pages(store, 5, (3, 4))
    for number, page in ((1, 3), (2, 4)):
        saved = pdf_extract_tables(store, file_id, page_number=0, table_number=number)
        assert saved["page"] == page and saved["note"] == f"The table is on page {page} of 5."
        assert list(load_workbook(io.BytesIO(store.read(saved["file_id"], {"xlsx"}))).active.values)[1] == (f"Pens {page}", "12")
    with pytest.raises(OfficeError, match="Found only 2 tables"):
        pdf_extract_tables(store, file_id, page_number=0, table_number=3)
    with pytest.raises(OfficeError, match="No table with lines on the first 2 pages"):
        pdf_extract_tables(store, pages(store, 2), page_number=0)
    with pytest.raises(OfficeError, match="Found 0 ruled tables on page 1"):
        pdf_extract_tables(store, file_id)
    chat = plan("Trích xuất bảng trong file PDF này ra Excel")
    assert chat.spec("pdf_extract_tables")[1]["page_number"] == 0


def plan(request, name="Report.pdf", text=""):
    from llmserver.office_chat import OfficeChat
    from llmserver.office_mcp import operations
    shown = f'<file name="{name}">\n{text}\n</file>\n\n' if text else ""
    return OfficeChat.from_inputs([{"role": "user", "content": shown + request}], operations(), [{"name": name, "id": "a"}], False)


@pytest.mark.parametrize("request_, chosen, one", [
    ("Tách từng trang thành file riêng", [], False), ("Split this PDF into single pages", [], False), ("Split every page into its own file", [], False),
    ("Tách trang 1 đến 3 thành file mới", [1, 2, 3], True), ("Lấy trang 2 ra một file riêng", [2], True), ("Save page 4 as a separate PDF", [4], True),
    ("Give me only pages 2 and 4", [2, 4], True), ("Keep only pages 1-3", [1, 2, 3], True), ("Chỉ giữ lại trang 2 và 4", [2, 4], True), ("Extract only pages 2 and 4 as a ZIP", [2, 4], False),
    ("Tách trang 1-3 ra từng file riêng", [1, 2, 3], False), ("Split pages 2 and 3 into separate files", [2, 3], False)])
def test_which_pages_and_how_many_files(request_, chosen, one):
    """A single page came as a ZIP, and for "each page" the answer was "Specify one ordered page list"."""
    _, bound = plan(request_).spec("pdf_split")
    assert (bound["pages"], bound["single_pdf"]) == (chosen, one)


@pytest.mark.parametrize("request_, chosen, save", [
    ("Put the last page first", [-1], "first"), ("Move pages 2 and 3 to the end of the PDF", [2, 3], "last"), ("Đưa trang cuối lên đầu", [-1], "first"), ("Chuyển trang 1 xuống cuối giúp mình", [1], "last")])
def test_pages_that_move(request_, chosen, save):
    """The new file had the last page alone."""
    _, bound = plan(request_).spec("pdf_split")
    assert (bound["pages"], bound["save"], bound["single_pdf"]) == (chosen, save, True)


def test_only_a_page_to_read_or_translate_is_no_new_file():
    assert not any("pdf_split" in stage for request in ("I just need page 3 summarized", "Give me only page 2 translated into Vietnamese", "I want page 2 explained", "Chỉ cần tóm tắt trang 2")
                   for stage in getattr(plan(request, text="## Page 1\nx"), "stages", ()))


@pytest.mark.parametrize("request_, chosen, save", [
    ("Xóa trang 3", [3], "others"), ("Remove page 3 from the PDF", [3], "others"), ("Delete the last page", [-1], "others"), ("Xóa 2 trang cuối", [-2, -1], "others"),
    ("Bỏ trang 1 và 3 đi", [1, 3], "others"), ("Delete pages 2-4", [2, 3, 4], "others"), ("Remove the first page and keep the rest", [1], "others"), ("xoa trang 3", [3], "others"),
    ("Save all pages except page 3 to a new PDF", [3], "others"), ("Lưu tất cả các trang trừ trang 2 thành file mới", [2], "others"), ("Save the last page as a new PDF", [-1], None)])
def test_pages_that_should_go(request_, chosen, save):
    """"Xóa trang 3" saved a PDF with page 3 alone, and "Remove page 3" ended in "List only the pages to export"."""
    _, bound = plan(request_).spec("pdf_split")
    assert (bound["pages"], bound.get("save"), bound["single_pdf"]) == (chosen, save, True)


@pytest.mark.parametrize("request_, chosen, save, angle", [
    ("Xoay trang 1 sang phải", [1], "all", 90), ("Rotate page 2 90 degrees", [2], "all", 90), ("Rotate the last page to the left", [-1], "all", 270), ("Xoay file PDF này 180 độ", [], "all", 180), ("Trang 1 bị ngược, xoay lại 180 độ", [1], "all", 180),
    ("Rotate all pages 90 degrees clockwise", [], "all", 90), ("Rotate this PDF by 90 degrees counterclockwise", [], "all", 270), ("Extract page 2 and rotate it 90 degrees", [2], None, 90)])
def test_pages_to_rotate(request_, chosen, save, angle):
    """Many of these had no answer, and those with one saved the rotated page alone."""
    _, bound = plan(request_).spec("pdf_split")
    assert (bound["pages"], bound.get("save"), bound["rotate"], bound["single_pdf"]) == (chosen, save, angle, True)


@pytest.mark.parametrize("request_", ["Don't delete page 3", "Remove the page numbers", "Remove the table on page 2", "Why is page 3 rotated?", "Bỏ qua trang 1, tóm tắt phần còn lại", "Has page 3 been removed?"])
def test_no_pages_are_taken_out(request_):
    assert not plan(request_) or "pdf_split" not in plan(request_).requested


@pytest.mark.parametrize("name, request_", [
    ("A.pdf", "Skip page 1 and summarize the rest"), ("A.pdf", "Bỏ qua trang 1, tóm tắt phần còn lại"), ("A.pdf", "Read the PDF except page 2"), ("A.pptx", "Summarize all slides except slide 2"),
    ("A.pptx", "Skip slide 1 and read the rest"), ("A.pptx", "Tóm tắt các slide trừ slide 2")])
def test_a_page_to_leave_out_is_not_the_one_to_read(name, request_):
    """"Summarize all slides except slide 2" was answered with slide 2 alone. Normal chat has the text of the whole file."""
    assert plan(request_, name) is None


def test_the_other_pages_stay(store):
    from pypdf import PdfReader
    from llmserver.office_verify import run
    file_id = pages(store, 4)

    def split(chosen, **more):
        saved = run(pdf_split, store, dict(file_id=file_id, pages=chosen, single_pdf=True, **more), True)
        return [(re.search(r"\d+", p.extract_text())[0], p.rotation) for p in PdfReader(io.BytesIO(store.read(saved["file_id"], {"pdf"}))).pages]
    assert split([3], save="others") == split([-2], save="others") == [("1", 0), ("2", 0), ("4", 0)] and split([-1]) == [("4", 0)]
    assert split([2], save="all", rotate=90) == [("1", 0), ("2", 90), ("3", 0), ("4", 0)] and split([1, 4], save="others", rotate=180) == [("2", 180), ("3", 180)]
    assert [p for p, _ in split([4, 2], save="first")] == ["4", "2", "1", "3"] and [p for p, _ in split([1], save="last")] == ["2", "3", "4", "1"]
    for wrong in ([1, 2, 3, 4], [5], [4, -1]):
        with pytest.raises(OfficeError, match="every page|distinct pages"):
            split(wrong, save="others")


def test_phone_numbers_and_addresses_to_hide():
    """The 4B looked for the words "phone number" in the PDF, and the answer was "Not all terms were found"."""
    text = "Ký ngày 05/03/2026, gọi 090 123 4567 hoặc +84 24 3825 1234, a.b@x.vn. Số tiền 1.200.000.000, tài khoản 12345678901."

    def terms(request, text=text):
        return plan(request, text=text).spec("pdf_redact")[1].get("terms")
    assert terms("Black out the phone numbers") == terms("Che số điện thoại trong file này") == ["+84 24 3825 1234", "090 123 4567"]
    assert terms("Che số điện thoại và email") == ["+84 24 3825 1234", "090 123 4567", "a.b@x.vn"] and terms("Che số điện thoại 0901234567") == ["0901234567"]
    for shown in ("Nothing here", text + "\n[Preview only]"):
        with pytest.raises(ValueError, match="Write what to hide in quotation marks"):
            terms("Black out the phone number", shown)


def test_all_pages(store):
    import zipfile
    from llmserver.office_verify import run
    file_id = pages(store, 3)
    saved = run(pdf_split, store, dict(file_id=file_id, pages=[], filename="Pages.zip", single_pdf=False, rotate=0), True)
    raw = store.read(saved["file_id"], {"zip"})
    assert zipfile.ZipFile(io.BytesIO(raw)).namelist() == ["Page-001.pdf", "Page-002.pdf", "Page-003.pdf"]
    with pytest.raises(OfficeError, match="The PDF has 51 pages"):
        pdf_split(store, pages(store, 51), [])


def test_reading_a_scan_names_the_page():
    """Asked for the text of a scan with five pages, the answer had the first one and said nothing about the others."""
    result = dict(text="Hợp đồng", page=1, pages=5, truncated=False)
    assert readout("pdf_ocr", result) == "Page 1 of 5\n\nHợp đồng\n\nCheck OCR against the original. For another page, ask for example: OCR page 2."
    assert readout("pdf_ocr", {**result, "pages": 1}) == "Hợp đồng\n\nCheck OCR against the original."
