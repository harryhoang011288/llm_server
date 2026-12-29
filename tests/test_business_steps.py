"""Meeting, contract, email, payment and project requests with files as people have them, also in Vietnamese."""
from io import BytesIO
import json

from docx import Document
from openpyxl import Workbook
import pytest

from conftest import FAKE_ENGINE
from test_number_styles import Files, step
from test_office_chat import CHAT, done
from test_office_mcp import upload
from test_office_split import decide, message  # noqa: F401 (a fixture)

NOTES = ["Biên bản họp ngày 15/8/2026", "Thống nhất ngân sách 50.000.000 đồng.", "Lan sẽ gửi báo giá trước ngày 20/8.",
         "Minh phụ trách khách hàng, hạn 22/8/2026, ưu tiên: cao", "Phân công: chuẩn bị hợp đồng trước thứ Sáu",
         "Đây không phải là họp định kỳ.", "Chưa rõ ai in tài liệu.", "Tom to send the quote by 20 August."]


def word(*paragraphs):
    doc, buf = Document(), BytesIO()
    for text in paragraphs:
        doc.add_paragraph(text)
    doc.save(buf)
    return buf.getvalue()


def excel(*rows):
    book, buf = Workbook(), BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(buf)
    return buf.getvalue()


def test_vietnamese_meeting_notes():
    files = Files({"notes123.docx": word(*NOTES)})
    result, raw = step(files, "meeting_minutes", file_id="notes123.docx")
    doc = Document(BytesIO(raw))
    lines = [("# " if p.style.name.startswith("Heading") else "") + p.text for p in doc.paragraphs]
    assert lines == ["Biên bản họp", "# Nội dung trao đổi", NOTES[0], NOTES[5], "# Quyết định", NOTES[1],
                     "# Công việc", NOTES[2], NOTES[3], NOTES[4], NOTES[7], "# Vấn đề còn mở", NOTES[6]]
    _, rows = step(files, "extract_action_items", file_id="notes123.docx")
    assert [row[:4] for row in rows] == [
        ["Công việc", "Người phụ trách", "Hạn", "Ưu tiên"], [NOTES[2], "Lan", "20/8", None],
        [NOTES[3], "Minh", "22/8/2026", "cao"], ["chuẩn bị hợp đồng trước thứ Sáu", None, "thứ Sáu", None],
        [NOTES[7], "Tom", "20 August", None]]


@pytest.mark.parametrize("header", [("Công việc", "Bắt đầu", "Ngày kết thúc", "Người phụ trách"),
                                    ("Cong viec", "Tu ngay", "Den ngay", "Phu trach"), ("Task", "Start", "End", "Owner")])
def test_timeline_of_a_vietnamese_plan(header):
    files = Files({"plan1234.xlsx": excel(header, ("Thiết kế", "01/08/2026", "14/08/2026", "Lan"),
                                          ("Bàn giao", "31/08/2026", "31/08/2026", "Minh"))})
    result, rows = step(files, "project_timeline", file_id="plan1234.xlsx")
    assert [[str(v)[:10] for v in row[:5]] for row in rows[1:]] == [
        ["Thiết kế", "Lan", "2026-08-01", "2026-08-14", "14"], ["Bàn giao", "Minh", "2026-08-31", "2026-08-31", "1"]]
    assert "note" not in result


def test_timeline_picks_one_of_several_date_columns():
    plan = excel(("Task", "Start", "Due", "End (planned)", "Hoàn thành"), ("Design", "2026-08-03", "2026-08-20", "2026-08-14", "50%"))
    _, rows = step(Files({"plan1234.xlsx": plan}), "project_timeline", file_id="plan1234.xlsx")
    assert str(rows[1][3])[:10] == "2026-08-14"
    with pytest.raises(ValueError, match="The file has Việc, Ngày"):
        step(Files({"plan1234.xlsx": excel(("Việc", "Ngày"), ("a", "b"))}), "project_timeline", file_id="plan1234.xlsx")


def test_reconciling_vietnamese_tables():
    files = Files({"expense1.xlsx": excel(("Số hoá đơn", "Nhà cung cấp", "Tổng tiền (VNĐ)"), ("HD001", "ABC", "1.200.000"),
                                          ("HD002", "XYZ", "500.000"), ("HD003", "KLM", "750.000")),
                   "payment1.xlsx": excel(("Số hóa đơn", "Ngày", "Số tiền"), ("HD001", "20/08/2026", "1.200.000 ₫"),
                                          ("HD002", "21/08/2026", "450.000 ₫"))})
    _, rows = step(files, "expense_reconcile", expense_file_id="expense1.xlsx", payment_file_id="payment1.xlsx")
    assert [(row[0], row[1], row[2], row[5]) for row in rows[1:]] == [
        ("HD001", 1200000, 1200000, "Matched"), ("HD002", 500000, 450000, "Amount mismatch"),
        ("HD003", 750000, None, "Missing payment")]


def test_totals_of_a_vietnamese_table_in_a_briefing():
    files = Files({"sales123.xlsx": excel(("Tháng", "Doanh thu"), ("Tháng 1", 120), ("Tháng 2", 130))})
    raw = step(files, "executive_report", file_ids=["sales123.xlsx"])[1]
    assert "Doanh thu total — 250" in [p.text for p in Document(BytesIO(raw)).paragraphs]


@pytest.mark.parametrize("name, prompt, steps", [
    ("Thread.txt", "Tóm tắt email này", None), ("Thread.txt", "Summarize this email thread", None),
    ("Contract.docx", "Rà soát hợp đồng này giúp tôi", None), ("Contract.docx", "Check this contract for risks", None),
    ("Contract.docx", "Kiểm tra hợp đồng này có điều khoản nào bất lợi không", None),
    ("Contract.docx", "Review the contract for payment terms, penalties and obligations.", ["contract_review"]),
    ("Notes.docx", "List the action items in this file", None), ("Notes.docx", "Trích xuất đầu việc từ biên bản này", None),
    ("Notes.docx", "Extract action items to Excel", ["extract_action_items"]),
    ("Notes.docx", "Xuất đầu việc ra Excel", ["extract_action_items"]),
    ("Notes.docx", "Tạo biên bản họp từ ghi chú này", ["meeting_minutes"]),
    ("Report.docx", "Write an executive summary of this report", None),
    ("Report.docx", "Create an executive report from this document", ["executive_report"]),
    ("Thread.txt", "Summarize this email and draft a reply", ["email_summarize_thread", "email_draft"]),
])
def test_questions_about_a_whole_file_go_to_the_model(decide, name, prompt, steps):  # noqa: F811
    chat = decide(prompt, name)
    assert (chat and [group[0] for group in chat.stages]) == steps


def test_chat_makes_the_task_list_when_no_line_looks_like_a_task(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"FAKE_FUNCTIONS": json.dumps({"process_meeting": {}})})
    text = "The kitchen team is short of two people. The oven is broken."
    fid = upload(s, "Notes.txt", text.encode())
    call = {"format": "xlsx", "title": "Tasks", "content": "| Task | Owner |\n|---|---|\n| Repair the oven | Tom |"}
    ask = message(f"Extract the action items to Excel tool:make_file {json.dumps(call)}", "Notes.txt", text=text)
    _, events = s.stream(ask, **{**CHAT, "file_ids": [fid]})
    assert [f["name"] for event in done(events) for f in event.get("files", [])] == ["Tasks.xlsx"], events
