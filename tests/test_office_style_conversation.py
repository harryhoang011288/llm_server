"""Conversational Excel writes must retain sheet names, bounds and every requested attribute."""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from llmserver.office_excel import parse
from test_excel_edits import Store
from test_excel_routing import bound, request_plan
from test_excel_styles import sample


def saved(prompt):
    args = bound(prompt, "excel_batch")
    assert args["sheet"] == "Sales"
    book = sample()
    book.active["C2"] = 3
    store = Store(book)
    result = store.run(args["changes"])
    assert result["success"] and result["verification"], result
    copy = load_workbook(BytesIO(store.outputs[0]))
    assert copy["Other"]["A1"].value == "Unrelated"
    return copy.active


@pytest.mark.parametrize("prompt", [
    'Make Sales!D2:D20 a dropdown with "To do", "In progress" and "Done".',
    'Thêm menu xổ xuống cho các ô D2:D20 trên sheet Sales gồm "To do", "In progress" và "Done".',
    "Add a dropdown with To do, In progress, or Done to D2:D20 on the Sales tab.",
    "Tạo danh sách thả xuống gồm To do, In progress và Done cho vùng D2:D20 trong sheet Sales.",
])
def test_list_validation_in_saved_copy(prompt):
    rule, = saved(prompt).data_validations.dataValidation
    assert str(rule.sqref) == "D2:D20" and rule.formula1 == '"To do,In progress,Done"'
    assert rule.type == "list" and rule.showErrorMessage and rule.errorStyle == "stop"


@pytest.mark.parametrize("prompt,choices", [
    ("Give every cell in E2:E60 a dropdown with New, Contacted and Closed. Block anything else from being typed in.",
     ["New", "Contacted", "Closed"]),
    ("Tạo danh sách thả xuống cho từng ô từ E2 đến E60 gồm Mới, Đã gọi và Xong. Chặn luôn nếu ai nhập giá trị khác.",
     ["Mới", "Đã gọi", "Xong"]),
    ("Tạo danh sách chọn cho vùng E2:E60 với các lựa chọn Chờ xử lý, Đã duyệt hoặc Từ chối.",
     ["Chờ xử lý", "Đã duyệt", "Từ chối"]),
])
def test_choices_keep_original_text(prompt, choices):
    assert parse(prompt) == ("excel_batch", dict(sheet="", changes=[
        dict(kind="validation", range="E2:E60", values=choices)]), ())


@pytest.mark.parametrize("prompt", [
    "Could you put a live formula in D2 on the Sales tab that multiplies B2 by C2?",
    "Điền công thức vào ô D2 ở sheet Sales để lấy B2 nhân với C2 giúp mình nhé.",
])
def test_inferred_arithmetic_on_copy(prompt):
    ws = saved(prompt)
    assert ws["D2"].data_type == "f" and ws["D2"].value == "=B2*C2"
    assert ws["D3"].value == -900


@pytest.mark.parametrize("prompt,sheet", [
    ("Add a formula to Sales!D5 to sum D2 through D4.", "Sales"),
    ("Thêm công thức vào Sales!D5 để tính tổng từ D2 đến D4.", "Sales"),
    ("On the Q1 tab, put a formula in D5 that totals D2:D4.", "Q1"),
    ("Đặt công thức =SUM(D2:D4) vào ô D5 trong sheet 'Tháng 7'.", "Tháng 7"),
])
def test_sheet_and_aggregate(prompt, sheet):
    assert parse(prompt) == ("excel_batch", dict(sheet=sheet, changes=[
        dict(kind="formula", cell="D5", formula="=SUM(D2:D4)", arithmetic=True)]), ())


@pytest.mark.parametrize("prompt", [
    "On Sales, freeze the top two rows and wrap the text in C2:C3.",
    "Trong sheet Sales, cố định 2 hàng đầu và cho chữ tự xuống dòng ở C2:C3.",
])
def test_freeze_and_wrap_on_copy(prompt):
    ws = saved(prompt)
    assert ws.freeze_panes == "A3"
    assert ws["C2"].alignment.wrap_text and ws["C3"].alignment.wrap_text
    assert not ws["C1"].alignment.wrap_text


@pytest.mark.parametrize("prompt", [
    "Please make A1:D1 bold, centered and white on navy, then show B2:B5 as dollars with two decimals.",
    "Đặt chữ trắng trên nền xanh navy, in đậm và căn giữa cho A1:D1, rồi định dạng B2:B5 theo USD với hai chữ số lẻ.",
])
def test_color_contrast_and_currency(prompt):
    assert parse(prompt) == ("excel_batch", dict(sheet="", changes=[
        dict(kind="style", range="A1:D1", bold=True, alignment="center", font_color="FFFFFF", fill_color="000080"),
        dict(kind="style", range="B2:B5", format="usd", decimals=2)]), ())


@pytest.mark.parametrize("prompt", [
    "Make B2:B40 a dropdown with New, Closed and delete the rows.",
    "Set up a dropdown in B2:B40 with New, Done and sort.",
    "Give every cell in E2:E60 a dropdown with New, Closed and New.",
    "Tạo danh sách thả xuống cho từng ô từ E2 đến E60 lấy từ A2:A4.",
    "Tạo danh sách chọn cho E2:E60 gồm Mới, Xong và xóa cột B.",
    "Add a formula in D5 to sum D2:D4 for unpaid orders.",
    "Add a formula to D5 that sums D2:D4 and rounds the result.",
    "Thêm công thức vào Sales!D5 để tính tổng từ D2 đến D4 nếu đã thanh toán.",
    "Insert a formula on the Q1 tab into Q2!D2 that multiplies B2 by C2.",
    "Put a formula in D5 to average D2:D4 excluding zeroes.",
    "In đậm và cố định 2 hàng đầu.",
    "Freeze the first two rows and freeze the first column.",
    "Freeze the first two rows and wrap C2:C5 when empty.",
])
def test_no_partial_batch(prompt):
    assert parse(prompt) is None


@pytest.mark.parametrize("prompt", [
    "Can you please put =A2+B2 in C2 for open orders in Report.xlsx?",
    "In Report.xlsx, enter =A2+B2 in C2 as a formula for paid invoices.",
    "Add =A2+B2 in C2 for records that qualify.",
    "Điền =A2+B2 vào C2 dưới dạng công thức cho các đơn đang xử lý.",
    "Nhập công thức =A2+B2 vào C2 để tính cho các đơn mở.",
    "In Report.xlsx, add a dropdown to D2:D4 with Open, Closed and No blanks.",
    "Add a dropdown to D2:D4 with Approved, Rejected and Restrict inputs.",
    "Add a dropdown to D2:D4 with Approved, Rejected and print.",
    "Trong Report.xlsx, tạo danh sách thả xuống cho vùng D2:D4 gồm A, B và Không để trống.",
])
def test_conditions_cannot_be_ignored_or_inserted_as_options(prompt):
    assert parse(prompt) is None
    chat = request_plan(prompt)
    for name in chat.requested if chat else []:
        if chat.tools[name].writes:
            with pytest.raises(ValueError):
                chat.spec(name)


def test_quoted_choice_is_data():
    args = bound('Add a dropdown to D2:D4 with Approved, Rejected and "No blanks".', "excel_batch")
    assert args["changes"] == [dict(kind="validation", range="D2:D4", values=["Approved", "Rejected", "No blanks"])]


@pytest.mark.parametrize("prompt,formula", [
    ("Add a live average cost at C7 using =AVERAGE(C2:C6).", "=AVERAGE(C2:C6)"),
    ("Set C7 to =C2+C3 so it adds these two amounts.", "=C2+C3"),
    ("Enter =B7/A7 in C7 for the percentage of rooms booked.", "=B7/A7"),
    ("Điền =C2+C3 vào C7 để cộng doanh thu hai mục này.", "=C2+C3"),
    ("Nhập =MIN(C2:C6) vào C7 làm công thức theo dõi chi phí thấp nhất.", "=MIN(C2:C6)"),
    ("Điền =B7/A7 vào C7 để tính tỷ lệ phòng đã đặt.", "=B7/A7"),
])
def test_explicit_calculation_label(prompt, formula):
    assert parse(prompt) == ("excel_batch", dict(sheet="", changes=[
        dict(kind="formula", cell="C7", formula=formula, arithmetic=True)]), ())


@pytest.mark.parametrize("prompt,change", [
    ("Some product names are cut off. Turn on text wrapping for B3:B8.", dict(kind="style", range="B3:B8", wrap=True)),
    ("Bỏ in nghiêng ở vùng F4:F9.", dict(kind="style", range="F4:F9", italic=False)),
    ("Take the bold off B2:D2.", dict(kind="style", range="B2:D2", bold=False)),
    ("Make A1:C1 bold and center the headings.", dict(kind="style", range="A1:C1", bold=True, alignment="center")),
    ("Định dạng các ô chi phí G2:G30 theo tiền đô la Mỹ.", dict(kind="style", range="G2:G30", format="usd")),
    ("Add a dropdown in C2:C4 so users can select West or East.",
     dict(kind="validation", range="C2:C4", values=["West", "East"])),
    ("Thêm danh sách chọn cho C2:C4 với ba lựa chọn A, B và C thôi.",
     dict(kind="validation", range="C2:C4", values=["A", "B", "C"])),
    ("I'd like D7 to calculate the cost per item with the formula =B7/C7.",
     dict(kind="formula", cell="D7", formula="=B7/C7", arithmetic=True)),
    ("Điền công thức =B7/C7 vào D7 để tính chi phí trên mỗi người.",
     dict(kind="formula", cell="D7", formula="=B7/C7", arithmetic=True)),
])
def test_conversational_edits(prompt, change):
    assert parse(prompt) == ("excel_batch", dict(sheet="", changes=[change]), ())


@pytest.mark.parametrize("prompt", [
    "Add a dropdown in C2:C4 with three options West and East.",
    "Tạo danh sách chọn cho C2:C4 với hai lựa chọn A, B và C.",
    "Remove bold from A1:B1 when approved.",
    "Bỏ in đậm ở vùng A2:A5 và đổi tên trang.",
    "Set D7 to =B7/C7 to get cost per item for confirmed orders.",
])
def test_partial_instructions_stay_unbound(prompt):
    assert parse(prompt) is None
