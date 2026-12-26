"""Structural document and presentation edits, exact routing and isolated print export."""
import asyncio
from io import BytesIO
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pypdf import PdfReader
import pytest

from llmserver.office_mcp import OfficeError
from office_tools import _office_print
from test_office_chain_verify import Files, checked, reject, serialize
from test_office_targets import binding, plan


@pytest.mark.parametrize("text,target", [
    ('Set the header to "Sales".', "header"),
    ('Đổi chân trang thành “Sales”.', "footer"),
    ('Update table 1, row 1, column 2 to "Sales".', "table:1,1,2"),
    ('Đặt bảng 1, hàng 1, cột 2 thành “Sales”.', "table:1,1,2"),
])
def test_word_target(text, target):
    args = binding(plan(text, "file.docx"), "word_edit")
    assert args["target"] == target
    args["file_id"] = "file.docx"
    doc = Document()
    doc.add_paragraph("Keep")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Keep"
    files = Files({args["file_id"]: serialize(doc)})
    _, data = checked(files, "word_edit", **args)
    doc = Document(BytesIO(data))
    assert doc.paragraphs[0].text == doc.tables[0].cell(0, 0).text == "Keep"
    assert doc.sections[0].header.paragraphs[0].text == ("Sales" if target == "header" else "")
    assert doc.sections[0].footer.paragraphs[0].text == ("Sales" if target == "footer" else "")
    assert doc.tables[0].cell(0, 1).text == ("Sales" if target.startswith("table") else "")
    reject(files, "word_edit", args, {}, "docx", files["file.docx"])
    doc.paragraphs[0].text = "Changed"
    reject(files, "word_edit", args, {}, "docx", serialize(doc))


def test_ambiguous_word_targets_are_refused():
    doc = Document()
    doc.add_paragraph("Keep")
    doc.sections[0].different_first_page_header_footer = True
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1))
    files = Files({"file.docx": serialize(doc)})
    for target in ["header", "table:1,1,2", "table:0,1,2", "table:1,1,9"]:
        with pytest.raises(OfficeError):
            checked(files, "word_edit", file_id="file.docx", target=target, text="Unsafe")


def test_word_template_preserves_run_styles():
    doc = Document()
    p = doc.add_paragraph()
    p.add_run("Dear ").bold = True
    p.add_run("{{Na").italic = True
    p.add_run("me}}.")
    files = Files({"file.docx": serialize(doc)})
    _, data = checked(files, "word_apply_template", file_id="file.docx", replacements={"Name": "Mai"})
    p = Document(BytesIO(data)).paragraphs[0]
    assert p.text == "Dear Mai." and p.runs[0].bold and p.runs[1].italic


def deck():
    doc = Presentation()
    for title in ["First", "Second", "Third"]:
        slide = doc.slides.add_slide(doc.slide_layouts[1])
        slide.shapes.title.text = title
        slide.notes_slide.notes_text_frame.text = "Keep " + title
    return serialize(doc)


@pytest.mark.parametrize("text", ["Move slide 1 to position 3.", "Chuyển trang chiếu 1 đến vị trí 3."])
def test_slide_move(text):
    args = binding(plan(text, "deck.pptx"), "ppt_edit_slide")
    args["file_id"] = "deck.pptx"
    files = Files({args["file_id"]: deck()})
    _, data = checked(files, "ppt_edit_slide", **args)
    slides = Presentation(BytesIO(data)).slides
    assert [s.shapes.title.text for s in slides] == ["Second", "Third", "First"]
    assert slides[2].notes_slide.notes_text_frame.text == "Keep First"
    reject(files, "ppt_edit_slide", args, {}, "pptx", files[args["file_id"]])


def test_title_body_and_notes_stay_on_the_same_slide():
    files = Files({"deck.pptx": deck()})
    args = dict(file_id="deck.pptx", slide=2, title="Mới", body="Content", notes="Friday", move_to=1)
    _, data = checked(files, "ppt_edit_slide", **args)
    saved = Presentation(BytesIO(data))
    slide = saved.slides[0]
    assert (slide.shapes.title.text, slide.placeholders[1].text, slide.notes_slide.notes_text_frame.text) == (
        "Mới", "Content", "Friday")
    slide.notes_slide.notes_text_frame.text = "stale"
    reject(files, "ppt_edit_slide", args, {}, "pptx", serialize(saved))


def test_title_change_must_preserve_body():
    files = Files({"deck.pptx": deck()})
    args = dict(file_id="deck.pptx", slide=1, title="New")
    _, data = checked(files, "ppt_edit_slide", **args)
    saved = Presentation(BytesIO(data))
    saved.slides[0].placeholders[1].text = "Unrequested"
    reject(files, "ppt_edit_slide", args, {}, "pptx", serialize(saved))
    # A matching title does not verify a requested body edit.
    reject(files, "ppt_edit_slide", {**args, "body": "New"}, {}, "pptx", data)


@pytest.mark.parametrize("request_text", [
    "Insert an editable chart from Results.csv on slide 3.",
    "Chèn biểu đồ chỉnh sửa được từ Results.csv vào slide 3.",
])
def test_native_chart(request_text):
    args = binding(plan(request_text, "deck.pptx", "Results.csv"), "ppt_insert_chart")
    assert args["file_id"] == "source000" and args["chart_file_id"] == "source001"
    args.update(file_id="deck.pptx", chart_file_id="Results.csv")
    files = Files({args["file_id"]: deck(), args["chart_file_id"]: "Branch,Sales\n0047,12\nHuế,25.5\n".encode()})
    _, data = checked(files, "ppt_insert_chart", **args)
    chart = Presentation(BytesIO(data)).slides[2].shapes[-1].chart
    assert [c.label for c in chart.plots[0].categories] == ["0047", "Huế"]
    assert chart.series[0].values == (12.0, 25.5)
    for label in ["=2+3", "https://example.org", "mailto:example@example.org", "{=42}"]:
        files[args["chart_file_id"]] = f"Branch,Sales\n{label},20\n".encode()
        with pytest.raises(OfficeError):
            checked(files, "ppt_insert_chart", **args)


@pytest.mark.parametrize("text,file", [
    ("Export this workbook to PDF.", "file.xlsx"), ("Chuyển bảng tính này sang PDF.", "file.xlsx"),
    ("Convert the presentation to PDF.", "deck.pptx"), ("Xuất bài trình chiếu này sang PDF.", "deck.pptx"),
])
def test_print_requests(text, file):
    assert binding(plan(text, file), "file_convert")["target"] == "pdf"
    mixed = plan(text, "other.docx", file)
    assert binding(mixed, "file_convert")["file_id"] == "source001"


def test_office_print_refuses_unsafe_or_unavailable(monkeypatch):
    book = Workbook()
    book.active["A1"] = "Label"
    book.active["A1"].hyperlink = "https://example.org/"
    monkeypatch.delenv("LLM_OFFICE_LIBREOFFICE", raising=False)
    with pytest.raises(OfficeError, match="external links"):
        _office_print.print_pdf(serialize(book), "xlsx")
    with pytest.raises(OfficeError, match="bubblewrap"):
        _office_print.print_pdf(deck(), "pptx")
    with pytest.raises(OfficeError, match="unencrypted"):
        _office_print.print_pdf(b"not an Office file", "xlsx")


@pytest.mark.parametrize("name,reason", [
    ("word/document.xml", "match the file extension"),
    ("ppt/embeddings/data.bin", "embedded objects"),
    ("ppt/vbaProject.bin", "macros"),
])
def test_reject_mixed_or_active_print_package(name, reason):
    package = BytesIO(deck())
    with ZipFile(package, "a") as parts:
        parts.writestr(name, "<payload />")
    with pytest.raises(OfficeError, match=reason):
        _office_print.print_pdf(package.getvalue(), "pptx")


def test_print_isolated_failure_never_falls_back(tmp_path, monkeypatch):
    root = tmp_path / "office"
    (root/"program").mkdir(parents=True)
    (root/"share").mkdir()
    for name in ["soffice", "soffice.bin"]:
        (root/"program"/name).touch()
    monkeypatch.setattr(_office_print.sys, "platform", "linux")
    monkeypatch.setenv("LLM_OFFICE_LIBREOFFICE", str(root))
    monkeypatch.setenv("SECRET", "never pass")
    attempts = []

    def timeout(args, **kwargs):
        assert args[0] == "/usr/bin/bwrap" and "--unshare-all" in args and "--share-net" not in args
        assert "--disable-userns" in args and "/usr" not in args and "/usr/local" not in args
        assert "--die-with-parent" in args and "--core=0" in args
        assert "SECRET" not in kwargs["env"]
        attempts.append(Path(args[args.index("--bind")+1]))
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(_office_print.subprocess, "run", timeout)
    with pytest.raises(OfficeError, match="timed out"):
        _office_print.print_pdf(deck(), "pptx")
    assert len(attempts) == 1 and not attempts[0].exists()


@pytest.mark.skipif(not os.environ.get("LLM_OFFICE_LIBREOFFICE"), reason="Optional isolated LibreOffice renderer")
def test_real_print_layout(tmp_path):
    from llmserver.office_worker import OfficeWorker
    from llmserver.tool_files import FileStore
    from office_tools._mcp_files import Store

    word = Document()
    word.sections[0].header.paragraphs[0].text = "Letterhead"
    word.add_paragraph("First")
    word.add_page_break()
    word.add_paragraph("Second")
    book = Workbook()
    book.active["A1"] = 250
    book.active["B1"] = "=A1*2"
    cases = [("docx", serialize(word), ["First", "Second"]), ("xlsx", serialize(book), ["500"]),
             ("pptx", deck(), ["First", "Second", "Third"])]
    store = Store(FileStore(str(tmp_path), 7), "me")
    worker = OfficeWorker(0, store.files)
    worker.start()
    try:
        for ext, raw, expected in cases:
            fid = store.save("source", ext, raw)["file_id"]
            result = worker.call("file_convert", dict(file_id=fid, target="pdf", layout=ext == "docx"), store)
            assert result["success"] and result["data"]["renderer"] == "LibreOffice" and result["verification"], result
            pdf = store.read(result["data"]["file_id"], {"pdf"})
            pages = [p.extract_text() for p in PdfReader(BytesIO(pdf)).pages]
            assert len(pages) == len(expected) and all(label in page for label, page in zip(expected, pages))
            if ext == "docx":
                assert all("Letterhead" in page for page in pages)
    finally:
        worker.close()


def test_document_edits_over_the_wire(make_server, monkeypatch):
    """Exercise public selection, worker serialization, verification, downloads and disabled rendering."""
    from test_office_mcp import call, connect, download, upload

    monkeypatch.delenv("LLM_OFFICE_LIBREOFFICE", raising=False)
    server = make_server("--model", "echo")
    word = Document()
    word.add_paragraph("Original")
    doc_id = upload(server, "memo.docx", serialize(word))
    deck_id = upload(server, "meeting.pptx", deck())
    csv_id = upload(server, "sales.csv", b"Team,Sales\nWest,55\nEast,65\n")

    async def workflow():
        async with connect(server) as session:
            async def edit(op, **args):
                reply = await session.call_tool(op, args)
                result = reply.structured_content
                assert result["success"] and result["verification"], result
                return result["data"]

            changed = await edit("edit_word", file_id=doc_id, target="footer", text="Đã duyệt")
            assert Document(download(server, changed)).sections[0].footer.paragraphs[0].text == "Đã duyệt"
            moved = await edit("edit_slides", file_id=deck_id, slide=2, move_to=1, title="Sales", notes="Quarterly")
            added = await edit("edit_slides", file_id=moved["file_id"], slide=1, chart_file_id=csv_id)
            slide = Presentation(download(server, added)).slides[0]
            assert slide.shapes.title.text == "Sales" and slide.notes_slide.notes_text_frame.text == "Quarterly"
            assert slide.shapes[-1].chart.series[0].values == (55, 65)
            reply = await session.call_tool("convert_file", {"file_id": deck_id, "to": "pdf"})
            assert reply.structured_content["error"]["code"] == "RENDERER_UNAVAILABLE"
        async with connect(server, query="?tools=classic") as session:
            await call(session, "file_convert", "RENDERER_UNAVAILABLE", file_id=doc_id, target="pdf", layout=True)
            changed = await call(session, "ppt_edit_slide", file_id=deck_id, slide=1, title="New", notes="Today")
            assert Presentation(download(server, changed)).slides[0].notes_slide.notes_text_frame.text == "Today"

    asyncio.run(workflow())
