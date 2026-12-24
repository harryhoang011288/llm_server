"""Automatic planning through the reference client, real MCP and a scripted model."""
import asyncio
import json

import httpx2
import pytest
from openpyxl import load_workbook

from conftest import FAKE_ENGINE
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_mcp import operations
from llmserver.office_agent import run
from test_office_mcp import download, operation, sales


@pytest.fixture
def server(make_server):
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "Sales.xlsx"
    path.write_bytes(sales())
    return path


@pytest.mark.parametrize("prompt, names", [
    ("Set cell A2 to 42.", None),
    ("Cập nhật ô A2 thành 42.", ["read_file", "write_excel", "create_report"]),
    ("Change cell A2 on the Sales sheet in Sales.xlsx to 42.", None),
    ("Đổi giá trị ô A2 trên trang tính Sales trong tệp Sales.xlsx thành 42.", None),
])
def test_automatic_bound_edit(server, source, prompt, names):
    calls = []
    result = asyncio.run(run(server.url, prompt, upload=source, names=names,
                             trace=lambda name, reply: calls.append((name, reply))))
    assert result["answer"] and result["steps"][0]["mode"] == "update"
    event, = result["events"]
    assert operation(event) == "excel_write" and event["selection"] == "bound"
    (name, reply), = calls
    assert name == "write_excel" and reply["success"] and reply["verification"]
    artifact, = result["artifacts"]
    assert reply["data"]["file_id"] == artifact["file_id"]
    assert load_workbook(download(server, artifact)).active["A2"].value == 42
    original, = [f for f in server.get("/api/files").json()["files"] if f["kind"] == "upload"]
    assert server.get(original["url"]).content == source.read_bytes()
    assert not server.engine_requests()


def test_automatic_selection_asks_only_for_the_sort_column(make_server, source, monkeypatch):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                         env={"FAKE_FUNCTIONS": json.dumps({"query_data": {"sort_by": "Revenue"}})})
    requests = []
    post = httpx2.AsyncClient.post

    async def record(client, url, **kwargs):
        if url == "/v1/chat/completions":
            requests.append(kwargs["json"])
        return await post(client, url, **kwargs)

    monkeypatch.setattr(httpx2.AsyncClient, "post", record)
    result = asyncio.run(run(server.url, "Sort the spreadsheet by Revenue descending.", upload=source,
                             names=["inspect_file", "read_file", "query_data", "write_excel"]))
    request, = requests
    tool, = request["tools"]
    assert tool["function"]["name"] == "query_data"
    assert set(tool["function"]["parameters"]["properties"]) == {"sort_by"}
    original, = [f for f in server.get("/api/files").json()["files"] if f["kind"] == "upload"]
    assert original["id"] not in json.dumps(request)
    assert "Department" in request["messages"][-1]["content"]
    event, = result["events"]
    assert operation(event) == "data_filter" and event["selection"] == "model"
    assert load_workbook(download(server, result["artifacts"][0])).active["B2"].value == 1799.9


def test_automatic_guidance_and_negation_get_tool_free_answers(server, source):
    calls = []
    prompts = ("How do I change cell A2?", "Đừng tạo báo cáo Word.", "I didn't ask you to set cell A2 to 42.")
    for prompt in prompts:
        result = asyncio.run(run(server.url, prompt, upload=source,
                                 trace=lambda name, reply: calls.append(name)))
        assert result["answer"] and not result["artifacts"]
    assert not calls
    assert [request["tools"] for request in server.engine_requests()] == [[]] * len(prompts)
    assert all(f["kind"] == "upload" for f in server.get("/api/files").json()["files"])


def test_automatic_denial_does_not_substitute_another_operation(server, source):
    # First exclude the whole family. Then retain create access but disable update.
    for names in (["read_file"], ["write_excel"]):
        if "write_excel" in names:
            server.client.patch("/api/tools/excel_write", json={"enabled": False}).raise_for_status()
        with pytest.raises(Exception) as caught:
            asyncio.run(run(server.url, "Set cell A2 to 42.", upload=source, names=names))
        # MCP and AnyIO may wrap the client exception in nested task groups.
        error = caught.value
        while getattr(error, "exceptions", None):
            error, = error.exceptions
        assert isinstance(error, ValueError) and "No permitted Office plan" in str(error)
    assert not server.engine_requests()
    assert all(f["kind"] == "upload" for f in server.get("/api/files").json()["files"])


def test_automatic_unrecognized_request_preserves_the_general_loop(server, source):
    calls = []
    result = asyncio.run(run(server.url, 'tool:find_files {"query":"Sales"}', upload=source,
                             names=["find_files"], trace=lambda name, reply: calls.append(name)))
    assert calls == ["find_files"] and result["answer"]
    first, last = server.engine_requests()
    assert first["tools"] == ["find_files"]
    assert last["call_ids"] == last["result_ids"] == ["call_0x"]
    assert source.name in last["tool_text"]


def test_general_web_access_requires_opt_in_and_nonlocal_scope(server, source):
    for web, upload in ((False, None), (True, None), (True, source)):
        asyncio.run(run(server.url, "Suggest a topic for tomorrow.", upload=upload,
                        names=["find_files", "web_research"], web=web))
    offers = [set(r["tools"]) for r in server.engine_requests()]
    assert offers == [{"find_files"}, {"find_files", "web_research"}, {"find_files"}]


@pytest.mark.parametrize("ext, prompt, expected", [
    ("xlsx", "Read cells B2:C4", "excel_read"),
    ("xlsx", "Liệt kê tên các trang tính", "excel_inspect"),
    ("pdf", "How many pages are in this PDF?", "pdf_inspect"),
    ("pdf", "Đọc trang số 2 của tài liệu này", "pdf_read"),
    ("pdf", "How many entries are on page 2 of the PDF?", "pdf_read"),
    ("pdf", "Trích nguyên văn trang 3 của tài liệu này", "pdf_read"),
    ("docx", "Tệp đính kèm có dung lượng bao nhiêu byte?", "file_info"),
    ("xlsx", "How many cells are blank per column?", "data_profile"),
])
def test_explicit_read_or_inspect_has_one_candidate(ext, prompt, expected):
    assert route(prompt.casefold(), {ext}) == [(expected,)]


def test_ambiguous_workbook_can_still_offer_alternatives():
    assert route("what is in this workbook?", {"xlsx"}) == [("excel_inspect", "excel_read", "data_profile")]


@pytest.mark.parametrize("prompt, expected", [
    ("Tôi mới vào làm ở kho. Sales.xlsx có những trang tính nào?", "excel_inspect"),
    ("Trước khi làm ngân sách, cho tôi xem danh sách các tệp đã lưu.", "file_list"),
    ("Làm giúp mình một bảng tính Excel về chi phí.", "excel_create"),
    ("Soạn một tài liệu Word về giờ mở cửa.", "word_create"),
])
def test_vietnamese_background_work_and_explicit_creation(prompt, expected):
    assert route(prompt.casefold(), {"xlsx"} if "Sales.xlsx" in prompt else set()) == [(expected,)]


def test_filename_search_is_not_a_listing():
    prompt = "Which files have sales in the filename? Include their sizes."
    chat = OfficeChat.from_inputs([{"role": "user", "content": prompt}], operations(), [], web=False)
    assert chat.stages == [("file_search",)]
    assert chat.spec("file_search")[1]["query"] == "sales"


def test_failed_second_step_never_restarts_the_general_loop(server, source):
    calls = []
    # The workbook inspection is bound. The scripted model supplies no group,
    # so the aggregation stops after the planner's one correction.
    result = asyncio.run(run(server.url, "Rank departments by total Revenue in Sales.xlsx.", upload=source,
                             trace=lambda name, reply: calls.append(name)))
    assert calls == ["inspect_file"]
    assert not result["artifacts"] and "clarify" in result["answer"]
    assert [r["tools"] for r in server.engine_requests()] == [["query_data"], ["query_data"]]
