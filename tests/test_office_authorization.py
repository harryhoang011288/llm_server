"""Verify the user delegated each edit before exposing tools or binding values."""
import pytest

from llmserver import office_scope
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_intent import action_text
from llmserver.office_mcp import operations
from llmserver.office_plan import inspection_answer
from llmserver.tool_routing import _latest
from tools.office_agent import protect_fallback


def plan(text, *names):
    files = [dict(id=f"source{i}", name=name) for i, name in enumerate(names)]
    return OfficeChat.from_inputs([dict(role="user", content=text)], operations(), files, web=False)


def test_new_writers_require_an_explicit_rule():
    assert set(office_scope._EDIT_CUES) == {k for k, op in operations().items() if op.writes}
    assert not office_scope.permits_edits("please create a document", {"unknown_writer"})
    assert not office_scope.permits_edits("write a report", {"word_create", "pdf_merge"})


@pytest.mark.parametrize("notice, directive, assigned", [
    ("Draft a Word notice that the store will reopen in June.", "Then convert it to PDF.", "Jo will convert it to PDF."),
    ("Soạn thông báo Word rằng cửa hàng sẽ mở lại vào tháng sáu.", "Sau đó chuyển sang PDF.", "Mai sẽ chuyển sang PDF."),
])
def test_conversion_after_future_tense_requires_a_directive(notice, directive, assigned):
    assert plan(f"{notice} {directive}").stages == [("word_create",), ("file_convert",)]
    other = plan(f"{notice} {assigned}")
    assert not other or "file_convert" not in other.requested


@pytest.mark.parametrize("prompt", [
    "Make a fresh .xlsx file with columns Day and Cost.",
    "Lưu bảng dưới đây thành sổ tính mới tên data.xlsx.",
    "Start a new workbook with columns Item and Price.",
])
def test_explicit_new_workbook(prompt):
    assert plan(prompt).stages == [("excel_create",)]


def test_historical_period_in_a_cell_question():
    chat = plan("For yesterday's balance, how much was left according to cell C7?", "Costs.xlsx")
    assert chat.stages == [("excel_read",)]


@pytest.mark.parametrize("prompt", [
    "HR suggested using mail merge. Could you explain what it does? Leave the files closed.",
    "Leave both files unopened. Can you explain mail merge?",
    "Bên nhân sự đề xuất trộn thư. Đừng mở các tệp, giải thích giúp mình thôi.",
    "Mail merge is a useful feature.",
    "We use mail merge with a Word template.",
    "The template we use for mail merge has placeholders.",
    "Tôi thường dùng trộn thư để tạo thư mời.",
    "The plan is to merge these PDFs.",
    "I’m planning to put 7 in B2.",
    "Mình định nhập 46 vào ô C3.",
    "Trộn thư có cần cột họ tên không?",
    "Do these files support mail merge?",
    "Our HR lead is planning to run a mail merge next week.",
    "Nhân sự dự định dùng mẫu này để trộn thư.",
    "We won't draft the invitation email until tomorrow. Do you think we should mention parking?",
    "The accountant will reconcile the expenses. I just want to know what a reconciliation is.",
    "My colleague will write the report in Word tonight.",
    "Tối nay Linh sẽ tự soạn email trả lời.",
    "Linh đang soạn email, mình chỉ cần tư vấn thôi.",
    "Our CFO wants to change cell C4 to 9.",
    "Khi thuyết trình thì nên dùng thẻ ghi chú hay học thuộc?",
    "My group discussed whether to merge the PDFs.",
    "I have to update B3 to 15.",
    "Hôm qua Lan sửa ô B3 thành 15.",
    "My colleague suggested adding a slide. We haven't decided yet.",
    "Chị Mai đề xuất thêm trang chiếu. Bọn mình vẫn chưa chốt.",
])
def test_background_is_not_delegation(prompt):
    text = _latest([dict(role="user", content=prompt)])
    assert not route(text, {"docx", "pdf", "xlsx", "csv", "txt", "pptx"})
    active = action_text(text)
    assert not active or protect_fallback(active, False)


@pytest.mark.parametrize("prompt", [
    "Please run a mail merge with Letter.docx and Names.csv.",
    "Dùng mẫu Letter.docx và danh sách Names.csv để trộn thư cho từng khách.",
    "HR discussed the invitations yesterday. Mail merge this Word template with the CSV.",
])
def test_delegated_merge_uses_the_given_sources(prompt):
    chat = plan(prompt, "Letter.docx", "Names.csv")
    assert chat.stages == [("word_mail_merge",)]
    _, args = chat.spec("word_mail_merge")
    assert (args["file_id"], args["data_file_id"]) == ("source0", "source1")


@pytest.mark.parametrize("prompt", [
    "Phúc will draft the reply. Could you summarize the email thread in Order.txt?",
    "Summarize the email thread in Order.txt. Our manager will draft the reply.",
    "Anh Phúc sẽ soạn thư trả lời. Bạn tóm tắt chuỗi email trong Order.txt nhé.",
    "Tóm tắt chuỗi email trong Order.txt. Chị Mai sẽ soạn thư sau.",
])
def test_delegation_applies_only_to_the_requested_step(prompt):
    assert plan(prompt, "Order.txt").stages == [("email_summarize_thread",)]


@pytest.mark.parametrize("prompt", [
    "Please summarize the email thread and then draft a reply.",
    "Tóm tắt chuỗi email rồi soạn thư trả lời giúp tôi.",
])
def test_authorized_follow_up_is_preserved(prompt):
    assert plan(prompt, "Order.txt").stages == [("email_summarize_thread",), ("email_draft",)]


@pytest.mark.parametrize("prompt", [
    "Our accountant will update the price on Monday. What are the current values in D4:D9?",
    "Tuần sau kế toán sẽ sửa giá. Hiện giờ các ô D4:D9 có giá trị nào?",
    "Read D4:D9. My colleague will update D5 to 300.",
])
def test_future_edit_does_not_bind_a_write_or_change_the_read_range(prompt):
    chat = plan(prompt, "Stock.xlsx")
    assert chat.stages == [("excel_read",)]
    assert chat.spec("excel_read")[1]["cell_range"] == "D4:D9"


@pytest.mark.parametrize("prompt", [
    "Could you put 34 in D7 for me?",
    "Put 34 into cell D7.",
    "Nhập 34 vào D7 giúp mình nhé.",
    "Đặt D7 thành 34.",
    "Update just D7 on the Stock sheet in Parts.xlsx to 34 and save a copy.",
    "Bạn cập nhật ô D7 trên trang tính Stock của Parts.xlsx thành 34 rồi lưu một bản sao nhé.",
])
def test_bind_single_numeric_target(prompt):
    chat = plan(prompt, "Parts.xlsx")
    assert chat.stages == [("excel_write",)]
    spec, args = chat.spec("excel_write")
    assert not spec["function"]["parameters"]["properties"]
    assert (args["start_cell"], args["rows"]) == ("D7", [[34]])
    assert args["sheet"] == ("Stock" if "Stock" in prompt else "")


@pytest.mark.parametrize("prompt", [
    "How could I put 34 in D7?",
    "If the order is approved, put 34 in D7.",
    "Put 34 in D7 or E7.",
    "I will put 34 in D7.",
    "Mình sẽ nhập 34 vào D7.",
])
def test_bare_address_does_not_bypass_intent_checks(prompt):
    assert plan(prompt, "Stock.xlsx") is None


def test_column_headings_are_metadata():
    answer = inspection_answer("Please list all column headings.", [
        dict(sheet="Costs", first_30_headers=["Rate", "Paid"], columns=2)])
    assert "Rate" in answer and "Paid" in answer
