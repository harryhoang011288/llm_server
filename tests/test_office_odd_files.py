"""Steps that ended with only "Office operation failed", and charts that were refused for ordinary names and amounts."""
import io

import pytest

from llmserver.office_base import OfficeError
from llmserver.office_verify import run
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store
from office_tools._mcp_reports import file_convert
from office_tools._mcp_tables import _amount, chart_create, excel_create, excel_write


@pytest.fixture
def store(tmp_path):
    return Store(FileStore(str(tmp_path)), "owner")


def upload(store, name, data):
    return store.files.save("owner", name, data, kind="upload")["id"]


def chart(store, rows, title="Doanh thu"):
    from PIL import Image
    file_id = upload(store, "a.csv", "\n".join(";".join(map(str, row)) for row in [("Khách", "Doanh thu"), *rows]).encode())
    saved = run(chart_create, store, dict(file_id=file_id, title=title, label_column="", value_column="", sheet="", filename="Chart.png"), True)
    return Image.open(io.BytesIO(store.read(saved["file_id"], {"png"}))).convert("L")


def dark(image, left, right, row):
    """Whether something is written there in a row of the chart."""
    return image.crop((left, 100 + 70*row, right, 160 + 70*row)).getextrema()[0] < 120


def test_billions_and_company_names(store):
    """"Use smaller units or fewer decimal places" was the answer for 1,250,000,000, and "Use shorter chart labels" for a company."""
    names = ["Công ty TNHH Thương mại Dịch vụ An Phú", "Công ty Cổ phần Đầu tư Xây dựng và Phát triển Hạ tầng Hòa Bình", "TênKhôngCóKhoảngTrắngNàoVàDàiHơnChỗTrống", "Hà"]
    image = chart(store, list(zip(names, (1_250_000_000, 980_500_000, 12_250_000_000, 1_234_567_890_123))), "Biểu đồ doanh thu theo khách hàng trong quý 1 năm 2026 của toàn bộ chi nhánh miền Bắc và Trung")
    for row in range(4):
        assert dark(image, 35, 390, row) and dark(image, 1040, 1245, row) and not dark(image, 1246, 1280, row)
    assert not dark(image, 391, 399, 0) and image.crop((1240, 0, 1280, 90)).getextrema()[0] == 255
    assert [_amount(n) for n in (1_250_000_000, 1250000.5, 0.1239, 0.000012345, -22000, 1.005e3)] == ["1,250,000,000", "1,250,000.5", "0.12", "1.23e-05", "-22,000", "1,005"]


def test_a_label_with_a_line_break_and_a_long_table(store):
    from openpyxl import Workbook
    book, out = Workbook(), io.BytesIO()
    for row in (["Chi nhánh", "Doanh thu"], ["Huế\n(mới)", 5], ["Vinh", 7]):
        book.active.append(row)
    book.save(out)
    args = dict(title="Doanh thu\ntheo chi nhánh", label_column="", value_column="", sheet="", filename="Chart.png")
    assert run(chart_create, store, dict(args, file_id=upload(store, "a.xlsx", out.getvalue())), True)["name"] == "Chart.png"
    with pytest.raises(OfficeError, match="room for 20 rows, and this table has 25"):
        chart(store, [(f"Mã {i}", i) for i in range(1, 26)])


def test_rows_of_different_lengths_with_a_total(store):
    from openpyxl import load_workbook
    saved = run(excel_create, store, dict(rows=[["Tên", "Số lượng", "Tiền"], ["A", 1], ["B", 2, 5], ["Tổng", 3, 5]], filename="A.xlsx", sheet="Data", totals=True), True)
    rows = list(load_workbook(io.BytesIO(store.read(saved["file_id"], {"xlsx"}))).active.values)
    assert rows[1] == ("A", 1, None) and rows[3][1].startswith("=SUM(") and rows[3][2].startswith("=SUM(")


def test_merged_cells(store):
    from openpyxl import Workbook, load_workbook
    book, out = Workbook(), io.BytesIO()
    book.active.merge_cells("A1:C1")
    book.save(out)
    file_id = upload(store, "a.xlsx", out.getvalue())
    write = lambda *rows: run(excel_write, store, dict(file_id=file_id, rows=list(rows), start_cell="A1", sheet="", filename="B.xlsx"), True)
    with pytest.raises(OfficeError, match="B1 is a part of the merged cells A1:C1, which hold one value. Write it to A1."):
        write(["Tháng", "3"])
    saved = write(["Báo cáo", "", None], ["Tên", "Tiền"])
    assert list(load_workbook(io.BytesIO(store.read(saved["file_id"], {"xlsx"}))).active.values) == [("Báo cáo", None, None), ("Tên", "Tiền", None)]


def test_a_scan_has_no_text_to_save(store):
    from reportlab.pdfgen.canvas import Canvas
    out = io.BytesIO()
    canvas = Canvas(out)
    canvas.rect(10, 10, 50, 50)
    canvas.showPage()
    canvas.save()
    with pytest.raises(OfficeError, match="no text layer"):
        run(file_convert, store, dict(file_id=upload(store, "Scan.pdf", out.getvalue()), target="txt", filename="", layout=False), True)
