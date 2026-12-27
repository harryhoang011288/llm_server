"""Numbered Word body paragraphs, review and mail merge on copies."""
import difflib
import io
import re
from typing import Annotated

from pydantic import Field

from llmserver.office_base import require, tool
from llmserver.word_text import FALLBACK, Numbers, all_paragraphs, paragraph_text
from ._fields import Body, FileId
from ._mcp_archive import archive
from ._tables import data_rows
from ._word import FIELD, fields, paragraphs, rewrite, save_word, word

Short = Annotated[str, Field(min_length=1, max_length=500)]


def body_paragraph(doc, index):
    items = doc.paragraphs
    require(1 <= index <= len(items), f"Choose a paragraph between 1 and {len(items)}.")
    return items[index-1]


def structural_target(doc, target):
    """Select a plain single paragraph. Never silently update a linked header or a merged cell."""
    if target in ("header", "footer"):
        require(len(doc.sections) == 1 and not doc.sections[0].different_first_page_header_footer
                and not doc.settings.odd_and_even_pages_header_footer,
                "Use one section with the same header and footer on every page.")
        container = getattr(doc.sections[0], target)
    else:
        match = re.fullmatch(r"table:([1-9]\d{0,3}),([1-9]\d{0,3}),([1-9]\d{0,3})", target)
        require(match, "Choose header, footer, end or table:1,2,3 for table 1, row 2, column 3.")
        t, r, c = (int(v)-1 for v in match.groups())
        tables = doc.tables
        require(t < len(tables), "Choose an existing body table.")
        grid = tables[t]
        require(r < len(grid.rows) and c < len(grid.columns), "Choose an existing row and column.")
        row = grid.rows[r]
        require(not row.grid_cols_before and not row.grid_cols_after and
                not grid._tbl.xpath(".//w:gridSpan|.//w:vMerge|.//w:hMerge"),
                "Choose a simple table without merged or omitted cells.")
        require(c < len(row.cells), "Choose an existing column.")
        container = row.cells[c]
    require(len(container.paragraphs) == 1 and not container.tables, "Choose a target with one plain paragraph.")
    return container.paragraphs[0]


@tool(writes=True)
def word_edit(store, file_id: FileId, text: Body, paragraph: int = 0, section: str = "",
              filename: str = "Edited.docx", target: str = ""):
    """Edit a body paragraph, heading section, header, footer or table:1,2,3 (table, row, column), or add text with target="end"."""
    doc = word(store, file_id)
    require(sum(map(bool, (paragraph, section, target))) == 1, "Choose one paragraph, section or structural target.")
    if target == "end":
        require(text.strip(), "Give the text to add.")
        last = next((p for p in reversed(doc.paragraphs) if p.text.strip() and p.style.name.startswith(("Normal", "Body"))), None)
        for line in text.splitlines():
            new = doc.add_paragraph(line, last and last.style)
            if last:
                new.alignment = last.alignment
        return save_word(store, doc, filename)
    if target:
        targets, lines = [structural_target(doc, target)], [text]
    elif section:
        items, numbers = doc.paragraphs, Numbers(doc)
        headings = [i for i, p in enumerate(items) if section in (p.text, numbers(p._p) + p.text)
                    and p.style.name.startswith("Heading")]
        require(len(headings) == 1, "Specify a unique, exact heading.")
        targets = []
        for p in items[headings[0]+1:]:
            if p.style.name.startswith("Heading"):
                break
            targets.append(p)
        lines = text.splitlines()
        require(len(lines) == len(targets), f"Supply one line for each of {len(targets)} section paragraphs.")
    else:
        targets, lines = [body_paragraph(doc, paragraph)], [text]
    for paragraph_to_edit, line in zip(targets, lines):
        require(not paragraph_to_edit._p.xpath(
            ".//w:drawing|.//w:fldChar|.//w:hyperlink|.//w:fldSimple|.//w:ins|.//w:del|.//w:commentReference|"
            ".//w:object|.//w:pict|.//w:sdt"), "Use a plain text paragraph.")
        if paragraph_to_edit.runs:
            paragraph_to_edit.runs[0].text = line
            for run in paragraph_to_edit.runs[1:]:
                run.text = ""
        else:
            paragraph_to_edit.add_run(line)
    return save_word(store, doc, filename)


@tool
def word_compare(store, file_id: FileId, other_file_id: FileId):
    """Compare DOCX body and table text from original to revision. Returns a bounded unified diff."""
    def lines(fid):
        rows = [paragraph_text(p._p) for p in paragraphs(word(store, fid))]
        require(len(rows) <= 5000 and sum(map(len, rows)) <= 500000, "Compare shorter documents.")
        return rows

    diff = difflib.unified_diff(lines(file_id), lines(other_file_id), "original", "revision", lineterm="")
    text = "\n".join(diff)
    return {"different": bool(text), "diff": text[:6000], "truncated": len(text) > 6000}


@tool(writes=True)
def word_find_replace(store, file_id: FileId, find: Short, replacement: str, filename: str = "Replaced.docx"):
    """Replace all literal occurrences in a Word copy, also in tables, text boxes, headers and footers."""
    doc = word(store, file_id)
    pattern = re.compile(re.escape(find))
    budget = [10000, 500000]
    # Word keeps a second copy of a text box for its old versions.
    count = sum(rewrite(p, pattern, lambda _: replacement, budget) * (next(p.iterancestors(FALLBACK), None) is None)
                for p in all_paragraphs(doc))
    require(count, "No matching text found.")
    return {**save_word(store, doc, filename), "replacements": count}


@tool(writes=True)
def word_add_comments(store, file_id: FileId, paragraph: int, comment: Body, filename: str = "Reviewed.docx"):
    """Attach a native Word review comment to a nonempty 1-based body paragraph."""
    doc = word(store, file_id)
    target = body_paragraph(doc, paragraph)
    require(target.runs and target.text.strip(), "Select a paragraph containing text.")
    doc.add_comment(target.runs, text=comment, author="Office review", initials="OR")
    return save_word(store, doc, filename)


@tool(writes=True)
def word_mail_merge(store, file_id: FileId, data_file_id: FileId, sheet: str = "", filename: str = "Letters.zip"):
    """Fill DOCX {{column}} placeholders from 1–100 XLSX or CSV rows. Return one ZIP of numbered letters."""
    from docx import Document
    headers, rows, _ = data_rows(store, data_file_id, sheet)
    require(1 <= len(rows) <= 100, "Use 1–100 nonempty records.")
    template = word(store, file_id)
    found = fields(template)
    require(found and set(found) <= set(headers), "Match every {{field}} to an exact table header.")
    buf = io.BytesIO()
    template.save(buf)
    require(len(buf.getvalue()) * len(rows) <= 60_000_000, "Use a smaller template or fewer records.")

    def letters():
        for n, row in enumerate(rows, 1):
            doc = Document(io.BytesIO(buf.getvalue()))
            record = dict(zip(headers, row))
            require(all(record[k] not in (None, "") for k in found), f"Missing a merge value in record {n}.")
            budget = [10000, 500000]
            for p in all_paragraphs(doc):
                rewrite(p, FIELD, lambda m: str(record[m[1]]), budget)
            out = io.BytesIO()
            doc.save(out)
            yield f"Letter-{n:03}.docx", out.getvalue()

    return archive(store, filename, letters())
