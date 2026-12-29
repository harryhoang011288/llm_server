"""Opens, reads, changes and saves Word files for the Office steps."""
from bisect import bisect_right
import io
from itertools import accumulate
import re

from llmserver.office_base import require
from llmserver.word_text import all_paragraphs, paragraph_text, pieces
from ._xlsx import package

FIELD = re.compile(r"\{\{([^{}]+)\}\}")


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
