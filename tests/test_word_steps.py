"""Word files of the Office steps: a new one shows the model's Markdown, and an edited one keeps all the rest. Decks."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt
from PIL import Image
from pptx import Presentation
import pytest

from llmserver.office_pool import PUBLIC
from llmserver.word_text import word_text
from office_tools.make_file import literal
from test_number_styles import Files, step
from test_office_chat import CHAT, done, server  # noqa: F401 (a fixture)
from test_office_mcp import upload
from test_office_split import decide  # noqa: F401 (a fixture)

VALUES = {"number": "12/2026", "code": "X1", "name": "Chị Lan", "mail": "lan@example.com", "sum": "5.000.000"}
BOX = "<w:txbxContent><w:p><w:r><w:t>Mã {{code}}, ABC</w:t></w:r></w:p></w:txbxContent>"


def template():
    """A letter with fields in its header, in a text box, over two runs, and next to a picture and a link."""
    doc, picture = Document(), BytesIO()
    Image.new("RGB", (40, 20), "red").save(picture, "PNG")
    picture.seek(0)
    doc.sections[0].header.paragraphs[0].add_run("Số: {{number}}, ABC")
    first = doc.add_paragraph()
    first.add_run().add_picture(picture)
    first.add_run("Kính gửi: ").bold = True
    first.add_run("{{name}}, ABC").font.size = Pt(16)
    link = doc.part.relate_to("https://example.com", qn("r:id")[1:].split("}")[0] + "/hyperlink", is_external=True)
    contact = doc.add_paragraph("Email {{mail}}, web ")
    contact._p.append(parse_xml(f'<w:hyperlink {nsdecls("w", "r")} r:id="{link}"><w:r><w:t>www.ABC.example</w:t></w:r></w:hyperlink>'))
    cell = doc.add_table(1, 1).cell(0, 0).paragraphs[0]
    cell.add_run("Tổng: {{s").italic = True
    cell.add_run("um}} đồng")
    # Word keeps a text box twice, the second time for its old versions.
    doc.add_paragraph()._p.append(parse_xml(
        f'<w:r {nsdecls("w")} xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:AlternateContent>'
        f"<mc:Choice Requires='wps'><w:drawing>{BOX}</w:drawing></mc:Choice><mc:Fallback><w:pict>{BOX}</w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r>"))
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def look(raw):
    """(header, text, what else is in it)"""
    doc = Document(BytesIO(raw))
    fields = [t.text for root in (doc.element.body, doc.sections[0].header._element) for t in root.iter(qn("w:t")) if "{{" in t.text]
    return doc.sections[0].header.paragraphs[0].text, word_text(doc), (
        len(doc.inline_shapes), len(doc.element.body.findall(".//" + qn("w:hyperlink"))), len(fields))


def test_a_filled_template_keeps_the_rest():
    """Before, a paragraph with a field lost its bold text, sizes, links and pictures. Fields in headers and text
    boxes stayed as they were, and a mail merge refused the file."""
    files = Files({"Letter.docx": template(), "People.csv": (",".join(VALUES) + "\n" + ",".join(VALUES.values())).encode()})
    text = "Kính gửi: Chị Lan, ABC\n\nEmail lan@example.com, web www.ABC.example\n\nTổng: 5.000.000 đồng\n\nMã X1, ABC"
    filled = step(files, "word_apply_template", file_id="Letter.docx", replacements=VALUES)[1]
    letters = step(files, "word_mail_merge", file_id="Letter.docx", data_file_id="People.csv")[1]
    for raw in (filled, ZipFile(BytesIO(letters)).read("Letter-001.docx")):
        assert look(raw) == ("Số: 12/2026, ABC", text, (1, 1, 0))
        doc = Document(BytesIO(raw))
        assert [(r.text, r.bold, r.font.size) for r in doc.paragraphs[0].runs[1:]] == [
            ("Kính gửi: ", True, None), ("Chị Lan, ABC", None, Pt(16))]
        assert [(r.text, r.italic) for r in doc.tables[0].cell(0, 0).paragraphs[0].runs] == [
            ("Tổng: 5.000.000", True), (" đồng", None)]


def test_replace_a_word_everywhere():
    result, raw = step(Files({"Letter.docx": template()}), "word_find_replace", file_id="Letter.docx", find="ABC", replacement="XYZ\nLtd")
    header, text, kept = look(raw)
    assert result["replacements"] == 4 and header == "Số: {{number}}, XYZ\nLtd" and "ABC" not in text
    assert "web www.XYZ\nLtd.example" in text and "Mã {{code}}, XYZ\nLtd" in text and kept[:2] == (1, 1)


def test_deleted_text_stays_deleted():
    """Tracked changes: Word shows the new text and keeps the old one until somebody accepts the change."""
    doc = Document()
    doc.add_paragraph("ABC, ")._p.extend(parse_xml(f'<w:{tag} {nsdecls("w")} w:id="{n}" w:author="A"><w:r><w:{text}>{own}</w:{text}></w:r></w:{tag}>')
                                         for n, (tag, text, own) in enumerate([("del", "delText", "old ABC"), ("ins", "t", "new ABC")]))
    out = BytesIO()
    doc.save(out)
    result, raw = step(Files({"Letter.docx": out.getvalue()}), "word_find_replace", file_id="Letter.docx", find="ABC", replacement="XYZ")
    changed = Document(BytesIO(raw))
    assert result["replacements"] == 2 and word_text(changed) == "XYZ, new XYZ"
    assert [t.text for t in changed.element.body.iter(qn("w:delText"))] == ["old ABC"]


def test_a_report_shows_markdown():
    text = ("# Time management\n\n## Why\n**Good planning** saves time.\n\n### Tips\n| Tip | Minutes |\n|---|---|\n| *Breaks* | 5 |\n\n"
            "1. List your tasks\n   - at work\n2. Choose three\n\nSigned:\n\n____________________\nAnna Lee\nTeam lead\n\n"
            "This paragraph is a long one, and the model wrote only one line break after it.\nThe next one.")
    files = Files({"Data.csv": b"Region,Sum\nNorth,1\nSouth,2"})
    _, raw = step(files, "word_create", title="Time management", content=text, data_file_id="Data.csv")
    doc = Document(BytesIO(raw))
    assert [(p.style.name, p.text) for p in doc.paragraphs] == [
        ("Title", "Time management"), ("Heading 1", "Why"), ("Normal", "Good planning saves time."), ("Heading 2", "Tips"),
        ("Normal", ""), ("List Number", "List your tasks"), ("List Bullet 2", "at work"), ("List Number", "Choose three"),
        ("Normal", "Signed:"), ("Normal", "____________________\nAnna Lee\nTeam lead"),
        ("Normal", "This paragraph is a long one, and the model wrote only one line break after it."), ("Normal", "The next one.")]
    assert [r.bold for r in doc.paragraphs[2].runs] == [True, None]
    assert [[c.text for c in row.cells] for t in doc.tables for row in t.rows] == [
        ["Tip", "Minutes"], ["Breaks", "5"], ["Region", "Sum"], ["North", "1"], ["South", "2"]]


@pytest.mark.parametrize("text", [
    "Do not change this.", "# 1 *not bold*, __x__ and [a](b)", "1. a\n2) b\n- c\n> d", "| a | b |\n|---|---|\n| 1 | 2 |",
    "---\n***\n___", "```\nx = 5 \\* 3\n```", "C:\\_x_\\*.txt", "a<br>b",
])
def test_an_exact_text_is_no_markdown(decide, text):  # noqa: F811
    assert literal("Do not change this.") == "Do not change this."
    chat = decide(f'Create a Word document with the exact body "{text}"')
    _, bound = chat.spec("word_create")
    _, raw = step(Files(), "word_create", title="Note", content=bound["content"], include_heading=False)
    assert "\n".join(p.text for p in Document(BytesIO(raw)).paragraphs) == text


def test_the_chat_names_a_missing_field(server):  # noqa: F811
    source = upload(server, "Letter.docx", template())
    prompt = "Fill in the Word template tool:" + PUBLIC["word_apply_template"] + ' {"replacements":{"name":"Lan"}}'
    answer, events = server.stream(prompt, office_file_ids=[source], **CHAT)
    # Before, the user got a letter with {{number}} in its header.
    assert "Supply a value for mail, sum, code, number." in answer and not done(events)


ROWS = "| a | b |\n|---|---|\n" + "\n".join(f"| {i} | {i} |" for i in range(20))


@pytest.mark.parametrize("body, slides", [
    ("\n".join(f"- Point {i} about solar panels" for i in range(18)), ["Costs"]),   # smaller text instead of two slides
    (ROWS, ["Costs"]),
    ("All prices:\n\n" + ROWS, ["Costs", "Costs (cont.)"]),                       # text and a table need two
    ("\n".join(f"- Point {i}" for i in range(70)), ["Costs"] + ["Costs (cont.)"] * 3),
])
def test_a_deck_with_a_requested_number_of_slides(body, slides):
    """One long slide more made the whole deck fail."""
    deck = dict(title="Solar", content=f"## Costs\n{body}\n\n## Summary\nThe end.")
    saved = Presentation(BytesIO(step(Files(), "ppt_create", expected_slide_count=3, **deck)[1]))
    assert [s.shapes.title.text for s in saved.slides] == ["Solar", *slides, "Summary"]
    with pytest.raises(ValueError, match="requested slide count"):
        step(Files(), "ppt_create", expected_slide_count=9, **deck)
    step(Files(), "ppt_create", title="Solar", content="## Costs\n- 1\n\n## Costs (cont.)\n- 2", expected_slide_count=3)  # its own
