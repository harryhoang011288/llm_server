"""What holds for a file of any kind: which ones are plain text, how big they may be, the text in their bytes. Imports only accents.py."""
import io
import re
import unicodedata
import zipfile

from .accents import composed

TEXT_EXTS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml", "html", "htm", "yaml",
    "yml", "log", "ini", "toml", "cfg", "conf", "py", "js", "ts", "jsx", "tsx", "java",
    "c", "cpp", "cc", "h", "hpp", "cs", "go", "rs", "rb", "php", "sh", "ps1", "bat",
    "sql", "css", "scss", "kt", "swift", "r", "m", "lua", "pl", "tex", "rst", "srt",
}
MAX_FILE_MB = 30
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
# Word and Excel files are zip archives: a small upload can unpack to gigabytes (a "zip bomb").
# Checked from the archive's directory before anything is unpacked.
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024
MAX_XML_PART_BYTES = 50 * 1024 * 1024  # parts parsed whole into memory (sheets are streamed, so exempt)
MAX_ZIP_ENTRIES = 10_000


# Windows-1258 writes a Vietnamese tone as a letter of its own after the vowel. Western texts (Windows-1252)
# have other letters at those places, but not after one like the \xea of "ti\xea\xccn" (tiền), and no
# word that starts with \xf0 (đ).
_VIETNAMESE = re.compile(rb"[\xc2\xc3\xca\xd4\xd5\xdd\xe2\xe3\xea\xf4\xf5\xfd][\xcc\xd2\xde\xec\xf2]"
                         rb"|(?<![A-Za-z\xc0-\xff])[\xd0\xf0]")
_NOT_VIETNAMESE = re.compile(
    rb"(?<![aeiouyAEIOUY\xc2\xc3\xca\xd4\xd5\xdd\xe2\xe3\xea\xf4\xf5\xfd])[\xcc\xd2\xde\xec\xf2]")


def decode_text(data: bytes) -> str:
    """The text of a file: UTF-8, UTF-16 with its marker, or what Windows programs save as "ANSI"."""
    # UTF-16 only with its marker: any even number of bytes "decodes" as UTF-16, into nonsense
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return composed(data.decode(enc))
        except UnicodeDecodeError:
            pass
    text = data.decode("utf-8-sig", errors="replace")
    if text.count("\ufffd") * 5 < len(text) - len(text.encode("ascii", "ignore")):   # UTF-8 with a few letters cut in half
        return composed(text)
    if _VIETNAMESE.search(data) and not _NOT_VIETNAMESE.search(data):
        return unicodedata.normalize("NFC", data.decode("cp1258", errors="replace"))
    return data.decode("cp1252", errors="replace")


def check_zip(name: str, data: bytes):
    """Refuses an Office file (a zip) that would unpack to more than the limits above."""
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):   # the container of old Office versions, and of a password
            if "EncryptedPackage".encode("utf-16-le") in data:
                raise ValueError(f"Could not read {name}: it has a password. Save a copy without it and use that one")
            raise ValueError(f"Could not read {name}: it has the format of an old Office version. "
                             "Save it in the current one (.xlsx or .docx) and use that copy")
        raise ValueError(f"Could not read {name}: {e}")
    if (len(infos) > MAX_ZIP_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED_BYTES
            or any(i.file_size > MAX_XML_PART_BYTES and not i.filename.startswith("xl/worksheets/") for i in infos)):
        raise ValueError(f"Could not read {name}: it unpacks to more than {MAX_UNZIPPED_BYTES // 1048576} MB "
                         "or has a part too big to read")
