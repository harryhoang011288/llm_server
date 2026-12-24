"""Test selection and argument binding together, including near-miss instructions."""
from types import SimpleNamespace

import pytest

from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_intent import action_text, cell_edit
from llmserver.office_mcp import operations
from llmserver.office_plan import slide_count
from llmserver.tool_routing import _latest


def plan(prompt, *names):
    files = [{"name": name, "id": f"ownedId{i}"} for i, name in enumerate(names)]
    return OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), files, web=True)


@pytest.mark.parametrize("template", [
    "Enter the exact phrase “{}” into cell ab21 of 'Log.xlsx'.",
    "In Log.xlsx, set cell AB21 to “{}”.",
    "Nhập nguyên văn “{}” vào ô AB21 trong Log.xlsx.",
    "Trong Log.xlsx, điền vào ô AB21 nội dung “{}”.",
])
@pytest.mark.parametrize("value", ["Old.xlsx", "Do not edit cell C5", "Tạo báo cáo và xuất PDF", "007"])
def test_cell_edit_treats_value_as_data(template, value):
    chat = plan(template.format(value), "Old.xlsx", "Log.xlsx")
    assert chat.stages == [("excel_write",)]
    _, bound = chat.spec("excel_write")
    assert bound["file_id"] == "ownedId1"
    assert bound["start_cell"] == "AB21"
    assert bound["rows"] == [[value]]


def test_cell_edit_does_not_guess_workbook_or_range():
    chat = plan("Enter 'A.xlsx' in cell B1.", "A.xlsx", "B.xlsx")
    with pytest.raises(ValueError, match="Which file"):
        chat.spec("excel_write")
    assert not cell_edit("Paste 'yes' in cell A1:B2.")
    assert not cell_edit("Set cell A1 to 'x' and cell B2 to 'y'.")


@pytest.mark.parametrize("prompt", [
    "Fill in cell D8 with the number -12.",
    "Type the number -12 into cell D8.",
    "Ghi số -12 vào ô D8.",
    "Đổi ô D8 thành số -12.",
])
def test_explicit_number_is_not_written_as_a_string(prompt):
    chat = plan(prompt, "Stock.xlsx")
    assert chat.stages == [("excel_write",)]
    _, bound = chat.spec("excel_write")
    assert (bound["start_cell"], bound["rows"]) == ("D8", [[-12]])


@pytest.mark.parametrize("prompt", [
    "Use Brand.pptx as the template for Talk.pptx.",
    "Use Brand.pptx’s theme on Talk.pptx.",
    "For Talk.pptx, apply the theme from Brand.pptx.",
    "Dùng Brand.pptx làm mẫu cho Talk.pptx.",
    "Dùng Brand.pptx để làm mẫu cho Talk.pptx.",
    "Với Talk.pptx, áp dụng mẫu từ Brand.pptx.",
])
def test_template_roles_are_independent_of_attachment_order(prompt):
    for names in [("Brand.pptx", "Talk.pptx"), ("Talk.pptx", "Brand.pptx")]:
        chat = plan(prompt, *names)
        assert chat.stages == [("ppt_apply_template",)]
        _, bound = chat.spec("ppt_apply_template")
        assert bound["template_file_id"] == f"ownedId{names.index('Brand.pptx')}"
        assert bound["file_id"] == f"ownedId{names.index('Talk.pptx')}"


@pytest.mark.parametrize("prompt", [
    "Do I need to enter 'Sent' in cell C9?",
    "Do we need a PDF copy of this Word document?",
    "Where in PowerPoint do I click to create a slide deck?",
    "I no longer want a PDF copy of this Word document.",
    "Does it make sense to enter 'Y' in cell C2?",
    "Did you put 'Sent' in cell C9?",
    "What happens when I enter 'Sent' in cell C9?",
    "We used to edit cell C9.",
    "Không gõ 'Xong' vào ô C9.",
    "Không dán 'Xong' vào ô C9.",
    "Mình đã nhập 'Xong' vào ô C9 rồi.",
    "Enter 'Sent' in cell C9 only if C8 is empty.",
    "Điền 'Xong' hoặc 'Đợi' vào ô C9.",
    "Does Talk.pptx use the template from Brand.pptx?",
    "Talk.pptx có dùng mẫu Brand.pptx không?",
    "Cụm từ 'Xong' có bị che trong PDF không?",
    "Tạm dừng việc tách PDF.",
    "I changed my mind about creating a PowerPoint.",
    "Just draft a Word memo here in chat.",
    "Viết thử một văn bản Word trong đoạn chat này.",
])
def test_inactive_request_also_disables_fallback(prompt):
    text = _latest([{"role": "user", "content": prompt}])
    assert not action_text(text)
    assert not route(text, {"pdf", "xlsx", "docx"})


@pytest.mark.parametrize("prompt, count", [
    ("Put together a four-slide presentation about 'Five slides'.", 4),
    ("Make a 6-slide PowerPoint for Monday.", 6),
    ("Làm giúp mình bản PowerPoint ba trang về Đà Nẵng.", 3),
    ("Tạo bài thuyết trình gồm tám trang về Hội An.", 8),
])
def test_deck_size_includes_cover(prompt, count):
    chat = plan(prompt)
    assert chat.stages == [("ppt_create",)]
    spec, bound = chat.spec("ppt_create")
    assert bound["expected_slide_count"] == count
    slides = spec["function"]["parameters"]["properties"]["slides"]
    assert slides["minItems"] == slides["maxItems"] == count - 1


def test_content_and_quoted_counts_do_not_constrain_total():
    assert slide_count("Create 4 content slides and a cover.") is None
    assert slide_count('Create a presentation titled "A 5-slide deck".') is None
    # The deck tool makes 2–21 slides. Other sizes are the model's best effort, not an error.
    assert slide_count("Create a one-slide presentation about tea.") is slide_count("Create 30 slides about tea.") is None


@pytest.mark.parametrize("ext, prompt, operation", [
    ("docx", "Read the attached executive briefing.", "word_read"),
    ("", "Tôi đang lưu những tệp nào?", "file_list"),
    ("csv", "Turn the attached task list into a weekly Gantt chart.", "project_timeline"),
    ("pdf", "Bản quét không chọn được chữ. Chạy OCR giúp mình.", "pdf_ocr"),
    ("pdf docx", "Read the executive summary on page 3 of this PDF.", "pdf_read"),
    ("pdf", "Trích nguyên văn trang 2 của hóa đơn PDF này.", "pdf_read"),
    ("pdf", "Trích nguyên văn nội dung trang 2 của PDF có bảng giá.", "pdf_read"),
    ("docx", "Đọc biên bản họp trong tài liệu đính kèm.", "word_read"),
    ("txt", "Pull the values for fields ‘Name’ and ‘Count’.", "office_extract_fields"),
    ("txt", "Trích ra các đầu việc từ ghi chép cuộc họp.", "extract_action_items"),
    ("pdf", "Che vĩnh viễn mọi chỗ có cụm từ ‘Khách hàng’.", "pdf_redact"),
    ("pdf docx xlsx", "Put the attached letter, sheet and invoice into one ZIP.", "office_package_files"),
    ("", "Find publicly available PDF manuals about water pumps.", "web_search_documents"),
    ("", "Check whether https://example.org/ contains this claim “In stock”.", "web_verify_claims"),
    ("", "Xem https://example.org/ có gì thay đổi.", "web_monitor_changes"),
])
def test_intent_has_priority_over_input_description(ext, prompt, operation):
    assert route(prompt.casefold(), set(ext.split())) == [(operation,)]


@pytest.mark.parametrize("prompt", [
    "Put the attached Excel workbook and PDF into a ZIP.",
    "Nén bảng tính và tệp PDF đính kèm vào một tệp ZIP.",
])
def test_zip_selects_requested_formats(prompt):
    chat = plan(prompt, "Private.docx", "Invoice.pdf", "Expenses.xlsx")
    assert chat.stages == [("office_package_files",)]
    assert chat.spec("office_package_files")[1]["file_ids"] == ["ownedId1", "ownedId2"]


def test_zip_after_edit_uses_only_the_new_copy():
    chat = plan("Put the chart on slide 2 and zip the results.", "Budget.pdf", "Sales.pptx", "Q4.png")
    assert chat.stages == [("ppt_insert_chart",), ("office_package_files",)]
    chat.results["ppt_insert_chart"] = {"file_id": "updated", "name": "New.pptx"}
    assert chat.spec("office_package_files")[1]["file_ids"] == ["updated"]


@pytest.mark.parametrize("prompt", [
    "Get the values of the Owner and Region fields from the attached note.",
    "Cho mình xin giá trị của các trường Owner và Region trong tệp đính kèm.",
])
def test_unquoted_field_pair_preserves_spelling(prompt):
    chat = plan(prompt, "List.txt")
    assert chat.stages == [("office_extract_fields",)]
    assert chat.spec("office_extract_fields")[1]["fields"] == ["Owner", "Region"]


@pytest.mark.parametrize("prompt", [
    "Extract the third table on page 6 of the PDF.",
    "Trích giúp tôi bảng thứ ba ở trang 6 của tệp PDF.",
])
def test_pdf_table_position_and_page_are_distinct(prompt):
    chat = plan(prompt, "Notes.pdf")
    assert chat.stages == [("pdf_extract_tables",)]
    _, bound = chat.spec("pdf_extract_tables")
    assert (bound["page_number"], bound["table_number"]) == (6, 3)


@pytest.mark.parametrize("prompt", [
    "Look up the latest news on 'Office templates' from the past 7 days.",
    "Tra giúp tôi tin tức về 'Office templates' trong 7 ngày qua.",
])
def test_news_parameters_preserve_topic_and_window(prompt):
    chat = plan(prompt)
    chat.store = SimpleNamespace()
    assert chat.stages == [("web_search_news",)]
    _, bound = chat.spec("web_search_news")
    assert (bound["query"], bound["days"]) == ("Office templates", 7)
