"""Translated copies of ordinary Word and PowerPoint files: their length, dates, weekdays, links, blanks and formatting."""
from io import BytesIO
import json
import threading
import unicodedata

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Pt
from pptx import Presentation
import pytest

from llmserver.office_mcp import operations
from llmserver.office_workflows import translate_segments
from office_tools._translate import same_numbers
from office_tools._weekdays import about, counts_points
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
    ("Từ 8h đến 17h30", "From 8:00 to 17:30", True),
    ("Từ 8 giờ", "From 8:30", False),
    ("Từ 8h đến 17h30", "From 8:00 AM to 5:30 PM", True),
    ("Từ 8h đến 17h30", "From 8 a.m. to 6:30 p.m.", False),
    ("Open until 5 PM", "Mở cửa đến 5 giờ chiều", True),
    ("Doanh thu quý II/2026 tăng 12% so với quý I", "Q2 2026 revenue rose 12% from Q1", True),
    ("Doanh thu quý II/2026", "Q3 2026 revenue", False),
])
def test_numbers_that_became_words(text, new, same):
    assert same_numbers(text, new) is same


@pytest.mark.parametrize("text, right, wrong", [
    ("Hai bên gặp nhau lúc 14h30 thứ 2 tuần sau", "The two parties meet at 14:30 on Monday next week", "on Tuesday"),  # "two" is a 2
    ("Hạn nộp là thứ Hai, 3 tháng 6", "The deadline is Monday, June 3", "The deadline is Tuesday, June 3"),
    ("Thứ 2, 3/6/2026", "Monday, 3/6/2026", "Tuesday, 3/6/2026"),
    ("THỨ HAI", "MONDAY", "TUESDAY"),
    ("Mở cửa từ thứ 2 đến thứ 6", "Open from Monday to Friday", "Open from Tuesday to Saturday"),
    ("Lớp học thứ 2, 4, 6 lúc 18:00", "Classes on Monday, Wednesday and Friday at 18:00", "Classes on Tuesday and Friday at 18:00"),
    ("T2-T6: 8h-17h, CN nghỉ", "Mon-Fri: 8:00-17:00, closed on Sunday", "Mon-Fri: 8:00-17:00, closed on Saturday"),
    ("Họp vào Chủ nhật", "The meeting is on Sunday", "The meeting is on Saturday"),
    ("Both sides meet on Monday", "Hai bên gặp nhau vào thứ Hai", "Hai bên gặp nhau vào thứ ba"),
    ("Closed on Wednesdays", "Đóng cửa vào thứ 4", "Đóng cửa vào thứ 3"),
    ("lundi 15 juin", "thứ Hai, ngày 15 tháng 6", "thứ Ba, ngày 15 tháng 6"),
    ("Giao hàng vào thứ 2", "月曜日に納品", "火曜日に納品"),
])
def test_weekdays_stay_the_same_day(text, right, wrong):
    """Vietnamese counts the days: "thứ 2" is Monday. A small model wrote Tuesday, and nothing noticed it."""
    assert same_numbers(text, right) and not same_numbers(text, wrong)
    assert same_numbers(unicodedata.normalize("NFD", text), right)  # a Mac writes "ứ" as three characters


@pytest.mark.parametrize("text, new", [
    ("Bên thứ ba giao hàng vào thứ 7", "The third party delivers on Saturday"), ("Đây là lần thứ hai", "This is the second time"),
    ("The second meeting is on Friday", "Cuộc họp thứ hai vào thứ Sáu"), ("The third party", "Bên thứ ba"),
    ("Doanh thu T2/2026", "Revenue in February 2026")])
def test_not_every_number_is_a_weekday(text, new):
    assert same_numbers(text, new)


@pytest.mark.parametrize("text, language, note", [
    ("Gặp nhau thứ 2 tuần sau", "English", '"thứ 2" means Monday'),
    ("Bên thứ ba trả tiền", "English", '"thứ ba" means Tuesday or third'),
    ("Từ thứ 2-6, nghỉ thứ 7, chủ nhật", "English", '"thứ 2-6" means Monday to Friday, "thứ 7" means Saturday, "chủ nhật" means Sunday'),
    ("Học thứ 3, 5 và 7 hằng tuần", "English", '"thứ 3, 5 và 7" means Tuesday, Thursday, Saturday'),
    ("Thứ 2, 5 người họp", "English", '"Thứ 2" means Monday'), ("Từ 8 giờ thứ 2 đến 6 giờ sáng", "English", '"thứ 2" means Monday'),
    ("Closed on Sundays and Monday", "tiếng Việt", '"Sundays" means chủ nhật, "Monday" means thứ hai'),
    ("Closed on Monday", "French", ""), ("Ngày 15 tháng 8", "English", "")])
def test_the_model_learns_what_the_weekdays_mean(text, language, note):
    assert about(text, language) == (f" In it, {note}." if note else "")


def test_points_are_no_weekdays():
    """"Thứ hai, …" is "Secondly, …" in a file that has a "Thứ nhất, …"."""
    points = counts_points(["Hợp đồng", "Thứ nhất, bên A giao nhà.", "Thứ hai, bên B trả tiền."])
    assert points and not counts_points(["Lịch tuần", "Thứ hai: họp giao ban"])
    assert about("Thứ hai, bên B trả tiền vào thứ 6.", "English", points) == ' In it, "Thứ hai" means secondly, "thứ 6" means Friday.'
    assert '"Thứ hai" means Monday' in about("Thứ hai, 29/6/2026", "English", points)
    assert '"Thứ hai" means Monday' in about("Thứ hai: họp giao ban", "English")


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


def test_a_wrong_weekday_is_written_again():
    asked = []

    class LateByOne:
        def stream(self, messages, cancel, **opts):
            asked.append(messages[1]["content"].split("\n")[0])
            yield "The two parties meet on Tuesday" if len(asked) == 1 else "The two parties meet on Monday"

    args = {"language": "English"}
    list(translate_segments(["Hai bên gặp nhau thứ 2"], args, LateByOne(), threading.Event(), {}, None))
    assert args["translations"] == ["The two parties meet on Monday"]
    assert len(asked) == 2 and asked[0].endswith('Return only its translation. In it, "thứ 2" means Monday.')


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
