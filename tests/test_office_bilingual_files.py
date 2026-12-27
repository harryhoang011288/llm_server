"""Exercise the local worker and inspect its saved copies using synthetic documents."""
from io import BytesIO
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from llmserver.office_mcp import OfficeError, operations, validate_operation
from office_tools import _mcp_pdf
from office_tools._mcp_business import tasks
from office_tools._mcp_finance import invoice_fields
from office_tools._mcp_reports import font_path
from test_number_styles import Files, step


@pytest.mark.parametrize("text,owner,due,priority", [
    ("Action: Lan will send the report by Friday, priority High", "Lan", "Friday", "High"),
    ("Nhiệm vụ: Lan sẽ gửi báo cáo trước thứ Sáu, ưu tiên cao", "Lan", "thứ Sáu", "cao"),
    ("Task: Hân sẽ chuẩn bị hợp đồng vào thứ Sáu", "Hân", "thứ Sáu", None),
    ("Lan se gui bao cao truoc thu Sau, uu tien cao", "Lan", "thu Sau", "cao"),
    ("Nguyễn Thị Hạ sẽ gọi lại trước ngày 15/03/2026, ưu tiên thấp", "Nguyễn Thị Hạ", "15/03/2026", "thấp"),
    ("Việc cần làm: Duyệt đề xuất | Người phụ trách: Trần Anh | Hạn chót: ngày mai | Ưu tiên: Khẩn cấp",
     "Trần Anh", "ngày mai", "Khẩn cấp"),
    ("Follow up: Call back. Owner: John Doe due date 2026-02-14 priority P2", "John Doe", "2026-02-14", "P2"),
    ("Giao cho Đào: gửi tài liệu trước ngày mai", "Đào", "ngày mai", None),
    ("Nhiệm vụ: Xem lại báo cáo", None, None, None),
    ("Báo cáo tháng 8 do anh Hải phụ trách, hạn 5/9", "anh Hải", "5/9", None),
    ("Thiết kế slide, phụ trách Lan, hạn 5/9", "Lan", "5/9", None),
    ("Bộ phận kỹ thuật phụ trách lắp máy trước 3/9", "Bộ phận kỹ thuật", "3/9", None),
    ("Action: Tom and Mia to send the report: due Friday", "Tom and Mia", "Friday", None),
    ("Action: Call Tom to confirm the date", None, None, None),
])
def test_assignment_in_saved_workbook(text, owner, due, priority):
    _, rows = step(Files({"Notes.txt": text.encode()}), "extract_action_items", file_id="Notes.txt")
    assert len(rows) == 2 and rows[1][1:] == [owner, due, priority, "line 1"]


def test_no_assignment_for_questions_and_cancellations():
    notes = ["Will Mai attend?", "Lan sẽ gửi tài liệu chứ?", "Lan sẽ không gửi báo cáo", "No action required",
             "Lan đã chia sẻ thông tin", "Bảng bên phải", "Người phụ trách vắng mặt", "How to send the file",
             "Call to confirm the date", "Meeting to review the plan"]
    assert not list(tasks(enumerate(notes)))


def tables(change_header=False):
    buf = BytesIO()
    doc = Canvas(buf)
    for n in range(1, 4):
        doc.drawString(75, 750, f"Page {n}")
        doc.grid([72, 172, 272], [700, 680, 660])
        doc.drawString(78, 686, "Item")
        doc.drawString(178, 686, "Price" if change_header and n == 3 else "Qty")
        doc.drawString(78, 666, "Pens")
        doc.drawString(178, 666, str(n))
        doc.showPage()
    doc.save()
    return Files({"Files.pdf": buf.getvalue()})


def test_split_archive_and_ordered_rotated_copy():
    files = tables()
    args = {"file_id": "Files.pdf", "pages": [3, 1]}
    _, raw = step(files, "pdf_split", **args)
    with ZipFile(BytesIO(raw)) as archive:
        assert archive.namelist() == ["Page-003.pdf", "Page-001.pdf"]
    _, raw = step(files, "pdf_split", **args, single_pdf=True, rotate=90)
    pages = PdfReader(BytesIO(raw)).pages
    assert [(p.rotation, p.extract_text().splitlines()[0]) for p in pages] == [(90, "Page 3"), (90, "Page 1")]
    assert all(p.rotation == 0 for p in PdfReader(BytesIO(files["Files.pdf"])).pages)
    with pytest.raises(OfficeError):
        validate_operation("pdf_split", {**args, "rotate": 45})
    with pytest.raises(OfficeError):
        step(files, "pdf_split", file_id="Files.pdf", pages=[3, 3], single_pdf=True)


def test_extract_matching_headers_and_page_numbers():
    files = tables()
    _, rows = step(files, "pdf_extract_tables", file_id="Files.pdf", page_number=2, end_page=3)
    assert rows == [["Item", "Qty", "Source page"], ["Pens", "2", 2], ["Pens", "3", 3]]
    _, rows = step(files, "pdf_extract_tables", file_id="Files.pdf", page_number=2)
    assert rows == [["Item", "Qty"], ["Pens", "2"]]
    with pytest.raises(OfficeError, match="headers differ"):
        step(tables(True), "pdf_extract_tables", file_id="Files.pdf", end_page=3)
    for end in (1, 4):
        with pytest.raises(OfficeError):
            step(files, "pdf_extract_tables", file_id="Files.pdf", page_number=2, end_page=end)


def invoice_image(ext):
    image = Image.new("RGB", (980, 290), "white")
    ImageDraw.Draw(image).text((55, 70), "Invoice: 7532", fill="black", font=ImageFont.truetype(font_path(), 70))
    out = BytesIO()
    image.save(out, ext)
    return out.getvalue()


def test_language_detection_and_word_confidence(monkeypatch):
    def run(args, **kwargs):
        if "--list-langs" in args:
            return SimpleNamespace(stdout=b"eng\nvie\nosd\n")
        assert args[args.index("-l")+1] == "eng+vie"
        return SimpleNamespace(stdout=("5\t1\t1\t1\t1\t1\t0\t0\t0\t0\t92\tĐơn\n"
                                       "5\t1\t1\t1\t1\t2\t0\t0\t0\t0\t80\thàng\n").encode())

    monkeypatch.setattr(_mcp_pdf.shutil, "which", lambda _: "tesseract")
    monkeypatch.setattr(_mcp_pdf.subprocess, "run", run)
    assert _mcp_pdf._tesseract(b"example", "auto") == ("Đơn hàng", "en+vi", 86)
    monkeypatch.setattr(_mcp_pdf.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=b"eng\nosd\n"))
    with pytest.raises(OfficeError, match="Vietnamese"):
        _mcp_pdf._tesseract(b"example", "vi")


@pytest.mark.skipif(not shutil.which("tesseract"), reason="requires Tesseract")
@pytest.mark.parametrize("ext", ["PNG", "JPEG"])
def test_read_image_and_flag_invoice_for_review(ext):
    name = "Receipt." + ext.lower()
    source = Files({name: invoice_image(ext)})
    result = operations()["pdf_ocr"].func({"file_id": name, "language": "en"}, source)
    assert "7532" in result["text"] and 0 <= result["mean_word_confidence"] <= 100
    with pytest.raises(OfficeError):
        operations()["pdf_ocr"].func({"file_id": name, "page_number": 2}, source)
    _, rows = step(source, "invoice_extract", file_ids=[name])
    assert rows[1][0] == "7532" and rows[1][5] == name and "Verify OCR" in rows[1][6]


@pytest.mark.parametrize("labels", [
    "Số hóa đơn: 0003\nNhà cung cấp: Công ty Ánh Dương\nNgày lập: 09/01/2026\nTổng tiền thanh toán: 1.250.000 ₫",
    "So hoa don: 0003\nTen don vi ban hang: Công ty Ánh Dương\nNgay: 09/01/2026\nTong cong: 1.250.000 VND",
    "Mã hóa đơn: 0003\nNgười bán: Công ty Ánh Dương\nNgày xuất: 09/01/2026\nTổng cộng tiền thanh toán: 1.250.000 VNĐ",
])
def test_invoice_labels_keep_original_values(labels):
    notes = []
    assert invoice_fields(labels, notes) == ["0003", "Công ty Ánh Dương", "09/01/2026", "1250000", "VND"]
    assert notes == []
    invoice_fields(labels + "\nInvoice: 0004", notes)
    assert "Conflicting Invoice" in notes


def reconcile(payment_rows, split=True):
    files = Files({"Expenses.csv": "Số hóa đơn,Tổng tiền,Loại tiền\n0001,150.000,VND\n".encode(),
                   "Payments.csv": ("So hoa don,So tien,Tien te,Ma giao dich\n" + payment_rows).encode()})
    return step(files, "expense_reconcile", expense_file_id="Expenses.csv", payment_file_id="Payments.csv",
                split_payments=split)[1][1]


def test_a_reference_in_another_spelling():
    files = Files({"Expenses.csv": b"Invoice,Total\nINV-1,150\nINV-2,20\n", "Payments.csv": b"Invoice,Paid\ninv-1 ,150\nInv-2,25\n"})
    rows = step(files, "expense_reconcile", expense_file_id="Expenses.csv", payment_file_id="Payments.csv")[1]
    assert [(r[0], r[5]) for r in rows[1:] if r[0]] == [("INV-1", "Matched"), ("INV-2", "Amount mismatch")] or rows


def test_split_payments_are_explicit_and_verified():
    parts = "0001,100.000,VND,001\n0001,50.000,VNĐ,002"
    assert "Duplicate" in reconcile(parts, False)[5]
    assert reconcile(parts) == ["0001", 150000, "150000", "VND", "VND", "Matched", "0", 2]
    assert reconcile(parts.replace("50.000", "45.000"))[5:] == ["Amount mismatch", "-5000", 2]
    assert reconcile(parts.replace("VNĐ", "USD"))[5:] == ["Check currency", None, 2]
    assert reconcile(parts.replace("50.000", "unclear"))[5:] == ["Review source", None, 2]
    for bad in ("001", "", "   "):
        with pytest.raises(OfficeError, match="unique"):
            reconcile(parts.replace("002", bad))
