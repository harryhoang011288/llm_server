"""Keep existing public modes stable and preserve read-only access on ambiguous requests."""

import pytest

from llmserver.office_route import route
from llmserver.office_mcp import operations
from llmserver.office_pool import FAMILIES


def test_public_mode_and_permission_compatibility():
    # These names occur in saved client configurations. Adding a mode must
    # preserve the effects and permissions of every previously granted mode.
    grouped = {
        "find_files": "list search", "inspect_file": "metadata excel pdf",
        "read_file": "text word excel pdf ocr slides", "write_excel": "create update",
        "query_data": "filter aggregate", "create_report": "word executive",
        "edit_word": "edit replace comment", "fill_word_template": "fill mail_merge",
        "review_document": "structure numbers contract", "organize_pdf": "merge split",
        "edit_slides": "edit notes chart", "web_research": "research advanced news documents",
        "web_extract": "fields compare", "web_export": "table sources", "process_meeting": "minutes actions",
    }
    readers = {"find_files", "inspect_file", "read_file", "search_content", "extract_fields", "profile_data",
               "compare_documents", "review_document", "summarize_email", "web_research", "web_extract",
               "web_verify_claims"}
    web = {"web_research", "web_extract", "web_verify_claims", "web_export", "web_monitor_changes"}
    tools = operations()
    for family, names in grouped.items():
        assert set(names.split()) <= FAMILIES[family].keys()
    for family, modes in FAMILIES.items():
        for op in modes.values():
            assert tools[op].writes == (family not in readers)
            assert tools[op].requires == ("web" if family in web else None)


@pytest.mark.parametrize("ext,expected,prompt", [
    ("xlsx", "excel_read", "Transcribe the range B4:E7 as tab-separated text so I can paste it elsewhere."),
    ("xlsx", "excel_read", "Tôi cần các ngày ghi ở B14:B20 trong trang tính Bookings."),
    ("xlsx", "excel_read", "Xem ô F12 rồi ghi lại đúng số tiền đang hiển thị."),
    ("xlsx", "excel_inspect", "Give me an inventory of the tabs in this spreadsheet."),
    ("csv", "data_profile", "Check this data export for missing values. Include a total row count."),
    ("csv", "data_profile", "Kiểm tra các giá trị bị thiếu trong dữ liệu xuất ra này."),
    ("csv", "data_profile", "Từ tệp xuất khảo sát, thống kê số ô bỏ trống theo cột và giá trị cao nhất mỗi cột."),
    ("csv", "data_filter", "Arrange the rows alphabetically by Name and save the sorted table as names.xlsx."),
    ("csv", "data_profile excel_create", "Check this data export for missing values, then save the profile to Excel."),
    ("csv", "data_profile excel_create", "Kiểm tra dữ liệu xuất ra có giá trị thiếu rồi lưu kết quả vào Excel."),
])
def test_source_and_output_requests(ext, expected, prompt):
    assert [s[0] for s in route(prompt.casefold(), {ext})] == expected.split()



@pytest.mark.parametrize("prompt,expected", [
    ("Cho tôi tên tất cả các tab trong bảng tính, giữ nguyên cách viết hoa và viết thường.", "excel_inspect"),
    ("Những cột nào còn thiếu dữ liệu? Hãy ghi số ô chưa có câu trả lời cho từng cột.", "data_profile"),
])
def test_capitalization_and_counts_are_not_edit_instructions(prompt, expected):
    assert route(prompt.casefold(), {"xlsx"}) == [(expected,)]
