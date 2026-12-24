"""Run explicitly with LLM_OFFICE_MODEL and LLM_OFFICE_ENGINE. No fake or prompt markers."""
import io
import os
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from test_office_mcp import operation, NEW_NAMES
from test_office_next import fixtures, check_redaction
from test_ui import page, ready

pytest_plugins = ["test_ui"]


def test_next_live(browser, make_server, tmp_path):
    server = make_server("--model", os.environ["LLM_OFFICE_MODEL"], "--llama-server", os.environ["LLM_OFFICE_ENGINE"],
                         "--device", "cpu", "--parallel", "1", "--threads", "4", "--ctx", "8192")
    exercise_catalog(browser, server, tmp_path)


def exercise_catalog(browser, server, tmp_path, ocr_available=True):
    pg = page(browser, server)
    ready(pg)
    pg.wait_for_function("!!current")
    files = fixtures()
    for name, raw in files.items():
        (tmp_path / name).write_bytes(raw)
    seen, originals = set(), {}
    failures = []

    def ask(prompt, tools, *inputs):
        print(prompt, flush=True)
        if inputs:
            pg.click("#newChat")
            pg.wait_for_function("current.messages.length === 0")
            pg.set_input_files("#fileInput", [str(tmp_path / f) for f in inputs])
            pg.wait_for_function("n => pendingFiles.filter(f=>f.id).length === n", arg=len(inputs))
            for f in pg.evaluate("pendingFiles"):
                originals[f["id"]] = files[f["name"]]
        pg.fill("#input", prompt)
        pg.press("#input", "Enter")
        pg.wait_for_function("!controller && current.messages.at(-1)?.role === 'assistant'", timeout=300000)
        msg = pg.evaluate("current.messages.at(-1)")
        events = msg.get("searches", [])
        print([(e.get("tool"), e["status"]) for e in events], msg.get("answer", "")[:350], flush=True)
        actual = [operation(e) for e in events if e["status"] == "done"]
        if actual != tools.split() or len(events) != len(actual) or not msg.get("answer"):
            failures.append((prompt, actual, msg.get("answer")))
        seen.update(actual)
        results = {}
        for e in events:
            for f in e.get("files", []):
                with pg.expect_download() as download:
                    pg.locator(f'.downloads a[href="{f["url"]}"]').last.click()
                results[operation(e)] = download.value.path().read_bytes()
        return msg.get("answer", ""), results

    median, outputs = ask("Trung vị của cột Revenue trên trang tính Sales là bao nhiêu?", "data_analyze", "Sales.xlsx")
    assert "900" in median and not outputs
    _, updated = ask('Set cells: C1 = "Account"; C2 = "0047"', "excel_batch", "Sales.xlsx")
    edited = load_workbook(io.BytesIO(updated["excel_batch"])).active
    assert edited["C1"].value == "Account" and edited["C2"].value == "0047" and edited["B2"].value == 100.1
    _, revised = ask('Update paragraph 2 to "Launch Friday", add a comment to paragraph 2 saying "Confirm date", '
                     'export as PDF and package the results in a ZIP.',
                     'word_edit word_add_comments file_convert office_package_files', "Draft.docx")
    diff, _ = ask("Compare the Word documents Draft.docx and Revision.docx.", "word_compare",
                  "Draft.docx", "Revision.docx")
    _, replaced = ask('Replace "Monday" with "Friday" throughout the Word document.', "word_find_replace", "Draft.docx")
    _, mail = ask("Run a mail merge using the Word template and attached CSV.", "word_mail_merge", "Draft.docx", "People.csv")
    _, split = ask("Split the PDF into separate files for pages 1 and 2.", "pdf_split", "Records.pdf")
    _, table = ask("Extract table 1 on page 1 of this PDF into Excel.", "pdf_extract_tables", "Records.pdf")
    if ocr_available:
        ocr, _ = ask("Run OCR on page 1 of the scanned PDF.", "pdf_ocr", "Scan.pdf")
    _, form = ask('Fill the PDF form by setting "City" to "Dublin".', "pdf_fill_form", "Form.pdf")
    _, redacted = ask('Redact "ORCHID" from this PDF.', "pdf_redact", "Records.pdf")
    slide, _ = ask("Read slide 2 including the table and speaker notes.", "ppt_read", "Deck.pptx")
    _, edits = ask('Set the title of slide 1 to "Q4 sales" and add speaker notes "Explain growth".',
                   "ppt_edit_slide ppt_speaker_notes", "Deck.pptx")
    _, brand = ask("Apply the Brand.pptx template to Deck.pptx.", "ppt_apply_template", "Deck.pptx", "Brand.pptx")
    _, insert = ask("Create a chart of Revenue by Department from Totals.csv and insert it on slide 1 of Deck.pptx.",
                    "chart_create ppt_insert_chart", "Totals.csv", "Deck.pptx")
    search, _ = ask('Find "Monday" across the attached documents.', "office_search_content", "Draft.docx", "Memo.txt")
    fields, _ = ask('Extract the fields City and Project from this memo.', "office_extract_fields", "Memo.txt")
    numbers, _ = ask("Verify the figures in Report.txt against Totals.csv.", "office_check_numbers", "Report.txt", "Totals.csv")
    review, _ = ask('Check the document for unresolved placeholders and missing sections "Schedule" and "Budget".',
                    "office_check_document", "Draft.docx")
    local, _ = ask('Search for "Monday" in Draft.docx.', "office_search_content", "Draft.docx")
    assert "Meet on Monday" in local
    count, _ = ask("How many slides are in this presentation?", "file_info", "Deck.pptx")
    assert "2 slides" in count
    _, plotted = ask("Extract a table from this PDF and create a bar chart.", "pdf_extract_tables chart_create",
                     "Records.pdf")
    from PIL import Image
    assert Image.open(io.BytesIO(plotted["chart_create"])).size == (1280, 210)
    assert not failures, failures
    assert seen & NEW_NAMES == (NEW_NAMES if ocr_available else NEW_NAMES - {"pdf_ocr"})
    assert not pg.errors
    for fid, data in originals.items():
        assert server.get("/api/files/" + fid).content == data
    assert Document(io.BytesIO(revised["word_edit"])).paragraphs[1].text == "Launch Friday"
    doc = Document(io.BytesIO(revised["word_add_comments"]))
    assert next(iter(doc.comments)).text == "Confirm date" and doc.paragraphs[1].text == "Launch Friday"
    assert "Launch Friday" in PdfReader(io.BytesIO(revised["file_convert"])).pages[0].extract_text()
    bundle = ZipFile(io.BytesIO(revised["office_package_files"]))
    assert {bundle.read(n) for n in bundle.namelist()} == {revised["word_add_comments"], revised["file_convert"]}
    assert "-Meet on Monday" in diff and "+Meet on Tuesday" in diff
    doc = Document(io.BytesIO(replaced["word_find_replace"]))
    assert doc.paragraphs[1].text == "Meet on Friday" and doc.tables[0].cell(0, 0).text == "Friday"
    letters = ZipFile(io.BytesIO(mail["word_mail_merge"]))
    assert [Document(io.BytesIO(letters.read(n))).paragraphs[-1].text for n in letters.namelist()] == [
        "Owner: Alex", "Owner: Jo"]
    pages = ZipFile(io.BytesIO(split["pdf_split"]))
    assert pages.namelist() == ["Page-001.pdf", "Page-002.pdf"]
    assert "Second page" in PdfReader(io.BytesIO(pages.read("Page-002.pdf"))).pages[0].extract_text()
    assert list(load_workbook(io.BytesIO(table["pdf_extract_tables"])).active.values) == [("Item", "Qty"), ("Pens", "12")]
    if ocr_available:
        assert "7532" in ocr
    assert PdfReader(io.BytesIO(form["pdf_fill_form"])).get_fields()["City"]["/V"] == "Dublin"
    check_redaction(io.BytesIO(redacted["pdf_redact"]))
    assert "Review" in slide and "Denver" in slide and "Ask for feedback." in slide
    deck = Presentation(io.BytesIO(edits["ppt_speaker_notes"]))
    assert deck.slides[0].shapes.title.text == "Q4 sales"
    assert deck.slides[0].notes_slide.notes_text_frame.text == "Explain growth"
    branded = Presentation(io.BytesIO(brand["ppt_apply_template"]))
    assert branded.slide_master._element.cSld.get("name") == "Brand"
    assert branded.slides[0].shapes.title.text == "Sales"
    assert str(branded.slides[0].slide_layout.slide_master.background.fill.fore_color.rgb) == "18466E"
    chart = Presentation(io.BytesIO(insert["ppt_insert_chart"]))
    assert chart.slides[0].shapes[-1].image.blob == insert["chart_create"]
    assert "Draft.docx" in search and "Memo.txt" in search and "line 1" in search
    assert "Dublin" in fields and "Atlas" in fields
    assert "1950" in numbers and "1900" in numbers and "1 mismatch" in numbers
    assert "Budget" in review and "{{Name}}" in review and "Schedule" not in review
    pg.context.close()
