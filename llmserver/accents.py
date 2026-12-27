"""One way to write a Vietnamese letter, for texts, file names and Office files that hold its accents as characters of their own."""
import hashlib
import io
import re
import unicodedata
import zipfile
import zlib

from .raw_files import check_zip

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
