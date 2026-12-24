"""Keep display instructions, literal assignments and chat-only questions distinct."""
import pytest

from llmserver import office_cells
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations


def compile_request(prompt):
    return OfficeChat.from_inputs([dict(role="user", content=prompt)], operations(),
                                  [dict(name="Jobs.xlsx", id="file")], False)


@pytest.mark.parametrize("question, expected", [
    ("Put the readings from Jobs!A2:B3 on one line, separated by slashes.", "8 / 0 / 12 / 3"),
    ("Ghi các số đo tại Jobs!A2:B3 trên một dòng, ngăn cách bằng dấu gạch chéo.", "8 / 0 / 12 / 3"),
    ("Read A2:B3 on 'Jobs' as tab-separated lines.", "8\t0\n12\t3"),
    ("Chép lại dữ liệu Jobs!A2:B3 vào đây, ngăn cách các cột bằng phím Tab.", "8\t0\n12\t3"),
    ("Show the contents of Jobs!A2:B3, one per line.", "8\n0\n12\n3"),
])
def test_reply_instructions_are_not_a_destination(question, expected):
    chat = compile_request(question)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1] == dict(file_id="file", sheet="Jobs", cell_range="A2:B3")
    assert office_cells.formatted_rows(question, [[8, 0], [12, 3]]) == expected


@pytest.mark.parametrize("question", [
    "Which address did we enter in cell J19 on the Jobs sheet?",
    "Trên trang Jobs, ô J19 đang ghi ngày xuất hàng là ngày nào?",
    "Ở tab 'Jobs', lấy các ghi nhận trong ô J19.",
])
def test_previous_entry_is_read_only(question):
    chat = compile_request(question)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1] == dict(file_id="file", sheet="Jobs", cell_range="J19")


@pytest.mark.parametrize("question, value", [
    ("On 'Jobs', overwrite J19 with “A-012”.", "A-012"),
    ("Thay nội dung ô J19 trên trang Jobs bằng chữ “A-012”.", "A-012"),
    ("Amend the amount in Jobs!J19 to -620.", -620),
    ("Điều chỉnh số tại Jobs!J19 thành -620.", -620),
    ("Mark J19 on the Jobs sheet as ‘Ready’.", "Ready"),
    ("Assign the text “0012” to cell J19 of 'Jobs'.", "0012"),
    ("Make J19 on Jobs read 42 as a number.", 42),
])
def test_one_explicit_assignment(question, value):
    chat = compile_request(question)
    assert chat.stages == [("excel_write",)]
    schema, args = chat.spec("excel_write")
    assert not schema["function"]["parameters"]["properties"]
    assert args["sheet"] == "Jobs" and args["start_cell"] == "J19" and args["rows"] == [[value]]


@pytest.mark.parametrize("question", [
    "Is it safe to overwrite J19 with “On hold”?",
    "Suppose I changed the amount in C8. What would D8 show? A paper exercise only.",
    "I counted 9 missing entries in Num and 6 in Loc. How many did I count?",
    "Tôi đã đếm được 8 ô trống và 3 ô có số. Tổng cộng tôi tìm thấy bao nhiêu ô?",
    "No file is involved. Which is better for sending results, CSV or XLSX?",
    "Nếu tôi sửa ô H19 thành 15 thì có ảnh hưởng gì không?",
])
def test_message_alone_does_not_grant_a_read_or_write(question):
    assert compile_request(question) is None


def test_mixed_targets_do_not_become_a_reply_or_a_write():
    question = "Read B2:D2 and put the values in E3, one per line."
    assert not office_cells.lookup(question)
    with pytest.raises(ValueError, match="specify one"):
        office_cells.bindings(question, "Jobs.xlsx", True, None, {})


@pytest.mark.parametrize("question", [
    "Không điều chỉnh ô A1 thành 5 nhé.",
    "Tuyệt đối không điều chỉnh A1 thành 5.",
    "Tôi đã điều chỉnh A1 thành 5.",
    "Tôi được yêu cầu điều chỉnh A1 thành 5.",
    "Mình đang điều chỉnh ô A1 thành 5.",
    "Sếp yêu cầu điều chỉnh ô A1 thành 5.",
    "I did overwrite A1 with 5.",
    "I told them to mark A1 as 'done'.",
    "My boss wants me to mark A1 as 'done'.",
    "My colleagues want to mark A1 as 'done'.",
    "My notes say to mark A1 as 'done'.",
    "Apparently someone did overwrite A1 with 5.",
    "I have yet to overwrite A1 with 5.",
    "Don't overwrite A1 with 5.",
])
def test_reported_or_refused_assignment_does_not_run(question):
    assert compile_request(question) is None


@pytest.mark.parametrize("question", [
    "I did overwrite A1 with 5. Now read B2.",
    "Tôi đã điều chỉnh ô A1 thành 5. Hãy đọc B2.",
])
def test_report_does_not_hide_a_followup_lookup(question):
    chat = compile_request(question)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "B2"


@pytest.mark.parametrize("question", [
    'Mark A1 as "done". Wait, "open".',
    'Set A1 to "A" + "B".',
    'Ghi đè ô A1 bằng "xong", à "chưa".',
    'Ghi đè ô A1 bằng "xong", à "Jobs.xlsx".',
])
def test_multiple_values_need_clarification(question):
    with pytest.raises(ValueError, match="specify one"):
        compile_request(question).spec("excel_write")


@pytest.mark.parametrize("question", [
    'Set Jobs!A1 to say "Data.xlsx".',
    'Set Jobs!A1="Data.xlsx".',
    'Set A1 on Jobs to say exactly "Data.xlsx".',
    'Đặt A1 trên Jobs thành chữ "Data.xlsx".',
    'Đặt ô A1 trên trang Jobs thành đúng câu “Data.xlsx”.',
])
def test_qualified_value_cannot_choose_the_attachment(question):
    def plan(prompt):
        files = [dict(name="Data.xlsx", id="data"), dict(name="Backup.xlsx", id="backup")]
        return OfficeChat.from_inputs([dict(role="user", content=prompt)], operations(), files, False)

    with pytest.raises(ValueError, match="Which file"):
        plan(question).spec("excel_write")
    _, args = plan('In "Backup.xlsx", ' + question).spec("excel_write")
    assert (args["file_id"], args["sheet"], args["rows"]) == ("backup", "Jobs", [["Data.xlsx"]])


@pytest.mark.parametrize("question,sheet,address", [
    ("Xem giúp mình. Trang Delivery ghi ngày nào ở ô J16 vậy?", "Delivery", "J16"),
    ("Ô A13 ở trang Vendors trong bảng tính ghi V-018 hay V-081 nhỉ?", "Vendors", "A13"),
    ("Paste H15:H17 from the Handover sheet here, one cell per line.", "Handover", "H15:H17"),
])
def test_read_an_entry_with_a_worksheet_context(question, sheet, address):
    chat = compile_request(question)
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1] == dict(file_id="file", sheet=sheet, cell_range=address)


def test_entering_a_value_in_an_existing_workbook_is_an_update():
    chat = compile_request("Make Linh the team lead by entering “Linh” in B16 on the Teams worksheet.")
    assert chat.stages == [("excel_write",)]
    _, args = chat.spec("excel_write")
    assert (args["sheet"], args["start_cell"], args["rows"]) == ("Teams", "B16", [["Linh"]])
