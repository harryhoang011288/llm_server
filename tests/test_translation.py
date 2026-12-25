"""Translated copies of ordinary Word and PowerPoint files: their length, dates, links, blanks and formatting."""
from io import BytesIO
import json
import threading

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Pt
from pptx import Presentation
import pytest

from llmserver.office_mcp import operations
from llmserver.office_workflows import translate_segments
from office_tools._translate import same_numbers
from test_number_styles import Files, step
from test_office_chat import CHAT, done
from test_office_mcp import download, upload
from test_office_split import decide  # noqa: F401 (a fixture)
from conftest import FAKE_ENGINE

FIELDS = "Ông/Bà: ………………… CMND số: .............."


def linked(paragraph, text, address):
    rel = paragraph.part.relate_to(address, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
                                   is_external=True)
    paragraph._p.append(parse_xml(f'<w:hyperlink {nsdecls("w", "r")} r:id="{rel}"><w:r><w:t>{text}</w:t></w:r></w:hyperlink>'))


def contract(articles=1):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Công ty ABC"
    doc.add_paragraph("Hà Nội, ngày 15 tháng 8 năm 2026")
    for n in range(1, articles + 1):
        p = doc.add_paragraph()
        p.add_run(f"Điều {n}.").bold = True
        p.add_run(" Giá thuê nhà là 12.000.000 đồng")
        p.add_run("/tháng").font.size = Pt(14)
    p = doc.add_paragraph()
    p.add_run("Bên A").bold = True
    p.add_run(": Công ty ABC")
    p = doc.add_paragraph("Liên hệ ")
    linked(p, "lan@example.com", "mailto:lan@example.com")
    p.add_run(" để biết thêm")
    doc.add_paragraph(FIELDS)
    doc.add_paragraph("BÊN A\tBÊN B\n(ký tên)")
    table = doc.add_table(1, 3)
    for cell, text in zip(table.rows[0].cells, ("Tiền cọc", "24.000.000", "https://example.com")):
        cell.text = text
    return doc


def saved(file):
    buf = BytesIO()
    file.save(buf)
    return buf.getvalue()


def segments(files, name):
    return operations()["document_translate"].func({"file_id": name, "language": "English"}, files)["segments"]


def test_a_translated_contract_keeps_its_form():
    files = Files({"contract1.docx": saved(contract())})
    parts = segments(files, "contract1.docx")
    assert parts == ["Hà Nội, ngày 15 tháng 8 năm 2026", "Điều 1.", "Giá thuê nhà là 12.000.000 đồng/tháng", "Bên A",
                     "Công ty ABC", "Liên hệ lan@example.com để biết thêm", "Ông/Bà:", "CMND số:", "BÊN A", "BÊN B", "(ký tên)",
                     "Tiền cọc", "Công ty ABC"]
    new = ["Hanoi, August 15, 2026", "Article 1.", "The rent is 12,000,000 VND a month", "Party A", "ABC Company",
           "Write to lan@example.com to know more", "Mr./Ms.:", "ID number:", "PARTY A", "PARTY B", "(signature)", "Deposit",
           "ABC Company"]
    copy = Document(BytesIO(step(files, "document_translate", file_id="contract1.docx", language="English",
                                 translations=new)[1]))
    body = [p.text for p in copy.paragraphs]
    assert body == ["Hanoi, August 15, 2026", "Article 1. The rent is 12,000,000 VND a month", "Party A: ABC Company",
                    "Write to lan@example.com to know more", "Mr./Ms.: ………………… ID number: ..............",
                    "PARTY A\tPARTY B\n(signature)"]
    assert [(r.text, bool(r.bold)) for r in copy.paragraphs[1].runs if r.text] == [
        ("Article 1.", True), (" The rent is 12,000,000 VND a month", False)]
    assert copy.paragraphs[3].hyperlinks[0].text == "lan@example.com"
    assert [c.text for c in copy.tables[0].rows[0].cells] == ["Deposit", "24.000.000", "https://example.com"]
    assert copy.sections[0].header.paragraphs[0].text == "ABC Company"
    with pytest.raises(ValueError, match="segment 3 "):
        step(files, "document_translate", file_id="contract1.docx", language="English",
             translations=[*new[:2], "The rent is 1,200,000 VND a month", *new[3:]])


def test_a_translated_deck_keeps_line_breaks_and_links():
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Kế hoạch\vnăm 2026"
    p = slide.placeholders[1].text_frame.paragraphs[0]
    p.add_run().text = "Xem "
    link = p.add_run()
    link.text, link.hyperlink.address = "example.com/gia", "https://example.com/gia"
    p.add_run().text = " nhé"
    files = Files({"deck12345.pptx": saved(deck)})
    parts = segments(files, "deck12345.pptx")
    assert parts == ["Kế hoạch", "năm 2026", "Xem example.com/gia nhé"]
    raw = step(files, "document_translate", file_id="deck12345.pptx", language="English",
               translations=["The plan", "for 2026", "Please see example.com/gia"])[1]
    slide = Presentation(BytesIO(raw)).slides[0]
    assert slide.shapes.title.text == "The plan\vfor 2026"
    assert [(r.text, r.hyperlink.address) for r in slide.placeholders[1].text_frame.paragraphs[0].runs if r.text] == [
        ("Please see ", None), ("example.com/gia", "https://example.com/gia")]


@pytest.mark.parametrize("text, new, same", [
    ("Hà Nội, ngày 15 tháng 8 năm 2026", "Hanoi, August 15, 2026", True),
    ("August 15, 2026", "ngày 15 tháng 9 năm 2026", False),
    ("Thứ 2, 30/6/2026", "Monday, June 30, 2026", True),
    ("15 août 2026", "ngày 15 tháng 8 năm 2026", True),
    ("Lập thành 02 (hai) bản", "Made in two copies", True),
    ("12.000.000 đồng", "12,000,000 VND", True),
    ("12.000.000 đồng", "1,200,000 VND", False),
    ("trước ngày 05/08/2026", "before 08/05/2026", False),
    ("tăng 12,5%", "up 5.12%", False),
    ("You may cancel within 5 days", "Bạn có thể hủy trong 6 ngày", False),
    ("Good morning", "Bonjour 3", False),
])
def test_numbers_that_became_words(text, new, same):
    assert same_numbers(text, new) is same


class Translator:
    """Always writes 1,000 in place of another amount, and never finishes a text that mentions a loop."""
    def stream(self, messages, cancel, **opts):
        text = messages[1]["content"].split("\n", 1)[1]
        yield "EN " + text.replace("5.000", "1,000")
        yield {"finish_reason": "length" if "loop" in text else "stop"}


def test_one_bad_paragraph_does_not_stop_the_translation():
    args, seen = {"language": "English"}, []
    steps = translate_segments(["Một", "Giá 5.000", "loop", "Một"], args, Translator(), threading.Event(), {}, seen.append)
    counts = []
    with pytest.raises(StopIteration) as end:
        while True:
            counts.append(next(steps))
    assert counts == [0, 1, 2, 3] and end.value.value == ["Giá 5.000", "loop"]
    assert args["translations"] == ["EN Một", "Giá 5.000", "loop", "EN Một"] and len(seen) == 5
    with pytest.raises(ValueError, match="changed numbers"):
        list(translate_segments(["loop"], args, Translator(), threading.Event(), {}, seen.append))


def test_translating_a_long_contract_in_chat(make_server):
    """It took one page at most: 40 paragraphs, 3,000 characters, and no links."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"FAKE_FUNCTIONS": json.dumps({"translate_document": {}}), "FAKE_TRANSLATION": "EN {}"})
    fid = upload(s, "Contract.docx", saved(contract(90)))
    text, events = s.stream("Translate this document into English", **{**CHAT, "file_ids": [fid]})
    copy = Document(download(s, done(events)[-1]["files"][0] | {"file_id": done(events)[-1]["files"][0]["id"]}))
    assert copy.paragraphs[90].text == "EN Điều 90. EN Giá thuê nhà là 12.000.000 đồng/tháng", text
    fid = upload(s, "Book.docx", saved(contract(900)))
    text, _ = s.stream("Translate this document into English", **{**CHAT, "file_ids": [fid]})
    assert "characters in 1,8" in text and "Up to 40,000 characters" in text


@pytest.mark.parametrize("prompt, whole", [
    ("Dịch tài liệu này sang tiếng Anh", True), ("Dịch file Word 3 trang này sang tiếng Anh", True),
    ("Translate this 10 page contract into Vietnamese", True), ("Dịch trang 2 sang tiếng Anh", False),
    ("Dịch đoạn đầu của tài liệu này sang tiếng Anh", False), ("Translate only the title into French", False),
    ("Translate the last two paragraphs of this document into Vietnamese", False)])
def test_only_whole_files_get_a_translated_copy(decide, prompt, whole):  # noqa: F811
    chat = decide(prompt, "Contract.docx")
    assert (chat is not None and chat.stages == [("document_translate",)]) is whole
