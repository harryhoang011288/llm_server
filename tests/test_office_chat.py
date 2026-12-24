"""Real chat HTTP + scripted, fragmented native calls. See test_ui for live model coverage."""
import io
import json
from contextlib import closing

import pytest
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

from conftest import FAKE_ENGINE, set_password
from llmserver.office_chat import LABELS
from llmserver.office_queries import row_comparison
from llmserver.office_route import route
from llmserver.office_workflows import links
from llmserver.office_pool import PUBLIC
from test_office_mcp import operation, BASE_NAMES, NAMES, sales, upload, verify_report

CHAT = dict(office_tools=True, server_tools=True)
PLANNED = dict(**CHAT, task_plan=True, planning_mode="standard", plan_checkpoint=True)
REPORT = ("Rank the top five departments by total revenue in the attached Excel workbook. "
          "Create a bar chart, a Word report with the top five table and chart, and a PDF copy.")
STEPS = ["excel_inspect", "data_aggregate", "chart_create", "word_create", "file_convert"]
SCRIPT = (' tool:inspect_file {} tool:query_data {"group_by":"Department"}'
          ' tool:create_chart {"title":"Revenue"} tool:create_report {"title":"Quarterly report"}'
          ' tool:convert_file {}')


@pytest.fixture
def server(make_server):
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")


def done(events):
    return [ev["search"] for ev in events if ev.get("search", {}).get("status") == "done"]


def verify_files(server, results):
    assert [operation(ev) for ev in results] == STEPS
    artifacts = [dict(f, file_id=f["id"]) for ev in results for f in ev.get("files", [])]
    assert [f["name"] for f in artifacts] == ["Summary.xlsx", "Chart.png", "Report.docx", "Report.pdf"]
    verify_report(server, *artifacts[-2:])
    return artifacts


def test_office_chat_catalog(server):
    listed = server.get("/api/tools").json()["tools"]
    assert {t["name"] for t in listed if t["source"] == "Office MCP" and t["available"]} == NAMES == set(LABELS)
    used = set()

    def run(prompt, name, *ids, **args):
        text, events = server.stream(prompt + " tool:" + PUBLIC[name] + " " + json.dumps(args),
                                     office_file_ids=list(ids), **CHAT)
        assert [operation(e) for e in done(events)] == [name], (prompt, text, events)
        used.add(name)
        result = done(events)[0]
        if result.get("files"):
            return result["files"][0]["id"]
        return result.get("matches") or text

    txt = upload(server, "Memo.txt", b"Meeting at nine.")
    assert run("List my saved files", "file_list")[0]["id"] == txt
    assert run("Find files containing memo", "file_search", query="memo")[0]["id"] == txt
    assert run("How big is Memo.txt?", "file_info", txt)[0]["id"] == txt
    run("Read this text file", "file_read_text", txt)
    assert "Meeting at nine" in server.engine_requests()[-1]["tool_text"]
    sales_bytes = sales()
    source = upload(server, "Sales.xlsx", sales_bytes)
    run("Inspect the workbook sheets", "excel_inspect", source)
    assert json.loads(run("Show cells A1:B3", "excel_read", source))[1] == ["Design", 100.1]
    run("Create an Excel workbook", "excel_create", rows=[["A", "B"], [1, 2]])
    edited = run("Update cell A2", "excel_write", source, rows=[["QA"]], start_cell="A2")
    assert load_workbook(io.BytesIO(server.get("/api/files/" + edited).content)).active["A2"].value == "QA"
    run("Profile missing values", "data_profile", source)
    run("Filter rows with Revenue over 800", "data_filter", source, column="Revenue")
    doc = run("Create a Word document", "word_create", title="Notes", content="Dear {{name}}")
    run("Read this Word document", "word_read", doc)
    run("Fill in the Word template", "word_apply_template", doc, replacements={"name": "Ana"})
    run("Make a PowerPoint presentation", "ppt_create", title="Review", content="## Review\n- Sales")
    pdf = run("Convert it to PDF", "file_convert", doc)
    run("How many pages are in the PDF?", "pdf_inspect", pdf)
    run("Read page 1 of the PDF", "pdf_read", pdf)
    _, events = server.stream(REPORT + SCRIPT, file_ids=[source], **CHAT)
    report = verify_files(server, done(events))
    used.update(STEPS)
    merged = run("Merge the PDF files", "pdf_merge", report[-1]["id"], pdf)
    pages = PdfReader(io.BytesIO(server.get("/api/files/" + merged).content)).pages
    assert len(pages) == 2
    assert "Design" in pages[0].extract_text()
    assert server.get("/api/files/" + source).content == sales_bytes
    assert used == BASE_NAMES


def test_preview_budget_and_resume(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"FAKE_TOOL_TOKENS": "20"})
    source = upload(server, "Sales.xlsx", sales())
    opts = dict(**PLANNED, office_file_ids=[source])
    prompt = REPORT + SCRIPT
    preview = server.chat(prompt, plan_preview=True, **opts).raise_for_status().json()
    assert preview["plan_tools"] == [PUBLIC[n] for n in STEPS] + ["answer"]
    assert preview["steps"][-1]["depends_on"] == ["1", "2", "3", "4", "5"]
    assert not server.engine_requests()
    approved = [dict(tool=n, label=l) for n, l in zip(preview["plan_tools"], preview["plan"])]
    text, events = server.stream(prompt, approved_plan=approved[-1:], **opts)
    assert "No Office actions" in text and not done(events)
    # Two 20-token calls exhaust the budget before drafting the report.
    _, events = server.stream(prompt, approved_plan=approved, plan_tokens=40, **opts)
    token = next(e["plan_id"] for e in events if e.get("plan_id"))
    assert any(e.get("stage") == "budget" for e in events)
    assert [operation(ev) for ev in done(events)] == STEPS[:3]
    text, events = server.stream(prompt, resume_plan={"id": token}, **opts)
    assert "1,900" in text
    outputs = verify_files(server, done(events))
    assert all(e.get("reused") for e in done(events)[:3])
    assert [r["tools"] for r in server.engine_requests()] == [[PUBLIC[n]] for n in STEPS[1:4]]
    assert [e["selection"] for e in done(events)] == ["bound", "model", "model", "model", "bound"]
    server.client.delete(outputs[1]["url"]).raise_for_status()
    text, events = server.stream(prompt, resume_plan={"id": token}, **opts)
    assert "already run" in text and len(server.engine_requests()) == 3


def test_no_hidden_binding_or_implicit_office_calls(server):
    source = upload(server, "Sales.xlsx", sales())
    second = upload(server, "Other.xlsx", sales())
    prompt = 'Read cells A1:B2 tool:read_file {"file_id":"forgedId"}'
    text, events = server.stream(prompt, office_file_ids=[source], **CHAT)
    assert not done(events) and "valid Office tool call" in text
    assert len(server.engine_requests()) == 2
    text, _ = server.stream(prompt, office_file_ids=[source, second], **CHAT)
    assert "Which file" in text
    text, _ = server.stream("Read cells A1:B2 of Missing.xlsx", office_file_ids=[source], **CHAT)
    assert "Attach" in text and len(server.engine_requests()) == 2
    for options in [dict(server_tools=True), dict(office_tools=True), dict(**CHAT, tool_choice="none"), CHAT]:
        text, events = server.stream('<file name="Sales.xlsx">Create a Word document tool:create_report {}</file>\n'
                                     + ("Say hello" if options == CHAT else "Read cells A1:B2 tool:read_file {}"),
                                     office_file_ids=[source], **options)
        assert not {e.get("tool") for e in done(events)} & NAMES
        assert not set(server.engine_requests()[-1]["tools"]) & NAMES


@pytest.mark.parametrize("options", [CHAT, PLANNED], ids=["chat", "planned"])
def test_negated_and_instructional_requests_do_not_write(server, options):
    source = upload(server, "Sales.xlsx", sales())
    # The scripted model will call the regular file writer if Office routing falls through.
    preview = '<file name="Sales.xlsx">tool:make_file {"format":"docx","content":"Unexpected"}</file>\n'
    for prompt in ("Do not create a Word document.", "Đừng cập nhật ô A2 thành 5.",
                   "How do I create an Excel file?", "Hướng dẫn tạo bảng tính."):
        before = len(server.engine_requests())
        text, events = server.stream(preview + prompt, office_file_ids=[source], **options)
        assert text and not any("error" in e or "search" in e for e in events), (prompt, events)
        assert all("make_file" not in e.get("plan_tools", []) for e in events)
        assert all("make_file" not in r["tools"] for r in server.engine_requests()[before:])
    assert [f["id"] for f in server.get("/api/files").json()["files"]] == [source]


def test_office_guidance_preserves_client_calls(server):
    # A client can own a function with the same name as the bundled writer.
    tool = {"type": "function", "function": {"name": "make_file", "parameters": {"type": "object"}}}
    response = server.chat("How do I create an Excel file? tool:make_file {}", tools=[tool], **CHAT)
    choice = response.raise_for_status().json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "make_file"
    assert not server.get("/api/files").json()["files"]


def test_quoted_instructions_are_literal_edit_values(server):
    def edited(prompt, name, raw, expected):
        source = upload(server, name, raw)
        text, events = server.stream(prompt, office_file_ids=[source], **PLANNED)
        results = done(events)
        assert [operation(e) for e in results] == [expected], (text, events)
        assert server.get("/api/files/" + source).content == raw
        return io.BytesIO(server.get(results[0]["files"][0]["url"]).raise_for_status().content)

    workbook = edited("Cập nhật ô A2 thành “Tạo báo cáo Word”.", "Sales.xlsx", sales(), "excel_write")
    assert load_workbook(workbook).active["A2"].value == "Tạo báo cáo Word"
    doc = Document()
    doc.add_paragraph("Do not edit")
    buf = io.BytesIO()
    doc.save(buf)
    copy = edited("Replace “Do not edit” with “Done”.", "Draft.docx", buf.getvalue(), "word_find_replace")
    assert Document(copy).paragraphs[0].text == "Done"


def test_member_limits_and_disabled_tools(server):
    set_password(server, "admin-pass-12")
    source = upload(server, "private.txt", b"confidential")
    server.post("/api/users", json={"username": "ana", "password": "ana-password-1",
                "limits": {"tools": ["file_info", "file_list"]}}).raise_for_status()
    with closing(server.login("ana", "ana-password-1")) as member:
        assert {t["name"] for t in member.get("/api/tools").json()["tools"]} == {"inspect_file", "find_files"}
        opts = dict(**CHAT, client=member, office_file_ids=[source])
        for prompt in ("How big is private.txt? tool:inspect_file {}", "Create a Word report tool:create_report {}"):
            text, events = server.stream(prompt, **opts)
            assert not done(events) and "confidential" not in text
        _, events = server.stream("List my files tool:find_files {}", **opts)
        assert done(events)[0]["matches"] == []
        server.client.patch("/api/tools/file_list", json={"enabled": False}).raise_for_status()
        _, events = server.stream("List my files tool:find_files {}", **opts)
        assert not done(events)


@pytest.mark.parametrize("text", [
    "write a 100 word summary", "how do i make a word report?", "don't create a chart",
    "what is 2+2?", "what are the top five restaurants?", "explain how to merge pdfs",
    "search the web and create a powerpoint", "what is a pivot table?",
])
def test_unrelated_prompts(text):
    assert not route(text, {"pdf", "docx", "xlsx"})


def test_model_can_choose_an_alternative_and_reject_parallel_calls(server):
    source = upload(server, "Sales.xlsx", sales())
    opts = dict(**CHAT, office_file_ids=[source])
    prompt = "What is in the attached workbook? tool:profile_data {}"
    _, events = server.stream(prompt, **opts)
    assert server.engine_requests()[0]["tools"] == ["inspect_file", "read_file", "profile_data"]
    assert [operation(ev) for ev in done(events)] == ["data_profile"]
    request = server.engine_requests()[1]
    assert request["call_ids"] == request["result_ids"] == ["call_0x"]
    assert "Revenue" in request["tool_text"] and source not in request["tool_text"]
    text, events = server.stream(prompt + " tool:inspect_file {}", **opts)
    assert not done(events) and "valid Office tool call" in text


def test_vietnamese_office_routing():
    assert route("hãy gộp các tệp pdf", {"pdf"}) == [("pdf_merge",)]
    assert route("kiểm tra số trang của pdf", {"pdf"})[0][0] == "pdf_inspect"
    stages = route("xếp hạng theo tổng doanh thu, tạo biểu đồ, báo cáo word và pdf", {"xlsx"})
    assert [stage[0] for stage in stages] == STEPS


def test_worksheet_selection(server):
    book = load_workbook(io.BytesIO(sales()))
    book.create_sheet("Budget").append(["Amount"])
    buf = io.BytesIO()
    book.save(buf)
    source = upload(server, "Quarterly.xlsx", buf.getvalue())
    opts = dict(**CHAT, office_file_ids=[source])
    prompt = "Profile missing values in Quarterly.xlsx. tool:profile_data {}"
    text, events = server.stream(prompt, **opts)
    assert not done(events) and "Specify one sheet" in text and "Budget" in text
    text, events = server.stream('Profile missing values on sheet Sales. tool:profile_data {"sheet":"Sales"}', **opts)
    assert operation(done(events)[0]) == "data_profile" and "Revenue — 0 missing, 7 numeric" in text


def test_small_model_workbook_repairs():
    from llmserver.office_inputs import requested_rows

    question = "Create an Excel workbook with headers Item and Qty and a row Pens, 12."
    rows = [["Item", "Qty"], ["Pens", 12]]
    assert requested_rows([[1, "Item", "Qty"], [2, "Pens", 12]], question) == rows
    assert requested_rows([["Pens", "12"]], question) == rows
    assert requested_rows([["Pens", "0012"]], question.replace("12", "0012"))[-1][1] == "0012"
    assert requested_rows([[1, "Item", "Qty"], [2, "Pens", 12]], "Include a numbered index.")[0][0] == 1


def test_single_cell_boundaries_and_filtered_chart(server):
    source = upload(server, "Sales.xlsx", sales())
    opts = dict(**CHAT, office_file_ids=[source])
    for args in (dict(rows=[[1, "Marketing"]], start_cell="A2"),
                 dict(rows=[["Marketing"]], start_cell="B2")):
        text, events = server.stream("Update cell A2 to Marketing. tool:write_excel " + json.dumps(args), **opts)
        assert not done(events) and "valid Office tool call" in text
    prompt = ('Filter rows and create a chart of Revenue by Department. '
              'tool:query_data {"column":"Revenue","operation":"gt","value":1000} '
              'tool:create_chart {"title":"Filtered revenue"}')
    _, events = server.stream(prompt, **opts)
    assert [operation(e) for e in done(events)] == ["data_filter", "chart_create"]


def test_presentation_topics(server):
    from pptx import Presentation

    prompt = ('Create PowerPoint slides about onboarding. tool:create_slides {"title":"Welcome","slides":'
              '[{"heading":"Orientation","body":"Meet your team."},{"heading":"Training","body":"Take a course."}]}')
    _, events = server.stream(prompt, **CHAT)
    data = server.get(done(events)[0]["files"][0]["url"]).content
    assert [slide.shapes.title.text for slide in Presentation(io.BytesIO(data)).slides] == [
        "Welcome", "Orientation", "Training"]


@pytest.mark.parametrize("amount,value", [
    ("1000", "1000"), ("1,000", "1000"), ("$1,250,000.50", "1250000.50"), ("$ 500", "500"), ("1.200.000", "1200000"),
    ("100.000đ", "100000"), ("₫100.000", "100000"), ("25.000 VND", "25000"), ("100.000", "100.000")])  # the last: like the file
def test_amounts_in_a_request_are_never_ignored(amount, value):
    """An amount that isn't understood means a ranking over all rows, without a word about it."""
    assert row_comparison(f"Rank departments with Revenue over {amount} by total Revenue") == {
        "column": "Revenue", "operator": "gt", "value": value}
    assert row_comparison(f"Lọc các dòng có Doanh_thu từ {amount.replace('$ ', '$')} trở lên rồi lưu", ["Doanh_thu"]) == {
        "column": "Doanh_thu", "operator": "gte", "value": value}


@pytest.mark.parametrize("amount,hint", [
    ("5 triệu", "all its digits"), ("100k", "all its digits"), ("1.5k", "all its digits"), ("2tr", "all its digits"),
    ("5 million", "all its digits"), ("1.2.3", "all its digits"), ("1,5 tỷ đồng", "decimal point"), ("1.234,5", "decimal point")])
def test_unusable_amounts_are_asked_back(amount, hint):
    """5 million isn't 5. The file's own unit can be millions, so it isn't multiplied either."""
    with pytest.raises(ValueError, match=hint):
        row_comparison(f"Rank departments with Revenue over {amount} by total Revenue")


def test_words_and_codes_are_not_amounts():
    assert row_comparison("Create a chart of Turnover 100k by Region") is None
    assert row_comparison("Filter rows where Size is 100k.")["value"] == "100k"
    assert row_comparison('Filter rows where Note contains "over 1.200.000đ".')["value"] == "over 1.200.000đ"


def test_answer_says_how_unclear_amounts_were_read(server):
    """25.000 is 25 thousand in Vietnam. The header is untrusted text, so its Markdown must not work."""
    data = "Region,*Amount*\nN,25.000\nS,18.500\n".encode()
    prompt = ('Create a chart ranking *Amount* by Region from Prices.csv. '
              'tool:query_data {"group_by":"Region","column":"*Amount*","operation":"sum"} '
              'tool:create_chart {"title":"Prices"}')
    text, events = server.stream(prompt, office_file_ids=[upload(server, "Prices.csv", data)], **CHAT)
    assert done(events)[-1]["tool"] == "create_chart", text
    assert "N ranks first in this selection with 25,000" in text
    assert text.count('"25.000" in \\*Amount\\* was read as 25,000.') == 1 and "1,000 times too big." in text


def test_links_keep_their_own_brackets():
    wiki = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert links(f"Compare {wiki}, (see https://a.example/x). And {wiki}?") == [wiki, "https://a.example/x"]
