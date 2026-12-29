"""What the model gets from a file: a Word file as its reader sees it, text in the encodings that Windows
programs save, and a clear message for a file that can't be read."""
from io import BytesIO
import re
import unicodedata

from docx import Document
from docx.oxml import parse_xml
import pytest
from pypdf import PdfReader, PdfWriter

from llmserver.extract import FileError, extract_text
from llmserver.office_mcp import operations
from llmserver.passages import passages
from llmserver.raw_files import decode_text
from office_tools import _tables, analyze_table
from test_number_styles import Context, Files, step

SPACES = "xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main' " \
         "xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006'"


def run(text, tag="t"):
    return f"<w:r><w:{tag} xml:space='preserve'>{text}</w:{tag}></w:r>"


def par(*content, style="", num="", level=None):
    marks = (f"<w:pStyle w:val='{style}'/>" if style else "") + (
        "<w:numPr>" + (f"<w:ilvl w:val='{level}'/>" if level is not None else "") + f"<w:numId w:val='{num}'/></w:numPr>"
        if num else "")
    return f"<w:p><w:pPr>{marks}</w:pPr>{''.join(c if c.startswith('<') else run(c) for c in content)}</w:p>"


def table(*rows):
    def cell(text, *marks):
        return f"<w:tc><w:tcPr>{''.join(marks)}</w:tcPr>{text if text.startswith('<') else par(text)}</w:tc>"
    return "<w:tbl><w:tblPr/><w:tblGrid/>" + "".join(
        "<w:tr>" + "".join(cell(*c) if isinstance(c, tuple) else cell(c) for c in row) + "</w:tr>" for row in rows) + "</w:tbl>"


def word(*body, lists=(), styles=()):
    """A Word file from pieces of its XML. lists: (number, its levels, more), styles: (name, numbering)."""
    doc = Document()
    for name, numbering in styles:
        doc.styles[name].element.get_or_add_pPr().append(parse_xml(f"<w:numPr {SPACES}>{numbering}</w:numPr>"))
    root = doc.part.numbering_part.element
    for number, levels, more in lists:
        if levels:
            root.insert(0, parse_xml(f"<w:abstractNum {SPACES} w:abstractNumId='{number}'>" + "".join(
                f"<w:lvl w:ilvl='{i}'><w:start w:val='1'/><w:numFmt w:val='{style}'/>{extra}<w:lvlText w:val='{text}'/></w:lvl>"
                for i, (style, text, *rest) in enumerate(levels) for extra in ["".join(rest)]) + "</w:abstractNum>"))
        kind = re.search(r"kind=(\d+)", more)
        root.append(parse_xml(f"<w:num {SPACES} w:numId='{number}'><w:abstractNumId w:val='{kind[1] if kind else number}'/>"
                              + re.sub(r"kind=\d+", "", more) + "</w:num>"))
    for piece in body:
        doc.element.body.insert(len(doc.element.body) - 1, parse_xml(re.sub(r"<(w:\w+)", rf"<\1 {SPACES}", piece, count=1)))
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


CONTRACT = word(
    par("Điều 1. Bên A bán cho Bên B:"),
    table(["STT", "Tên hàng", "Số lượng", "Thành tiền"], ["1", "Máy in", "2", "9.000.000"],
          [("Tổng cộng", "<w:gridSpan w:val='3'/>"), "9.000.000"]),
    # changed from 30 to 45 days with tracked changes
    par("Điều 2. Trả tiền trong ", f"<w:del w:id='1' w:author='A'>{run('30', 'delText')}</w:del>",
        f"<w:ins w:id='2' w:author='A'>{run('45')}</w:ins>", " ngày."),
    # form fields: one in a line, one around a paragraph
    par("Họ tên: ", f"<w:sdt><w:sdtContent>{run('Nguyễn Văn An')}</w:sdtContent></w:sdt>"),
    f"<w:sdt><w:sdtContent>{par('Điều 3. Phạt 0,05% mỗi ngày.')}</w:sdtContent></w:sdt>",
    table(["Bên A", table(["Mã số thuế", "0101234567"]) + par("")]),
    par("Hai bên cùng ký tên."))


def test_word_file_in_its_order():
    """Before, all tables came at the end, merged cells three times, and form fields and insertions not at all."""
    assert extract_text("a.docx", CONTRACT).split("\n\n") == [
        "Điều 1. Bên A bán cho Bên B:",
        "STT | Tên hàng | Số lượng | Thành tiền\n1 | Máy in | 2 | 9.000.000\nTổng cộng |  |  | 9.000.000",
        "Điều 2. Trả tiền trong 45 ngày.",
        "Họ tên: Nguyễn Văn An",
        "Điều 3. Phạt 0,05% mỗi ngày.",
        "Bên A | Mã số thuế | 0101234567",
        "Hai bên cùng ký tên."]


def test_word_cells_over_several_rows_and_text_boxes():
    group = "<w:vMerge w:val='restart'/>"
    box = "<w:txbxContent>" + par("Chữ trong khung") + "</w:txbxContent>"
    toc = "<w:sdt><w:sdtPr><w:docPartObj><w:docPartGallery w:val='Table of Contents'/></w:docPartObj></w:sdtPr>" \
          f"<w:sdtContent>{par('Doanh thu 5')}</w:sdtContent></w:sdt>"
    data = word(toc, table([("Kinh doanh", group), "An"], [("", "<w:vMerge/>"), "Bình"], ["Kế toán", "Chi"], ["", ""]),
                par("Trước", f"<w:r><mc:AlternateContent><mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback>"
                             "</mc:AlternateContent></w:r>"), par("Sau"))
    assert extract_text("a.docx", data) == \
        "Kinh doanh | An\nKinh doanh | Bình\nKế toán | Chi\n\nTrước\n\nChữ trong khung\n\nSau"


# "Điều 1." comes from the heading's style, "1.1" and "a)" from the paragraph.
ARTICLES = (90, [("decimal", "Điều %1.", "<w:pStyle w:val='Heading2'/>"), ("decimal", "%1.%2"), ("lowerLetter", "%3)")], "")
NUMBERED = word(
    par("Đối tượng", style="Heading2"), par("Hàng mới.", num="90", level=1), par("Có hóa đơn.", num="90", level=1),
    par("Thanh toán", style="Heading2"), par("Trả hai lần:", num="90", level=1), par("30% khi ký", num="90", level=2),
    par("70% khi giao", num="90", level=2), par("Chuyển khoản.", num="90", level=1),
    table([par(num="91"), "Máy in"], [par(num="91"), "Giấy"]),
    table([par(num="92"), "Mực"]),   # the same kind of list, started again
    par("Bảo hành", style="Heading2"), par("12 tháng", style="ListBullet"),
    lists=[ARTICLES, (91, [("decimal", "%1")], ""),
           (92, [], "kind=91<w:lvlOverride w:ilvl='0'><w:startOverride w:val='1'/></w:lvlOverride>")],
    styles=[("Heading 2", "<w:numId w:val='90'/>")])


def test_word_numbers():
    """"What does Điều 2 say?" needs the numbers that Word shows and the file doesn't hold as text."""
    assert extract_text("a.docx", NUMBERED).split("\n\n") == [
        "Điều 1. Đối tượng", "1.1 Hàng mới.", "1.2 Có hóa đơn.", "Điều 2. Thanh toán", "2.1 Trả hai lần:",
        "a) 30% khi ký", "b) 70% khi giao", "2.2 Chuyển khoản.", "1 | Máy in\n2 | Giấy", "1 | Mực",
        "Điều 3. Bảo hành", "- 12 tháng"]


def test_word_numbers_that_never_start_again():
    """In laws, "Điều" goes on counting in the next "Chương"."""
    never = "<w:lvlRestart w:val='0'/>"
    data = word(*(par(text, num="90", level=level) for text, level in [
        ("Chung", 0), ("Phạm vi", 1), ("Đối tượng", 1), ("Quyền", 0), ("Bên A", 1), ("Bên B", 1)]),
        lists=[(90, [("upperRoman", "Chương %1."), ("decimal", "Điều %2.", never)], "")])
    assert extract_text("a.docx", data).split("\n\n") == [
        "Chương I. Chung", "Điều 1. Phạm vi", "Điều 2. Đối tượng", "Chương II. Quyền", "Điều 3. Bên A", "Điều 4. Bên B"]


def test_the_knowledge_base_finds_the_numbers():
    """A search for "Điều 2" or for what a form field holds found nothing."""
    found = passages("Quy chế.docx", NUMBERED)
    assert "Điều 2. Thanh toán" in [heading for _, heading, _ in found]
    text = "\n".join(text for *_, text in found)
    assert "2.2 Chuyển khoản." in text and "1 | Máy in\n2 | Giấy" in text and "- 12 tháng" in text
    text = "\n".join(f"{heading}\n{text}" for _, heading, text in passages("Hợp đồng.docx", CONTRACT))
    assert "trong 45 ngày" in text and "Nguyễn Văn An" in text and text.count("Tổng cộng") == 1


def test_office_steps_see_the_whole_word_file():
    """The PDF, the search and the comparison left out the same parts."""
    files = Files({"contract.docx": CONTRACT, "numbered.docx": NUMBERED,
                   "first.docx": word(par("Điều 2. Trả tiền trong 30 ngày."))})
    _, raw = step(files, "file_convert", file_id="contract.docx", target="pdf")
    text = "\n".join(p.extract_text() for p in PdfReader(BytesIO(raw)).pages)
    assert "trong 45 ngày" in text and "Nguyễn Văn An" in text and "Phạt 0,05%" in text and "0101234567" in text
    assert text.count("Tổng cộng") == 1
    _, raw = step(files, "file_convert", file_id="numbered.docx", target="pdf")
    text = PdfReader(BytesIO(raw)).pages[0].extract_text()
    assert [w in text for w in ("Điều 2. Thanh toán", "b) 70% khi giao", "2.2 Chuyển khoản.")] == [True] * 3

    def ask(name, **params):
        return operations()[name].func(params, files)
    assert "Điều 2. Trả tiền trong 45 ngày." in ask("word_read", file_id="contract.docx")["text"]
    assert ask("office_search_content", file_ids=["contract.docx"], query="45 ngày")["matches"]
    diff = ask("word_compare", file_id="first.docx", other_file_id="contract.docx")["diff"]
    assert "-Điều 2. Trả tiền trong 30 ngày." in diff and "+Điều 2. Trả tiền trong 45 ngày." in diff
    assert ask("office_check_document", file_id="numbered.docx",
               required_sections=["Điều 1. Đối tượng", "Bảo hành", "Điều 9. Khác"])["missing_sections"] == ["Điều 9. Khác"]
    _, raw = step(files, "word_edit", file_id="numbered.docx", section="Điều 3. Bảo hành", text="24 tháng")
    assert extract_text("a.docx", raw).endswith("Điều 3. Bảo hành\n\n- 24 tháng")


TONES = "\u0300\u0301\u0303\u0309\u0323"


def windows_1258(text):
    """As Windows saves Vietnamese text: most tones are letters of their own."""
    out = b""
    for ch in text:
        parts = unicodedata.normalize("NFD", ch)
        tone = "".join(c for c in parts if c in TONES)
        try:
            out += ch.encode("cp1258")
        except UnicodeEncodeError:
            out += (unicodedata.normalize("NFC", "".join(c for c in parts if c not in TONES)) + tone).encode("cp1258")
    return out


@pytest.mark.parametrize("text", [
    "Tên hàng;Số lượng;Thành tiền\nMáy in;2;9.000.000\n", "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", "Tiền", "Ngày\n25.000 đ",
    "ẲẴẶẨẪẬỂỄỆỔỖỘỞỠỢỬỮỰỲỴỶỸ ắằẳẵặấầẩẫậếềểễệốồổỗộớờởỡợứừửữự ìỉĩịỳỷỹỵòỏõọ"])
def test_vietnamese_text_saved_as_ansi(text):
    data = windows_1258(text)
    assert decode_text(data) == text and "\ufffd" not in text
    assert extract_text("a.txt", data) == text


def test_table_tools_read_vietnamese_ansi():
    data = windows_1258("Tên hàng,Số lượng\nMáy in,2\nGiấy,5\n")
    assert analyze_table.load_table(Context(**{"a.csv": data})).header == ["Tên hàng", "Số lượng"]
    headers, rows = _tables.table(Files({"a.csv": data}), "a.csv")
    assert (headers, rows) == (["Tên hàng", "Số lượng"], [["Máy in", "2"], ["Giấy", "5"]])


@pytest.mark.parametrize("text", [
    "Città;Perché\nPuò;ciò più così già lunedì", "può ciò può ciò", "Où êtes-vous? Élève, forêt, île, goût, ambiguë",
    "Größe;Straße ÄÖÜ", "São Paulo;ação;não;avô;você;pôde", "¿Qué?;Año;teléfono", "Þórður;það;Ísland;ýmir", "això;però;què",
    "Prix;25 €", "Åland;öppen", "één;coördinatie"])
def test_western_text_stays_as_it_is(text):
    assert decode_text(text.encode("cp1252")) == text


def test_utf8_with_a_letter_cut_in_half():
    """A program that cuts a cell after a number of bytes: one broken letter must not garble the others."""
    text = "Tên hàng;Số lượng\nMáy in;2\nGiấy in khổ lớn;5\n"
    assert decode_text(text.encode() + "ề".encode()[:2] + b";3") == text + "\ufffd;3"
    assert decode_text(text.encode("utf-16")) == decode_text(b"\xef\xbb\xbf" + text.encode()) == text


def test_messages_for_files_that_cannot_be_read():
    old = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)
    locked = old + "EncryptedPackage".encode("utf-16-le")
    pdf, out = PdfWriter(), BytesIO()
    pdf.add_blank_page(200, 200)
    pdf.encrypt("secret")
    pdf.write(out)
    for name, data, words in [
            ("a.xlsx", locked, "Excel file: it has a password"), ("a.docx", locked, "Word file: it has a password"),
            ("a.pptx", locked, "PowerPoint file: it has a password"), ("a.pdf", out.getvalue(), "This PDF has a password"),
            ("a.xlsx", old, "an old Office version"), ("a.docx", b"nope", "Could not read Word file"),
            ("IMG_1.heic", b"\0\0\0\x18ftypheic", ".heic files aren't supported.* pictures as JPEG"),
            ("a.ods", b"PK\3\4\0\0", ".ods files aren't supported")]:
        with pytest.raises(FileError, match=words):
            extract_text(name, data)


def test_word_file_in_the_chat(make_server):
    """From the attachment to the text the model gets."""
    s = make_server("--model", "echo")
    r = s.post("/app/v1/files/extract", files={"file": ("a.docx", NUMBERED)}, data={"keep": "true"})
    assert r.status_code == 200 and "Điều 2. Thanh toán\n\n2.1 Trả hai lần:" in r.json()["text"]
