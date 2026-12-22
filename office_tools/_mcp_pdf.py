"""PDF copies, local OCR and a raster-only export for literal text redactions."""
import io
import os
import shutil
import subprocess
import threading
from typing import Annotated

from pydantic import Field

from llmserver.office_mcp import tool, OfficeError
from ._mcp_archive import archive
from ._mcp_files import FileId
from ._mcp_reports import pdf
from ._mcp_tables import create, require

# PDFium must never be called simultaneously on different worker threads.
_pdfium = threading.Lock()
Pages = Annotated[list[int], Field(min_length=1, max_length=50)]
Terms = Annotated[list[Annotated[str, Field(min_length=1, max_length=150)]], Field(min_length=1, max_length=30)]


@tool(writes=True)
def pdf_split(store, file_id: FileId, pages: Pages, filename: str = "Pages.zip"):
    """Extract selected 1-based pages to individual PDFs in one ZIP. Supply up to 50 distinct pages."""
    from pypdf import PdfWriter
    reader = pdf(store, file_id)
    require(len(set(pages)) == len(pages) and all(1 <= n <= len(reader.pages) for n in pages),
            f"Choose distinct pages from 1 to {len(reader.pages)}.")

    def entries():
        for n in pages:
            writer = PdfWriter()
            writer.add_page(reader.pages[n-1])
            out = io.BytesIO()
            writer.write(out)
            yield f"Page-{n:03}.pdf", out.getvalue()
    return archive(store, filename, entries())


@tool(writes=True)
def pdf_extract_tables(store, file_id: FileId, page_number: int = 1, table_number: int = 1,
                       filename: str = "Table.xlsx"):
    """Extract a ruled, selectable-text PDF table to Excel. Page and table numbers start at 1."""
    import pdfplumber
    raw = store.read(file_id, {"pdf"})
    require(1 <= page_number <= len(pdf(store, file_id).pages), "Choose an existing page.")
    with pdfplumber.open(io.BytesIO(raw), pages=[page_number]) as doc:
        page = doc.pages[0]
        require(len(page.edges) < 3000, "Page has too many lines to analyze.")
        tables = page.extract_tables()
        require(1 <= table_number <= len(tables), f"Found {len(tables)} ruled tables on page {page_number}.")
        rows = tables[table_number-1]
        require(rows and len(rows) <= 2000 and max(map(len, rows)) <= 100 and any(any(r) for r in rows),
                "Choose a text table up to 2000 rows and 100 columns.")
        return {**create(store, rows, filename), "row_count": len(rows)}


def render(page):
    w, h = page.get_size()
    require(0 < w <= 2500 and 0 < h <= 2500 and w*h <= 3_000_000, "Page is too large to render.")
    bitmap = page.render(scale=2)
    try:
        return bitmap.to_pil().convert("RGB").copy()
    finally:
        bitmap.close()


@tool
def pdf_ocr(store, file_id: FileId, page_number: int = 1):
    """Recognize text on a scanned PDF page locally. Pages start at 1. Check against the image."""
    return recognize_page(store, file_id, page_number)


def recognize_page(store, file_id, page_number):
    raw = store.read(file_id, {"pdf"})
    require(1 <= page_number <= len(pdf(store, file_id).pages), "Choose an existing page.")
    if os.name == "nt":
        from llmserver.windows_ocr import recognize
        try:
            text = recognize(raw, [page_number-1])[page_number-1]
        except ValueError as exc:
            raise OfficeError("OCR_UNAVAILABLE", str(exc)) from exc
    else:
        import pypdfium2 as pdfium
        executable = shutil.which("tesseract")
        if not executable:
            raise OfficeError("OCR_UNAVAILABLE", "Install Tesseract with English language data on the server.")
        buf = io.BytesIO()
        with _pdfium, pdfium.PdfDocument(raw) as doc:
            render(doc[page_number-1]).save(buf, format="PNG")
        process = subprocess.run([executable, "stdin", "stdout", "-l", "eng"], input=buf.getvalue(),
                                 capture_output=True, timeout=30)
        require(process.returncode == 0, "Check Tesseract English language data.")
        text = process.stdout.decode("utf-8", "replace")
    text = text.strip()
    require(text, "No text recognized on this page.")
    return {"text": text[:6000], "page": page_number, "truncated": len(text) > 6000}


@tool(writes=True)
def pdf_fill_form(store, file_id: FileId, fields: dict[str, str], filename: str = "Completed.pdf"):
    """Fill existing interactive PDF text fields by exact name. Returns a new PDF with editable fields."""
    from pypdf import PdfWriter, PdfReader
    reader = pdf(store, file_id)
    available = reader.get_fields() or {}
    supported = {k for k, v in available.items() if v.get("/FT") == "/Tx" and not int(v.get("/Ff", 0)) & 1}
    require(fields and fields.keys() <= supported, f"Choose editable text fields from {sorted(supported)[:20]}.")
    require(len(fields) <= 100 and all(len(v) <= min(2000, int(available[k].get("/MaxLen", 2000)))
                                       for k, v in fields.items()), "Too many fields or text too long.")
    writer = PdfWriter(clone_from=reader)
    writer.update_page_form_field_values(None, fields, auto_regenerate=False)
    out = io.BytesIO()
    writer.write(out)
    saved = PdfReader(io.BytesIO(out.getvalue())).get_fields() or {}
    require(all(saved.get(k, {}).get("/V") == v for k, v in fields.items()), "Could not verify saved form fields.")
    return store.save(filename, "pdf", out.getvalue())


def mask(page, image, terms, hits):
    from PIL import ImageDraw
    left, bottom, right, top = page.get_bbox()
    require(page.get_rotation() == 0 and abs(right-left-page.get_width()) < .01
            and abs(top-bottom-page.get_height()) < .01, "Use unrotated pages without custom scaling.")
    draw = ImageDraw.Draw(image)
    text = page.get_textpage()
    try:
        require(text.count_chars() > 0, "Image-only pages cannot be redacted by text.")
        for term in terms:
            search = text.search(term, consecutive=True)
            try:
                while found := search.get_next():
                    start, length = found
                    hits[term] += 1
                    require(hits[term] <= 2000, "Too many matches.")
                    for i in range(start, start+length):
                        a, b, c, d = text.get_charbox(i, loose=True)
                        x, y = 2*(a-left), 2*(top-d)
                        require(0 <= x < image.width and 0 <= y < image.height and c >= a and d >= b,
                                "Cannot locate every character safely.")
                        draw.rectangle((x-4, y-4, 2*(c-left)+4, 2*(top-b)+4), fill="black")
            finally:
                search.close()
    finally:
        text.close()


@tool(writes=True)
def pdf_redact(store, file_id: FileId, terms: Terms, filename: str = "Redacted.pdf"):
    """Remove literal searchable terms on unrotated pages. Creates an image-only copy. Inspect images manually."""
    import pypdfium2 as pdfium
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader
    require(all(t.strip() and "\x00" not in t for t in terms), "Use nonblank text terms.")
    raw = store.read(file_id, {"pdf"})
    require(not pdf(store, file_id).get_fields(), "Redaction does not support interactive forms.")
    out = io.BytesIO()
    writer = Canvas(out, pageCompression=1)
    hits = dict.fromkeys(terms, 0)
    with _pdfium, pdfium.PdfDocument(raw) as doc:
        require(1 <= len(doc) <= 20, "Redact at most 20 pages at a time.")
        pixels = 0
        for page in doc:
            pixels += page.get_width()*page.get_height()*4
            require(pixels <= 50_000_000, "Use fewer or smaller pages.")
            image = render(page)
            mask(page, image, terms, hits)
            w, h = page.get_size()
            writer.setPageSize((w, h))
            writer.drawImage(ImageReader(image), 0, 0, w, h)
            writer.showPage()
    require(all(hits.values()), "Not all terms were found. No copy saved.")
    writer.save()
    return {**store.save(filename, "pdf", out.getvalue()), "matches": sum(hits.values())}
