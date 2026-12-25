"""Text from uploaded files (PDF, Word, Excel, text)."""
import io
import math
import re
from typing import Optional

TEXT_EXTS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml", "html", "htm", "yaml",
    "yml", "log", "ini", "toml", "cfg", "conf", "py", "js", "ts", "jsx", "tsx", "java",
    "c", "cpp", "cc", "h", "hpp", "cs", "go", "rs", "rb", "php", "sh", "ps1", "bat",
    "sql", "css", "scss", "kt", "swift", "r", "m", "lua", "pl", "tex", "rst", "srt",
}
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_FILE_CHARS = 1_000_000
# Word and Excel files are zip archives: a small upload can unpack to gigabytes (a "zip bomb").
# Checked from the archive's directory before anything is unpacked.
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024
MAX_XML_PART_BYTES = 50 * 1024 * 1024  # parts parsed whole into memory (sheets are streamed, so exempt)
MAX_ZIP_ENTRIES = 10_000


MAX_ROWS = 5000    # rows read of each sheet
PREVIEW_ROWS = 50  # rows per sheet the model sees of a spreadsheet kept for analyze_table
TABLE_EXTS = ("xlsx", "xlsm", "csv", "tsv")
PICTURE_EXTS = {"png", "jpg", "jpeg"}
PICTURE_SIDE = 1280   # pixels on the longer side of a page the chat model reads: about 1,300 tokens for A4


class FileError(Exception):
    pass


class NoPdfText(FileError):
    """A valid PDF that needs explicit scan processing."""


class NoImageText(FileError):
    """A decoded single image that can be kept for explicit Office OCR."""


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def check_zip_size(data: bytes, what: str = "file"):
    """Refuses an Office file (a zip) that would unpack to more than the limits above."""
    import io
    import zipfile
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        raise FileError(f"Could not read {what}: {e}")
    total = sum(i.file_size for i in infos)
    big_part = any(i.file_size > MAX_XML_PART_BYTES and not i.filename.startswith("xl/worksheets/")
                   for i in infos)
    if len(infos) > MAX_ZIP_ENTRIES or total > MAX_UNZIPPED_BYTES or big_part:
        raise FileError(f"This {what} unpacks to more than {MAX_UNZIPPED_BYTES // 1048576} MB "
                        "(or has a part too big to read); it can't be read here")


def _mostly_picture(page, text: str) -> bool:
    """A page without text, or a scan with only a stamp or a scanner app's line printed on it."""
    if not text:
        return True
    try:
        parts = [part.get_object() for part in page["/Resources"]["/XObject"].values()] if len(text) < 100 else []
        return any(p.get("/Subtype") == "/Image" and p["/Width"] * p["/Height"] >= 500_000 for p in parts)
    except Exception:   # no pictures, or a damaged list of them
        return False


def pdf_pages(data: bytes, look=None, scans: Optional[list] = None) -> list:
    """The text of each page. look(page, text, size, bold) gets every piece of text as it is printed.
    A page without a text layer is read by OCR where the system has it, or with `scans` only noted there."""
    import io
    try:
        from pypdf import PdfReader
    except ImportError:
        raise FileError("PDF support needs: pip install pypdf")
    try:
        reader = PdfReader(io.BytesIO(data))
        def visitor(page):
            def seen(text, cm, tm, font, size):
                look(page, text, size * math.hypot(tm[2], tm[3]) * math.hypot(cm[2], cm[3]),
                     bool(re.search("bold|black|heavy", str((font or {}).get("/BaseFont")), re.I)))
            return seen if look else None
        pages = []
        for i, p in enumerate(reader.pages):
            pages.append((p.extract_text(visitor_text=visitor(i)) or "").strip())
            if scans is not None and _mostly_picture(p, pages[-1]):
                scans.append(i)
    except Exception as e:
        raise FileError(f"Could not read PDF: {e}")
    if scans is not None:
        return pages
    missing = [i for i, text in enumerate(pages) if not text]
    if missing:
        from .windows_ocr import recognize
        try:
            for i, text in recognize(data, missing).items():
                if text.strip():
                    pages[i] = "[OCR · check against original]\n" + text
        except ValueError as exc:
            if not any(pages):
                raise NoPdfText(f"PDF has no text layer. {exc}") from exc
            for i in missing:
                pages[i] = "[No text layer. OCR unavailable.]"
    if not any(pages):
        raise NoPdfText("This PDF has no text layer (it may be a scan); it can't be read as text")
    return pages


def page_picture(filename: str, data: bytes, page: int) -> bytes:
    """One page (counted from 1) of a scanned PDF, or a picture file, as a JPEG for the chat model. b"" for an empty page."""
    import io
    from PIL import Image, ImageOps
    if filename.lower().endswith(".pdf"):
        import pypdfium2
        with pypdfium2.PdfDocument(data) as doc:
            sheet = doc[page - 1]
            image = sheet.render(scale=PICTURE_SIDE / max(*sheet.get_size(), 1)).to_pil()
    else:
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    if image.mode in ("RGBA", "LA", "PA", "P"):
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    image = image.convert("RGB")
    image.thumbnail((PICTURE_SIDE, PICTURE_SIDE))
    dark, light = image.convert("L").getextrema()
    if light - dark < 24:   # one color: nothing is written on it
        return b""
    out = io.BytesIO()
    image.save(out, "JPEG", quality=88)
    return out.getvalue()


def open_word(data: bytes):
    """The Word file as a python-docx document."""
    import io
    try:
        import docx
    except ImportError:
        raise FileError("Word support needs: pip install python-docx")
    check_zip_size(data, "Word file")
    try:
        return docx.Document(io.BytesIO(data))
    except Exception as e:
        raise FileError(f"Could not read Word file: {e}")


def sheet_rows(data: bytes) -> list:
    """[(sheet name, its rows as lists of text, whether rows were left out)]. An empty row is []."""
    import io
    try:
        import openpyxl
    except ImportError:
        raise FileError("Excel support needs: pip install openpyxl")
    check_zip_size(data, "Excel file")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise FileError(f"Could not read Excel file: {e}")
    from office_tools import _xlsx as x
    out = []
    try:
        for ws in wb.worksheets:
            flags = x.markers(wb._archive, ws._worksheet_path)
            ws.reset_dimensions()       # the size written in the file is optional and sometimes wrong
            rows, cut = [], False
            for i, record in enumerate(ws.iter_rows()):
                row = []
                for cell in record:
                    marker = flags.get(getattr(cell, "coordinate", None))
                    value = x.displayed(cell)
                    if marker == x.CACHED:
                        value = f"{value} {marker}" if value is not None else x.UNKNOWN
                    elif marker:
                        value = marker
                    row.append(value)
                if i >= MAX_ROWS:
                    cut = True
                    break
                rows.append(["" if v is None else str(v) for v in row] if any(v is not None for v in row) else [])
            out.append((ws.title, rows, cut))
    except Exception as e:
        raise FileError(f"Could not inspect Excel data: {e}") from e
    finally:
        wb.close()
    if not any(any(rows) for _, rows, _ in out):
        raise FileError("The workbook is empty")
    return out


def extract_text(filename: str, data: bytes) -> str:
    """Turns an uploaded document into plain text for the model to read."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if len(data) > MAX_FILE_BYTES:
        raise FileError("File is larger than 30 MB")

    if ext in {"png", "jpg", "jpeg"}:
        from .windows_ocr import recognize
        try:
            text = recognize(data)[0].strip()
        except ValueError as exc:
            text, reason = "", str(exc)
        else:
            reason = "No text detected in this image."
        if not text:
            # Only a fully decoded image may enter the keep-for-OCR path.
            # Decode here in the resource-limited document worker.
            from PIL import Image
            try:
                with Image.open(io.BytesIO(data), formats=["PNG" if ext == "png" else "JPEG"]) as image:
                    if image.width * image.height > 12_000_000 or getattr(image, "n_frames", 1) != 1:
                        raise FileError("Use a single image up to 12 megapixels.")
                    image.load()
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                raise FileError("Use a readable PNG or JPEG.") from exc
            raise NoImageText(reason)
        return "[OCR · check against original]\n" + text
    if ext == "pdf":
        return "\n\n".join(f"[Page {i}]\n{t}" for i, t in enumerate(pdf_pages(data), 1) if t)

    if ext == "pptx":
        from office_tools._mcp_ppt import presentation, slide_data
        try:
            deck = presentation(data)
            return "\n".join(f"[Slide {n}]\n{info['text']}\n{info['notes']}"
                             for n, info in enumerate(map(slide_data, deck.slides), 1)) or "[Empty presentation]"
        except Exception as exc:
            raise FileError("Could not read PowerPoint presentation.") from exc
    if ext == "docx":
        d = open_word(data)
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            rows = [" | ".join(c.text.strip() for c in r.cells) for r in t.rows]
            parts.append("\n".join(rows))
        return "\n\n".join(parts)

    if ext in ("xlsx", "xlsm"):
        return "\n\n".join(f"## Sheet: {title}\n" + "\n".join(["\t".join(r) for r in rows if r] + ["... (more rows not included)"] * cut)
                           for title, rows, cut in sheet_rows(data) if any(rows))

    if ext in ("doc", "xls", "ppt", "zip", "exe", "dll", "png", "jpg", "jpeg", "gif"):
        raise FileError(f".{ext} files aren't supported; try PDF, Word (.docx), Excel (.xlsx) or text")
    if ext in TEXT_EXTS or b"\x00" not in data[:4096]:
        return _decode_text(data)
    raise FileError("This doesn't look like a text file")


def table_preview(filename: str, text: str, rows: int = PREVIEW_ROWS) -> str:
    """The first rows of each sheet of a spreadsheet's text (as extract_text wrote it), with a note
    saying how many were left out, or "" for other files and sheets that are short already.
    Used when the original is kept for analyze_table, which reads the whole file itself."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in TABLE_EXTS:
        return ""
    if ext in ("xlsx", "xlsm"):
        sheets = [("## Sheet: " + part).rstrip("\n") for part in text.split("## Sheet: ")[1:]]
    else:
        sheets = [text]
    out, cut = [], False
    for sheet in sheets:
        lines = sheet.split("\n")
        head = 1 if ext in ("xlsx", "xlsm") else 0  # the "## Sheet:" line
        body = lines[head:]
        capped = bool(body) and body[-1].startswith("... (more rows")
        if capped:
            body = body[:-1]
        keep = rows + 1  # the column names, then `rows` rows
        if len(body) <= keep and not capped:
            out.append(sheet)
            continue
        cut = True
        more = len(body) - keep
        out.append("\n".join(lines[:head] + body[:keep]) +
                   f"\n... ({'at least ' if capped else ''}{more:,} more rows not shown here. The whole file is "
                   "attached: use the analyze_table tool for totals, averages, counts, filters and other exact answers.)")
    return "\n\n".join(out) if cut else ""
