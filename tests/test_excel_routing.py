"""Public Excel modes, bilingual host binding, grants and real saved files."""
import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook

from llmserver import office_mcp as mcp
from llmserver.office_chat import OfficeChat
from llmserver.office_intent import allow_writers
from llmserver.office_pool import PUBLIC, encode
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store
from tools.office_agent import protect_fallback
from test_office_mcp import call, connect, download, sales, upload


def request_plan(prompt, *names, denied=()):
    files = [dict(id=f"upload{i:03}", name=n) for i, n in enumerate(names or ["Report.xlsx"])]
    tools = {k: v for k, v in mcp.operations().items() if k not in denied}
    return OfficeChat.from_inputs([dict(role="user", content=prompt)], tools, files, False)


def bound(prompt, name, *names):
    chat = request_plan(prompt, *names)
    assert not chat.blocked and chat.stages == [(name,)]
    spec, args = chat.spec(name)
    assert not spec["function"]["parameters"]["properties"]
    mcp.validate_operation(name, args)
    public = PUBLIC[name]
    schema = next(t.parameters for t in mcp.catalog() if t.name == public)
    mcp.validate_call(public, encode(name, args), schema)
    return args


@pytest.mark.parametrize("prompt", [
    "Calculate the median of the Cost column in the Orders sheet.",
    "Trung vị của cột Cost trên trang tính Orders là bao nhiêu?",
    "On the Orders sheet, calculate median Cost without exporting anything.",
    "Tính trung vị cột Cost ở trang Orders, không cần xuất tệp.",
])
def test_answer_without_saving(prompt):
    args = bound(prompt, "data_analyze")
    assert args == {"file_id": "upload000", "sheet": "Orders", "analysis": {"kind": "median", "column": "Cost"}}


@pytest.mark.parametrize("prompt", ["Preview: set B2 to 123", "Xem trước đặt ô B2 thành 123"])
def test_preview_is_read_only(prompt):
    assert bound(prompt, "data_analyze")["analysis"] == dict(
        kind="preview", changes=[dict(kind="set", cell="B2", value=123)])


@pytest.mark.parametrize("prompt", [
    'Preview only: put "Blue" in cell B2.', "Preview the filter where Amount > 500.",
    "Xem trước kết quả lọc doanh thu trên 10.", "Dry run: update cell B2 to 30.",
    "I need just a simulation. Please set B2 to 1.", "Chỉ mô phỏng, đặt ô B2 thành 5.",
    "Preview the change to set B2 to 10", "Cho mình xem trước thay đổi ô C3 thành 15.",
])
def test_unrecognized_preview_never_runs_a_writer(prompt):
    chat = request_plan(prompt)
    assert not chat or not any(chat.tools[n].writes for n in chat.requested)
    assert not allow_writers(prompt.casefold())
    assert protect_fallback(prompt.casefold(), False)


@pytest.mark.parametrize("prompt", [
    'Set cells: B2 = 123; C2 = "0047"', 'Đặt các ô: B2 = 123; C2 = “0047”',
])
def test_host_binds_batch_literals(prompt):
    assert bound(prompt, "excel_batch")["changes"] == [
        dict(kind="set", cell="B2", value=123), dict(kind="set", cell="C2", value="0047")]
    assert request_plan(prompt, denied=["excel_batch"]).blocked


@pytest.mark.parametrize("prompt", [
    'Insert the formula =IF(B7>10,"High","Low") in C7 on the Levels tab.',
    'Ở trang Levels, hãy nhập công thức Excel =IF(B7>10,"High","Low") vào C7.',
])
def test_host_binds_formulas(prompt):
    assert bound(prompt, "excel_batch") == {
        "file_id": "upload000", "sheet": "Levels",
        "changes": [dict(kind="formula", cell="C7", formula='=IF(B7>10,"High","Low")')]}


@pytest.mark.parametrize("prompt", [
    "Đặt các ô: B2 = 25.000; C2 = 26.000", "Lọc các dòng khi Cost > 25.000 và Units = 4",
])
def test_ambiguous_amounts_need_clarification(prompt):
    chat = request_plan(prompt)
    with pytest.raises(ValueError, match="thousands"):
        chat.spec(chat.stages[0][0])


@pytest.mark.parametrize("prompt", ["Export join of Sales.xlsx and Names.xlsx by ID",
                                    "Xuất bảng ghép Sales.xlsx và Names.xlsx theo ID"])
def test_explicit_sources_use_mention_order(prompt):
    assert bound(prompt, "data_filter", "Names.xlsx", "Other.xlsx", "Sales.xlsx") == {
        "file_id": "upload002", "other_file_id": "upload000", "query": {"kind": "join", "key": "ID"}}
    with pytest.raises(ValueError):
        request_plan(prompt, "Names.xlsx", "Other.xlsx").spec("data_filter")


def test_both_grants_for_advanced_plans():
    assert request_plan("Export pivot sum of Cost by Team across City", denied=["data_aggregate"]).blocked
    assert request_plan("Xem tiêu đề ở dòng 3", denied=["excel_read"]).blocked


@pytest.mark.parametrize("name, params, grant", [
    ("inspect_file", dict(mode="excel", detail=dict(header_row=3)), "excel_inspect"),
    ("excel_inspect", dict(detail=dict(header_row=2)), "excel_inspect"),
    ("query_data", dict(query=dict(kind="aggregate", column="Revenue", group_by=["Region"])), "data_filter"),
    ("data_filter", dict(query=dict(kind="pivot", column="Revenue", group_by=["City"], pivot_by="Team")), "data_filter"),
    ("profile_data", dict(mode="analyze", analysis=dict(kind="sum", column="Revenue")), "data_profile"),
    ("write_excel", dict(mode="batch", changes=[dict(kind="set", cell="B2", value=123)]), "excel_write"),
])
def test_no_legacy_permission_expansion(monkeypatch, name, params, grant):
    worker = Mock()
    settings = SimpleNamespace(office_operations=lambda _: {grant: mcp.operations()[grant]})
    monkeypatch.setattr(mcp.shared, "TOOLS", settings)
    monkeypatch.setattr(mcp.shared, "OFFICE_WORKER", worker)
    result = mcp.invoke({"id": "member"}, name, dict(file_id="upload000", **params), None)
    assert result["error"]["code"] == "PERMISSION_DENIED"
    worker.call.assert_not_called()


def test_regions_header_pages_permissions_and_cache(tmp_path, monkeypatch):
    from office_tools import _excel_navigation as nav
    book = Workbook()
    ws = book.active
    ws.title = "Q1 Sales"
    ws.merge_cells("A1:C1")
    ws["A1"] = "Units"
    ws.append([])
    ws.append([f"Header {n}" for n in range(34)])
    ws.append(list(range(34)))
    book.create_sheet("Other")
    buf = BytesIO()
    book.save(buf)
    files = FileStore(tmp_path)
    store, other = Store(files, "a"), Store(files, "b")
    store.cache_tables = other.cache_tables = True
    fid = files.save("a", "Report.xlsx", buf.getvalue())["id"]
    detail = dict(sheet="q1_sales", header_row=3, offset=30, limit=2)
    reader = Mock(wraps=nav.detailed)
    monkeypatch.setattr(nav, "detailed", reader)
    page = nav.inspect_sheets(store, fid, detail)
    assert page["headers"] == ["Header 30", "Header 31"] and page["next_offset"] == 32
    assert page["sheet"] == "Q1 Sales" and "A1:C1" in page["merges"] and "A3:AH4" in page["regions"]
    page["headers"][0] = "mutated"
    assert nav.inspect_sheets(store, fid, detail)["headers"][0] == "Header 30"
    assert reader.call_count == 1
    assert nav.inspect_sheets(store, fid, dict(detail, offset=32))["next_offset"] is None
    with pytest.raises(mcp.OfficeError):
        nav.inspect_sheets(other, fid, detail)
    files.delete("a", fid)
    with pytest.raises(mcp.OfficeError):
        nav.inspect_sheets(store, fid, detail)


def test_excel_modes_through_mcp_worker(make_server):
    server = make_server("--model", "echo")
    original = sales()
    fid = upload(server, "Sales.xlsx", original)

    async def run():
        async with connect(server) as session:
            info = await call(session, "excel_inspect", file_id=fid, detail={"sheet": "Sales", "limit": 1})
            assert info["headers"] == ["Department"] and info["next_offset"] == 1
            stats = await call(session, "data_analyze", file_id=fid, analysis=dict(kind="median", column="Revenue"))
            assert stats["value"] == 900
            changes = [{"kind": "formula", "cell": "C2", "formula": "=SUM(B2:B8)"},
                       {"kind": "chart", "range": "A1:B8", "type": "bar"}]
            preview = await call(session, "data_analyze", file_id=fid, analysis=dict(kind="preview", changes=changes))
            assert preview["changed_cells"] == 1 and "file_id" not in preview
            output = await call(session, "excel_batch", file_id=fid, changes=changes)
            saved = load_workbook(download(server, output))
            assert saved.active["C2"].value == "=SUM(B2:B8)" and len(saved.active._charts) == 1
            query = dict(kind="aggregate", group_by=["Department"], column="Revenue", operation="sum")
            output = await call(session, "data_filter", file_id=fid, query=query)
            summary = load_workbook(download(server, output)).active
            assert ("Design", 1900) in list(summary.values)
    asyncio.run(run())
    assert server.get("/api/files/" + fid).content == original


@pytest.mark.parametrize("prompt", [
    "What is the median of Sales!B2:B5?", "Trung vị của vùng Sales!B2:B5 là bao nhiêu?",
])
def test_range_statistics(prompt):
    assert bound(prompt, "data_analyze") == {
        "file_id": "upload000", "sheet": "Sales",
        "analysis": dict(kind="range", range="B2:B5", statistics=["median"])}


@pytest.mark.parametrize("prompt", [
    "Walk me through the formulas in Sales!B2:B5. Don't edit them.",
    "Giải thích công thức trong Sales!B2:B5. Đừng chỉnh sửa các công thức đó.",
])
def test_range_diagnostics_without_edits(prompt):
    assert bound(prompt, "data_analyze")["analysis"] == dict(kind="formulas", cell="B2:B5")


@pytest.mark.parametrize("prompt", [
    "Enter =B2-C2 in D2 on Sales and fill the formula down through D5.",
    "Trên trang Sales, nhập =B2-C2 vào D2 rồi kéo công thức xuống đến D5.",
])
def test_relative_formula_fill(prompt):
    args = bound(prompt, "excel_batch")
    assert args["sheet"] == "Sales"
    assert args["changes"] == [dict(kind="formula", cell=f"D{i}", formula=f"=B{i}-C{i}") for i in range(2, 6)]


@pytest.mark.parametrize("prompt", [
    "Insert an editable Excel column chart on Sales using A1:B5 to show Revenue by Department.",
    "Chèn biểu đồ cột trong Excel vào trang Sales, dùng vùng A1:B5 để thể hiện Revenue theo Department.",
])
def test_chart_source_headers(prompt):
    args = bound(prompt, "excel_batch")
    assert args["sheet"] == "Sales"
    assert args["changes"] == [dict(kind="chart", range="A1:B5", type="column", headers=["Department", "Revenue"])]


@pytest.mark.parametrize("prompt", [
    "Calculate the median of Sales!B2:B5 without opening the file, without exporting anything.",
    "Set cells: B2 = 1; C2 = 2. I will let you know when to start.",
    "Đặt các ô: B2 = 1; C2 = 2. Tôi sẽ phê duyệt sau.",
    "Explain how to add a formula in C5.", "We could rename the heading in B2 to Marketing.",
])
def test_no_action_after_refusal_or_guidance(prompt):
    chat = request_plan(prompt)
    assert not chat or not chat.stages


@pytest.mark.parametrize("prompt", [
    "Đặt ô B2 thành 25.000", "Set cell B2 to 25.000", "Put 25.000 in cell B2", "Set cell B2 to 1.200.000",
    "Set cells: B2 = 25.000; C2 = 26.000", "Preview: set B2 to 25.000",
])
def test_ambiguous_new_cell_values(prompt):
    """25.000 was written as 25. No file shows what it means as a new value, in any language."""
    chat = request_plan(prompt)
    with pytest.raises(ValueError, match="thousands"):
        chat.spec(chat.stages[0][0])
    assert request_plan("Set cell B2 to 12.5").spec("excel_write")[1]["rows"] == [[12.5]]
    assert request_plan("Set cell B2 to 3.125").spec("excel_write")[1]["rows"] == [[3.125]]


@pytest.mark.parametrize("prompt", [
    "What is the sum of North Sales!A2:A5?", "Calculate sum A1:A4 for completed rows only.",
    "What is the sum of A2:A5 plus 10?",
    "Tính tổng vùng A1:A4 cho các dòng đã hoàn tất.",
])
def test_avoid_partial_range_answers(prompt):
    chat = request_plan(prompt)
    assert not chat or (not chat.advanced and not any(chat.tools[n].writes for n in chat.requested))


def test_header_question_with_workbook_context():
    prompt = "Các cột trong bảng tính này có tiêu đề là gì? Tôi cần nguyên văn từng tiêu đề."
    assert bound(prompt, "excel_inspect") == {"file_id": "upload000"}


def test_explicit_worksheet_before_purpose_clause():
    args = bound("I need the value in cell C4 on Sales for a meeting. What does it say?", "excel_read")
    assert args["sheet"] == "Sales" and args["cell_range"] == "C4"


@pytest.mark.parametrize("prompt", [
    "Export the rows from Orders where Cost is above 20 to a new Excel workbook.",
    "Lọc các hàng trên trang Orders có Cost lớn hơn 20 rồi xuất riêng các hàng đó sang một tệp Excel mới.",
])
def test_named_worksheet_in_numeric_export(prompt):
    args = bound(prompt, "data_filter")
    assert args["sheet"] == "Orders"
    assert args["query"]["filters"] == [dict(column="Cost", operator="gt", value="20", type="number")]


def test_single_named_sheet_after_range():
    args = bound("What is the sum of A2:A5 on Sales?", "data_analyze")
    assert args["sheet"] == "Sales"
    assert args["analysis"] == dict(kind="range", range="A2:A5", statistics=["sum"], arithmetic=True)
