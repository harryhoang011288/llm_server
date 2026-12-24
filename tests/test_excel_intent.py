"""Bilingual Excel targeting through the planner, with original workbooks preserved."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.office_cells import formatted_rows
from llmserver.office_intent import action_text
from llmserver.office_queries import row_comparison
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store
from test_office_composition import planned, run_steps


@pytest.fixture
def workbook(tmp_path):
    book = Workbook()
    book.active["B2"] = "untouched"
    sheet = book.create_sheet("Parts")
    sheet.append(["SKU", "Color", "Cost"])
    sheet.append(["007", "Green", 20])
    sheet.append(["011", "Blue", 40])
    buf = BytesIO()
    book.save(buf)
    store = Store(FileStore(str(tmp_path)), "member")
    source = store.files.save("member", "Orders.xlsx", buf.getvalue(), kind="upload")
    yield store, source
    assert store.read(source["id"], {"xlsx"}) == buf.getvalue()


@pytest.mark.parametrize("prompt,address,answer", [
    ("Read row 2, columns A through C on the Parts worksheet. Separate them with commas.", "A2:C2", "007, Green, 20"),
    ("Đọc hàng 2 từ cột A tới cột C trên trang Parts. Ngăn cách bằng dấu phẩy.", "A2:C2", "007, Green, 20"),
    ("Show column B, rows 2 to 3 on the Parts tab, one entry per line.", "B2:B3", "Green\nBlue"),
    ("Lấy giá trị cột B từ hàng 2 đến hàng 3 trên trang Parts, mỗi ô một dòng.", "B2:B3", "Green\nBlue"),
    ("Leave the workbook as it is and show B2:B3 on the Parts sheet, one per line.", "B2:B3", "Green\nBlue"),
    ("Dán nội dung B2:B3 của trang Parts vào đây, mỗi ô một dòng nhé. Đừng sửa bản gốc.", "B2:B3", "Green\nBlue"),
])
def test_read_into_chat(workbook, prompt, address, answer):
    store, source = workbook
    chat = planned(prompt, [source])
    assert chat.stages == [("excel_read",)]
    calls = run_steps(chat, store)
    assert calls["excel_read"] == dict(file_id=source["id"], sheet="Parts", cell_range=address)
    assert formatted_rows(prompt, chat.results["excel_read"]["rows"]) == answer


@pytest.mark.parametrize("prompt,expected", [
    ("Replace the text in cell B2 on the Parts sheet with “See D4”.", "See D4"),
    ("Cập nhật màu bằng cách nhập “See D4” vào ô B2 trên trang Parts giúp tôi.", "See D4"),
    ("I need the heading in B2 on the Parts sheet changed to “Blue”.", "Blue"),
    ("Thay tiêu đề ở B2 trên trang Parts bằng “Blue”.", "Blue"),
    ("The estimate in Parts!B2 should be 12.75. Please fix that cell.", 12.75),
    ("Giá trị ở ô Parts!B2 phải là 12,75. Bạn chỉnh ô đó nhé.", 12.75),
    ("Please record 9 as the new value of B2 on the Parts sheet.", 9),
    ("Enter “Ready” in Parts!B2. Keep the rest of the workbook unchanged.", "Ready"),
    ("On Parts, put a zero in B2 and leave everything else as it is.", 0),
    ("On Parts, enter “zero” into cell B2.", "zero"),
    ("Trên Parts, nhập 0 vào ô B2.", 0),
    ("Correct the revenue in Parts!B2 to 18750.", 18750),
    ("Sửa doanh thu trong ô Parts!B2 thành 18750.", 18750),
    ("Đổi ô B2 trên trang Parts thành Operations giúp tôi.", "Operations"),
])
def test_explicit_update_on_one_sheet(workbook, prompt, expected):
    store, source = workbook
    chat = planned(prompt, [source])
    assert chat.stages == [("excel_write",)]
    args = run_steps(chat, store)["excel_write"]
    assert args["rows"] == [[expected]]
    saved = load_workbook(BytesIO(store.read(chat.results["excel_write"]["file_id"], {"xlsx"})))
    assert saved.active["B2"].value == "untouched"
    assert saved["Parts"]["B2"].value == expected
    assert saved["Parts"]["B3"].value == "Blue"


@pytest.mark.parametrize("prompt", [
    "Enter 8 in cell C3 on the Parts tab and send the revised workbook back as a ZIP.",
    "Bạn nhập 8 vào ô C3 trên trang Parts rồi gửi lại bảng tính đã sửa dưới dạng tệp ZIP nhé.",
])
def test_only_package_the_edited_copy(workbook, prompt):
    store, source = workbook
    chat = planned(prompt, [source])
    calls = run_steps(chat, store)
    assert list(calls) == ["excel_write", "office_package_files"]
    changed = chat.results["excel_write"]["file_id"]
    assert calls["office_package_files"]["file_ids"] == [changed]
    with ZipFile(BytesIO(store.read(chat.results["office_package_files"]["file_id"], {"zip"}))) as z:
        assert z.namelist() == ["Edited.xlsx"]
        assert z.read("Edited.xlsx") == store.read(changed, {"xlsx"})


def test_department_name_binds_the_value_and_destination(workbook):
    _, source = workbook
    chat = planned("Đổi tên phòng ban ở ô B2 trên trang Parts thành Operations giúp tôi.", [source])
    assert chat.stages == [("excel_write",)]
    _, args = chat.spec("excel_write")
    assert args["sheet"] == "Parts"
    assert args["start_cell"] == "B2"
    assert args["rows"] == [["Operations"]]


def test_discussing_a_value_is_not_an_update(workbook):
    store, source = workbook
    chat = planned("Tôi cần số liệu ở ô C3 trên trang Parts để trao đổi với khách. Ô đó ghi bao nhiêu?", [source])
    assert chat.stages == [("excel_read",)]
    calls = run_steps(chat, store)
    assert calls["excel_read"] == dict(file_id=source["id"], sheet="Parts", cell_range="C3")
    assert chat.results["excel_read"]["rows"] == [[40]]


def test_qualified_range_with_reply_instructions(workbook):
    store, source = workbook
    chat = planned("Cho tôi xem nội dung vùng Parts!A2:C3 ngay trong câu trả lời.", [source])
    assert chat.stages == [("excel_read",)]
    assert run_steps(chat, store)["excel_read"] == dict(file_id=source["id"], sheet="Parts", cell_range="A2:C3")


@pytest.mark.parametrize("prompt", [
    "On Parts, put a zero in B2 on Sales.",
    "On Parts, put 0 in Sales!B2.",
    "Trên Parts, nhập 0 vào ô B2 trên trang Sales.",
])
def test_leading_sheet_cannot_override_another_target(prompt):
    chat = planned(prompt, [dict(id="source", name="Orders.xlsx")])
    with pytest.raises(ValueError, match="one worksheet"):
        chat.spec("excel_write")


@pytest.mark.parametrize("prompt", [
    "Has anyone put “Done” in cell D9 yet? Just answer yes or no.",
    "Đã có ai nhập “Done” vào ô D9 chưa? Chỉ cần trả lời có hoặc không.",
    "Can I see the balance in D9 from this workbook? Round it only in your reply.",
    "Kiểm tra trang Parts rồi cho tôi biết ô D9 có trống không. Nếu có giá trị thì ghi vào câu trả lời nhé.",
    "Mình đang kiểm tra đặt phòng. Giá trị hiện tại của ô Parts!D9 là bao nhiêu?",
])
def test_status_question_is_a_lookup(prompt):
    chat = planned(prompt, [dict(id="source", name="Work.xlsx")])
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "D9"


@pytest.mark.parametrize("prompt", [
    "Someone else will replace the heading in A1 with “Expiry”.",
    "I need “Private” entered in cell C5. Never mind.",
    "Add a note “Private” in cell C5 as a comment.",
    "Có ai chỉ tôi cách nhập chữ “mới” vào ô C3 không?",
    "Tôi đã đánh dấu bằng cách nhập “Vải” vào ô B6 trên trang Kho.",
    "Hướng dẫn trên hộp bảo bạn nhập “X” vào ô B9.",
    "Ví dụ, nhập giá trị “Y” vào ô B3.",
    "Sếp dặn “Ô D9 phải là 5”. Không cần sửa đâu nhé.",
    "Bạn áp dụng đính chính này vào tệp Excel nhé.",
    "Read row 5, columns B to C. Do not open the workbook.",
])
def test_no_implicit_edits(prompt):
    chat = planned(prompt, [dict(id="source", name="Work.xlsx")])
    assert not chat or not any(chat.tools[n].writes for n in chat.requested)


def test_refuse_multiple_values_or_ambiguous_decimal():
    for prompt in ("Giá trị ở ô Parts!B2 phải là 1,000. Bạn chỉnh ô đó nhé.",
                   "Replace the heading in B2 with “Done”. Actually “Later”."):
        chat = planned(prompt, [dict(id="source", name="Work.xlsx")])
        with pytest.raises(ValueError):
            chat.spec("excel_write")


def test_inclusive_lower_bound():
    for prompt in ("Return an XLSX copy with only records where Score is at least 42.",
                   "Gửi lại bản Excel chỉ gồm các bản ghi có Score từ 42 trở lên."):
        assert row_comparison(prompt, ["Score"]) == dict(column="Score", operator="gte", value="42")


def test_specific_formula_explanations_allow_a_read():
    for text in ("explain the formula in b3.", "giải thích công thức ở ô c5 trên trang kho."):
        assert action_text(text)
    for text in ("explain how to add a formula in c5.", "giải thích công thức.", "explain the formula in a4. never mind."):
        assert not action_text(text)
