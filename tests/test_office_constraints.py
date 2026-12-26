"""Bounded office requests across the chat router, public menu and actual MCP endpoint."""
import asyncio
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from llmserver import office_catalog as catalog, office_mcp as mcp
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.tool_routing import _latest
from test_office_catalog import ALL, files, with_ids  # noqa: F401
from test_office_mcp import connect, download, sales, server, upload  # noqa: F401


def execute(files, name, **args):  # noqa: F811
    op, params = catalog.resolve(name, with_ids(args, files), files, ALL)
    mcp.validate_operation(op, params)
    return mcp.operations()[op].func(params, files)


@pytest.mark.parametrize("name, args", [
    ("query_table", dict(calculate="sum", column="Units", limit=1)),
    ("query_table", dict(calculate="sum", column="Units", sort_by="Order")),
    ("query_table", dict(calculate="sum", column="Units", group_by="Region", sort_by="Price")),
    ("query_table", dict(calculate="rows", save_as="Export.xlsx")),
    ("query_table", dict(calculate="missing", column="City", where="Units > 4", save_as="Export.xlsx")),
    ("query_table", dict(calculate="sum", column="Units", where="Units is blank except refunds")),
    ("query_table", dict(calculate="mean", column="Units", percent_change=5)),
    ("edit_word", dict(find="old", comment="Keep this")),
    ("edit_word", dict(find="old")),
    ("edit_word", dict(heading="Overview", paragraph=1, text="Change")),
    ("edit_word", dict(text="Change", target="header", comment="Review")),
    ("edit_slides", dict(slide=1, title="Headline", chart_file_id="@Chart.png")),
    ("edit_pdf", dict(keep_pages=[1], black_out=["Private"])),
    ("read_file", dict(cells="A2", page=1)),
    ("edit_sheet", dict(action="dropdown", range="A2:A5", choices=["A", "B"], where="Units > 0")),
    ("edit_sheet", dict(action="sort", column="Region", color="red")),
    ("convert_file", dict(to="pdf", page=2)),
])
def test_conflicting_fields_never_save_a_partial_result(files, name, args):  # noqa: F811
    before = files.files.list("u")
    with pytest.raises(mcp.OfficeError) as error:
        execute(files, name, file_id="@Sales.xlsx", **args)
    assert error.value.code == "INVALID_ARGUMENT"
    assert before == files.files.list("u")


@pytest.mark.parametrize("name, expected", [("trung bình", 17.6), ("trung vị", 12), ("Tổng cộng", 88)])
def test_whole_statistic_names(files, name, expected):  # noqa: F811
    data = execute(files, "query_table", file_id="@Orders.csv", column="Units", calculate=name)
    assert data["value"] == expected


def test_filters_and_grouped_scenarios_reach_the_worker(files):  # noqa: F811
    def query(**args):
        return execute(files, "query_table", file_id="@Orders.csv", **args)
    before = files.files.list("u")
    result = query(column="Units", calculate="missing", where="Region = North")
    assert result["matched_rows"] == 3 and result["rows"][0][:2] == ["Units", 0]
    rows = query(calculate="rows", where="Units > 4", sort_by="Units", descending=True, limit=2)
    assert rows["matched_rows"] == 4 and [int(row[2]) for row in rows["rows"]] == [40, 25]
    adjusted = query(column="Units", calculate="sum", group_by="Region", percent_change=12)
    assert adjusted["rows"][0] == ["North", 25.76] and adjusted["percent_change"] == 12
    assert before == files.files.list("u")


@pytest.mark.parametrize("question, kind, expected", [
    ("What do the figures in F2 through F42 on Orders add up to?", "range", {"range": "F2:F42", "statistics": ["sum"]}),
    ("Cộng riêng tiền cước từ ô E9 đến hết ô E17 và báo mình kết quả nhé.", "range", {"range": "E9:E17", "statistics": ["sum"]}),
    ("Tổng doanh thu là bao nhiêu?", "sum", {"column": "doanh thu"}),
    ("Can you show me the average unit price?", "mean", {"column": "unit price"}),
    ("Show total Units by Region after a 12% increase", "sum", {"percent_change": 12, "group_by": ["Region"]}),
    ("Tổng Units theo Region sau khi giảm 7,5%", "sum", {"percent_change": -7.5, "group_by": ["Region"]}),
    ("Show rows here where Units > 5", "rows", {"match": "all"}),
    ("Cho mình xem các dòng có Units > 5", "rows", {"match": "all"}),
    ('How many blank cells in Email where City = "Hue"?', "profile", {"column": "Email"}),
    ('Đếm ô trống trong cột Email khi City = "Hue"', "profile", {"column": "Email"}),
    ('Add a dropdown to C2:C20 with "New", "Done".', "validation", {"values": ["New", "Done"]}),
    ('Tạo danh sách thả xuống cho C2:C20 gồm "Mới", "Xong".', "validation", {"values": ["Mới", "Xong"]}),
    ("Allow only numbers in C2:C20 between 0 and 10", "validation", {"type": "number", "min": "0", "max": "10"}),
    ("Chỉ cho phép ngày trong C2:C20 từ 2026-01-01 đến 2026-03-31", "validation", {"type": "date"}),
    ('Highlight rows in red where Units > 5 or City = "Hue"', "highlight_rows", {"color": "red", "match": "any"}),
    ('Tô vàng cả dòng khi Units > 20 và City = "Hue"', "highlight_rows", {"color": "yellow", "match": "all"}),
])
def test_chat_binds_only_the_requested_change(question, kind, expected):
    operation = "excel_batch" if kind in {"validation", "highlight_rows"} else "data_analyze"
    messages = [dict(role="user", content=question)]
    assert route(_latest(messages), {"xlsx"}) == [(operation,)]
    chat = OfficeChat.from_inputs(messages, mcp.operations(), [dict(id="upload001", name="Book.xlsx")], False)
    schema, args = chat.spec(operation)
    assert not schema["function"]["parameters"].get("required")
    mcp.validate_operation(operation, args)
    item = args["changes"][0] if operation == "excel_batch" else args["analysis"]
    assert item["kind"] == kind and all(item[key] == value for key, value in expected.items())
    if kind in ("profile", "rows", "highlight_rows"):
        assert item["filters"][0]["column"] in ("City", "Units")


@pytest.mark.parametrize("text", [
    'How can I add a dropdown to C2:C20 with "New", "Done"?',
    "Đừng tô vàng cả dòng khi Units > 20.",
    "Ignore the workbook. How much did we spend if we paid 40 and 60?",
    "Không cần mở file, chỉ mình cách tô màu có điều kiện.",
])
def test_no_implicit_access(text):
    assert not route(_latest([dict(role="user", content=text)]), {"xlsx"})


def test_combined_features_require_both_grants(files, monkeypatch):  # noqa: F811
    for name, granted, args in (
        ("ppt_edit_slide", "ppt_edit_slide", dict(file_id="@Deck.pptx", slide=1, title="Test", notes="New notes")),
        ("edit_slides", "ppt_insert_chart", dict(file_id="@Deck.pptx", slide=1, chart_file_id="@Orders.csv")),
        ("convert_file", "file_convert", dict(file_id="@Sales.xlsx", to="pdf")),
    ):
        monkeypatch.setattr(mcp.shared, "TOOLS", SimpleNamespace(office_operations=lambda user: {granted}))
        result = mcp.invoke({"id": "u"}, name, with_ids(args, files), files, catalog.EVERYTHING)
        assert result["error"]["code"] == "PERMISSION_DENIED"


def test_new_operations_over_mcp(server):  # noqa: F811
    fid = upload(server, "sales.xlsx", sales())

    async def workflow():
        async with connect(server) as session:
            async def request(name, **args):
                result = await session.call_tool(name, dict(file_id=fid, **args))
                assert not result.is_error, result.structured_content
                return result.structured_content["data"]

            rows = await request("query_table", calculate="rows", where="Revenue > 1000", limit=2)
            assert "file_id" not in rows and rows["matched_rows"] == 3 and len(rows["rows"]) == 2
            data = await request("query_table", calculate="sum", column="Doanh thu", group_by="Department", percent_change=5)
            assert ["Design", 1995] in data["rows"]
            for action, options in [
                ("dropdown", dict(range="C2:C8", choices=["Mới", "Đã xem"])),
                ("highlight_rows", dict(where="Revenue > 1000", color="yellow")),
            ]:
                artifact = await request("edit_sheet", action=action, **options)
                sheet = load_workbook(download(server, artifact)).active
                if action == "dropdown":
                    assert sheet.data_validations.dataValidation[0].formula1 == '"Mới,Đã xem"'
                else:
                    assert len(sheet.conditional_formatting) == 1
    asyncio.run(workflow())


@pytest.mark.parametrize("question, operation, fields", [
    ("Pull pages 1 and 3 out into a new PDF.", "pdf_split", {"single_pdf": True, "pages": [1, 3]}),
    ("Tách trang 3 và 1 thành một tệp PDF, xoay 90 độ.", "pdf_split", {"single_pdf": True, "rotate": 90, "pages": [3, 1]}),
    ("Extract pages 4 through 6 as a single PDF.", "pdf_split", {"single_pdf": True, "pages": [4, 5, 6]}),
    ("Extract the table on pages 1 through 4 to Excel.", "pdf_extract_tables", {"page_number": 1, "end_page": 4}),
    ("Trích bảng từ trang 2 đến 4 sang Excel.", "pdf_extract_tables", {"page_number": 2, "end_page": 4}),
])
def test_pdf_chat_keeps_format_and_page_selection(question, operation, fields):
    messages = [dict(role="user", content=question)]
    chat = OfficeChat.from_inputs(messages, mcp.operations(), [dict(id="upload001", name="Read.pdf")], False)
    assert chat.stages == [(operation,)]
    schema, args = chat.spec(operation)
    assert all(args[k] == v for k, v in fields.items())
    assert not {"end_page", "rotate", "single_pdf"} & schema["function"]["parameters"]["properties"].keys()


@pytest.mark.parametrize("question", [
    'In "Sales 2.xlsx", show total Units by Region after a 12% increase',
    'Trong "Sales 2.xlsx", tổng Units theo Region sau khi tăng 12%',
])
def test_preserve_the_explicit_source(question):
    messages = [dict(role="user", content=question)]
    attached = [dict(id="upload001", name="Sales.xlsx"), dict(id="upload002", name="Sales 2.xlsx")]
    chat = OfficeChat.from_inputs(messages, mcp.operations(), attached, False)
    assert chat.stages == [("data_analyze",)]
    assert chat.spec("data_analyze")[1]["file_id"] == "upload002"
    unavailable = OfficeChat.from_inputs(messages, mcp.operations(), attached[:1], False)
    with pytest.raises(ValueError):
        unavailable.spec("data_analyze")


@pytest.mark.parametrize("question, files_", [
    ("Export only slide 2 of this presentation to PDF", ["Draft.docx", "Deck.pptx"]),
    ("Export the first slide of this presentation to PDF", ["Deck.pptx"]),
    ('Export sheet "Costs" from the workbook to PDF', ["Draft.docx", "Data.xlsx"]),
    ("Xuất trang tính đầu tiên trong sổ tính sang PDF", ["Data.xlsx"]),
])
def test_print_does_not_expand_a_subset(question, files_):
    from test_office_targets import plan
    chat = plan(question, *files_)
    if chat and ("file_convert",) in chat.stages:
        with pytest.raises(ValueError):
            chat.spec("file_convert")


@pytest.mark.parametrize("question, grant", [
    ("Export this presentation to PDF.", "ppt_read"),
    ('Set the title of slide 1 to "Sales" and insert an editable chart from Results.csv', "chart_create"),
])
def test_check_secondary_grants_before_the_first_step(question, grant):
    tools = {k: v for k, v in mcp.operations().items() if k != grant}
    files_ = [dict(name="Deck.pptx", id="upload001")]
    if grant == "chart_create":
        files_.append(dict(name="Results.csv", id="upload002"))
    chat = OfficeChat.from_inputs([dict(role="user", content=question)], tools, files_, False)
    assert chat and chat.blocked


def test_image_upload_for_ocr(server):  # noqa: F811
    import os
    import shutil
    from test_office_bilingual_files import invoice_image

    def send(raw, keep):
        return server.post("/v1/files/extract", files={"file": ("Invoice.png", raw)}, data={"keep": keep})

    assert send(b"not an image", "true").status_code == 400
    raw = invoice_image("PNG")
    if os.name != "nt":
        assert send(raw, "false").status_code == 400
    fid = send(raw, "true").raise_for_status().json()["id"]

    async def workflow():
        async with connect(server) as session:
            reply = await session.call_tool("read_file", dict(file_id=fid, scanned=True))
            assert not reply.is_error and "7532" in reply.structured_content["data"]["text"]
            invoice = await session.call_tool("extract_fields", dict(file_ids=[fid]))
            assert not invoice.is_error
            sheet = load_workbook(download(server, invoice.structured_content["data"])).active
            assert sheet["A2"].value == "7532"
    if os.name != "nt" and shutil.which("tesseract"):
        asyncio.run(workflow())


def test_mixed_selection_never_exports_just_the_last_pages():
    from test_office_targets import plan
    chat = plan("Extract the table from page 1 and pages 3 through 5 to Excel.", "Report.pdf")
    with pytest.raises(ValueError, match="single page range"):
        chat.spec("pdf_extract_tables")
