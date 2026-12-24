"""Regressions for English and Vietnamese intent selection in automatic chat."""
import unicodedata

import pytest

from llmserver.office_chat import OfficeChat
from llmserver.office_inputs import ranking_constraints
from llmserver.office_route import route
from llmserver.office_mcp import operations
from llmserver.planning import PlanOptions
from llmserver.tool_routing import _latest
from llmserver.verification import AnswerCheck


@pytest.mark.parametrize("ext, expected, english, vietnamese", [
    ("xlsx", "", "Please don't update cell C7 yet.", "Chưa được đổi ô C7 thành 100."),
    ("pdf", "", "Hold off on splitting the PDF.", "Khoan tách tệp PDF."),
    ("pdf", "", "Postpone merging these PDFs until tomorrow.", "Để mai hẵng gộp hai tệp PDF."),
    ("pdf", "", "Cancel the request to split this PDF.", "Mình rút lại yêu cầu tách tệp PDF."),
    ("pdf", "", "I'm not ready to merge PDFs.", "Mình chưa sẵn sàng gộp tệp PDF."),
    ("txt", "", "Wait for approval before drafting minutes.", "Chờ tôi duyệt rồi mới lập biên bản."),
    ("docx", "", "Avoid editing paragraph 2.", "Không sửa đoạn 2."),
    ("pptx", "", "Never translate this presentation.", "Đừng dịch bài thuyết trình này."),
    ("pptx", "", "I wouldn't add speaker notes to slide 2.", "Không đặt ghi chú vào trang chiếu số 2."),
    ("pptx", "", "What steps should I follow to apply a template?", "Áp dụng mẫu thì cần làm những bước nào?"),
    ("docx", "", "What if I save this Word document as a PDF?", "Nếu mình xuất tài liệu này thành PDF thì sao?"),
    ("xlsx", "", "What does 'sort by revenue' mean?", "“Sắp xếp theo doanh thu” nghĩa là gì?"),
    ("xlsx", "", "Explain the phrase \x60create a chart\x60.", "Giải thích cụm từ “tạo biểu đồ”."),
    ("docx", "", "Which menu lets me add comments?", "Thêm nhận xét trong Word bằng menu nào?"),
    ("pdf", "", "What is a PDF merge?", "Gộp PDF là gì?"),
    ("pdf", "", "Why does a PDF need OCR?", "Tại sao phải dùng OCR trong PDF?"),
    ("pdf", "", "Where do I click to extract a table?", "Phải nhấn vào đâu để trích xuất bảng?"),
    ("pdf", "pdf_inspect", "How many pages are in this manual?", "Tài liệu hướng dẫn này có bao nhiêu trang?"),
    ("xlsx", "excel_inspect", "What are the worksheet headers?", "Tiêu đề các cột trong trang tính này là gì?"),
    ("xlsx", "excel_write", "Can you change cell B2 to 40?", "Bạn có thể cập nhật ô B2 thành 40 không?"),
    ("pdf", "pdf_read", "Read page 2 titled “Create slides”.", "Đọc trang 2 có tiêu đề “Tạo bản trình chiếu”."),
    ("pdf", "pdf_read", "Read “Split.pdf”.", "Đọc “Tách.pdf”."),
    ("pdf", "pdf_read", "Read page 4 of Split.pdf.", "Trang 4 của PDF này viết gì?"),
    ("docx", "word_read", "Read Draft.docx.", "Đọc Draft.docx."),
    ("docx", "file_convert", "Save this Word document as a PDF.", "Lưu tài liệu này thành PDF."),
    ("pptx", "ppt_create", "Make a slide deck on the difference between A and B.", "Tạo bản trình chiếu về A và B."),
    ("txt", "office_extract_fields", "Pull out the fields 'Name' and 'Phone'.", "Trích xuất các trường “Tên” và “SĐT”."),
    ("csv", "data_profile", "Count the missing values.", "Đếm số giá trị thiếu ở từng cột."),
    ("tsv", "data_profile", "How many values are missing?", "Có bao nhiêu ô bị bỏ trống?"),
    ("txt", "file_read_text", "Let me see Notes.txt.", "Cho tôi xem Notes.txt."),
    ("docx", "office_search_content", "Where does “hi” appear in this contract?", "“Chào” xuất hiện ở đâu trong hợp đồng?"),
    ("xlsx", "data_profile", "Show the missing data.", "Đếm xem mỗi cột có bao nhiêu ô bị thiếu dữ liệu."),
    ("", "file_search", "Show files whose names contain “May”.", "Tìm các tệp đã lưu có chữ “May” trong tên."),
    ("", "web_extract_table", "Save the table from https://a.test", "Lưu bảng tại https://a.test vào bảng tính."),
    ("", "web_monitor_changes", "Has https://a.test changed?", "Kiểm tra xem https://a.test có thay đổi không?"),
])
def test_bilingual_routing(ext, expected, english, vietnamese):
    for prompt in (english, unicodedata.normalize("NFD", vietnamese)):
        text = _latest([{"role": "user", "content": prompt}])
        assert [group[0] for group in route(text, set(ext.split()))] == expected.split(), prompt


@pytest.mark.parametrize("ext, prompt, operation, values", [
    ("docx", "Replace 'Do not edit' with 'Done'.", "word_find_replace",
     {"find": "Do not edit", "replacement": "Done"}),
    ("docx", "In ‘Test.docx’, replace “June” with “July”.", "word_find_replace",
     {"find": "June", "replacement": "July"}),
    ("docx", "Replace “Test.docx” with “Final.docx”.", "word_find_replace",
     {"find": "Test.docx", "replacement": "Final.docx"}),
    ("docx", "Thay cụm từ “Tháng 9” bằng “Tháng 10”.", "word_find_replace",
     {"find": "Tháng 9", "replacement": "Tháng 10"}),
    ("docx", "Add a comment to paragraph 1 saying “Review paragraph 3”.", "word_add_comments",
     {"paragraph": 1, "comment": "Review paragraph 3"}),
    ("pptx", "Đặt ghi chú vào trang chiếu số 2 “Xem trang chiếu 5”.", "ppt_speaker_notes",
     {"slide": 2, "notes": "Xem trang chiếu 5"}),
    ("xlsx", "Set cell B3 to “Do not change cell C4”.", "excel_write",
     {"start_cell": "B3", "rows": [["Do not change cell C4"]]}),
    ("xlsx", "Put “Do not ship” into cell B3.", "excel_write",
     {"start_cell": "B3", "rows": [["Do not ship"]]}),
    ("xlsx", "Điền “Khoan gửi hàng” vào ô B3.", "excel_write",
     {"start_cell": "B3", "rows": [["Khoan gửi hàng"]]}),
    ("pdf", "Read “Create a chart on page 3” on page 2.", "pdf_read", {"page_number": 2}),
    ("txt", "Tìm các tệp đã lưu có chữ “Mai” trong tên.", "file_search", {"query": "Mai"}),
])
def test_quoted_arguments(ext, prompt, operation, values):
    chat = OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(),
                                  [{"id": "ownedId1", "name": "Test." + ext}], web=False)
    assert [stage[0] for stage in chat.stages] == [operation]
    _, bound = chat.spec(operation)
    assert all(bound[k] == v for k, v in values.items())


def test_file_scope_alone_does_not_select_an_unrelated_attachment():
    assert not route("merge first.xlsx and second.xlsx", {"pdf"})
    assert not route("read missing.xlsx", {"docx"})
    assert not route("đọc ‘missing.xlsx’", {"docx"})
    assert route('merge "one.pdf" and "two.pdf"', {"pdf"}) == [("pdf_merge",)]


def test_bilingual_ranking_questions():
    for prompt in ("Which five branches have the highest total sales in the CSV?",
                   "Trong tệp CSV, năm chi nhánh nào có tổng doanh thu cao nhất?"):
        assert route(prompt.casefold(), {"csv"}) == [("data_aggregate",)]
        assert ranking_constraints(prompt) == {"operation": "sum", "limit": 5, "order": "desc"}
    assert "limit" not in ranking_constraints("Năm 2025 nhóm nào có tổng chi phí thấp nhất?")


@pytest.mark.parametrize("prompt, requested", [
    ("Do not create an Excel file.", False),
    ("Đừng tạo bản trình chiếu PowerPoint.", False),
    ("Explain “make a Word document”.", False),
    ("Create an Excel file.", True),
    ("Tạo bản trình chiếu PowerPoint.", True),
])
def test_implicit_plan_and_verification_agree(prompt, requested):
    steps = PlanOptions("standard").normalize([], {"make_file"}, prompt)
    assert any(step.startswith("[make_file]") for step in steps) == requested
    assert any("No generated" in note for note in AnswerCheck(prompt, False).report()) == requested
