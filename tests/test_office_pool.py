"""Bilingual Office routing, privacy and recovery gates, independent of generation quality."""
import asyncio
import json
from threading import Event

import pytest
from openpyxl import load_workbook

from llmserver.office_chat import OfficeChat
from llmserver.office_route import local_scope, route
from llmserver.office_mcp import catalog, operations
from llmserver.office_pool import AREAS, FAMILIES, PUBLIC
from llmserver.tool_registry import ToolRegistry
from test_office_mcp import NAMES, connect, download, sales, upload


# Two independent phrasings per intent. Assert the operation as well as the tool family.
SINGLE = [
    ("file_list", "", "List my files", "Liệt kê các tệp"),
    ("file_info", "pptx", "How many slides are here?", "Có bao nhiêu trang chiếu?"),
    ("word_read", "docx", "Read this Word document", "Đọc tài liệu này"),
    ("office_search_content", "docx", 'Search for "renewal" in Contract.docx', 'Tìm "gia hạn" trong tài liệu này'),
    ("office_extract_fields", "txt", "Extract the fields from the memo", "Trích xuất trường từ văn bản"),
    ("file_convert", "docx", "Convert this document to PDF", "Chuyển tài liệu sang PDF"),
    ("office_package_files", "txt", "Zip my files", "Nén các tệp"),
    ("excel_create", "", "Build an Excel workbook", "Tạo bảng tính Excel"),
    ("data_filter", "csv", "Filter the rows above 20", "Lọc doanh thu trên 20"),
    ("data_profile", "xlsx", "Profile missing values", "Kiểm tra dữ liệu thiếu"),
    ("chart_create", "csv", "Plot a chart of sales", "Vẽ biểu đồ doanh thu"),
    ("word_create", "", "Draft a Word report", "Tạo báo cáo Word"),
    ("word_edit", "docx", "Edit paragraph 2", "Sửa đoạn 2"),
    ("word_apply_template", "docx", "Fill this Word template", "Điền biểu mẫu"),
    ("word_compare", "docx", "Compare these documents", "So sánh hai tài liệu"),
    ("contract_review", "txt", "Review this contract", "Rà soát hợp đồng"),
    ("document_translate", "docx", "Translate into French", "Dịch sang tiếng Pháp"),
    ("pdf_merge", "pdf", "Combine these PDFs", "Ghép các tệp PDF"),
    ("pdf_extract_tables", "pdf", "Extract the PDF table", "Trích xuất bảng trong PDF"),
    ("pdf_fill_form", "pdf", "Complete this PDF form", "Điền biểu mẫu PDF"),
    ("pdf_redact", "pdf", 'Redact "secret"', 'Che thông tin "mật"'),
    ("ppt_create", "", "Build a slide deck", "Tạo bản trình chiếu"),
    ("ppt_speaker_notes", "pptx", "Write speaker notes", "Thêm ghi chú cho trang chiếu"),
    ("ppt_apply_template", "pptx", "Apply this template", "Áp dụng mẫu này"),
    ("web_research", "", 'Research "wind power"', 'Nghiên cứu "năng lượng gió"'),
    ("web_extract_data", "", 'Extract "Cost" fields from https://a.test', 'Trích xuất trường "Giá" từ https://a.test'),
    ("web_verify_claims", "", 'Verify "X" against https://a.test', 'Xác minh "X" với https://a.test'),
    ("web_extract_table", "", "Export table 1 at https://a.test", "Xuất bảng tại https://a.test"),
    ("web_monitor_changes", "", "Monitor https://a.test", "Theo dõi https://a.test"),
    ("meeting_minutes", "txt", "Make meeting minutes", "Lập biên bản cuộc họp"),
    ("email_draft", "", "Draft an email without sending it.", "Soạn thư điện tử"),
    ("email_summarize_thread", "txt", "Summarize this email thread without sending anything.", "Tóm tắt thư điện tử"),
    ("invoice_extract", "pdf", "Extract invoices", "Trích xuất hóa đơn"),
    ("expense_reconcile", "csv", "Reconcile the expenses", "Đối chiếu chi phí"),
    ("project_timeline", "csv", "Make a project timeline", "Tạo tiến độ dự án"),
]
MULTI = [
    ("excel_inspect data_aggregate", "xlsx", "Filter Sales.xlsx to Revenue over 1000 and rank departments by total Revenue.",
     "Lọc Revenue trên 1000 và xếp hạng theo tổng Revenue"),
    ("data_aggregate chart_create word_create file_convert", "csv",
     "Rank by total, plot a chart and write a Word and PDF report", "Xếp hạng theo tổng, tạo biểu đồ, báo cáo Word và PDF"),
    ("data_filter chart_create", "csv", "Filter rows and create a chart", "Lọc và tạo biểu đồ"),
    ("word_create file_convert", "", "Write a Word report with a PDF copy", "Tạo báo cáo Word và PDF"),
    ("data_profile excel_create", "xlsx", "Profile missing values and export to Excel", "Xuất dữ liệu thiếu ra Excel"),
    ("word_edit word_add_comments", "docx", "Rewrite paragraph 1 then add a comment", "Sửa đoạn 1 và thêm nhận xét"),
    ("word_find_replace file_convert", "docx", 'Replace "A" with "B" then export PDF', 'Thay thế "A" bằng "B" và xuất PDF'),
    ("pdf_extract_tables chart_create", "pdf", "Extract a table from this PDF and create a bar chart.",
     "Trích xuất bảng từ PDF và vẽ biểu đồ"),
    ("pdf_ocr office_extract_fields", "pdf", "OCR this scan and extract fields", "Nhận dạng và trích xuất trường"),
    ("ppt_edit_slide ppt_speaker_notes", "pptx", "Rename the title and add speaker notes", "Đổi tiêu đề và thêm ghi chú"),
    ("chart_create ppt_insert_chart", "csv pptx", "Create a chart and insert it into slide 1",
     "Tạo biểu đồ và chèn vào trang chiếu 1"),
    ("document_translate ppt_speaker_notes", "pptx", "Translate my presentation to French and add speaker notes.",
     "Dịch sang tiếng Anh và thêm ghi chú"),
    ("web_research ppt_create", "", 'Research "renewable energy" and create a PowerPoint presentation.',
     'Nghiên cứu "điện gió" và tạo bản trình chiếu'),
    ("web_search_news web_save_sources", "", "Find news and save the sources", "Tìm tin tức và lưu nguồn"),
    ("web_research executive_report", "", "Research solar power and write an executive report",
     "Nghiên cứu điện mặt trời và tạo báo cáo điều hành"),
    ("meeting_minutes extract_action_items", "txt", "Create meeting minutes and list action items",
     "Lập biên bản và liệt kê đầu việc"),
    ("email_summarize_thread email_draft", "txt", "Summarize this email and draft a reply",
     "Tóm tắt và soạn thư điện tử"),
    ("invoice_extract expense_reconcile", "csv pdf", "Extract invoices and reconcile payments",
     "Trích xuất hóa đơn và đối chiếu thanh toán"),
    ("office_check_document contract_review", "docx", "Check this contract for missing sections and payment terms",
     "Kiểm tra hợp đồng và đề mục"),
    ("document_translate file_convert", "docx", "Translate to French and export to PDF", "Dịch sang tiếng Pháp và xuất PDF"),
]
AMBIGUOUS = [
    ("file_search", "docx", "Find files containing renewal"),
    ("office_search_content", "docx", 'Find "renewal" in this Word document.'),
    ("office_search_content", "txt", 'Find "news" within these files'),
    ("web_search_documents", "", "Find public PDF manuals on storage"),
    ("web_search_advanced", "", "Search the web for jobs on domain example.org"),
    ("pdf_inspect", "pdf", "How many pages in the latest PDF?"),
    ("pdf_read", "pdf", "Read page 1 of this PDF"),
    ("pdf_ocr", "pdf", "Read the scanned PDF"),
    ("pdf_split", "pdf", "Extract pages 2 and 5"),
    ("excel_read", "xlsx", "Display cells A1:B4"),
    ("excel_inspect", "xlsx", "Show the workbook headers"),
    ("excel_write", "xlsx", "Change cell B2"),
    ("ppt_read", "pptx", "Show speaker notes on slide 2"),
    ("ppt_insert_chart", "pptx png", "Insert this chart on slide 2"),
    ("word_mail_merge", "csv docx", "Make personalized letters"),
    ("word_find_replace", "docx", 'Replace "add comments" with "read only"'),
    ("word_add_comments", "docx", 'Leave a comment "replace the heading"'),
    ("office_check_numbers", "txt csv", "Check report figures against Sales.csv"),
    ("office_check_document", "docx", "Check all headings and placeholders"),
    ("word_read", "docx", "Read the meeting minutes in this document"),
    ("executive_report", "csv", "Create a management briefing"),
    ("extract_action_items", "txt", "List action items"),
    ("web_compare_sources", "", 'Compare "Price" on https://a.test and https://b.test'),
    ("web_save_sources", "", "Save sources from https://a.test"),
    ("file_info", "docx", "Check file size"),
]
NO_TOOL = [
    "How do I make a report?", "What is a Word template?", "How can I edit a PDF?", "Don't redact this PDF",
    "Explain how to merge PDFs", "Never update the spreadsheet", "Write a 100 word introduction", "Hello",
    "What is 2 + 2?", "What are the top five restaurants?", "Describe how to apply a template",
    "Give me a short poem", "What is a pivot table?", "Explain how to make a chart",
    "How should I draft an email?", "Hướng dẫn tạo bảng tính", "Làm sao để gộp PDF?",
    "Không cần tạo báo cáo Word", "Cách tạo biểu đồ", "Chào bạn",
]


def stages(prompt, extensions):
    return [group[0] for group in route(prompt.casefold(), set(extensions.split()))]


def test_routing_corpus():
    assert len(SINGLE) == 35 and {PUBLIC[op] for op, *_ in SINGLE} == NAMES
    assert stages("Sort the table by Revenue descending", "xlsx") == ["data_filter"]
    assert len(MULTI) == 20 and len(AMBIGUOUS) == 25 and len(NO_TOOL) == 20
    cases = [(ops.split(), ext, prompt) for ops, ext, *prompts in SINGLE + MULTI + AMBIGUOUS for prompt in prompts]
    cases.extend(([], "docx pdf xlsx", prompt) for prompt in NO_TOOL)
    assert not [(prompt, expected, actual) for expected, ext, prompt in cases if (actual := stages(prompt, ext)) != expected]


def test_every_public_tool_is_in_one_area():
    assert sorted(name for names in AREAS.values() for name in names) == sorted([*FAMILIES, "search_knowledge_base"])


def test_schema_budget():
    size = sum(len(json.dumps(t.spec(), ensure_ascii=False, separators=(",", ":"))) for t in catalog())
    assert size <= 0.6 * 31251
    assert set(operations()) == set(PUBLIC)
    assert sum(map(len, FAMILIES.values())) == len(PUBLIC) == 62


@pytest.mark.parametrize("op, file, prompt, expected", [
    ("file_info", "Deck.pptx", "How many slides?", {}),
    ("excel_read", "Sales.xlsx", "Read A1:B5", {}),
    ("excel_inspect", "Sales.xlsx", "List headers", {}),
    ("word_read", "Draft.docx", "Read the Word document", {}),
    ("pdf_read", "Manual.pdf", "Read page 1", {}),
    ("pdf_inspect", "Manual.pdf", "Count PDF pages", {}),
    ("file_read_text", "Notes.txt", "Read this memo", {}),
    ("word_edit", "Draft.docx", 'Update paragraph 1 to "Done"', {}),
    ("word_find_replace", "Draft.docx", 'Replace "June" with "July"', {}),
    ("word_add_comments", "Draft.docx", 'Add comment "OK" on paragraph 2', {}),
    ("ppt_edit_slide", "Deck.pptx", 'Set slide 1 title to "Sales"', {}),
    ("ppt_speaker_notes", "Deck.pptx", 'Add speaker notes "Hi" to slide 1', {}),
    ("pdf_split", "Manual.pdf", "Split page 1", {"pages": [1]}),
    ("pdf_extract_tables", "Manual.pdf", "Extract table 1", {}),
    ("pdf_redact", "Manual.pdf", 'Redact "secret"', {}),
    ("pdf_ocr", "Manual.pdf", "Run OCR", {}),
    ("data_filter", "Data.csv", "Filter Revenue over 50", {"column": "Revenue"}),
    ("data_profile", "Data.csv", "Profile this data", {}),
    ("excel_write", "Sales.xlsx", "Update cell A2 to Marketing in Sales.xlsx.", {}),
    ("file_convert", "Draft.docx", "Convert to PDF", {}),
])
def test_correct_one_invalid_call(op, file, prompt, expected):
    # A forged host field must never reach dispatch, even when the model guessed the tool correctly.
    class Backend:
        attempts = 0

        def stream(self, prompt, cancel, **options):
            self.attempts += 1
            assert [s["function"]["name"] for s in options["tools"]] == [PUBLIC[op]]
            if self.attempts == 2:
                assert "Correct the call" in prompt[-1]["content"]
            args = '{"file_id":"forged"}' if self.attempts == 1 else json.dumps(expected)
            yield {"tool_calls": [{"function": {"name": PUBLIC[op], "arguments": args}}]}

    chat = OfficeChat()
    chat.results, chat.attached = {}, False
    chat.question = prompt
    chat.files = [{"name": file, "id": "ownedId1"}]
    chat.tools = operations()
    backend = Backend()
    name, args, _ = chat.select(backend, [{"role": "user", "content": chat.question}], Event(), (op,), {}, lambda _: None)
    assert (name, args["file_id"], backend.attempts) == (op, "ownedId1", 2)
    if op == "excel_write":
        assert args["rows"] == [["Marketing"]] and args["start_cell"] == "A2"


def test_file_scope_and_restricted_grants():
    registry = ToolRegistry(None, None)
    # Ten private searches and all sixteen family permission boundaries.
    for suffix in ("docx", "xlsx", "pdf", "pptx", "txt"):
        for prefix in ('Search for "secret" in', 'Tìm "bí mật" trong'):
            prompt = f"{prefix} Contract.{suffix}".casefold()
            assert local_scope(prompt)
            assert stages(prompt, suffix) == ["office_search_content"]
    grouped = [name for name, modes in FAMILIES.items() if len(modes) > 1]
    assert len(grouped) == 16
    for name in grouped:
        ops = list(FAMILIES[name].values())
        user = {"role": "member", "limits": {"web": True, "tools": [ops[0]]}}
        assert list(registry.office_operations(user)) == ops[:1]
        (family,) = registry.for_user(user, mcp=True)
        assert family.parameters["properties"]["mode"]["enum"] == [next(iter(FAMILIES[name]))]
        registry.set_enabled(name, False)
        assert not registry.office_operations(user)
        registry.set_enabled(name, True)


def test_combined_query_and_compatibility(make_server):
    server = make_server("--model", "echo")
    source = upload(server, "sales.xlsx", sales())

    async def run():
        async with connect(server) as s:
            params = dict(file_id=source, group_by="Department", metric="Revenue", aggregation="sum",
                          filter={"column": "Revenue", "operator": "gt", "value": 1000}, sort="descending", limit=5)
            result = (await s.call_tool("query_data", params)).structured_content
            assert result["success"], result
            sheet = load_workbook(download(server, result["data"])).active
            assert list(sheet.values)[1:] == [("Design", 1799.9), ("Sales", 1700), ("Ops", 1200)]
            sorted_result = (await s.call_tool("query_data", dict(file_id=source, sort_by="Revenue",
                                                                  sort="descending", limit=1))).structured_content
            assert list(load_workbook(download(server, sorted_result["data"])).active.values)[1:] == [("Design", 1799.9)]
            for invalid in ({}, {"column": "Revenue", "operator": "delete", "value": 1000}):
                reply = await s.call_tool("query_data", {**params, "filter": invalid})
                assert reply.is_error and reply.structured_content["error"]["code"] == "INVALID_ARGUMENT"
            assert not (await s.call_tool("file_list", {})).is_error
            server.client.patch("/api/tools/find_files", json={"enabled": False}).raise_for_status()
            assert (await s.call_tool("file_list", {})).is_error
            assert (await s.call_tool("find_files", {})).is_error
    asyncio.run(run())
