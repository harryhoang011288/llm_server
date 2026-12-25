"""Numbered Word body paragraphs, review and mail merge on copies."""
import difflib
import io
import re
from bisect import bisect_right
from itertools import accumulate
from typing import Annotated

from pydantic import Field

from llmserver.office_mcp import OfficeError, tool
from llmserver.word_text import FALLBACK, Numbers, all_paragraphs, paragraph_text, pieces
from ._mcp_archive import archive
from ._mcp_files import FileId
from ._mcp_reports import Body, blocks, save_word, word
from ._mcp_tables import require, table

Short = Annotated[str, Field(min_length=1, max_length=500)]
FIELD = re.compile(r"\{\{([^{}]+)\}\}")


def paragraphs(doc):
    seen = set()
    for block in blocks(doc):
        if isinstance(block, list):
            for cell in block:
                # A merged cell appears repeatedly in row.cells.
                if cell._tc not in seen:
                    seen.add(cell._tc)
                    yield from paragraphs(cell)
        else:
            yield block


def rewrite(paragraph, pattern, replacement, budget):
    """Edit the matches in a paragraph element back to front. The rest stays as it is: styles, links and pictures."""
    found = list(pieces(paragraph, []))
    texts = [text for _, text in found]
    changes = list(pattern.finditer("".join(texts)))
    budget[0] -= len(changes)
    require(budget[0] >= 0, "Too many replacements.")
    ends, touched = [0, *accumulate(map(len, texts))], set()
    for m in reversed(changes):
        a, b = m.span()
        text = replacement(m)
        budget[1] -= len(text)
        require(budget[1] >= 0, "Replacement output too large.")
        i, j = bisect_right(ends, a) - 1, bisect_right(ends, b - 1) - 1
        right = texts[j][b - ends[j]:]
        texts[i:j + 1] = [texts[i][:a - ends[i]] + text] + [""] * (j - i)
        texts[j] += right
        touched.update(range(i, j + 1))
    for i in touched:
        put(found[i][0], texts[i])
    return len(changes)


def put(node, text):
    """Write text in the place of a w:t, a tab or a line break."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    new = []
    for part in filter(None, re.split(r"([\n\t])", text)):
        new.append(OxmlElement({"\n": "w:br", "\t": "w:tab"}.get(part, "w:t")))
        if part not in "\n\t":
            new[-1].text = part
            new[-1].set(qn("xml:space"), "preserve")
    run = node.getparent()
    at = run.index(node)
    run[at:at + 1] = new


def fields(doc):
    """The names in its {{name}} fields, in their order."""
    return list(dict.fromkeys(key for p in all_paragraphs(doc) for key in FIELD.findall(paragraph_text(p))))


def body_paragraph(doc, index):
    items = doc.paragraphs
    require(1 <= index <= len(items), f"Choose a paragraph between 1 and {len(items)}.")
    return items[index-1]


@tool(writes=True)
def word_edit(store, file_id: FileId, text: Body, paragraph: int = 0, section: str = "",
              filename: str = "Edited.docx"):
    """Edit a 1-based body paragraph or a named heading's text section. Supply exactly one target."""
    doc = word(store, file_id)
    require(bool(paragraph) != bool(section), "Choose either paragraph or section.")
    if section:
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
    for target, line in zip(targets, lines):
        require(not target._p.xpath(".//w:drawing|.//w:fldChar|.//w:hyperlink"), "Use a plain text paragraph.")
        if target.runs:
            target.runs[0].text = line
            for run in target.runs[1:]:
                run.text = ""
        else:
            target.add_run(line)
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
def word_apply_template(store, file_id: FileId, replacements: dict[str, str], filename: str = "Filled.docx"):
    """Fill {{name}} fields in a DOCX, also in its header and footer. Pass replacements like {"name":"Ana"}. Saves a copy."""
    doc = word(store, file_id)
    found = fields(doc)
    missing = [key for key in found if key not in replacements]
    if missing:
        raise OfficeError("MISSING_FIELD", f"Supply a value for {', '.join(missing[:20])}.")
    require(found and set(found) == set(replacements), "Match every replacement key to a {{field}} in the template.")
    budget = [10000, 500000]
    for p in all_paragraphs(doc):
        rewrite(p, FIELD, lambda m: replacements[m[1]], budget)
    return save_word(store, doc, filename)


@tool(writes=True)
def word_mail_merge(store, file_id: FileId, data_file_id: FileId, sheet: str = "", filename: str = "Letters.zip"):
    """Fill DOCX {{column}} placeholders from 1–100 XLSX or CSV rows. Return one ZIP of numbered letters."""
    from docx import Document
    headers, rows = table(store, data_file_id, sheet)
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
