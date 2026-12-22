"""Explicit live-model test. Run with pytest tests/office_live.py and the two LLM_OFFICE_* paths."""
import io
import json
import os
import re

from docx import Document
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from test_office_chat import REPORT, STEPS, verify_files
from test_office_mcp import operation, BASE_NAMES, sales
from test_ui import page, ready

pytest_plugins = ["test_ui"]


def test_catalog(browser, make_server, tmp_path):
    server = make_server("--model", os.environ["LLM_OFFICE_MODEL"], "--llama-server", os.environ["LLM_OFFICE_ENGINE"],
                         "--device", "cpu", "--parallel", "1", "--threads", "4", "--ctx", "8192")
    pg = page(browser, server)
    ready(pg)
    pg.wait_for_function("!!current")
    originals = {}
    seen = set()
    (tmp_path / "Sales.xlsx").write_bytes(sales())
    (tmp_path / "Memo.txt").write_text("The meeting is at nine in Berlin.")
    doc = Document()
    doc.add_paragraph("Dear {{name}}, welcome to Oslo.")
    doc.save(tmp_path / "Invite.docx")
    for label in ("North", "South"):
        pdf = Canvas(str(tmp_path / (label + ".pdf")))
        pdf.drawString(80, 600, label + " office")
        pdf.save()

    def ask(prompt, expected, *files, fresh=False):
        print(prompt, flush=True)
        if fresh or files:
            pg.click("#newChat")
            pg.wait_for_function("current.messages.length === 0")
        if files:
            pg.set_input_files("#fileInput", [str(tmp_path / f) for f in files])
            pg.wait_for_function("n => pendingFiles.filter(f=>f.id).length === n", arg=len(files))
            for f in pg.evaluate("pendingFiles"):
                originals[f["id"]] = (tmp_path / f["name"]).read_bytes()
        pg.fill("#input", prompt)
        pg.press("#input", "Enter")
        pg.wait_for_function("!controller && current.messages.at(-1)?.role === 'assistant'", timeout=350000)
        msg = pg.evaluate("current.messages.at(-1)")
        events = msg.get("searches", [])
        print([(e["tool"], e["status"]) for e in events], msg.get("answer", "")[:180], flush=True)
        assert [operation(e) for e in events] == expected.split()
        assert all(e["status"] == "done" for e in events) and msg["answer"]
        seen.update(expected.split())
        for e in events:
            for f in e.get("files", []) + e.get("matches", []):
                assert pg.locator(f'.downloads a[href="{f["url"]}"]').count()
        return msg["answer"], events

    def output(events, n=-1):
        url = events[n]["files"][0]["url"]
        with pg.expect_download() as download:
            pg.locator(f'.downloads a[href="{url}"]').last.click()
        return io.BytesIO(download.value.path().read_bytes())

    _, events = ask("Create an Excel workbook with headers Item and Qty and a row Pens, 12.", "excel_create")
    created = list(load_workbook(output(events)).active.values)
    assert created == [("Item", "Qty"), ("Pens", 12)]
    _, events = ask("Update cell A2 to Marketing in Sales.xlsx.", "excel_write", "Sales.xlsx")
    expected = load_workbook(tmp_path / "Sales.xlsx")
    expected.active["A2"] = "Marketing"
    assert list(load_workbook(output(events)).active.values) == list(expected.active.values)
    _, events = ask("Filter Sales.xlsx to rows where Revenue is greater than 1000 and create a chart of Revenue by Department.",
                    "data_filter chart_create", "Sales.xlsx")
    assert list(load_workbook(output(events, 0)).active.values) == [
        ("Department", "Revenue"), ("Ops", 1200), ("Design", 1799.9), ("Sales", 1700)]
    chart = Image.open(output(events))
    assert chart.size == (1280, 350)
    # Sample the three bars at a threshold between the first and last values.
    assert [chart.getpixel((940, y)) == (0, 125, 121) for y in (130, 200, 270)] == [False, True, True]
    _, events = ask("Fill the Word template by replacing {{name}} with Ana.", "word_apply_template", "Invite.docx")
    assert Document(output(events)).paragraphs[0].text == "Dear Ana, welcome to Oslo."
    _, events = ask("Create a Word report titled Travel with a sentence about London and a PDF copy.",
                    "word_create file_convert", fresh=True)
    assert "London" in " ".join(p.text for p in Document(output(events, 0)).paragraphs)
    assert "London" in PdfReader(output(events)).pages[0].extract_text()
    assert "London" in ask("Read page 1 of the PDF. Which city is mentioned?", "pdf_read")[0]
    _, events = ask("Merge the PDFs in this order: South.pdf then North.pdf.", "pdf_merge", "North.pdf", "South.pdf")
    assert [p.extract_text().strip() for p in PdfReader(output(events)).pages] == ["South office", "North office"]
    assert "Berlin" in ask("Read the text file. Where is the meeting?", "file_read_text", "Memo.txt")[0]
    _, events = ask("Find files containing Memo.", "file_search")
    assert [f["name"] for f in events[0]["matches"]] == ["Memo.txt"]
    assert "33 bytes" in ask("How big is Memo.txt?", "file_info")[0]
    assert "Oslo" in ask("Read this Word document. Which city is mentioned?", "word_read", "Invite.docx")[0]
    cells, _ = ask("Show cells A1:B3 in Sales.xlsx.", "excel_read", "Sales.xlsx")
    assert json.loads(cells) == [["Department", "Revenue"], ["Design", 100.1], ["Ops", 1200]]
    _, events = ask("Create a PowerPoint presentation on onboarding with slides on orientation and training.",
                    "ppt_create", fresh=True)
    slides = Presentation(output(events)).slides
    assert len(slides) >= 3
    headings = [s.shapes.title.text.casefold() for s in slides if s.shapes.title]
    assert all(any(topic in h for h in headings) for topic in ("orientation", "training")), headings
    _, events = ask(REPORT, " ".join(STEPS), "Sales.xlsx")
    artifacts = verify_files(server, events)
    assert "1 page" in ask("How many pages are in the latest PDF?", "pdf_inspect")[0]
    assert "Revenue — 0 missing, 7 numeric" in ask("Profile missing values in Sales.xlsx.", "data_profile")[0]
    _, events = ask("List my saved files.", "file_list")
    assert {f["id"] for f in artifacts} <= {f["id"] for f in events[0]["matches"]}
    for key, data in originals.items():
        assert server.get("/api/files/" + key).content == data
    _, events = ask("Filter Sales.xlsx to Revenue over 1000 and rank departments by total Revenue.",
                    "excel_inspect data_aggregate", "Sales.xlsx")
    assert list(load_workbook(output(events)).active.values)[1:] == [("Design", 1799.9), ("Sales", 1700), ("Ops", 1200)]
    _, events = ask("Profile missing values in Sales.xlsx and export the profile to Excel.",
                    "data_profile excel_create", "Sales.xlsx")
    assert list(load_workbook(output(events)).active.values)[-1] == ("Revenue", 0, 7)
    vi, _ = ask("Hãy kiểm tra số trang của PDF.", "pdf_inspect", "North.pdf")
    # Both a Vietnamese answer and a translated English answer can report the exact count.
    assert re.findall(r"\d+", vi) == ["1"] and re.search(r"\b(?:trang|page)\b", vi, re.I), vi
    located, vi = ask("Tìm chỗ nhắc đến \"Berlin\" trong tài liệu này.", "office_search_content", "Memo.txt")
    assert vi[0]["status"] == "done" and "meeting is at nine in Berlin" in located
    assert seen & BASE_NAMES == BASE_NAMES
    assert not pg.errors
    pg.context.close()
