"""Text from uploaded files (PDF, Word, Excel, text)."""



TEXT_EXTS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml", "html", "htm", "yaml",
    "yml", "log", "ini", "toml", "cfg", "conf", "py", "js", "ts", "jsx", "tsx", "java",
    "c", "cpp", "cc", "h", "hpp", "cs", "go", "rs", "rb", "php", "sh", "ps1", "bat",
    "sql", "css", "scss", "kt", "swift", "r", "m", "lua", "pl", "tex", "rst", "srt",
}
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_FILE_CHARS = 1_000_000


class FileError(Exception):
    pass


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def extract_text(filename: str, data: bytes) -> str:
    """Turns an uploaded document into plain text for the model to read."""
    import io
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if len(data) > MAX_FILE_BYTES:
        raise FileError("File is larger than 30 MB")

    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise FileError("PDF support needs: pip install pypdf")
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or "").strip() for p in reader.pages]
        except Exception as e:
            raise FileError(f"Could not read PDF: {e}")
        if not any(pages):
            raise FileError("This PDF has no text layer (it may be a scan); it can't be read as text")
        return "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)

    if ext == "docx":
        try:
            import docx
        except ImportError:
            raise FileError("Word support needs: pip install python-docx")
        try:
            d = docx.Document(io.BytesIO(data))
        except Exception as e:
            raise FileError(f"Could not read Word file: {e}")
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            rows = [" | ".join(c.text.strip() for c in r.cells) for r in t.rows]
            parts.append("\n".join(rows))
        return "\n\n".join(parts)

    if ext in ("xlsx", "xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise FileError("Excel support needs: pip install openpyxl")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:
            raise FileError(f"Could not read Excel file: {e}")
        out = []
        for ws in wb.worksheets:
            rows = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 5000:
                    rows.append("... (more rows not included)")
                    break
                if any(v is not None for v in row):
                    rows.append("\t".join("" if v is None else str(v) for v in row))
            if rows:
                out.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
        wb.close()
        if not out:
            raise FileError("The workbook is empty")
        return "\n\n".join(out)

    if ext in ("doc", "xls", "ppt", "pptx", "zip", "exe", "dll", "png", "jpg", "jpeg", "gif"):
        raise FileError(f".{ext} files aren't supported; try PDF, Word (.docx), Excel (.xlsx) or text")
    if ext in TEXT_EXTS or b"\x00" not in data[:4096]:
        return _decode_text(data)
    raise FileError("This doesn't look like a text file")
