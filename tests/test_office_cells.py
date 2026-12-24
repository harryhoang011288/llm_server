"""Bilingual checks at the boundary between displaying values and editing XLSX."""
import json
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from llmserver import office_cells
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations


def plan(prompt, *names):
    files = [{"name": n, "id": f"source{i}"} for i, n in enumerate(names or ("Parts.xlsx",))]
    return OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), files, False)


@pytest.mark.parametrize("prompt", [
    "Read Z8:AA9. Write the cell address next to each value.",
    "Give me all the values in Z8:AA9. Label each with its address.",
    "What are the values of Z8:AA9? Put the address next to the number.",
    "Đọc Z8:AA9. Ghi mỗi giá trị kèm địa chỉ ô.",
    "Cho tôi biết từng giá trị trong vùng Z8:AA9. Ghi địa chỉ ô bên cạnh từng giá trị.",
    "Xem Z8:AA9 và viết mỗi giá trị kèm địa chỉ ô.",
])
def test_address_labels_are_part_of_the_answer(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_read",)]
    spec, bound = chat.spec("excel_read")
    assert not spec["function"]["parameters"]["properties"]
    assert bound == {"file_id": "source0", "sheet": "", "cell_range": "Z8:AA9"}
    rows = [[0, None], ['"quoted"', "001"]]
    assert json.loads(office_cells.addressed_rows(prompt, rows)) == {
        "Z8": 0, "AA8": None, "Z9": '"quoted"', "AA9": "001"}


@pytest.mark.parametrize("prompt", [
    "Give me the values in B9:C10, without changing the spreadsheet.",
    "Do not change B3. Show me B9:C10.",
    "Cho mình xem giá trị B9:C10, đừng sửa tệp.",
    "Không cần vẽ biểu đồ nữa. Cho tôi xem B9:C10.",
    "Bỏ kế hoạch cập nhật A1 đi. Chỉ cần cho tôi biết giá trị B9:C10.",
    "Cancel the chart. Instead, read B9:C10.",
])
def test_preserve_separate_read(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "B9:C10"


@pytest.mark.parametrize("prompt", [
    "Cancel my request to plot a chart from this workbook.",
    "Bỏ yêu cầu vẽ biểu đồ cột từ tệp Excel này nhé.",
    "I want to withdraw my request to update C3.",
    "If approved, put 5 in Sales!D7.",
    "Nhập 5 vào Sales!D7 nếu được duyệt.",
    "If approved, fill D7 with 5.",
    "Put 5 in D7 only after approval.",
    "Nhập 5 vào D7 sau khi tôi xác nhận.",
    "Did John put 5 in D7?",
    "Check whether the assistant put 5 in D7.",
    "Should Pat put 5 in D7?",
])
def test_unapproved_or_reported_assignment(prompt):
    chat = plan(prompt)
    assert not chat or not any(chat.tools[op].writes for group in chat.stages for op in group)


@pytest.mark.parametrize("prompt, sheet, value", [
    ("Change just cell C3 in the event workbook to the number 82.", "", 82),
    ("Vui lòng chỉ đổi giá trị ô C3 trong bảng tính chỗ ngồi thành số 82.", "", 82),
    ("82 is the final allocation. Enter that number in C3 only. Lan will handle the rest.", "", 82),
    ("82 là số ghế đã duyệt. Chỉ nhập con số đó vào ô C3.", "", 82),
    ("The new capacity is 82. Enter that value in cell C3.", "", 82),
    ("Update C3 on Sheet2 to -4.", "Sheet2", -4),
    ("Set Sales!C3 to 5.", "Sales", 5),
    ("Set 'North Park'!C3 to 54.", "North Park", 54),
    ("Set C3 on sheet 'North Park' to 9.", "North Park", 9),
    ("Make cell C3 on the Retail sheet read 125000?", "Retail", 125000),
    ("Đổi giá trị ô C3 trên trang tính Lương thành số 12.", "Lương", 12),
    ("Đặt C3 thành 42 được không?", "", 42),
    ("Change cell C3 to 84 and leave the rest alone.", "", 84),
    ("Set cell C3 to -3.25.", "", -3.25),
    ("Set C3 to '007'.", "", "007"),
    ("Nhập “007” vào ô C3.", "", "007"),
])
def test_exact_cell_and_type_are_host_bound(prompt, sheet, value):
    chat = plan(prompt)
    assert chat.stages == [("excel_write",)]
    spec, bound = chat.spec("excel_write")
    assert not spec["function"]["parameters"]["properties"]
    assert bound == dict(file_id="source0", sheet=sheet, start_cell="C3", rows=[[value]], filename="Edited.xlsx")
    assert type(bound["rows"][0][0]) is type(value)


@pytest.mark.parametrize("prompt", [
    "Put 5 in D7. Actually, make it 9.",
    "Set D7 to “Red”, actually “Blue”.",
    "Set D7 to 12 or 34.",
    "Set D7 to 12,34.",
    "Set D7 to 45%.",
    "Set D7 to the amount.",
    "Change 'O''Brien'!D7 to 34.",
    "Update cell D7.",
    "21 or 24 is possible. Enter that number into D7.",
    "Put 5 in D7 on the Sales sheet and 6 in D7 on the Cash sheet.",
    "Set D7 on the first sheet to 3.",
])
def test_uncertain_cell_or_value_cannot_be_invented(prompt):
    chat = plan(prompt)
    if chat and ("excel_write",) in chat.stages:
        with pytest.raises(ValueError, match="specify one"):
            chat.spec("excel_write")


def test_target_name_is_not_a_source():
    chat = plan('Set Sales!D7 to "Budget.xlsx".', "Register.xlsx", "Budget.xlsx")
    with pytest.raises(ValueError, match="Which file"):
        chat.spec("excel_write")
    chat = plan('In Missing.xlsx, set Sales!D7 to "Budget.xlsx".', "Budget.xlsx")
    with pytest.raises(ValueError, match="Attach"):
        chat.spec("excel_write")


@pytest.mark.parametrize("prompt, expected, names", [
    ("Do the totals in the Word report match the Excel sheet?", "office_check_numbers", ("Notes.docx", "Totals.xlsx")),
    ("I copied the totals into Word. Check them against the sheet.", "office_check_numbers", ("Notes.docx", "Totals.xlsx")),
    ("Số liệu trong báo cáo Word có khớp với bảng Excel không?", "office_check_numbers", ("Notes.docx", "Totals.xlsx")),
    ("Count missing values and numeric cells per column.", "data_profile", ("Data.xlsx",)),
    ("Đếm số ô trống và ô chứa số theo từng cột.", "data_profile", ("Data.xlsx",)),
    ("Các cột có tiêu đề gì?", "excel_inspect", ("Data.xlsx",)),
    ("Extract invoices then match amounts against payments.", "invoice_extract", ("Bill.pdf", "Payments.csv")),
])
def test_specific_read_or_invoice_workflow_wins(prompt, expected, names):
    chat = plan(prompt, *names)
    assert chat.stages[0] == (expected,)
    if expected == "invoice_extract":
        assert chat.stages[-1] == ("expense_reconcile",)
    else:
        assert len(chat.stages) == 1


def test_concrete_edit_checks_sheet_before_copy_and_preserves_original():
    from office_tools._mcp_tables import put, worksheet
    from llmserver.office_mcp import OfficeError
    book = Workbook()
    book.active.title = "Public"
    book.active["C3"] = 7
    book.create_sheet("Internal")["C3"] = 8
    original = BytesIO()
    book.save(original)
    for sheet in ("Absent", ""):
        with pytest.raises(OfficeError, match="Specify one sheet"):
            worksheet(book, sheet)
    chat = plan("Change Internal!C3 to 16.")
    _, args = chat.spec("excel_write")
    put(worksheet(book, args["sheet"]), args["rows"], args["start_cell"])
    output = BytesIO()
    book.save(output)
    assert [s["C3"].value for s in load_workbook(original)] == [7, 8]
    assert [s["C3"].value for s in load_workbook(output)] == [7, 16]



@pytest.mark.parametrize("prompt", [
    "Set F4 in Old.xlsx to 77. Scratch that. Read H2 on the New tab in Books.xlsx.",
    "Sửa ô F4 trong Old.xlsx thành 77. Hủy yêu cầu này. Đọc H2 trên trang tính New trong Books.xlsx.",
])
def test_replacement_has_its_own_target(prompt):
    chat = plan(prompt, "Old.xlsx", "Books.xlsx")
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1] == {"file_id": "source1", "sheet": "New", "cell_range": "H2"}


@pytest.mark.parametrize("prompt", [
    'Put "wrong" in D1. Forget that. Set H2 to -8.25 and save a copy for our team.',
    'Điền "sai" vào ô D1. Hủy yêu cầu này. Sửa ô H2 thành -8.25 rồi lưu một bản sao cho nhóm nhé.',
])
def test_replacement_discards_the_previous_literal(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_write",)]
    bound = chat.spec("excel_write")[1]
    assert bound["start_cell"] == "H2"
    assert bound["rows"] == [[-8.25]]


@pytest.mark.parametrize("prompt", [
    "Put 7 in E5. Wait, please skip the whole thing.",
    "Sửa ô E5 thành 7. À thôi, hủy yêu cầu đó nhé.",
    "Don't edit, set E5 to 7 and save it.",
    "Đừng sửa, điền 7 vào ô E5.",
    "Cancel the chart. If approved, set E5 to 7.",
    "Hủy yêu cầu vẽ biểu đồ. Nếu được duyệt, sửa ô E5 thành 7.",
])
def test_withdrawal_does_not_authorize_a_write(prompt):
    assert plan(prompt) is None


@pytest.mark.parametrize("prompt, marker", [
    ("Put 1 in either C9 or C10.", "Which cell"),
    ("Điền 1 vào ô C9 hoặc C10.", "ô nào"),
    ("Should I put 1 in C9 or C10?", None),
    ("Đừng điền 1 vào ô C9 hoặc C10.", None),
    ('Set C4 to "C9 or C10".', None),
])
def test_alternative_destinations_need_clarification(prompt, marker):
    from llmserver.office_intent import cell_choice
    reply = cell_choice(prompt.lower())
    if marker:
        assert plan(prompt) is None
        assert marker in reply
    else:
        assert reply is None


@pytest.mark.parametrize("prompt, rows, answer", [
    ("Paste the contents of B3:C4 here, one line per row.", [[1, 2], [3, 4]], "1\t2\n3\t4"),
    ("List B3:B4, separated by commas.", [[1], ["002"]], "1, 002"),
    ("Liệt kê các giá trị B3:B4 cách nhau bằng dấu phẩy.", [[0], [2]], "0, 2"),
    ("Ghi giá trị các ô B3:D3 vào câu trả lời, dùng dấu gạch chéo để ngăn cách.", [[0, None, 2]], "0 /  / 2"),
])
def test_range_response_format(prompt, rows, answer):
    assert plan(prompt).stages == [("excel_read",)]
    assert office_cells.formatted_rows(prompt, rows) == answer


@pytest.mark.parametrize("prompt", [
    "Our team received 74 boxes. Please put that figure into cell F7.",
    "Nhân viên đã nhận 74 hộp. Vui lòng nhập con số đó vào ô F7.",
    "F7 should now read 74. Update the workbook.",
    "Số mới ở ô F7 là 74. Bạn cập nhật bảng tính nhé.",
    "Please correct F7 to 74 in Parts.xlsx.",
    "Sửa ô F7 thành 74 trong tệp Parts.xlsx.",
])
def test_adopt_one_quantity(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_write",)]
    args = chat.spec("excel_write")[1]
    assert args["start_cell"] == "F7" and args["rows"] == [[74]]


@pytest.mark.parametrize("prompt", [
    "F7 should now read 74.",
    "Số mới ở ô F7 là 74.",
    "The buyer received 8 or 74 boxes. Put that figure into F7.",
    "Họ đã nhận 8 hoặc 74 hộp. Nhập con số đó vào ô F7.",
    "Explain A1:B2 without consulting the file.",
])
def test_no_implicit_numeric_change(prompt):
    chat = plan(prompt)
    if chat and ("excel_write",) in chat.stages:
        with pytest.raises(ValueError):
            chat.spec("excel_write")


@pytest.mark.parametrize("prompt", [
    "Which formula is in E3? Put the formula in a code block.",
    "Ô E3 có công thức nào? Đặt công thức vào khối mã.",
])
def test_formula_in_a_code_block_is_a_read(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "E3"
    result = office_cells.formatted_rows(prompt, [["=A1+A2"]])
    assert result.splitlines() == ["\x60" * 3, "=A1+A2", "\x60" * 3]
    assert office_cells.formatted_rows(prompt, [["\x60" * 3]]).splitlines()[0] == "\x60" * 4


@pytest.mark.parametrize("prompt", [
    "OCR on this document is unnecessary. Do nothing with this PDF.",
    "Đây là PDF đã qua OCR. Đừng làm gì với tệp này.",
])
def test_explicit_inaction_overrides_ocr_mention(prompt):
    assert plan(prompt, "Scan.pdf") is None


def test_definition_and_superseded_lookup_need_no_access():
    assert plan("Is OCR the same as text extraction?", "Scan.pdf") is None
    assert plan("Đọc ô D3 nhé. Thôi, tôi đã tìm được thông tin rồi.") is None


@pytest.mark.parametrize("prompt", [
    "Cancel the request to open the workbook and put 18 in D5.",
    "Withdraw my request to open Orders.xlsx and set D5 to 18.",
    "Cancel the request to open the workbook, set D5 to 18 and save it.",
    "Do not edit the chart and put 18 in D5.",
    "Đừng sửa biểu đồ, điền 18 vào D5.",
    "Hủy yêu cầu mở sổ làm việc, sửa ô D5 thành 18.",
    "Is it correct to replace the entry in D5 with 18?",
    "Please confirm you set D5 to 18.",
    "Thay giá trị ô D5 bằng 18 có hợp lý không?",
    "The coordinator put 18 in D5.",
    "Alex set D5 to 18.",
    "Tôi đã điền 18 vào ô D5.",
])
def test_reported_canceled_or_hypothetical_cell_request_cannot_write(prompt):
    chat = plan(prompt, "Orders.xlsx")
    assert not chat or not any(chat.tools[name].writes for stage in chat.stages for name in stage)


@pytest.mark.parametrize("prompt", [
    "Linh put 80 in D5. What did she enter there?",
    "What did they enter in cell D5?",
    "Write the code you see in D5 here.",
    "Ô D5 trên trang tính Sales ghi tên nào vậy?",
    "Theo ghi chép thủ công, số trong ô D5 là 45 đúng không?",
])
def test_lookup_about_recorded_data_is_not_an_assignment(prompt):
    chat = plan(prompt)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "D5"
