"""Text from uploaded files (PDF, Word, Excel, text)."""
import re
import unicodedata

from .tokens import count_tokens
from .word_text import word_text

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


PREVIEW_ROWS = 50  # rows per sheet the model sees of a spreadsheet kept for analyze_table
PREVIEW_TOKENS = 4096  # of all sheets together
TABLE_EXTS = ("xlsx", "xlsm", "csv", "tsv")


class FileError(Exception):
    pass


class NoPdfText(FileError):
    """A valid PDF that needs explicit scan processing."""


# Windows-1258 writes a Vietnamese tone as a letter of its own after the vowel. Western texts (Windows-1252)
# have other letters at those places, but not after one like the \xea of "ti\xea\xccn" (tiền), and no
# word that starts with \xf0 (đ).
_VIETNAMESE = re.compile(rb"[\xc2\xc3\xca\xd4\xd5\xdd\xe2\xe3\xea\xf4\xf5\xfd][\xcc\xd2\xde\xec\xf2]"
                         rb"|(?<![A-Za-z\xc0-\xff])[\xd0\xf0]")
_NOT_VIETNAMESE = re.compile(
    rb"(?<![aeiouyAEIOUY\xc2\xc3\xca\xd4\xd5\xdd\xe2\xe3\xea\xf4\xf5\xfd])[\xcc\xd2\xde\xec\xf2]")


def _decode_text(data: bytes) -> str:
    """The text of a file: UTF-8, UTF-16 with its marker, or what Windows programs save as "ANSI"."""
    # UTF-16 only with its marker: any even number of bytes "decodes" as UTF-16, into nonsense.
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    text = data.decode("utf-8-sig", errors="replace")
    broken = text.count("\ufffd")
    if broken * 5 < len(text) - len(text.encode("ascii", "ignore")):  # UTF-8 with a few letters cut in half
        return text
    if _VIETNAMESE.search(data) and not _NOT_VIETNAMESE.search(data):
        return unicodedata.normalize("NFC", data.decode("cp1258", errors="replace"))
    return data.decode("cp1252", errors="replace")


def check_zip_size(data: bytes, what: str = "file"):
    """Refuses an Office file (a zip) that would unpack to more than the limits above."""
    import io
    import zipfile
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):  # the container of old Office versions, and of a password
            if "EncryptedPackage".encode("utf-16-le") in data:
                raise FileError(f"This {what} has a password. Save a copy without it and use that one")
            raise FileError(f"This {what} has the format of an old Office version. Save it in the current one "
                            "(.xlsx or .docx) and use that copy")
        raise FileError(f"Could not read {what}: {e}")
    total = sum(i.file_size for i in infos)
    big_part = any(i.file_size > MAX_XML_PART_BYTES and not i.filename.startswith("xl/worksheets/")
                   for i in infos)
    if len(infos) > MAX_ZIP_ENTRIES or total > MAX_UNZIPPED_BYTES or big_part:
        raise FileError(f"This {what} unpacks to more than {MAX_UNZIPPED_BYTES // 1048576} MB "
                        "(or has a part too big to read); it can't be read here")


def extract_text(filename: str, data: bytes) -> str:
    """Turns an uploaded document into plain text for the model to read."""
    import io
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if len(data) > MAX_FILE_BYTES:
        raise FileError("File is larger than 30 MB")

    if ext in {"png", "jpg", "jpeg"}:
        from .windows_ocr import recognize
        try:
            text = recognize(data)[0].strip()
        except ValueError as exc:
            raise FileError(str(exc)) from exc
        if not text:
            raise FileError("No text detected in this image.")
        return "[OCR · check against original]\n" + text
    if ext == "pdf":
        try:
            from pypdf import PdfReader
            from pypdf.errors import FileNotDecryptedError
        except ImportError:
            raise FileError("PDF support needs: pip install pypdf")
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or "").strip() for p in reader.pages]
        except FileNotDecryptedError:
            raise FileError("This PDF has a password. Save a copy without it and use that one")
        except Exception as e:
            raise FileError(f"Could not read PDF: {e}")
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
        return "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)

    if ext == "pptx":
        from office_tools._mcp_ppt import presentation, slide_data
        check_zip_size(data, "PowerPoint file")
        try:
            deck = presentation(data)
            return "\n".join(f"[Slide {n}]\n{info['text']}\n{info['notes']}"
                             for n, info in enumerate(map(slide_data, deck.slides), 1)) or "[Empty presentation]"
        except Exception as exc:
            raise FileError("Could not read PowerPoint presentation.") from exc
    if ext == "docx":
        try:
            import docx
        except ImportError:
            raise FileError("Word support needs: pip install python-docx")
        check_zip_size(data, "Word file")
        try:
            return word_text(docx.Document(io.BytesIO(data)))
        except Exception as e:
            raise FileError(f"Could not read Word file: {e}")

    if ext in ("xlsx", "xlsm"):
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
                flags=x.markers(wb._archive, ws._worksheet_path)
                ws.reset_dimensions()       # the size written in the file is optional and sometimes wrong
                rows = []
                for i, record in enumerate(ws.iter_rows()):
                    row=[]
                    for cell in record:
                        marker=flags.get(getattr(cell,"coordinate",None))
                        value=x.displayed(cell)
                        if marker==x.CACHED:
                            value=f"{value} {marker}" if value is not None else x.UNKNOWN
                        elif marker:
                            value=marker
                        row.append(value)
                    if i >= 5000:
                        rows.append("... (more rows not included)")
                        break
                    if any(v is not None for v in row):
                        rows.append("\t".join("" if v is None else str(v) for v in row))
                if rows:
                    out.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
        except Exception as e:
            raise FileError(f"Could not inspect Excel data: {e}") from e
        finally:
            wb.close()
        if not out:
            raise FileError("The workbook is empty")
        return "\n\n".join(out)

    if ext not in ("doc", "xls", "ppt", "zip", "exe", "dll", "gif") and (
            ext in TEXT_EXTS or b"\x00" not in data[:4096]):
        return _decode_text(data)
    if not ext:
        raise FileError("This doesn't look like a text file")
    raise FileError(f".{ext} files aren't supported; "
                    "try PDF, Word (.docx), Excel (.xlsx) or text, and pictures as JPEG or PNG")


def _shorter(line, tokens):
    """The first cells of a very wide row."""
    size = count_tokens(line)
    if size <= tokens:
        return line
    start = line[:len(line) * tokens // size]
    end = max(start.rfind("\t"), start.rfind(","), start.rfind(";"))
    return (start[:end] if end > 0 else start) + " …"


def table_preview(filename: str, text: str, rows: int = PREVIEW_ROWS, tokens: int = PREVIEW_TOKENS) -> str:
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
    sizes = [count_tokens("\n".join(body[:rows + 1])) for body in bodies]
    out, cut = list(sheets), False
    for left, i in zip(range(len(sheets), 0, -1), sorted(range(len(sheets)), key=sizes.__getitem__)):
        # Small sheets come first and leave more room for the others.
        body, room = bodies[i], max(60, tokens // left)
        capped = bool(body) and body[-1].startswith("... (more rows")
        if capped:
            body = body[:-1]
        if len(body) <= rows + 1 and sizes[i] <= room and not capped:
            tokens -= sizes[i]
            continue
        cut, shown, width = True, [], room // 2
        for line in body[:rows + 1]:  # the column names, then `rows` rows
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
