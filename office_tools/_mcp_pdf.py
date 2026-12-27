"""PDF copies, local OCR and a raster-only export for literal text redactions."""
import io
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from typing import Annotated, Literal

from pydantic import Field

from llmserver.office_base import OfficeError, require, tool
from ._fields import FileId
from ._mcp_archive import archive
from ._mcp_reports import office_font, pdf
from ._tables import create

# PDFium must never be called simultaneously on different worker threads.
_pdfium = threading.Lock()
Pages = Annotated[list[int], Field(max_length=50)]
Terms = Annotated[list[Annotated[str, Field(min_length=1, max_length=150)]], Field(min_length=1, max_length=30)]


def chosen_pages(count, pages, save="these"):
    """(the pages of the new file, those to rotate)."""
    named = [n + count + 1 if n < 0 else n for n in pages] or list(range(1, count+1))
    require(len(set(named)) == len(named) and all(1 <= n <= count for n in named), f"Choose distinct pages from 1 to {count}.")
    if save == "these":
        return named, named
    left = [n for n in range(1, count+1) if save == "all" or n not in named]
    if save in ("first", "last"):
        return named + left if save == "first" else left + named, named
    require(left, "This would remove every page.")
    return left, named if save == "all" else left


@tool(writes=True)
def pdf_split(store, file_id: FileId, pages: Pages, filename: str = "Pages.zip", single_pdf: bool = False,
              rotate: Annotated[int, Field(ge=0, le=270, multiple_of=90)] = 0, save: Literal["these", "others", "all", "first", "last"] = "these"):
    """Export up to 50 distinct 1-based pages in order as a ZIP or one PDF, or all pages for []. Page -1 is the last. save="others" removes
    these pages instead, and "first" or "last" moves them there. Rotate them clockwise by quarter turns, among all the others with save="all"."""
    from pypdf import PdfWriter
    reader = pdf(store, file_id)
    chosen, turned = chosen_pages(len(reader.pages), pages, save)
    require(single_pdf or len(chosen) <= 50, f"The PDF has {len(reader.pages)} pages. Choose up to 50 of them, such as pages 1-50.")

    def extract(numbers):
        writer = PdfWriter()
        for n in numbers:
            page = writer.add_page(reader.pages[n-1])
            if rotate and n in turned:
                page.rotate(rotate)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()

    if single_pdf:
        name = "Pages.pdf" if filename == "Pages.zip" else filename
        return {**store.save(name, "pdf", extract(chosen)), "count": len(chosen)}
    return archive(store, filename, ((f"Page-{n:03}.pdf", extract([n])) for n in chosen))


@tool(writes=True)
def pdf_extract_tables(store, file_id: FileId, page_number: int = 1, table_number: int = 1,
                       filename: str = "Table.xlsx", end_page: int | None = None):
    """Export a ruled text table to Excel. page_number 0 looks for it. For up to 20 consecutive pages, require matching repeated headers."""
    import pdfplumber
    raw, count, found = store.read(file_id, {"pdf"}), len(pdf(store, file_id).pages), {}
    if page_number == 0:
        require(table_number >= 1 and end_page is None, "Choose a page for this table.")
        page_number, table_number = _table_page(raw, min(count, 50), table_number)
        found = {"page": page_number, "note": f"The table is on page {page_number} of {count}."} if count > 1 else {}
    last = page_number if end_page is None else end_page
    require(1 <= page_number <= last <= count and last-page_number < 20, "Choose 1–20 existing consecutive pages in ascending order.")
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
    return {**create(store, rows, filename), "row_count": len(rows), **found}


def _table_page(raw, count, number):
    """(page, its place there) of a table counted from the start of the PDF."""
    import pdfplumber
    seen = 0
    with pdfplumber.open(io.BytesIO(raw), pages=list(range(1, count+1))) as doc:
        for n, page in enumerate(doc.pages, 1):
            here = len(page.extract_tables()) if 4 <= len(page.edges) < 3000 else 0
            if number <= seen + here:
                return n, number - seen
            seen += here
            page.close()
    require(seen, f"No table with lines on the first {count} pages." if count > 1 else "No table with lines on this page.")
    require(False, f"Found only {seen} table{'s' * (seen > 1)} with lines on the first {count} pages.")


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
    return {"text": text[:6000], "page": page_number, "pages": len(pdf(store, file_id).pages) if is_pdf else 1, "truncated": len(text) > 6000,
            "language": language, "mean_word_confidence": confidence}


def _inherited(field, key, default=None):
    """A value of a form field, which its group can hold for all of its parts."""
    while field is not None:
        if key in field:
            return field[key]
        field = field["/Parent"].get_object() if "/Parent" in field else None
    return default


def _show_values(writer, values):
    """Draw the values that the form's own font can't show, with a font that comes along in the file. "Nguyễn" was printed as "Nguy?n"."""
    from pypdf.generic import ArrayObject, FloatObject, NameObject
    for page in writer.pages:
        for box in page.get("/Annots") or ():
            box, names = box.get_object(), []
            part = box
            while part is not None:
                names[:0] = [str(part["/T"])] if "/T" in part else []
                part = part["/Parent"].get_object() if "/Parent" in part else None
            value = values.get(".".join(names))
            if value is None or value.encode("cp1252", "ignore").decode("cp1252") == value:
                continue
            x1, y1, x2, y2 = map(float, box["/Rect"])
            look = _inherited(box, "/MK", {})
            w, h, turn = abs(x2-x1), abs(y2-y1), int(look.get("/R", 0)) % 360
            size = (h, w) if turn in (90, 270) else (w, h)
            form = _drawn_value(value, *size, box, str(_inherited(box, "/DA", writer.root_object["/AcroForm"].get("/DA", ""))), look)
            form[NameObject("/Resources")] = form["/Resources"].clone(writer)
            if turn:
                form[NameObject("/Matrix")] = ArrayObject(map(FloatObject, {90: (0, 1, -1, 0, w, 0), 180: (-1, 0, 0, -1, w, h), 270: (0, -1, 1, 0, 0, h)}[turn]))
            box.setdefault(NameObject("/AP"), type(box)())[NameObject("/N")] = writer._add_object(form)


def _drawn_value(value, w, h, box, style, look):
    """The value as it stands in its box: border, color, size and place as the form says."""
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DecodedStreamObject, FloatObject, NameObject
    from reportlab.lib.colors import CMYKColor, Color
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen.canvas import Canvas
    font, flags = office_font(value), int(_inherited(box, "/Ff", 0))
    several, comb = flags & 1 << 12, flags & 1 << 24 and int(_inherited(box, "/MaxLen", 0))

    def color(numbers):
        numbers = [float(n) for n in numbers]
        return {1: lambda g: Color(g, g, g), 3: Color, 4: CMYKColor}[len(numbers)](*numbers) if len(numbers) in (1, 3, 4) else None
    asked = float(m[1]) if (m := re.search(r"([\d.]+)\s+Tf", style)) else 0
    border = float((box.get("/BS") or {}).get("/W", 1)) if look.get("/BC") else 0
    room, value = w - 4 - 2*border, "*" * len(value) if flags & 1 << 13 else value
    size = asked or (12 if several else min(12, max(4, .7*h)))
    lines = simpleSplit(value, font, size, room) if several else [" ".join(value.split("\n"))]
    while not asked and size > 4 and (len(lines)*size*1.2 > h - 2*border if several else stringWidth(lines[0], font, size) > room):
        size -= .5
        lines = simpleSplit(value, font, size, room) if several else lines
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=(w, h))
    for name, paint in (("/BG", dict(fill=1, stroke=0)), ("/BC", dict(fill=0, stroke=1))):
        if look.get(name) and (shade := color(look[name])):
            inset = border/2 if name == "/BC" else 0
            (canvas.setStrokeColor if paint["stroke"] else canvas.setFillColor)(shade)
            canvas.setLineWidth(border)
            canvas.rect(inset, inset, w - 2*inset, h - 2*inset, **paint)
    clip = canvas.beginPath()
    clip.rect(border, border, w - 2*border, h - 2*border)
    canvas.clipPath(clip, stroke=0)
    ink = re.search(r"((?:[\d.]+\s+){1,4})(?:g|rg|k)\b", style)
    canvas.setFillColor(color(ink[1].split()) if ink else Color(0, 0, 0))
    canvas.setFont(font, size)
    place = int(_inherited(box, "/Q", 0))
    y = h - border - size if several else (h - size*.7)/2
    for line in lines:
        if comb:        # one letter in each box
            for i, letter in enumerate(line[:comb]):
                canvas.drawCentredString((i+.5)*w/comb, y, letter)
        elif place in (1, 2):
            (canvas.drawCentredString if place == 1 else canvas.drawRightString)(w/2 if place == 1 else w - 2 - border, y, line)
        else:
            canvas.drawString(2 + border, y, line)
        y -= size*1.2
    canvas.save()
    page, form = PdfReader(out).pages[0], DecodedStreamObject()
    form.set_data(page.get_contents().get_data())
    form.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"), NameObject("/Resources"): page["/Resources"].get_object(),
                 NameObject("/BBox"): ArrayObject(map(FloatObject, (0, 0, w, h)))})
    return form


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
    _show_values(writer, fields)
    out = io.BytesIO()
    writer.write(out)
    saved = PdfReader(io.BytesIO(out.getvalue())).get_fields() or {}
    require(all(saved.get(k, {}).get("/V") == v for k, v in fields.items()), "Could not verify saved form fields.")
    return store.save(filename, "pdf", out.getvalue())


def _occurrences(letters, term):
    """The positions of the letters of each place that has the term, also where a line ends in it: "0123-" and "456" below it. PDFium's own search
    missed those, and names whose accents are letters of their own in the file. The copy still showed them."""
    flat, places = [], []
    for i, letter in enumerate(letters):
        if flat and unicodedata.combining(letter) and len(whole := unicodedata.normalize("NFC", flat[-1] + letter)) == 1:
            flat[-1] = whole
            places[-1].append(i)
        elif letter not in "\r\u00ad\u200b\ufeff":
            flat.append(letter)
            places.append([i])
    text = "".join(c.lower() if len(c.lower()) == 1 else c for c in flat)
    term = re.sub(r"\s+", " ", unicodedata.normalize("NFC", term).strip())
    term = "".join(c.lower() if len(c.lower()) == 1 else c for c in term)
    pattern = ""
    for here, after in zip(term, term[1:] + " "):
        pattern += r"\s+" if here == " " else "[-\x02\u2010\u2011\ufffe]" if here in "-\u2010\u2011" else re.escape(here)
        if here != " " != after:        # PDFium writes \x02 for the hyphen of a word that goes on in the next line
            pattern += r"(?:\x02|\ufffe|-?\s*\n\s*)?" if not (here.isalpha() and after.isalpha()) else r"(?:\x02|\ufffe|-\s*\n\s*)?"
    for found in re.finditer(f"(?=({pattern}))", text):
        yield [i for n in range(*found.span(1)) if flat[n] != "\n" for i in places[n]]


def mask(page, image, terms, hits):
    import pypdfium2.raw as raw
    from PIL import ImageDraw
    left, bottom, right, top = page.get_bbox()
    require(page.get_rotation() == 0 and abs(right-left-page.get_width()) < .01
            and abs(top-bottom-page.get_height()) < .01, "Use unrotated pages without custom scaling.")
    draw = ImageDraw.Draw(image)
    text = page.get_textpage()
    try:
        require(text.count_chars() > 0, "Image-only pages cannot be redacted by text.")
        letters = [chr(raw.FPDFText_GetUnicode(text, i)) for i in range(text.count_chars())]
        for term in terms:
            for found in _occurrences(letters, term):
                hits[term] += 1
                require(hits[term] <= 2000, "Too many matches.")
                for i in found:
                    a, b, c, d = text.get_charbox(i, loose=True)
                    x, y = 2*(a-left), 2*(top-d)
                    require(0 <= x < image.width and 0 <= y < image.height and c >= a and d >= b,
                            "Cannot locate every character safely.")
                    draw.rectangle((x-4, y-4, 2*(c-left)+4, 2*(top-b)+4), fill="black")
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
