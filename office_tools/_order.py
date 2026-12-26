"""The order of words in a sorted table. Vietnamese has letters of its own, each after the plain one: a ă â b c d đ e ê."""
import unicodedata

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
