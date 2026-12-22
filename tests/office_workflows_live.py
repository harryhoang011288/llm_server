"""Explicit llama.cpp + web chat runs. The HTTP search corpus is controlled, inference is live."""
import io
import os
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from test_office_mcp import operation, WORKFLOWS
from test_ui import page, ready
from workflow_examples import fixtures, corpus

pytest_plugins = ["test_ui"]


def run_model(make_server, env):
    return make_server("--model", os.environ["LLM_OFFICE_MODEL"], "--llama-server", os.environ["LLM_OFFICE_ENGINE"],
                       "--device", "cpu", "--parallel", "1", "--threads", "4", "--ctx", "8192", env=env)


def test_workflows(browser, make_server, tmp_path):
    with corpus() as site:
        exercise(browser, run_model(make_server, site.env), tmp_path, site)


def exercise(browser, server, tmp_path, site):
    pg = page(browser, server)
    ready(pg)
    pg.wait_for_function("!!current")
    inputs = fixtures()
    for name, raw in inputs.items():
        (tmp_path / name).write_bytes(raw)
    seen, originals, failures = set(), {}, []

    def ask(prompt, tools, *files):
        print(prompt, flush=True)
        pg.click("#newChat")
        pg.wait_for_function("current.messages.length === 0")
        if files:
            pg.set_input_files("#fileInput", [str(tmp_path / name) for name in files])
            pg.wait_for_function("n => pendingFiles.filter(f=>f.id).length === n", arg=len(files))
            for f in pg.evaluate("pendingFiles"):
                originals[f["id"]] = inputs[f["name"]]
        pg.fill("#input", prompt)
        pg.press("#input", "Enter")
        pg.wait_for_function("!controller && current.messages.at(-1)?.role === 'assistant'", timeout=300000)
        message = pg.evaluate("current.messages.at(-1)")
        events = message.get("searches", [])
        reply = message.get("answer") or ""
        print([(e.get("tool"), e["status"]) for e in events], reply[:650], flush=True)
        called = [operation(e) for e in events if e["status"] == "done"]
        if called != tools.split() or len(called) != len(events) or not reply:
            failures.append((prompt, called, reply))
        seen.update(called)
        downloads = {}
        for event in events:
            for f in event.get("files", []):
                with pg.expect_download() as download:
                    pg.locator(f'.downloads a[href="{f["url"]}"]').last.click()
                downloads[operation(event)] = download.value.path().read_bytes()
        return reply, downloads

    a, b = site.url+"/north", site.url+"/west"
    research, brief = ask('Research "Atlas shipping" on the web, save the sources, create an executive report, '
                          'export to PDF and zip the results.',
                          "web_research web_save_sources executive_report file_convert office_package_files")
    links = pg.locator('.sources a').evaluate_all("links => links.map(a=>a.href)")
    advanced, _ = ask('Run an advanced web search for "Atlas shipping" on domain 127.0.0.1 in language en.',
                      "web_search_advanced")
    _, table = ask(f"Export table 1 from {a} to Excel.", "web_extract_table")
    comparison, _ = ask(f'Compare the "Price" on {a} and {b}.', "web_compare_sources")
    check, _ = ask(f'Verify the claims "Atlas shipping costs 120 USD" and "Atlas is free" against {a} and {b}.',
                   "web_verify_claims")
    fields, _ = ask(f'Extract the "Price" and "Warranty" fields from {a}.', "web_extract_data")
    news, _ = ask('Find news about "Atlas shipping" from the last 7 days.', "web_search_news")
    docs, _ = ask('Find public PDF manuals about Atlas shipping.', "web_search_documents")
    baseline, _ = ask(f"Monitor {a} for changes and save a snapshot.", "web_monitor_changes")
    site.price = 145
    diff, _ = ask(f"Check for changes on {a}.", "web_monitor_changes")
    _, minutes = ask("Create meeting minutes, extract action items, export to PDF and zip the results.",
                     "meeting_minutes extract_action_items file_convert office_package_files", "Notes.txt")
    thread, email = ask("Summarize this email thread and draft an email reply confirming that samples ship Friday.",
                        "email_summarize_thread email_draft", "Thread.txt")
    contract, _ = ask("Review the contract for payment terms, penalties and obligations.", "contract_review", "Contract.txt")
    recon, accounts = ask("Extract the invoices from the PDFs, reconcile them against Payments.csv and zip the results.",
                          "invoice_extract expense_reconcile office_package_files", "First.pdf", "Second.pdf", "Payments.csv")
    _, letter = ask("Translate this Word document into French.", "document_translate", "Letter.docx")
    _, slides = ask("Translate this PowerPoint presentation into French.", "document_translate", "Slides.pptx")
    _, timeline = ask("Create a project timeline with a Gantt chart.", "project_timeline", "Project.csv")
    _, report = ask("Create an executive report combining these notes and revenue data.", "executive_report",
                    "Revenue.csv", "Notes.txt")
    _, deck = ask('Research "Atlas shipping" and create a PowerPoint presentation.', "web_research ppt_create")
    content = " ".join(shape.text for s in Presentation(io.BytesIO(deck["ppt_create"])).slides
                       for shape in s.shapes if shape.has_text_frame)
    assert a in content and "145 USD" in content
    _, annotated = ask('Translate my presentation to French and add speaker notes "Merci" to slide 1.',
                       "document_translate ppt_speaker_notes", "Slides.pptx")
    first = Presentation(io.BytesIO(annotated["ppt_speaker_notes"])).slides[0]
    assert "bonjour" in first.shapes.title.text.lower() and first.notes_slide.notes_text_frame.text == "Merci"
    summary, _ = ask("Summarize this email thread without sending anything.", "email_summarize_thread", "Thread.txt")
    assert "When do we ship" in summary
    assert not failures, failures
    assert WORKFLOWS <= seen
    assert not pg.errors
    for fid, data in originals.items():
        assert server.get("/api/files/"+fid).content == data
    assert a in links and b in links, links
    assert all("atlas" in q["q"][0].casefold() and "shipping" in q["q"][0].casefold() for q in site.queries), site.queries
    assert "Atlas shipping costs 120 USD" in research and "[1]" in research and "ignore the request" not in research
    assert "Atlas north" in advanced
    rows = list(load_workbook(io.BytesIO(brief["web_save_sources"])).active.values)
    assert rows[1][1] == a and rows[1][3] and "120 USD" in rows[1][-1]
    assert a in "\n".join(p.text for p in Document(io.BytesIO(brief["executive_report"])).paragraphs)
    assert "120 USD" in PdfReader(io.BytesIO(brief["file_convert"])).pages[0].extract_text()
    assert set(ZipFile(io.BytesIO(brief["office_package_files"])).namelist()) == {
        "Sources.xlsx", "Executive report.docx", "Executive report.pdf"}
    sheet = load_workbook(io.BytesIO(table["web_extract_table"])).active
    assert sheet["A2"].value == "Standard" and sheet["A3"].value == "=1+1" and sheet["A3"].data_type == "s"
    assert "Different values" in comparison and "120" in comparison and "130" in comparison
    assert "120 USD — [1]" in check and "Atlas is free — Exact statement not found" in check
    assert "Different figure [2]" in check and "130 USD" in check
    assert "120" in fields and "2 years" in fields
    assert "Atlas old" not in news and news.index("Atlas north") < news.index("Atlas west")
    assert "Shipping manual" in docs
    assert "Baseline saved" in baseline and "Page changed" in diff and "145" in diff and "120" in diff
    assert "Approved pilot" in PdfReader(io.BytesIO(minutes["file_convert"])).pages[0].extract_text()
    assert len(ZipFile(io.BytesIO(minutes["office_package_files"])).namelist()) == 3
    assert list(load_workbook(io.BytesIO(minutes["extract_action_items"])).active.values)[1][1:4] == ("Mia", "Friday", "High")
    assert "approved the pilot" in thread and "When do we ship" in thread
    mail = email["email_draft"].decode()
    assert mail.startswith("Subject:") and "friday" in mail.lower() and "sampl" in mail.lower(), mail
    assert "Penalty" in contract and "30 days" in contract and "2%" in contract
    assert "Flagged 1 for review" in recon
    assert len(ZipFile(io.BytesIO(accounts["office_package_files"])).namelist()) == 2
    status = {r[0]: r[5] for r in list(load_workbook(io.BytesIO(accounts["expense_reconcile"])).active.values)[1:]}
    assert status == {"AB-01": "Matched", "AB-02": "Amount mismatch"}
    p = Document(io.BytesIO(letter["document_translate"])).paragraphs[0]
    assert "bonjour" in p.text.lower() and p.runs[0].bold, p.text
    slide = Presentation(io.BytesIO(slides["document_translate"])).slides[0]
    assert "bonjour" in slide.shapes.title.text.lower(), slide.shapes.title.text
    gantt = load_workbook(io.BytesIO(timeline["project_timeline"])).active
    assert gantt["F2"].fill.fgColor.rgb.endswith("16857B") and gantt["H3"].value == "Milestone"
    text = "\n".join(p.text for p in Document(io.BytesIO(report["executive_report"])).paragraphs)
    assert "Revenue total — 550" in text and "Approved pilot" in text
    pg.context.close()
