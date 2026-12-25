"""PDF copies, local OCR and a raster-only export for literal text redactions."""
import io
import os
import shutil
import subprocess
import threading
from typing import Annotated, Literal

from pydantic import Field

from llmserver.office_base import tool, OfficeError
from ._mcp_archive import archive
from ._mcp_files import FileId
from ._mcp_reports import pdf
from ._mcp_tables import create, require

# PDFium must never be called simultaneously on different worker threads.
_pdfium = threading.Lock()
Pages = Annotated[list[int], Field(min_length=1, max_length=50)]
Terms = Annotated[list[Annotated[str, Field(min_length=1, max_length=150)]], Field(min_length=1, max_length=30)]


@tool(writes=True)
def pdf_split(store, file_id: FileId, pages: Pages, filename: str = "Pages.zip", single_pdf: bool = False,
              rotate: Annotated[int, Field(ge=0, le=270, multiple_of=90)] = 0):
    """Export up to 50 distinct 1-based pages in order as a ZIP or one PDF. Rotate clockwise by quarter turns."""
    from pypdf import PdfWriter
    reader = pdf(store, file_id)
    require(len(set(pages)) == len(pages) and all(1 <= n <= len(reader.pages) for n in pages),
            f"Choose distinct pages from 1 to {len(reader.pages)}.")

    def extract(numbers):
        writer = PdfWriter()
        for n in numbers:
            page = writer.add_page(reader.pages[n-1])
            if rotate:
                page.rotate(rotate)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()

    if single_pdf:
        name = "Pages.pdf" if filename == "Pages.zip" else filename
        return {**store.save(name, "pdf", extract(pages)), "count": len(pages)}
    return archive(store, filename, ((f"Page-{n:03}.pdf", extract([n])) for n in pages))


@tool(writes=True)
def pdf_extract_tables(store, file_id: FileId, page_number: int = 1, table_number: int = 1,
                       filename: str = "Table.xlsx", end_page: int | None = None):
    """Export a ruled text table to Excel. For up to 20 consecutive pages, require matching repeated headers."""
    import pdfplumber
    raw = store.read(file_id, {"pdf"})
    last = page_number if end_page is None else end_page
    require(1 <= page_number <= last <= len(pdf(store, file_id).pages) and last-page_number < 20,
            "Choose 1–20 existing consecutive pages in ascending order.")
    rows = []
    with pdfplumber.open(io.BytesIO(raw), pages=list(range(page_number, last+1))) as doc:
        require(len(doc.pages) == last-page_number+1, "Could not read every requested page.")
        for n, page in enumerate(doc.pages, page_number):
            require(len(page.edges) < 3000, "Page has too many lines to analyze.")
            tables = page.extract_tables()
            require(1 <= table_number <= len(tables), f"Found {len(tables)} ruled tables on page {n}.")
            data = tables[table_number-1]
            require(data and len(data) <= 2000 and max(map(len, data)) <= 100 and any(any(r) for r in data),
                    "Choose a text table up to 2000 rows and 100 columns.")
            if last == page_number:
                rows = data
            else:
                header = [" ".join((v or "").split()) for v in data[0]]
                require(all(header) and len(header) < 100 and len(set(header + ["Source page"])) == len(header)+1
                        and len(data) > 1 and all(len(r) == len(header) for r in data),
                        f"Use a complete table with unique headers and up to 99 columns on page {n}.")
                if not rows:
                    rows.append([*header, "Source page"])
                require(rows[0][:-1] == header, f"Table headers differ on page {n}. Export this page separately.")
                require(len(rows)+len(data)-1 <= 2000, "Extract up to 2000 rows including the header.")
                rows.extend([*r, n] for r in data[1:])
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
def pdf_ocr(store, file_id: FileId, page_number: int = 1, language: Literal["auto", "en", "vi", "en+vi"] = "auto"):
    """Read one scanned PDF page, PNG or JPEG locally. Auto uses available language packs. Check against the image."""
    return recognize_page(store, file_id, page_number, language)


def _ocr_image(raw):
    from PIL import Image, ImageOps
    buf = io.BytesIO()
    with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG"]) as image:
        require(image.width * image.height <= 12_000_000 and getattr(image, "n_frames", 1) == 1,
                "Use a single PNG or JPEG of up to 12 megapixels.")
        ImageOps.exif_transpose(image).convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _tesseract(png, language):
    executable = shutil.which("tesseract")
    if not executable:
        raise OfficeError("OCR_UNAVAILABLE", "Install Tesseract and the requested English or Vietnamese data.")
    try:
        packs = subprocess.run([executable, "--list-langs"], capture_output=True, timeout=5, check=True)
        available = set(packs.stdout.decode("utf-8", "replace").splitlines())
        langs = {"en": "eng", "vi": "vie"}
        wanted = [k for k in langs if langs[k] in available] if language == "auto" else language.split("+")
        if not wanted or any(langs[k] not in available for k in wanted):
            raise OfficeError("OCR_UNAVAILABLE", "Check installed Tesseract language data for English (eng) and Vietnamese (vie).")
        process = subprocess.run([executable, "stdin", "stdout", "-l", "+".join(langs[k] for k in wanted),
                                  "-c", "tessedit_create_tsv=1"], input=png, capture_output=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OfficeError("OCR_UNAVAILABLE", "Local OCR failed or timed out. Check the language packs.") from exc
    # Use word records only. Keep line breaks for labelled invoice fields.
    lines, scores = {}, []
    for line in process.stdout.decode("utf-8", "replace").splitlines():
        fields = line.split("\t", 11)
        if len(fields) == 12 and fields[0] == "5" and fields[11].strip():
            lines.setdefault(tuple(fields[1:5]), []).append(fields[11].strip())
            scores.append(float(fields[10]))
    confidence = round(sum(scores)/len(scores), 1) if scores else None
    return "\n".join(" ".join(words) for words in lines.values()), "+".join(wanted), confidence


def recognize_page(store, file_id, page_number, language="auto"):
    is_pdf = store.get(file_id)["name"].lower().endswith(".pdf")
    if is_pdf:
        raw = store.read(file_id, {"pdf"})
        require(1 <= page_number <= len(pdf(store, file_id).pages), "Choose an existing page.")
    else:
        require(page_number == 1, "Use page 1 for a single image.")
        raw = _ocr_image(store.read(file_id, {"png", "jpg", "jpeg"}))
    if os.name == "nt" and language == "auto":
        from llmserver.windows_ocr import recognize
        try:
            text = recognize(raw, [page_number-1] if is_pdf else None)[page_number-1]
        except ValueError as exc:
            raise OfficeError("OCR_UNAVAILABLE", str(exc)) from exc
        language, confidence = "Windows profile", None
    else:
        if is_pdf:
            import pypdfium2 as pdfium
            buf = io.BytesIO()
            with _pdfium, pdfium.PdfDocument(raw) as doc:
                render(doc[page_number-1]).save(buf, format="PNG")
            raw = buf.getvalue()
        text, language, confidence = _tesseract(raw, language)
    text = text.strip()
    require(text, "No text recognized on this page.")
    return {"text": text[:6000], "page": page_number, "truncated": len(text) > 6000,
            "language": language, "mean_word_confidence": confidence}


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
