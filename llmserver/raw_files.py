"""What holds for a file of any kind: which ones are plain text, how big they may be, the text in their bytes. Imports no other file."""
import hashlib
import io
import re
import unicodedata
import zipfile
import zlib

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


# Vietnamese can be saved as one letter (ễ) or as a letter with its marks behind it ("Unicode tổ hợp"). Both look the same, but
# a column, a value or a word that somebody types was not found in the other one.
_LOOSE_MARKS = re.compile("[A-Za-z\u00c0-\u024f\u1ea0-\u1ef9][\u0300-\u0303\u0306\u0309\u031b\u0323]+")
_LOOSE_BYTES = re.compile(rb"\xcc[\x80-\x83\x86\x89\x9b\xa3]|&#(?:76[89]|77[0147]|795|803|x0?3(?:0[0-369]|1b|23));", re.I)
_CODED = re.compile(r"&#(?:x0*([0-9a-f]+)|0*(\d+));", re.I)


def composed(text: str) -> str:
    """The text with each letter and its marks as one letter."""
    return text if text.isascii() else _LOOSE_MARKS.sub(lambda m: unicodedata.normalize("NFC", m[0]), text)


def composed_office(data: bytes) -> bytes:
    """An Office file whose texts are written that way. Nearly every file is already, and comes back as it is."""
    key = hashlib.blake2b(data, digest_size=16).digest()        # a step reads its file several times
    if key not in _checked:
        if len(_checked) > 1000:
            _checked.clear()
        _checked[key] = _loose_office(data)
    return _composed_office(data) if _checked[key] else data


_checked = {}


def _loose_office(data):
    try:
        check_zip("file", data)
        with zipfile.ZipFile(io.BytesIO(data)) as parts:
            return any((b"\xcc" in part or b"&#" in part) and _LOOSE_BYTES.search(part) for name in parts.namelist() if name.endswith(".xml") for part in [parts.read(name)])
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile, zlib.error, NotImplementedError):     # whoever opens it says what is wrong with it
        return False


def _composed_office(data):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as parts, zipfile.ZipFile(out, "w") as new:
        for info in parts.infolist():
            part = parts.read(info)
            if info.filename.endswith(".xml") and _LOOSE_BYTES.search(part):
                try:
                    text = _CODED.sub(lambda m: c if (c := chr(int(m[1], 16) if m[1] else int(m[2]))) > "\x7f" else m[0], part.decode("utf-8"))
                    part = composed(text).encode("ascii" if part.isascii() else "utf-8", "xmlcharrefreplace")
                except ValueError:      # another encoding, or a number that is no letter
                    pass
            new.writestr(info, part, info.compress_type)
    return out.getvalue()


def decode_text(data: bytes) -> str:
    # UTF-16 only with its marker: any even number of bytes "decodes" as UTF-16, into nonsense
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return composed(data.decode(enc))
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def check_zip(name: str, data: bytes):
    """Refuses an Office file (a zip) that would unpack to more than the limits above."""
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except (zipfile.BadZipFile, ValueError) as e:
        raise ValueError(f"Could not read {name}: {e}")
    if (len(infos) > MAX_ZIP_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED_BYTES
            or any(i.file_size > MAX_XML_PART_BYTES and not i.filename.startswith("xl/worksheets/") for i in infos)):
        raise ValueError(f"Could not read {name}: it unpacks to more than {MAX_UNZIPPED_BYTES // 1048576} MB "
                         "or has a part too big to read")
