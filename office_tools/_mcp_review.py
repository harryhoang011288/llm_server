"""Evidence-based search, labelled fields, spreadsheet checks and document review."""
import re
from decimal import Decimal
from typing import Annotated

from pydantic import Field

from llmserver.office_base import require, tool
from llmserver.raw_files import MAX_FILE_BYTES, MAX_FILE_MB, TEXT_EXTS, decode_text
from llmserver.word_text import Numbers, paragraph_text
from . import _numbers
from ._fields import FileId
from ._mcp_archive import FileIds
from ._mcp_ppt import load, slide_data
from ._mcp_reports import pdf
from ._numbers import number
from ._tables import table, workbook
from ._word import blocks, paragraphs, word

Labels = Annotated[list[Annotated[str, Field(min_length=1, max_length=100)]], Field(min_length=1, max_length=25)]


def sections(store, fid):
    ext = store.get(fid)["name"].rsplit(".", 1)[-1].lower()
    if ext == "pdf":
        for n, page in enumerate(pdf(store, fid).pages, 1):
            yield f"page {n}", page.extract_text() or ""
    elif ext == "docx":
        for n, par in enumerate(paragraphs(word(store, fid)), 1):
            yield f"paragraph {n}", paragraph_text(par._p)
    elif ext == "pptx":
        for n, slide in enumerate(load(store, fid).slides, 1):
            info = slide_data(slide)
            yield f"slide {n}", info["text"] + "\n" + info["notes"]
    elif ext == "xlsx":
        with workbook(store, fid) as book:
            for sheet in book.worksheets:
                require((sheet.max_column or 0) <= 100, "Use sheets up to 100 columns wide.")
                for n, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    yield f"{sheet.title}!{n}", " | ".join(str(v) for v in row if v is not None)
    else:
        for n, line in enumerate(decode_text(store.read(fid, TEXT_EXTS)).splitlines(), 1):
            yield f"line {n}", line


def content(store, fid):
    budget = 500000
    for n, (where, text) in enumerate(sections(store, fid)):
        budget -= len(text)
        require(n < 20000 and budget >= 0, "Use a smaller document or split it into sections.")
        yield where, text


def sources(store, ids):
    files = [store.get(fid) for fid in ids]
    require(sum(f["size"] for f in files) <= MAX_FILE_BYTES, f"Select up to {MAX_FILE_MB} MB total.")
    return files


@tool
def office_search_content(store, file_ids: FileIds, query: Annotated[str, Field(min_length=1, max_length=300)]):
    """Find a literal phrase across selected documents. Return up to 25 snippets with names and locations."""
    matches = []
    pattern = re.compile(re.escape(query), re.I)
    for f in sources(store, file_ids):
        for where, text in content(store, f["id"]):
            found = pattern.search(text)
            if found:
                if len(matches) == 25:
                    return {"matches": matches, "truncated": True}
                start = max(0, found.start()-60)
                matches.append({"file": f["name"], "location": where, "snippet": text[start:start+360]})
    return {"matches": matches, "truncated": False}


@tool
def office_extract_fields(store, file_ids: FileIds, fields: Labels, recognized_text: str = ""):
    """Extract named label/value lines (Label: value or Label = value) per file. Missing fields are null."""
    require(not recognized_text or len(file_ids) == 1, "Use OCR text with one source.")
    records = []
    for f in sources(store, file_ids):
        values = dict.fromkeys(fields)
        if not recognized_text and f["name"].lower().endswith(".pdf"):
            form = pdf(store, f["id"]).get_fields() or {}
            for label in fields:
                if label in form and form[label].get("/V") is not None:
                    values[label] = str(form[label]["/V"])
        parts = [("OCR", recognized_text)] if recognized_text else content(store, f["id"])
        for where, text in parts:
            for line in text.splitlines():
                pair = re.split(r"[:=]", line, maxsplit=1)
                if len(pair) == 2:
                    for field in fields:
                        if field.casefold() == pair[0].strip().casefold() and values[field] is None:
                            values[field] = pair[1].strip() or None
        records.append({"file": f["name"], "fields": values})
    return {"records": records, "source": "supplied OCR text" if recognized_text else "document"}


@tool
def office_check_numbers(store, file_id: FileId, data_file_id: FileId, sheet: str = ""):
    """Check figures against spreadsheet rows. First column is a unique label. Compare numbers on the same line."""
    headers, rows = table(store, data_file_id, sheet)
    require(2 <= len(headers) and 1 <= len(rows) <= 5000, "Supply labels and numeric columns for up to 5000 rows.")
    dots = _numbers.Dots(headers, rows)
    thousands = [dots.column(i)[0] for i in range(1, len(headers))]
    expected = {}
    for row in rows:
        label = str(row[0]).strip().casefold()
        require(row[0] is not None and label and label not in expected, "First column must contain unique labels.")
        values = [(v, number(v, t)) for v, t in zip(row[1:], thousands)]
        expected[label] = [(v, n) for v, n in values if n is not None]
    found = []

    def report_rows():
        if not store.get(file_id)["name"].lower().endswith(".docx"):
            yield from content(store, file_id)
            return
        for n, item in enumerate(blocks(word(store, file_id)), 1):
            if isinstance(item, list):
                yield f"table row at block {n}", " | ".join(cell.text for cell in item)
            else:
                yield f"paragraph at block {n}", item.text

    for where, text in report_rows():
        for line in text.splitlines():
            # The line must start with a known label. Never match a number from a different row.
            items = re.split(r"\s*[:|=]\s*|\s+(?=[$€£]?-?\d)", line.strip(), maxsplit=1)
            if len(items) == 2 and items[0].casefold() in expected and re.search(r"\d", items[1]):
                found.append((where, *items))
                require(len(found) <= 50, "Check up to 50 labelled rows at a time.")

    def compare(pattern, signs):
        checks = []
        for where, label, text in found:
            numbers, values = re.findall(pattern, text), expected[label.casefold()]
            ok = [Decimal(n.translate(signs)) for n in numbers] == [n for _, n in values]
            checks.append({"location": where, "label": label, "reported": numbers, "expected": [v for v, _ in values],
                           "match": ok})
        return checks, sum(not c["match"] for c in checks)

    # A report writes its numbers in one way, 1,234.50 or 1.234,50. Take the way that fits the table better.
    checks, mismatches = min(compare(r"-?\d+(?:,\d{3})*(?:\.\d+)?", str.maketrans("", "", ",")),
                             compare(r"-?\d+(?:\.\d{3})*(?:,\d+)?", str.maketrans(",", ".", ".")), key=lambda c: c[1])
    return {"checked": len(checks), "mismatches": mismatches, "checks": checks}


@tool
def office_check_document(store, file_id: FileId, required_sections: list[str] | None = None):
    """Find missing headings, unresolved {{fields}}, heading-level gaps and inconsistent Word heading formatting."""
    required = required_sections or []
    require(len(required) <= 30, "Use up to 30 required headings.")
    headings, issues, styles = set(), [], {}
    last = 0
    if store.get(file_id)["name"].lower().endswith(".docx"):
        doc = word(store, file_id)
        numbers = Numbers(doc)
        for n, p in enumerate(doc.paragraphs, 1):
            level, label = re.fullmatch(r"Heading (\d+)", p.style.name), numbers(p._p)
            if level:
                text = paragraph_text(p._p).strip()
                headings |= {text.casefold(), (label + text).casefold()}
                current = int(level[1])
                if current > last+1:
                    issues.append(f"Skipped heading level at paragraph {n}")
                last = current
                if p.runs:
                    r = p.runs[0]
                    style = (r.bold, r.font.name, r.font.size, r.italic)
                    if styles.setdefault(current, style) != style:
                        issues.append(f"Inconsistent heading formatting at paragraph {n}")
    else:
        headings = None
    seen = set()
    for where, text in content(store, file_id):
        if headings is None:
            seen.update(line.lstrip("# ").strip().casefold() for line in text.splitlines())
        for field in re.findall(r"\{\{[^{}]{1,100}\}\}", text):
            issues.append(f"Unresolved {field} at {where}")
    missing = [h for h in required if h.casefold() not in (headings if headings is not None else seen)]
    return {"missing_sections": missing, "issues": issues[:40], "issue_count": len(issues)}
