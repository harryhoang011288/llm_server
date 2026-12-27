"""The order of words in a sorted table, and which of them are the same name. Vietnamese has letters of its own, each after the plain one: a ă â b c d đ e ê."""
import unicodedata
from collections import Counter, defaultdict

# The marks that make another letter, as characters after all others: breve, circumflex, horn. The bar of đ counts as one.
_LETTERS = {"\u0306": "\U0010fff1", "\u0302": "\U0010fff2", "\u031b": "\U0010fff3"}
_TONES = "\u0300\u0309\u0303\u0301\u0323"  # in the order of a dictionary: mà mả mã má mạ


def letters(text):
    """What to sort a word by. Capitals never matter, and tones only between words that are the same without them."""
    text = str(text).strip().casefold()
    if text.isascii():
        return text, []
    word, tones = [], []
    for c in unicodedata.normalize("NFD", text.replace("đ", "d\u0302")):
        if not unicodedata.combining(c):
            word.append(c)
            tones.append("")
        elif c in _LETTERS:
            word.append(_LETTERS[c])
        elif tones:
            tones[-1] += chr(_TONES.find(c) + 1) if c in _TONES else c
    return "".join(word), tones


EMPTY = "(empty)"


def one_name(value):
    """What a name is compared by: capitals, spaces and the way an accent is stored don't matter."""
    return " ".join(unicodedata.normalize("NFC", "" if value is None else str(value)).casefold().split())


def groups(values):
    """The name of each value's group. "Huế", "HUẾ" and "Huế " are one city, as in a pivot table of Excel, under the spelling that is there most often.
    Whoever sold the most came out wrong with one half of the sales under each. Cells without a value are a group, too."""
    spellings = defaultdict(Counter)
    for v in values:
        if isinstance(v, str):
            spellings[one_name(v)][v if type(v) is not str else " ".join(v.split())] += 1
    usual = {key: found.most_common(1)[0][0] or EMPTY for key, found in spellings.items()}
    return [EMPTY if v is None else usual[one_name(v)] if isinstance(v, str) else v for v in values]
