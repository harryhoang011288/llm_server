"""Text from uploaded files (PDF, Word, Excel, text)."""
import io
import math
import re
from typing import Optional

from .accents import composed
from .raw_files import MAX_FILE_BYTES, MAX_FILE_MB, TEXT_EXTS, check_zip, decode_text
from .tokens import count_tokens, start_of
from .word_text import word_text

MAX_FILE_CHARS = 1_000_000


MAX_ROWS = 5000    # rows read of each sheet
PREVIEW_ROWS = 50  # rows per sheet the model sees of a spreadsheet kept for analyze_table
PREVIEW_TOKENS = 4096  # of all sheets together
TABLE_EXTS = ("xlsx", "xlsm", "csv", "tsv")
PICTURE_EXTS = {"png", "jpg", "jpeg"}
PICTURE_SIDE = 1280   # pixels on the longer side of a page the chat model reads: about 1,300 tokens for A4


class FileError(Exception):
    pass


class NoPdfText(FileError):
    """A valid PDF that needs explicit scan processing."""


class NoImageText(FileError):
    """A decoded single image that can be kept for explicit Office OCR."""


def _check_zip(name: str, data: bytes):
    try:
        check_zip(name, data)
    except ValueError as e:
        raise FileError(str(e))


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
        from pypdf.errors import FileNotDecryptedError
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
    except FileNotDecryptedError:
        raise FileError("This PDF has a password. Save a copy without it and use that one")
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


def web_pdf(data: bytes, pages: int = 60, characters: int = 100_000) -> tuple:
    """(title, text) of the first pages of a PDF from the web. Scans have none: nothing is read by OCR here."""
    from pypdf import PdfReader
    try:
        reader, out, size = PdfReader(io.BytesIO(data)), [], 0
        title = " ".join(str((reader.metadata or {}).get("/Title") or "").split())
        for page in reader.pages[:pages]:
            out.append((page.extract_text() or "").strip())
            size += len(out[-1])
            if size > characters:
                break
    except Exception as e:
        raise FileError(f"Could not read PDF: {e}") from e
    text = composed("\n".join(x for x in out if x))
    # Some fonts don't say which letters their signs are: "9ӅYLӋFWKD\\ÿәL".
    words = re.findall(r"[^\W\d]{3,}", text[:20_000])
    if sum(bool(re.search(r"[\u0400-\u052f]", w)) and bool(re.search(r"[A-Za-z]", w)) for w in words) > len(words) / 10:
        return "", ""
    # Programs often write the name of the file there: "Microsoft Word - report_final.doc".
    if len(title) < 8 or re.search(r"\.\w{2,4}$|^(?:microsoft|untitled|powerpoint)|[_/\\]", title, re.I):
        title = next((line.strip() for line in text.split("\n")[:12] if 8 <= len(line.strip()) <= 150 and sum(c.isalpha() for c in line) > len(line) / 2), "")
    return composed(title)[:200], text[:characters]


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
    _check_zip("Word file", data)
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
    _check_zip("Excel file", data)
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
        raise FileError(f"File is larger than {MAX_FILE_MB} MB")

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
        _check_zip("PowerPoint file", data)
        try:
            deck = presentation(data)
            return "\n".join(f"[Slide {n}]\n{info['text']}\n{info['notes']}"
                             for n, info in enumerate(map(slide_data, deck.slides), 1)) or "[Empty presentation]"
        except Exception as exc:
            raise FileError("Could not read PowerPoint presentation.") from exc
    if ext == "docx":
        try:
            return word_text(open_word(data))
        except FileError:
            raise
        except Exception as e:
            raise FileError(f"Could not read Word file: {e}")

    if ext in ("xlsx", "xlsm"):
        return "\n\n".join(f"## Sheet: {title}\n" + "\n".join(["\t".join(r) for r in rows if r] + ["... (more rows not included)"] * cut)
                           for title, rows, cut in sheet_rows(data) if any(rows))

    if ext not in ("doc", "xls", "ppt", "zip", "exe", "dll", "gif") and (ext in TEXT_EXTS or b"\x00" not in data[:4096]):
        return decode_text(data)
    if not ext:
        raise FileError("This doesn't look like a text file")
    raise FileError(f".{ext} files aren't supported; try PDF, Word (.docx), Excel (.xlsx) or text, and pictures as JPEG or PNG")


def _shorter(line, tokens):
    """The first cells of a very wide row."""
    start = start_of(line, tokens)
    if start == line:
        return line
    end = max(start.rfind("\t"), start.rfind(","), start.rfind(";"))
    return (start[:end] if end > 0 else start) + " …"


def table_preview(filename: str, text: str, tokens: int = PREVIEW_TOKENS) -> str:
    """The first rows of each sheet of a spreadsheet's text (as extract_text wrote it), with a note
    saying how many were left out, or "" for other files and sheets that are short already. All sheets
    together have about `tokens` tokens: 50 rows with 30 amounts each would fill the model's whole context.
    Used when the original is kept for analyze_table, which reads the whole file itself."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in TABLE_EXTS:
        return ""
    if ext in ("xlsx", "xlsm"):
        sheets = [("## Sheet: " + part).rstrip("\n") for part in text.split("## Sheet: ")[1:]]
    else:
        sheets = [text]
    head = 1 if ext in ("xlsx", "xlsm") else 0  # the "## Sheet:" line
    bodies = [sheet.split("\n")[head:] for sheet in sheets]
    keep = PREVIEW_ROWS + 1  # the column names, then the rows
    sizes = [count_tokens("\n".join(body[:keep])) for body in bodies]
    out, cut = list(sheets), False
    for left, i in zip(range(len(sheets), 0, -1), sorted(range(len(sheets)), key=sizes.__getitem__)):
        # Small sheets come first and leave more room for the others.
        body, room = bodies[i], max(60, tokens // left)
        capped = bool(body) and body[-1].startswith("... (more rows")
        if capped:
            body = body[:-1]
        if len(body) <= keep and sizes[i] <= room and not capped:
            tokens -= sizes[i]
            continue
        cut, shown, width = True, [], room // 2
        for line in body[:keep]:
            line = _shorter(line, width)
            room -= count_tokens(line)
            if room < 0 and len(shown) > 1:
                break
            shown.append(line)
        tokens -= count_tokens("\n".join(shown))
        more = len(body) - len(shown)
        what = f"{'at least ' if capped else ''}{more:,} more rows" if more or capped else "more columns"
        out[i] = "\n".join(sheets[i].split("\n")[:head] + shown) + (
            f"\n... ({what} not shown here. The whole file is attached: use the analyze_table tool for totals, "
            "averages, counts, filters and other exact answers.)")
    return "\n\n".join(out) if cut else ""
