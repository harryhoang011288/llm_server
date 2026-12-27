"""One way to write a Vietnamese letter in texts that hold its accents as characters of their own. Imports no other file."""
import re
import unicodedata

# Vietnamese can be saved as one letter (ễ) or as a letter with its marks behind it ("Unicode tổ hợp"). Both look the same, but
# a column, a value or a word that somebody types was not found in the other one.
_LOOSE_MARKS = re.compile("[A-Za-z\u00c0-\u024f\u1ea0-\u1ef9][\u0300-\u0303\u0306\u0309\u031b\u0323]+")


def composed(text: str) -> str:
    """The text with each letter and its marks as one letter."""
    return text if text.isascii() else _LOOSE_MARKS.sub(lambda m: unicodedata.normalize("NFC", m[0]), text)
