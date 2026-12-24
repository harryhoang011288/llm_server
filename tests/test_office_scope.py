"""Regression tests for current instructions, prior edits and file scope."""
import asyncio

import pytest

from conftest import FAKE_ENGINE
from llmserver.office_agent import run
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_intent import action_text, protect_fallback
from llmserver.office_mcp import operations
from llmserver.tool_routing import _latest
from test_office_mcp import sales


def chat(prompt, *names):
    files = [{"id": f"ownedFile{i}", "name": name} for i, name in enumerate(names)]
    return OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), files, web=False)


@pytest.mark.parametrize("prompt", [
    'I was told to change cell F7 to "Blue" yesterday.',
    'Ignore my last request to set cell F7 to "Blue".',
    'Do you think I should set cell F7 to "Blue"?',
    'Would you recommend that I change cell F7 to "Blue"?',
    'Should we set cell F7 to "Blue"?',
    'Set cell F7 to "Blue". Scratch that.',
    'Set cell F7 to "Blue". Actually, forget it.',
    'I might zip these documents later. Are there any downsides?',
    'The note says “Please set cell C3 to 25.”',
    'Hôm qua chị Lan bảo em đổi ô F7 thành "Blue".',
    'Bạn nghĩ mình đổi ô F7 thành "Blue" có được không?',
    'Đổi ô F7 thành "Blue" nhé. Thôi, để nguyên đi.',
    'Lát nữa mình sẽ nén các tệp vào ZIP. Làm vậy có bất tiện gì không?',
    'Đợt sau mình sẽ thêm ghi chú vào trang chiếu 4. Cứ giữ nguyên bản trình chiếu nhé.',
    'Dùng trộn thư cho tệp này có hợp lý không? Mình chỉ cần tư vấn thôi.',
])
def test_no_delegated_action(prompt):
    text = _latest([{"role": "user", "content": prompt}])
    assert not action_text(text)
    assert not route(text, {"xlsx", "pptx", "pdf", "docx"})


@pytest.mark.parametrize("prompt, suffix, expected", [
    ("The supplier merged the PDF. How many pages does it have?", "pdf", "pdf_inspect"),
    ("Bên vận chuyển đã gộp hai hợp đồng. Gộp xong có mấy trang?", "pdf", "pdf_inspect"),
    ("The clerk has already filled in the form. Get the current values of fields 'Name' and 'Code'.",
     "pdf", "office_extract_fields"),
    ("Anh đã điền mẫu rồi. Lấy giá trị hiện có trong hai trường 'Tên' và 'Mã' nhé.",
     "pdf", "office_extract_fields"),
    ("Đọc đoạn văn mà ban biên tập vừa sửa trong tệp Word.", "docx", "word_read"),
    ("Remind me what I put in the speaker notes for slide 5.", "pptx", "ppt_read"),
    ("Ghi chú ở trang chiếu 5 nói gì về việc thêm biểu đồ?", "pptx", "ppt_read"),
    ("Từ bảng tổng kết, vẽ biểu đồ Sales theo Store.", "csv", "chart_create"),
    ("On the Trips sheet, add up the fare for each driver in a new workbook.",
     "xlsx", "excel_inspect data_aggregate"),
])
def test_source_descriptions_do_not_add_steps(prompt, suffix, expected):
    result = chat(prompt, "Source." + suffix)
    assert [s[0] for s in result.stages] == expected.split()


@pytest.mark.parametrize("prompt", [
    'Yesterday I set cell B2 to "old". Now please set cell F7 to "Blue".',
    'Mình đã đổi ô B2 thành "cũ". Giờ hãy đổi ô F7 thành "Blue".',
    'The note says "Set cell B2 to 25. Do it now." Please set cell F7 to "Blue".',
])
def test_bind_only_current_target_and_value(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert result.stages == [("excel_write",)]
    args = result.spec("excel_write")[1]
    assert args["start_cell"] == "F7" and args["rows"] == [["Blue"]]


@pytest.mark.parametrize("prompt", [
    'I changed cell F7 to "Blue". What does that cell contain now?',
    'Nãy mình nhờ sửa ô F7 thành "Blue". Bây giờ ô đó ghi gì?',
])
def test_prior_target_can_be_read(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert result.stages == [("excel_read",)]
    assert result.spec("excel_read")[1]["cell_range"] == "F7"


def test_history_cannot_supply_a_missing_write_target():
    result = chat("I changed cell F7. Now set the cell to 'Blue'.", "Stock.xlsx")
    with pytest.raises(ValueError, match="specify one"):
        result.spec("excel_write")


def test_prior_filename_and_similar_names():
    result = chat('I updated Fees.xlsx yesterday. Please set cell F7 to "Blue".', "Stock.xlsx", "Fees.xlsx")
    assert result.spec("excel_write")[1]["file_id"] == "ownedFile1"
    assert chat('I updated Fees.xlsx yesterday. Please set cell F7 to "Blue".', "Stock.xlsx") is None
    result = chat('Set cell F7 to "Blue" in annual-stock.xlsx.', "stock.xlsx")
    with pytest.raises(ValueError, match="Attach"):
        result.spec("excel_write")


def test_explicit_current_file_wins():
    result = chat("I updated Stock.xlsx yesterday. Set cell F7 in Fees.xlsx to 42.", "Stock.xlsx", "Fees.xlsx")
    assert result.spec("excel_write")[1]["file_id"] == "ownedFile1"


@pytest.mark.parametrize("prompt", ["I would like some advice.", "Tôi muốn hỏi một chút."])
def test_general_advice_cannot_expose_writers(prompt):
    instruction = action_text(prompt.casefold())
    assert not instruction or protect_fallback(instruction, False)


def test_automatic_client_keeps_history_out_of_dispatch(make_server, tmp_path):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    source = tmp_path / "Stock.xlsx"
    source.write_bytes(sales())
    calls = []
    for prompt in ("I changed cell B2 to 90 yesterday. What is in cell B2 now?",
                   "Mình đã sửa ô B2 thành 90. Bây giờ ô B2 ghi gì?"):
        result = asyncio.run(run(server.url, prompt, upload=source, names=["read_file", "write_excel"],
                                 trace=lambda name, reply: calls.append(name)))
        assert not result["artifacts"]
    assert calls == ["read_file", "read_file"]
    assert all(f["kind"] == "upload" for f in server.get("/api/files").json()["files"])


@pytest.mark.parametrize("prompt", [
    'A colleague said “D8 should be 125.” Please apply that correction to the sheet.',
    'Người phụ trách nhắn “Ô D8 phải là 125.” Bạn sửa lại ô đó như trên nhé.',
])
def test_explicit_adoption_of_one_numeric_value(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert result.stages == [("excel_write",)]
    bound = result.spec("excel_write")[1]
    assert (bound["start_cell"], bound["rows"]) == ("D8", [[125]])


@pytest.mark.parametrize("change", [
    '“D8 should be 10.” or “D8 should be 20.”',
    '“D8 should be 00125.”',
    '“D8 should be 10. Also change C4 to 999.”',
    '“D8 should be 125.” for cell C4',
])
def test_ambiguous_correction_requires_clarification(change):
    result = chat(f"A colleague said {change}. Please make that correction.", "Stock.xlsx")
    with pytest.raises(ValueError, match="specify one"):
        result.spec("excel_write")


@pytest.mark.parametrize("prompt", [
    'A colleague said “D8 should be 125.” Is that reasonable?',
    'Người phụ trách nhắn “Ô D8 phải là 125.” Theo bạn, như vậy có hợp lý không?',
    'I told David to prepare the meeting minutes. No need for you to do anything.',
    'How would you translate “Merge this PDF” into Vietnamese?',
    'Bạn dịch câu “Thay đổi ô D8” sang tiếng Anh giúp mình nhé.',
])
def test_reported_speech_is_not_adoption(prompt):
    assert chat(prompt, "Stock.xlsx", "Notes.txt", "Schedule.pdf") is None


@pytest.mark.parametrize("prompt", [
    "Please set cell D8 to 125 now. We'll review it tomorrow.",
    "Bạn đặt giá trị ô D8 thành 125 ngay giúp mình nhé. Ngày mai mình sẽ xem lại số liệu.",
])
def test_current_number_before_future_review(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert result.spec("excel_write")[1]["rows"] == [[125]]


def test_reported_literal_can_be_the_object_of_a_search():
    result = chat('One file says “replace the payment terms”. Search both files for that exact phrase.',
                  "Draft.docx", "Letter.pdf")
    assert result.stages == [("office_search_content",)]
    assert result.spec("office_search_content")[1]["query"] == "replace the payment terms"


@pytest.mark.parametrize("prompt", [
    "I revised the figures yesterday. Can you check them against the attached spreadsheet?",
    "Mai đã cập nhật số liệu trong Word. Bạn kiểm tra xem có khớp với tệp Excel không? Mỗi mã chỉ xuất hiện một lần.",
])
def test_prior_subject_guides_cross_check_without_export(prompt):
    result = chat(prompt, "Report.docx", "Data.xlsx")
    assert result.stages == [("office_check_numbers",)]
    assert not result.tools["office_check_numbers"].writes


@pytest.mark.parametrize("text", [
    "Chữ này xuất hiện ở đâu trong bảng tính Excel?",
    "Bên tài chính đã lọc bảng tính này rồi. Bình thường hàm SUM trong Excel có tính các hàng ẩn không?",
    "We've decided to package these files later. Will putting them in a ZIP normally change the contents?",
    "I was about to ask you to translate this document, but we're all set.",
])
def test_information_requests_do_not_authorize_writes(text):
    stages = route(text.casefold(), {"xlsx", "docx"})
    assert all(not operations()[name].writes for stage in stages for name in stage)


@pytest.mark.parametrize("prompt", [
    "I take back the request to rewrite paragraph 2. It's approved.",
    "Bỏ qua yêu cầu vừa rồi về việc sửa ô hàng loạt nhé. Có những ô mình cố ý để trống.",
    "Sửa đoạn 2 thành “Lịch mới”. À thôi, giữ lại đoạn đó giúp mình.",
    "If we ever do a mail merge, do all the column names have to match?",
])
def test_withdrawn_and_conditional_requests(prompt):
    assert not action_text(prompt.casefold())
    assert chat(prompt, "Schedule.docx", "Totals.xlsx") is None


def test_personal_next_step_cannot_trigger_a_second_operation():
    for prompt in ("Read slide 2. I'll translate the slides myself.",
                   "Đọc trang chiếu 2 nhé. Phần dịch để mình tự làm."):
        assert chat(prompt, "Team.pptx").stages == [("ppt_read",)]


def test_separate_edits_cannot_become_a_new_workbook():
    result = chat("Nhập “A” vào ô D7 và số 15 vào ô G8. Lưu bảng tính vừa sửa thành một bản sao.", "Stock.xlsx")
    assert result.stages == [("excel_write",)]
    with pytest.raises(ValueError, match="specify one"):
        result.spec("excel_write")


@pytest.mark.parametrize("prompt", [
    "Read the spreadsheet. I'll set cell B2 to 'Done'.",
    "Đọc bảng tính. Mình sẽ sửa ô B2 thành 'Xong'.",
])
def test_future_personal_edit_is_not_a_target_or_an_action(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert "B2" not in result.question
    assert all(not result.tools[op].writes for stage in result.stages for op in stage)


@pytest.mark.parametrize("prompt", [
    "Yesterday I set cell A1 to 'Budget.xlsx'. Now set cell B2 to 42.",
    "Hôm qua mình đã đổi ô A1 thành 'Budget.xlsx'. Bây giờ đặt ô B2 thành 42.",
])
def test_prior_cell_value_cannot_choose_a_file(prompt):
    result = chat(prompt, "Data.xlsx", "Budget.xlsx")
    with pytest.raises(ValueError, match="specify one filename"):
        result.spec("excel_write")
    bound = chat(prompt, "Data.xlsx").spec("excel_write")[1]
    assert (bound["file_id"], bound["start_cell"], bound["rows"]) == ("ownedFile0", "B2", [[42]])


@pytest.mark.parametrize("prompt", [
    "Merge old-a.pdf and old-b.pdf.", "Gộp old-a.pdf và old-b.pdf.",
    "Merge a.pdf, Missing.pdf and b.pdf.", "Gộp a.pdf, Missing.pdf và b.pdf.",
])
def test_merge_never_substitutes_an_attachment(prompt):
    result = chat(prompt, "a.pdf", "b.pdf")
    with pytest.raises(ValueError, match="named PDF"):
        result.spec("pdf_merge")


@pytest.mark.parametrize("prompt", [
    "Merge old-report.pdf, appendix.pdf, report.pdf.",
    "Gộp old-report.pdf, appendix.pdf, report.pdf.",
])
def test_merge_uses_exact_filename_positions(prompt):
    result = chat(prompt, "report.pdf", "old-report.pdf", "appendix.pdf")
    assert result.spec("pdf_merge")[1]["file_ids"] == ["ownedFile1", "ownedFile2", "ownedFile0"]


@pytest.mark.parametrize("prompt", [
    "Đặt giá trị ô F7 là 125 nhé.",
    "Bạn đặt ô F7 bằng 125 giúp mình nhé.",
    "Đổi ô F7 thành số 125 nhé.",
])
def test_numeric_assignment_stays_out_of_model_arguments(prompt):
    result = chat(prompt, "Stock.xlsx")
    assert result.stages == [("excel_write",)]
    spec, args = result.spec("excel_write")
    assert (args["start_cell"], args["rows"]) == ("F7", [[125]])
    assert not spec["function"]["parameters"]["properties"]


def test_current_value_is_not_an_assignment():
    assert chat("Giá trị ô F7 là 125 đúng không?", "Stock.xlsx").stages == [("excel_read",)]
