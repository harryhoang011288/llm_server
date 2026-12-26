"""Opens, reads, changes and saves Word files for the Office steps."""
import io

from llmserver.office_base import require
from ._xlsx import package


def word(store, file_id):
    from docx import Document
    raw = store.read(file_id, {"docx"})
    package(raw)  # Check archive and XML bounds before parsing.
    return Document(io.BytesIO(raw))


def save_word(store, doc, filename):
    out = io.BytesIO()
    doc.save(out)
    return store.save(filename, "docx", out.getvalue())


def blocks(doc):
    from docx.table import Table
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            for row in item.rows:
                yield list(row.cells)
        else:
            yield item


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
    """Edit matches back to front so text outside the matched runs retains its style."""
    runs = paragraph.runs
    original = "".join(run.text for run in runs)
    changes = list(pattern.finditer(original))
    if not changes:
        return 0
    require(original == paragraph.text and not paragraph._p.xpath(
            ".//w:drawing|.//w:fldChar|.//w:fldSimple|.//w:ins|.//w:del|.//w:object|.//w:pict"),
            "Use plain text paragraphs without embedded objects, links or fields.")
    budget[0] -= len(changes)
    require(budget[0] >= 0, "Too many replacements.")
    offsets = []
    start = 0
    for run in runs:
        offsets.append(start)
        start += len(run.text)
    from bisect import bisect_right
    for m in reversed(changes):
        a, b = m.span()
        text = replacement(m)
        budget[1] -= len(text)
        require(budget[1] >= 0, "Replacement output too large.")
        i, j = bisect_right(offsets, a)-1, bisect_right(offsets, b-1)-1
        left = runs[i].text[:a-offsets[i]]
        right = runs[j].text[b-offsets[j]:]
        runs[i].text = left + text + (right if i == j else "")
        if i != j:
            for run in runs[i+1:j]:
                run.text = ""
            runs[j].text = right
    return len(changes)
