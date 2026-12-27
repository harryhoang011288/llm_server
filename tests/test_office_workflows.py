"""Every new tool over Streamable HTTP. Exercise denied access and confirm output semantics."""
import asyncio
import os
import shutil
from threading import Event

import pytest
from docx import Document
from openpyxl import load_workbook

from conftest import FAKE_ENGINE
from llmserver.office_workflows import translate_segments
from test_office_chat import CHAT, done
from test_office_mcp import WORKFLOWS, call, connect, download, upload
from workflow_examples import corpus, fixtures


@pytest.mark.parametrize("text, translation, fine", [
    ("Ký ngày 5 tháng 3 năm 2026.", "Signed on March 5, 2026.", True), ("Ký ngày 05/03/2026.", "Signé le 5 mars 2026.", True), ("Họp vào thứ 2, quý 3", "Meeting on Monday, third quarter", True),
    ("2 bên giữ hai (02) bản, giá 1.500.000 đồng", "Both parties keep two (2) copies at 1,500,000 VND", True), ("Due on 1 May 2026", "Đến hạn ngày 1 tháng 5 năm 2026", True),
    ("Thanh toán trong 30 ngày", "Payment within 45 days", False), ("Điều 12", "Article 11", False), ("Giá 5.000.000 đồng", "Price 500,000 VND", False), ("Phạt 8% giá 200", "A penalty of 8%", False)])
def test_a_translation_keeps_the_numbers(text, translation, fine):
    """A contract with "ngày 5 tháng 3 năm 2026" ended in "Translation missing or changed numbers", because March 5 has no 3."""
    args = dict(language="English")

    class Model:
        def stream(self, *_, **__):
            yield translation
    if fine:
        translate_segments([text], args, Model(), Event(), {}, lambda _: None)
        assert args["translations"] == [translation]
    else:
        with pytest.raises(ValueError, match="changed numbers"):
            translate_segments([text], args, Model(), Event(), {}, lambda _: None)


def test_workflow_catalog(make_server):
    with corpus() as site:
        server = make_server("--model", "echo", env=site.env)
        ids = {name: upload(server, name, data) for name, data in fixtures().items()}
        north, west = site.url+"/north", site.url+"/west"
        seen = set()

        async def exercise():
            async with connect(server) as s:
                async def run(tool, **args):
                    result = await call(s, tool, **args)
                    seen.add(tool)
                    return result

                tools = (await s.list_tools()).tools
                assert {t.name for t in tools if t.annotations.open_world_hint} == {
                    "web_research", "check_web_pages", "save_web_pages"}
                evidence = await run("web_research", query="Atlas shipping")
                assert len(evidence["queries"]) == 2 and len(evidence["sources"]) == 3
                result = await run("web_search_advanced", query="Atlas", domain="127.0.0.1", country="us", language="en")
                assert len(result["sources"]) == 3 and site.queries[-1]["country"] == ["US"]
                assert "site:127.0.0.1" in site.queries[-1]["q"][0]
                limited = await s.call_tool("web_research", {"query": "Atlas", "max_results": 1,
                    "filters": {"source_type": "official", "country": "us", "language": "en"}})
                assert len(limited.structured_content["data"]["sources"]) == 1
                assert "official" in site.queries[-1]["q"][0]
                docs = await run("web_search_documents", query="Atlas shipping")
                assert docs["sources"][0]["kind"] == "pdf"
                news = await run("web_search_news", query="Atlas", days=3)
                assert [x["url"] for x in news["sources"]] == [north, west]
                grid = await run("web_extract_table", url=north)
                assert load_workbook(download(server, grid)).active["A3"].data_type == "s"
                data = await run("web_extract_data", urls=[west], fields=["Price", "Typo"])
                assert data["records"] == [{"Price": "130", "Typo": None}]
                diff = await run("web_compare_sources", urls=[north, west], field="Price")
                assert diff["values"] == ["120", "130"]
                checked = await run("web_verify_claims", urls=[north, west], claims=["Atlas shipping costs 130 USD", "130 USD"])
                assert [c["quoted_by"] for c in checked["checks"]] == [[2], []]
                saved = await run("web_save_sources", urls=[north])
                assert load_workbook(download(server, saved)).active["B2"].value == north
                assert (await run("web_monitor_changes", url=north))["summary"] == "Baseline saved"
                assert (await run("web_monitor_changes", url=north))["summary"] == "No changes"
                site.price = 90
                assert "90" in str((await run("web_monitor_changes", url=north))["changes"])
                minutes = await run("meeting_minutes", file_id=ids["Notes.txt"])
                assert any("Approved pilot" in p.text for p in Document(download(server, minutes)).paragraphs)
                tasks = await run("extract_action_items", file_id=ids["Notes.txt"])
                assert load_workbook(download(server, tasks)).active["B2"].value == "Mia"
                assert "Sara" in (await run("email_summarize_thread", file_id=ids["Thread.txt"]))["summary"]
                email = await run("email_draft", subject="Launch", body="Please confirm Friday.")
                assert download(server, email).read() == b"Subject: Launch\n\nPlease confirm Friday."
                review = await run("contract_review", file_id=ids["Contract.txt"])
                assert "Penalty" in review["findings"][1]["topics"]
                invoices = await run("invoice_extract", file_ids=[ids["First.pdf"], ids["Second.pdf"]])
                assert load_workbook(download(server, invoices)).active["B2"].value == "North"
                audit = await run("expense_reconcile", expense_file_id=invoices["file_id"], payment_file_id=ids["Payments.csv"])
                assert load_workbook(download(server, audit)).active["F3"].value == "Amount mismatch"
                original = dict(file_id=ids["Letter.docx"], language="French")
                assert (await run("document_translate", **original))["segments"] == ["Good morning"]
                copy = await run("document_translate", translations=["Bonjour"], **original)
                assert Document(download(server, copy)).paragraphs[0].text == "Bonjour"
                timeline = await run("project_timeline", file_id=ids["Project.csv"])
                assert load_workbook(download(server, timeline)).active["H3"].value == "Milestone"
                report = await run("executive_report", file_ids=[ids["Notes.txt"], ids["Revenue.csv"]],
                                   references=evidence["sources"])
                text = "\n".join(p.text for p in Document(download(server, report)).paragraphs)
                assert "550" in text and "samples" in text and north in text
                assert seen == WORKFLOWS
                await call(s, "document_translate", "INVALID_ARGUMENT", translations=[], **original)
                await call(s, "document_translate", "INVALID_ARGUMENT", translations=["Bonjour 3"], **original)
                await call(s, "web_extract_table", "BLOCKED_URL", url="http://127.0.0.1:1/page")
                await call(s, "web_extract_data", "INVALID_ARGUMENT", urls=["file:///etc/passwd"], fields=["Data"])
                await call(s, "web_search_advanced", "NO_EVIDENCE", query="Atlas", domain="example.org")
                await call(s, "web_search_advanced", "INVALID_ARGUMENT", query="Atlas", after="2026-02-30")
                await call(s, "invoice_extract", "FILE_NOT_FOUND", file_ids=["foreignId"])
                await call(s, "expense_reconcile", "FILE_NOT_FOUND", expense_file_id=ids["Payments.csv"],
                           payment_file_id="foreignId")
                await call(s, "executive_report", "FILE_NOT_FOUND", file_ids=["foreignId"])
        asyncio.run(exercise())


def test_web_controls(make_server):
    with corpus() as site:
        server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env=site.env)
        user = server.post("/api/users", json={"username": "no-web", "password": "strong-password-1",
                           "limits": {"web": False, "tools": ["web_research", "email_draft"]}}).json()
        key = server.post("/api/keys", json={"name": "restricted", "user": user["id"]}).json()["key"]

        async def check():
            async with connect(server, {"Authorization": "Bearer "+key}) as s:
                assert {t.name for t in (await s.list_tools()).tools} == {"create_file"}
                await call(s, "web_research", "PERMISSION_DENIED", query="Atlas")
        asyncio.run(check())
        prompt = 'Research "Atlas" on the web. tool:web_research {}'
        _, events = server.stream(prompt, web_search=False, **CHAT)
        assert not done(events)
        _, events = server.stream('Extract table 1 from '+site.url+'/north tool:web_export {"url":"https://example.com"}',
                                  web_search=True, **CHAT)
        assert not done(events)
        assert not site.queries
        private = upload(server, "Contract.txt", b"Private renewal date")
        prompt_local = 'Search for "renewal" in Contract.txt. tool:search_content {}'
        answer, events = server.stream(prompt_local, web_search=True, office_file_ids=[private], **CHAT)
        assert "Private renewal date" in answer and done(events)[0]["tool"] == "search_content"
        server.client.patch("/api/tools/search_content", json={"enabled": False}).raise_for_status()
        before = len(server.engine_requests())
        answer, events = server.stream(prompt_local, web_search=True, office_file_ids=[private], **CHAT)
        assert "unavailable" in answer and not done(events) and not site.queries
        assert len(server.engine_requests()) == before
        _, events = server.stream('<file name="private.txt">Secret internal project</file>\n'+prompt,
                                  web_search=True, **CHAT)
        assert [e["tool"] for e in done(events)] == ["web_research"]
        assert site.queries and all("Secret" not in str(q) for q in site.queries)


@pytest.mark.skipif(os.name != "nt" and not shutil.which("tesseract"), reason="requires local Tesseract")
def test_invoice_scan(make_server):
    from test_office_next import fixtures as scans
    server = make_server("--model", "echo")
    scan = upload(server, "Invoice.pdf", scans()["Scan.pdf"])

    async def check():
        async with connect(server) as s:
            result = await call(s, "invoice_extract", file_ids=[scan])
            row = list(load_workbook(download(server, result)).active.values)[1]
            assert row[0] == "7532" and "Verify OCR" in row[-1]
    asyncio.run(check())


def test_local_requests_and_partial_filenames():
    from llmserver.office_route import route
    assert not route("how do i extract invoices from pdfs against payments.csv?", {"csv"}, {"csv", "pdf"})
    assert not route("do not search the web for news about my files", {"docx"})
    assert not route("research these attached documents", {"txt"})
    assert route("read the meeting minutes in this word document", {"docx"}) == [("word_read",)]
    assert route("dịch tài liệu sang tiếng việt", {"docx"}) == [("document_translate",)]
    assert route("lập biên bản và trích xuất đầu việc", {"txt"}) == [("meeting_minutes",), ("extract_action_items",)]
    assert route("extract invoices and reconcile against payments.csv", {"csv"}, {"csv", "pdf"}) == [
        ("invoice_extract",), ("expense_reconcile",)]


def test_research_approval(make_server):
    import json
    from test_office_chat import PLANNED
    with corpus() as site:
        replies = dict.fromkeys(["web_research", "web_export", "create_report"], {})
        server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                             env={**site.env, "FAKE_FUNCTIONS": json.dumps(replies)})
        prompt = 'Research "Atlas" on the web, save sources and write an executive report.'
        opts = dict(**PLANNED, web_search=True)
        plan = server.chat(prompt, plan_preview=True, **opts).raise_for_status().json()
        assert plan["plan_tools"] == [*replies, "answer"]
        assert not site.queries and not server.engine_requests()
        approved = [dict(tool=n, label=l) for n, l in zip(plan["plan_tools"], plan["plan"])]
        _, events = server.stream(prompt, approved_plan=approved, **opts)
        assert [e["tool"] for e in done(events)] == list(replies)
        assert len(site.queries) == 2
        assert len(done(events)[0]["results"]) == 3
        assert all(e["selection"] == "bound" for e in done(events))
        assert not server.engine_requests()
