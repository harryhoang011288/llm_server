"""Extended Office catalog. Generate fixtures locally and reopen artifacts independently."""
import asyncio
import io
import os
import shutil
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from office_tools._mcp_reports import font_path
from test_office_mcp import call, connect, download, NEW_NAMES, sales, upload


def fixtures():
    files = {"Sales.xlsx": sales()}
    for name, value in [("Draft", "Monday"), ("Revision", "Tuesday")]:
        doc = Document()
        doc.add_heading("Schedule", 1)
        par = doc.add_paragraph()
        par.add_run("Meet on ").bold = True
        par.add_run(value[:3])
        par.add_run(value[3:]).italic = True
        doc.add_table(1, 1).cell(0, 0).text = value
        doc.add_paragraph("Owner: {{Name}}")
        buf = io.BytesIO()
        doc.save(buf)
        files[name + ".docx"] = buf.getvalue()
    files["People.csv"] = b"Name\nAlex\nJo\n"
    files["Totals.csv"] = b"Department,Revenue\nOps,1200\nDesign,1900\n"
    files["Report.txt"] = b"Ops: 1200\nDesign: 1950"
    files["Memo.txt"] = b"Monday agenda\nCity: Dublin\nProject: Atlas"
    for name in ("Deck", "Brand"):
        deck = Presentation()
        deck.slide_master._element.cSld.set("name", name)
        if name == "Brand":
            from pptx.dml.color import RGBColor
            fill = deck.slide_master.background.fill
            fill.solid()
            fill.fore_color.rgb = RGBColor(24, 70, 110)
        deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "Sales" if name == "Deck" else "Sample"
        if name == "Deck":
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = "Review"
            slide.placeholders[1].text = "Next quarter"
            slide.notes_slide.notes_text_frame.text = "Ask for feedback."
            slide.shapes.add_table(1, 1, 1, 1, 800000, 500000).table.cell(0, 0).text = "Denver"
        buf = io.BytesIO()
        deck.save(buf)
        files[name + ".pptx"] = buf.getvalue()
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(400, 400))
    c.drawString(30, 350, "Private ORCHID")
    c.grid([30, 150, 270], [220, 250, 280])
    for x, y, s in [(40, 260, "Item"), (160, 260, "Qty"), (40, 230, "Pens"), (160, 230, "12")]:
        c.drawString(x, y, s)
    c.showPage()
    c.drawString(30, 350, "Second page")
    c.save()
    files["Records.pdf"] = buf.getvalue()
    buf = io.BytesIO()
    c = Canvas(buf)
    c.drawString(50, 730, "City")
    c.acroForm.textfield(name="City", x=50, y=680)
    c.showPage()
    c.save()
    files["Form.pdf"] = buf.getvalue()
    pic = Image.new("RGB", (950, 400), "white")
    ImageDraw.Draw(pic).text((50, 110), "Invoice: 7532", font=ImageFont.truetype(font_path(), 70), fill="black")
    buf = io.BytesIO()
    pic.save(buf, "PDF", resolution=144)
    files["Scan.pdf"] = buf.getvalue()
    return files


def check_redaction(buf):
    doc = PdfReader(buf)
    assert len(doc.pages) == 2 and not doc.get_fields()
    assert all("ORCHID" not in page.extract_text() for page in doc.pages)
    image = doc.pages[0].images[0].image.convert("RGB")
    assert image.getpixel((172, 93)) == (0, 0, 0)
    assert image.getpixel((550, 93)) == (255, 255, 255)


def test_next_catalog(make_server):
    server = make_server("--model", "echo")
    files = fixtures()
    ids = {name: upload(server, name, data) for name, data in files.items()}
    seen = set()

    async def workflow():
        async with connect(server) as s:
            async def run(name, filename=None, **args):
                if filename:
                    args["file_id"] = ids[filename]
                result = await call(s, name, **args)
                seen.add(name)
                if "file_id" in result:
                    return download(server, result)
                return result

            stats = await run("data_analyze", "Sales.xlsx", analysis={"kind": "median", "column": "Revenue"})
            assert stats["value"] == 900
            changes = [dict(kind="set", cell="C1", value="Total"), dict(kind="formula", cell="C2", formula="=SUM(B2:B8)")]
            updated = load_workbook(await run("excel_batch", "Sales.xlsx", changes=changes))
            assert updated.active["C1"].value == "Total" and updated.active["C2"].value == "=SUM(B2:B8)"
            draft = "Draft.docx"
            edit = await run("word_edit", draft, paragraph=2, text="New date")
            p = Document(edit).paragraphs[1]
            assert p.text == "New date" and p.runs[0].bold
            changes = await run("word_compare", draft, other_file_id=ids["Revision.docx"])
            assert "-Meet on Monday" in changes["diff"] and "+Meet on Tuesday" in changes["diff"]
            copy = Document(await run("word_find_replace", draft, find="Monday", replacement="Friday"))
            assert copy.paragraphs[1].text == "Meet on Friday" and copy.tables[0].cell(0, 0).text == "Friday"
            assert copy.paragraphs[1].runs[0].bold
            letters = ZipFile(await run("word_mail_merge", draft, data_file_id=ids["People.csv"]))
            assert [Document(io.BytesIO(letters.read(n))).paragraphs[-1].text for n in letters.namelist()] == [
                "Owner: Alex", "Owner: Jo"]
            review = Document(await run("word_add_comments", draft, paragraph=2, comment="Verify date"))
            assert next(iter(review.comments)).text == "Verify date"
            pages = ZipFile(await run("pdf_split", "Records.pdf", pages=[2, 1]))
            assert pages.namelist() == ["Page-002.pdf", "Page-001.pdf"]
            assert "Second page" in PdfReader(io.BytesIO(pages.read("Page-002.pdf"))).pages[0].extract_text()
            table = load_workbook(await run("pdf_extract_tables", "Records.pdf"))
            assert list(table.active.values) == [("Item", "Qty"), ("Pens", "12")]
            form = PdfReader(await run("pdf_fill_form", "Form.pdf", fields={"City": "Dublin"}))
            assert form.get_fields()["City"]["/V"] == "Dublin"
            check_redaction(await run("pdf_redact", "Records.pdf", terms=["ORCHID"]))
            deck = "Deck.pptx"
            slide = (await run("ppt_read", deck, slide=2))["slides"][0]
            assert "Denver" in slide["text"] and "feedback" in slide["notes"]
            updated = Presentation(await run("ppt_edit_slide", deck, slide=1, title="Updated"))
            assert updated.slides[0].shapes.title.text == "Updated"
            brand = Presentation(await run("ppt_apply_template", deck, template_file_id=ids["Brand.pptx"]))
            assert brand.slide_master._element.cSld.get("name") == "Brand"
            assert brand.slides[0].shapes.title.text == "Sales"
            assert str(brand.slides[0].slide_layout.slide_master.background.fill.fore_color.rgb) == "18466E"
            chart = await call(s, "chart_create", file_id=ids["Totals.csv"], title="Revenue")
            illustrated = Presentation(await run("ppt_insert_chart", deck, chart_file_id=chart["file_id"], slide=1))
            assert illustrated.slides[0].shapes[-1].image.blob == download(server, chart).read()
            notes = Presentation(await run("ppt_speaker_notes", deck, slide=1, notes="Hello"))
            assert notes.slides[0].notes_slide.notes_text_frame.text == "Hello"
            both = [ids[draft], ids["Memo.txt"]]
            found = await run("office_search_content", file_ids=both, query="Monday")
            assert {r["file"] for r in found["matches"]} == {draft, "Memo.txt"}
            fields = await run("office_extract_fields", file_ids=[ids["Memo.txt"]], fields=["City", "Project"])
            assert fields["records"][0]["fields"] == {"City": "Dublin", "Project": "Atlas"}
            check = await run("office_check_numbers", "Report.txt", data_file_id=ids["Totals.csv"])
            assert check["checked"] == 2 and check["mismatches"] == 1
            review = await run("office_check_document", draft, required_sections=["Schedule", "Budget"])
            assert review["missing_sections"] == ["Budget"] and review["issue_count"] == 1
            bundle = ZipFile(await run("office_package_files", file_ids=both))
            assert {n: bundle.read(n) for n in bundle.namelist()} == {n: files[n] for n in (draft, "Memo.txt")}
            table_doc = Document()
            grid = table_doc.add_table(rows=1, cols=2)
            grid.cell(0, 0).text, grid.cell(0, 1).text = "Ops", "1200"
            buf = io.BytesIO()
            table_doc.save(buf)
            ids["Numbers.docx"] = upload(server, "Numbers.docx", buf.getvalue())
            verified = await run("office_check_numbers", "Numbers.docx", data_file_id=ids["Totals.csv"])
            assert verified["checked"] == 1 and not verified["mismatches"]
            assert seen == NEW_NAMES - {"pdf_ocr"}
            await call(s, "word_mail_merge", "FILE_NOT_FOUND", file_id=ids[draft], data_file_id="foreignId")
            await call(s, "ppt_apply_template", "FILE_NOT_FOUND", file_id=ids[deck], template_file_id="foreignId")
            await call(s, "pdf_split", "INVALID_ARGUMENT", file_id=ids["Records.pdf"], pages=[1, 3])
            await call(s, "pdf_fill_form", "INVALID_ARGUMENT", file_id=ids["Form.pdf"], fields={"Missing": "x"})
            await call(s, "office_check_numbers", "FILE_NOT_FOUND", file_id=ids["Report.txt"], data_file_id="foreignId")
            await call(s, "pdf_redact", "INVALID_ARGUMENT", file_id=ids["Records.pdf"], terms=["unknown"])
            await call(s, "office_package_files", "FILE_NOT_FOUND", file_ids=[ids[draft], "invalidID"])
    asyncio.run(workflow())


@pytest.mark.skipif(os.name != "nt" and not shutil.which("tesseract"), reason="requires local Tesseract")
def test_scan(make_server):
    server = make_server("--model", "echo")
    fid = upload(server, "Scan.pdf", fixtures()["Scan.pdf"])

    async def workflow():
        async with connect(server) as s:
            assert "7532" in (await call(s, "pdf_ocr", file_id=fid))["text"]
    asyncio.run(workflow())


def test_extended_routing_and_approval(make_server):
    from conftest import FAKE_ENGINE
    from llmserver.office_route import route
    from test_office_chat import PLANNED, done, operation, PUBLIC

    assert not route("what is a zip file?", {"docx"})
    assert route("rank by sum and create a chart, then zip the results", {"csv"}) == [
        ("data_aggregate",), ("chart_create",), ("office_package_files",)]
    assert not route("do not redact this pdf", {"pdf"})
    assert route("tách các trang của pdf", {"pdf"}) == [("pdf_split",)]
    assert route("find the word Monday across documents".lower(), {"txt"}) == [("office_search_content",)]
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    fid = upload(server, "Draft.docx", fixtures()["Draft.docx"])
    opts = dict(**PLANNED, office_file_ids=[fid])
    prompt = ('Edit paragraph 2 to "Reviewed", add a comment on paragraph 1 saying "Check", '
              'export to PDF and zip the results. tool:edit_word {} '
              'tool:convert_file {} tool:package_files {}')
    plan = server.chat(prompt, plan_preview=True, **opts).raise_for_status().json()
    actions = ["word_edit", "word_add_comments", "file_convert", "office_package_files"]
    assert plan["plan_tools"] == [PUBLIC[n] for n in actions] + ["answer"]
    assert not server.engine_requests()
    _, events = server.stream(prompt, **opts)
    token = next(e["plan_id"] for e in events if e.get("plan_id"))
    assert [operation(ev) for ev in done(events)] == actions
    _, replay = server.stream(prompt, resume_plan={"id": token}, **opts)
    assert len(done(replay)) == 4 and all(e["reused"] for e in done(replay))
    assert all(e["selection"] == "bound" for e in done(events))
    assert not server.engine_requests()
    server.client.patch("/api/tools/word_add_comments", json={"enabled": False}).raise_for_status()
    _, denied = server.stream(prompt, **opts)
    assert not NEW_NAMES.intersection(operation(e) for e in done(denied))
