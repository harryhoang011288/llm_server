"""Word reports, PDF export and slide decks."""

import io
import os
import re
import unicodedata
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import Annotated, Literal
from xml.sax.saxutils import escape

from pydantic import Field

from llmserver.extract import FileError, extract_text
from llmserver.office_base import OfficeError, require, tool
from llmserver.raw_files import MAX_FILE_BYTES, MAX_FILE_MB
from llmserver.word_text import Numbers, all_paragraphs, parts, word_text
from office_tools._fields import Body, Chars, FileId, Offset
from office_tools._mcp_files import page
from office_tools._office_print import print_pdf
from office_tools._tables import table
from office_tools._word import FIELD, fields, rewrite, save_word, word
from office_tools.make_file import build_pptx, parse_markdown, plain, write_blocks

Title = Annotated[str, Field(min_length=1, max_length=160)]


@lru_cache(1)
def font_path():
    """A font with Vietnamese letters. Each Linux has another folder for them, and a small one may have none: reportlab's own font lacks these letters."""
    import reportlab
    known = [Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"]
    more = (p for name in ("DejaVuSans", "LiberationSans-Regular", "NotoSans-Regular", "Arimo-Regular", "Roboto-Regular", "FreeSans", "[Aa]rial") for p in sorted(Path("/usr/share/fonts").rglob(name + ".ttf")))
    return str(next((p for p in chain(known, more) if p.is_file()), Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"))


def office_font(text=""):
    """The name of a font for reportlab that has the letters of this text. Empty boxes in a finished PDF say nothing about the cause."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "OfficeSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("OfficeSans", font_path()))
    letters = pdfmetrics.getFont("OfficeSans").face.charToGlyph
    require(not any(ord(c) not in letters and unicodedata.name(c, "").startswith("LATIN") for c in set(text)),
            "The server has no font with these letters. On Linux, an administrator can add one: sudo apt-get install fonts-dejavu-core")
    return "OfficeSans"


@tool
def word_read(store, file_id: FileId, offset: Offset = 0, limit: Chars = 4000):
    """Read DOCX body paragraphs and table rows in document order, paged by character offset."""
    doc = word(store, file_id)
    return {**page(word_text(doc), offset, limit), "inline_images": len(doc.inline_shapes)}


def report_blocks(title, content):
    """The blocks of a report below its title. Its headings start at level 1, whatever the model begins with."""
    found = parse_markdown(content)
    if title and found and found[0][0] == "heading" and plain(found[0][2]).strip().casefold() == title.strip().casefold():
        found.pop(0)
    top = min((b[1] for b in found if b[0] == "heading"), default=1) - 1
    return [("heading", b[1] - top, b[2]) if b[0] == "heading" else b for b in found]


@tool(writes=True)
def word_create(store, title: Title, content: Body, data_file_id: str = "", chart_file_id: str = "",
                filename: str = "Report.docx", include_heading: bool = True):
    """Create a Word report. Write summary paragraphs in content (Markdown). Embed exact results via data_file_id (summary XLSX) and chart_file_id (chart PNG)."""
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    doc.core_properties.title = title
    section = doc.sections[0]
    section.left_margin = section.right_margin = Inches(.85)
    section.top_margin = section.bottom_margin = Inches(.7)
    doc.styles["Normal"].font.size = Pt(11)
    doc.styles["Title"].font.color.rgb = RGBColor.from_string("143858")
    if include_heading:
        doc.add_heading(title, 0)
    write_blocks(doc, report_blocks(title if include_heading else "", content))
    if data_file_id:
        headers, rows = table(store, data_file_id)
        require(len(rows) <= 100 and len(headers) <= 8, "Use a summary with up to 100 rows and 8 columns.")
        grid = doc.add_table(rows=0, cols=len(headers))
        grid.style = "Light Shading Accent 1"
        for row in [headers, *rows]:
            for cell, value in zip(grid.add_row().cells, row):
                cell.text = "" if value is None else str(value)
    if chart_file_id:
        raw = store.read(chart_file_id, {"png"})
        doc.add_picture(io.BytesIO(raw), width=Inches(6.4))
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


def pdf(store, file_id):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(store.read(file_id, {"pdf"})))
    require(not reader.is_encrypted, "Provide an unencrypted PDF.")
    return reader


@tool
def pdf_inspect(store, file_id: FileId):
    """Inspect the page count and title of an unencrypted PDF."""
    reader = pdf(store, file_id)
    return {"pages": len(reader.pages), "title": str((reader.metadata or {}).get("/Title", ""))[:200]}


@tool
def pdf_read(store, file_id: FileId, page_number: Annotated[int, Field(ge=1)] = 1,
             offset: Offset = 0, limit: Chars = 4000):
    """Read text from one 1-based PDF page. Follow next_offset within a page. Scans require separate OCR."""
    reader = pdf(store, file_id)
    count = len(reader.pages)
    require(page_number <= count, f"Choose a page from 1 to {count}.")
    text = reader.pages[page_number-1].extract_text() or ""
    return {**page(text, offset, limit), "page": page_number, "pages": count}


@tool(writes=True)
def pdf_merge(store, file_ids: Annotated[list[FileId], Field(min_length=2, max_length=10)],
              filename: str = "Merged.pdf"):
    """Combine 2–10 unencrypted PDFs in file_ids order into a new PDF."""
    from pypdf import PdfWriter
    require(sum(store.get(fid)["size"] for fid in file_ids) <= MAX_FILE_BYTES, f"Merge inputs up to {MAX_FILE_MB} MB total.")
    writer = PdfWriter()
    for fid in file_ids:
        writer.append(pdf(store, fid))
    out = io.BytesIO()
    writer.write(out)
    return store.save(filename, "pdf", out.getvalue())


def render(doc):
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph as WordParagraph
    from PIL import Image as Bitmap
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Image, Paragraph, Table, TableStyle

    font = office_font(word_text(doc))
    out = io.BytesIO()
    report = SimpleDocTemplate(out, pagesize=A4, title=doc.core_properties.title,
                               leftMargin=48, rightMargin=48, topMargin=48, bottomMargin=48)
    story = []
    ink = colors.HexColor("#143858")

    def paragraph(value, size=11, color=ink):
        style = ParagraphStyle("Office", fontName=font, fontSize=size, textColor=color,
                               leading=size*1.35, spaceAfter=8)
        return Paragraph(escape(value).replace("\n", "<br/>"), style)

    for element, text in parts(doc.element.body, Numbers(doc)):
        if isinstance(text, list):
            width = max(map(len, text), default=0)
            if width:
                grid = Table([[paragraph(cell, 10, ink if i else colors.white) for cell in row + [""] * (width-len(row))]
                              for i, row in enumerate(text)], repeatRows=1, colWidths=[480/width]*width, spaceAfter=14)
                grid.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ink),
                                          ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
                                          ("VALIGN", (0, 0), (-1, -1), "TOP")]))
                story.append(grid)
            continue
        if text:
            style = WordParagraph(element, doc._body).style.name
            story.append(paragraph(text, {"Title": 23, "Heading 1": 16, "Heading 2": 14, "Heading 3": 12}.get(style, 11)))
        for blip in element.iter(qn("a:blip")):
            ref = blip.get(qn("r:embed"))
            if ref:
                raw = io.BytesIO(doc.part.related_parts[ref].blob)
                with Bitmap.open(raw) as bitmap:
                    w, h = bitmap.size
                    require(bitmap.format in ("PNG", "JPEG") and w*h <= 8_000_000, "Use a smaller PNG or JPEG.")
                raw.seek(0)
                scale = min(480/w, 600/h)
                story.append(Image(raw, width=w*scale, height=h*scale))
    require(story, "No report content to render.")
    report.build(story)
    return out.getvalue()


@tool(writes=True)
def file_convert(store, file_id: FileId, target: Literal["pdf", "txt"] = "pdf", filename: str = "", layout: bool = False):
    """Export DOCX to PDF or DOCX/PDF to TXT. XLSX, PPTX and layout-preserving DOCX PDF require isolated LibreOffice."""
    source = Path(store.get(file_id)["name"])
    name = filename or source.stem
    require(not layout or target == "pdf", "Choose PDF for layout-preserving export.")
    if target == "pdf":
        if layout or source.suffix.lower() in (".xlsx", ".pptx"):
            raw = store.read(file_id, {"xlsx", "docx", "pptx"})
            output = print_pdf(raw, source.suffix.lower()[1:])
            return {**store.save(name, target, output), "renderer": "LibreOffice"}
        return store.save(name, target, render(word(store, file_id)))
    raw = store.read(file_id, {"docx", "pdf"})
    try:
        return store.save(name, target, extract_text(store.get(file_id)["name"], raw).encode("utf-8"))
    except FileError as exc:
        raise OfficeError("UNREADABLE", str(exc)) from exc


@tool(writes=True)
def ppt_create(store, title: Title, content: Body, filename: str = "Presentation.pptx",
               expected_slide_count: Annotated[int, Field(ge=1)] | None = None):
    """Create PowerPoint. The title automatically adds slide 1. Supply ONLY content slides in Markdown, one ## Heading per topic with short bullets. Never add a title or welcome slide."""
    from pptx import Presentation

    blocks = parse_markdown(content)
    if blocks and blocks[0][0] == "heading":
        heading = re.sub(r"^slide\s*1\s*[:.\-–—]\s*", "", blocks[0][2].strip().casefold())
        if heading in {title.strip().casefold(), "title slide", "cover slide", "title page"}:
            # The renderer uses leading text as the cover subtitle.
            blocks.pop(0)
    blob = build_pptx(title, blocks, dense=bool(expected_slide_count))
    count = len(Presentation(io.BytesIO(blob)).slides)
    return {**store.save(filename, "pptx", blob), "slide_count": count}
