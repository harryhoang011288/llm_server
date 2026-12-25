"""Full MCP wire tests with real HTTP, isolated accounts, model tool-call loop and artifact readback."""
import asyncio
import io
import json
from contextlib import asynccontextmanager

import httpx2
import pytest
from docx import Document
from mcp import Client, ClientSession
from mcp.client.streamable_http import streamable_http_client
from openpyxl import Workbook, load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader

from conftest import FAKE_ENGINE, set_password
from llmserver.office_agent import run
from llmserver.office_catalog import TOOLS
from llmserver.office_endpoint import CallLimit
from llmserver.office_pool import FAMILIES, PUBLIC, encode

BASE_NAMES = set("""file_list file_search file_info file_read_text file_convert excel_inspect excel_read
excel_create excel_write data_profile data_filter data_aggregate chart_create word_read word_create
word_apply_template pdf_inspect pdf_read pdf_merge ppt_create""".split())
NEW_NAMES = set("""excel_batch data_analyze word_edit word_compare word_find_replace word_mail_merge word_add_comments
pdf_split pdf_extract_tables pdf_ocr pdf_fill_form pdf_redact ppt_read ppt_edit_slide ppt_apply_template
ppt_insert_chart ppt_speaker_notes office_search_content office_extract_fields office_check_numbers
office_check_document office_package_files""".split())
WORKFLOWS = set("""web_research web_search_advanced web_extract_table web_compare_sources web_verify_claims
web_extract_data web_search_news web_search_documents web_monitor_changes web_save_sources meeting_minutes
extract_action_items email_draft email_summarize_thread contract_review invoice_extract expense_reconcile
document_translate project_timeline executive_report""".split())
NAMES = set("""find_files inspect_file read_file search_content extract_fields convert_file package_files
write_excel query_data profile_data create_chart create_report edit_word fill_word_template compare_documents
review_document translate_document organize_pdf extract_pdf_tables fill_pdf_form redact_pdf create_slides
edit_slides apply_slide_template web_research web_extract web_verify_claims web_export web_monitor_changes
process_meeting draft_email summarize_email extract_invoices reconcile_expenses create_project_timeline""".split())


def operation(event):
    return FAMILIES[event["tool"]][event["mode"]] if event["tool"] in FAMILIES else event["tool"]


@pytest.fixture
def server(make_server):
    return make_server("--model", "echo")


@asynccontextmanager
async def connect(server, headers=None, query=""):
    async with httpx2.AsyncClient(headers=headers, timeout=45) as client, \
            streamable_http_client(server.url + "/mcp" + query, http_client=client) as (r, w), ClientSession(r, w) as s:
        assert (await s.initialize()).capabilities.tools
        yield s


async def call(s, tool, error=None, **args):
    reply = await s.call_tool(PUBLIC[tool], encode(tool, args))
    result = reply.structured_content
    assert json.loads(reply.content[0].text) == result
    assert reply.is_error == bool(error) == (not result["success"]), (tool, result)
    if error:
        assert result["error"]["code"] == error
        return result["error"]["message"]
    return result["data"]


def upload(server, name, data):
    return server.post("/v1/files/extract", files={"file": (name, data)}, data={"keep": "true"}).raise_for_status().json()["id"]


def download(server, artifact):
    assert artifact["url"] == "/api/files/" + artifact["file_id"]
    return io.BytesIO(server.get(artifact["url"]).raise_for_status().content)


def sales():
    book = Workbook()
    book.active.title = "Sales"
    for row in [["Department", "Revenue"], ["Design", 100.1], ["Ops", 1200], ["Research", 870],
                ["Design", 1799.9], ["Sales", 1700], ["HR", 900], ["Support", 650]]:
        book.active.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def verify_report(server, report, exported):
    doc = Document(download(server, report))
    assert len(doc.inline_shapes) == 1
    expected = [["Design", "1900"], ["Sales", "1700"], ["Ops", "1200"], ["HR", "900"], ["Research", "870"]]
    assert [[cell.text for cell in row.cells] for row in doc.tables[0].rows[1:]] == expected
    pages = PdfReader(download(server, exported)).pages
    text = "".join(p.extract_text() for p in pages)
    assert any(p.images for p in pages)
    assert all(item in text for row in expected for item in row)
    assert "Support" not in text


def test_report_workflow(server):
    original = sales()
    fid = upload(server, "Quarterly Sales.xlsx", original)

    async def workflow():
        async with connect(server, query="?tools=classic") as s:
            assert set(PUBLIC) == BASE_NAMES | NEW_NAMES | WORKFLOWS
            tools = (await s.list_tools()).tools
            assert len(tools) == 35 and {t.name for t in tools} == NAMES
            assert all(t.description and not t.input_schema["additionalProperties"] for t in tools)
            # Several MCP clients and model APIs refuse a schema with these keys at the top. Calls are still checked.
            assert not [t.name for t in tools if {"allOf", "anyOf", "oneOf", "if"} & t.input_schema.keys()]
            for name, missing in (("find_files", {"mode": "search"}), ("write_excel", {"mode": "update"})):
                result = await s.call_tool(name, missing)
                assert result.structured_content["error"]["code"] == "INVALID_ARGUMENT", (name, result)
            assert all(t.annotations.destructive_hint is False for t in tools)
            found = (await call(s, "file_search", query="sales"))["files"][0]
            assert found["file_id"] == fid
            info = await call(s, "excel_inspect", file_id=fid)
            assert info["sheets"][0]["first_30_headers"] == ["Department", "Revenue"]
            args = dict(file_id=fid, sheet="Sales", column="Revenue", group_by="Department", limit=5)
            summary = await call(s, "data_aggregate", **args)
            assert summary["groups"] == 6 and summary["rows"][0] == ["Design", 1900]
            assert len(list(load_workbook(download(server, summary)).active.values)) == 6
            chart = await call(s, "chart_create", file_id=summary["file_id"], title="Top five")
            Image.open(download(server, chart)).verify()
            report = await call(s, "word_create", title="Quarterly report", content="Revenue by department",
                                data_file_id=summary["file_id"], chart_file_id=chart["file_id"])
            exported = await call(s, "file_convert", file_id=report["file_id"], target="pdf")
            verify_report(server, report, exported)
            assert download(server, found).read() == original
            count = (await call(s, "pdf_inspect", file_id=exported["file_id"]))["pages"]
            merged = await call(s, "pdf_merge", file_ids=[exported["file_id"]]*2)
            assert len(PdfReader(download(server, merged)).pages) == 2*count
            assert "Quarterly report" in (await call(s, "pdf_read", file_id=merged["file_id"]))["text"]
            await call(s, "pdf_read", "INVALID_ARGUMENT", file_id=merged["file_id"], page_number=0)
    asyncio.run(workflow())


def test_files_tables_and_templates(server):
    fid = upload(server, "notes.txt", b"alpha beta")

    async def workflow():
        async with connect(server) as s:
            assert (await call(s, "file_list"))["total"] == 1
            assert (await call(s, "file_info", file_id=fid))["name"] == "notes.txt"
            first = await call(s, "file_read_text", file_id=fid, limit=6)
            assert (await call(s, "file_read_text", file_id=fid, offset=first["next_offset"]))["text"] == "beta"
            a = await call(s, "excel_create", rows=[["Name", "Total"], ["=1+1", 2], ["A", 7]])
            assert load_workbook(download(server, a)).active["A2"].data_type == "s"
            b = await call(s, "excel_write", file_id=a["file_id"], rows=[[12]], start_cell="B2")
            assert (await call(s, "excel_read", file_id=a["file_id"], cell_range="B2"))["rows"] == [[2]]
            assert (await call(s, "data_profile", file_id=b["file_id"]))["columns"][1]["numeric"] == 2
            filtered = await call(s, "data_filter", file_id=b["file_id"], column="Total", operation="gt", value=10)
            assert (await call(s, "excel_read", file_id=filtered["file_id"], cell_range="A2:B2"))["rows"] == [["=1+1", 12]]
            assert "Data" in await call(s, "excel_read", "SHEET_NOT_FOUND", file_id=a["file_id"],
                                         sheet="missing", cell_range="A2")
            await call(s, "data_filter", "COLUMN_NOT_FOUND", file_id=b["file_id"], column="X", operation="eq", value=1)
            await call(s, "excel_read", "INVALID_ARGUMENT", file_id=a["file_id"], cell_range="A1:XFD1048576")
            template = await call(s, "word_create", title="Letter", content="Dear {{name}}")
            letter = await call(s, "word_apply_template", file_id=template["file_id"], replacements={"name": "Ana"})
            assert "Dear Ana" in (await call(s, "word_read", file_id=letter["file_id"]))["text"]
            text = await call(s, "file_convert", file_id=letter["file_id"], target="txt")
            assert b"Dear Ana" in download(server, text).read()
            deck = await call(s, "ppt_create", title="Quarter", content="## Trends\n- New sales")
            assert any("New sales" in getattr(shape, "text", "") for slide in Presentation(download(server, deck)).slides
                       for shape in slide.shapes)
    asyncio.run(workflow())


def test_authorization_and_validation(server):
    set_password(server, "admin-pass-12")
    fid = upload(server, "private.txt", b"private")
    assert server.remote().post("/mcp").status_code == 401
    assert server.post("/mcp", headers={"Origin": "https://foreign.example"}).status_code == 403
    assert server.post("/mcp", headers={"Authorization": "Bearer expired"}).status_code == 401
    user = server.post("/api/users", json={"username": "ana", "password": "ana-password-1",
                       "limits": {"tools": ["file_info", "file_list"]}}).json()
    key = server.post("/api/keys", json={"name": "member", "user": user["id"]}).json()["key"]

    async def workflow():
        async with connect(server, {"Authorization": "Bearer " + key}) as s:
            assert {t.name for t in (await s.list_tools()).tools} == {"read_file", "find_files"}
            assert not (await call(s, "file_list"))["files"]
            await call(s, "file_info", "FILE_NOT_FOUND", file_id=fid)
            await call(s, "file_info", "FILE_NOT_FOUND", file_id="../../secret")
            await call(s, "file_list", "INVALID_ARGUMENT", user="admin")
            await call(s, "word_create", "PERMISSION_DENIED", content="X", title="X")
            server.client.patch("/api/tools/file_list", json={"enabled": False}).raise_for_status()
            await call(s, "file_list", "PERMISSION_DENIED")
    asyncio.run(workflow())


def test_apps_can_ask_for_fewer_tools(server):
    upload(server, "notes.txt", b"alpha")

    async def workflow():
        async with connect(server, query="?tools=pdf,find_files") as s:
            names = {t.name for t in (await s.list_tools()).tools}
            assert names == {"find_files", "fill_template", "edit_pdf", "convert_file", "combine_files"}
            assert (await call(s, "file_list"))["total"] == 1
            await call(s, "word_create", "PERMISSION_DENIED", title="X", content="X")
    asyncio.run(workflow())
    reply = server.post("/mcp?tools=pdfs")
    assert reply.status_code == 400 and "pdfs" in reply.json()["detail"]
    assert "Office MCP user=" in server.log() and "operation=file_list success=True" in server.log()


def test_newest_protocol(server):
    async def workflow():
        async with Client(server.url + "/mcp") as c:  # probes server/discover first
            assert c.protocol_version == "2026-07-28"
            assert len((await c.list_tools()).tools) == len(TOOLS)
            assert not (await c.call_tool("find_files", {})).is_error
    asyncio.run(workflow())


def test_tool_calls_are_rate_limited(make_server):
    server = make_server("--model", "echo", config={"mcp_calls_per_minute": 2})

    async def workflow():
        async with connect(server) as s:
            await call(s, "file_list")
            await call(s, "file_list")
            assert "Wait" in await call(s, "file_list", "RATE_LIMITED")
            assert (await s.list_tools()).tools  # listing is not a tool call
    asyncio.run(workflow())


def test_call_limit_window():
    now = [0.0]
    limit = CallLimit(lambda: now[0])
    assert [limit.wait("a", 2), limit.wait("a", 2), limit.wait("a", 2), limit.wait("b", 2)] == [0, 0, 60, 0]
    now[0] = 59.5
    assert limit.wait("a", 2) == 1
    now[0] = 60.0
    assert limit.wait("a", 2) == 0 and limit.wait("a", 0) == 0


def test_llm_client_loop(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    upload(server, "sales.xlsx", sales())
    result = asyncio.run(run(server.url, 'tool:find_files {"query": "sales"}', names=["find_files"]))
    request = server.engine_requests()[-1]
    assert request["tools"] == ["find_files"] and request["call_ids"] == request["result_ids"] == ["call_0x"]
    assert "sales.xlsx" in request["tool_text"] and result["answer"]


def test_guided_report_through_chat(make_server, tmp_path):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    source = tmp_path / "input.xlsx"
    source.write_bytes(sales())
    # The fake inference backend emits only the calls offered in the current round.
    prompt = ('tool:query_data {"sheet":"Sales","metric":"Revenue","group_by":"Department",'
              '"aggregation":"sum","limit":5,"sort":"desc"} '
              'tool:create_chart {"title":"Revenue"} '
              'tool:create_report {"title":"Quarterly report"}')
    calls = []
    result = asyncio.run(run(server.url, prompt, upload=source, report=True,
                             trace=lambda name, result: calls.append(name)))
    assert calls == ["inspect_file", "query_data", "create_chart", "create_report", "convert_file"]
    assert [r["tools"] for r in server.engine_requests()] == [["query_data"], ["create_chart"], ["create_report"]]
    verify_report(server, *result["artifacts"][-2:])
    summary = Document(download(server, result["artifacts"][-2])).paragraphs[1].text
    assert "Design" in summary and "1,900" in summary and "$" not in summary


def test_input_limits_and_isolation(server):
    source = upload(server, "data.csv", b"Group,Value\nNorth,0.1\nNorth,0.2\nWest,1\n")
    book = Workbook()
    book.active.append(["Group", "Value"])
    book.active.append(["East", "=1+2"])
    raw = io.BytesIO()
    book.save(raw)
    formula = upload(server, "formula.xlsx", raw.getvalue())

    async def workflow():
        async with connect(server) as s:
            result = await call(s, "data_aggregate", file_id=source, column="Value", group_by="Group", order="asc")
            assert result["rows"] == [["North", 0.3], ["West", 1]]
            await call(s, "data_aggregate", "INVALID_ARGUMENT", file_id=formula, column="Value", group_by="Group")
            await call(s, "file_read_text", "WRONG_FORMAT", file_id=formula)
            await call(s, "excel_create", "INVALID_ARGUMENT", rows=[["x"]]*501)
            await call(s, "file_list", "INVALID_ARGUMENT", limit="1")
            await call(s, "file_list", "INVALID_ARGUMENT", offset=-1)
            assert (await call(s, "file_list", limit=1))["next_offset"] == 1
    asyncio.run(workflow())
