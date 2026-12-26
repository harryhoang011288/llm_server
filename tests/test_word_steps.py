"""Word files of the Office steps: a new one shows the model's Markdown, and an exact text stays exact."""
from io import BytesIO

from docx import Document
import pytest

from office_tools.make_file import literal
from test_number_styles import Files, step
from test_office_split import decide  # noqa: F401 (a fixture)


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
