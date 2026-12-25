"""How people say in which order rows come, in English and Vietnamese. Everything that reads an order in a request uses
this list, so that a new word works everywhere. tests/test_office_sorting.py asks with every one of them."""
import re

from .grounding import unaccented

# Written without Vietnamese marks, as some people type it. Descending means that the first word of a pair is on top.
_MOST = "highest|largest|biggest|greatest|most(?! (?:of|recent|common))|longest|priciest|best(?! (?:way|fit|chart))"
_LEAST = "lowest|smallest|littlest|least(?! recent)|fewest|shortest|cheapest|worst"
_NEW, _OLD = "newest|latest|most recent", "oldest|earliest|least recent"
_MOST_VI, _LEAST_VI = "cao|lon|to|nhieu|dat|dai|tot", "thap|nho|be|it|re|ngan|kem"
_NEW_VI, _OLD_VI = "moi|gan|muon", "cu|xa|som"

# "from high to low", "Z-A", "từ lớn đến nhỏ"
_DOWN = rf"(?:{_MOST}|{_NEW}|most \w+|high(?:er)?|large(?:r)?|big(?:ger)?|new(?:er)?|recent|z)"
_UP = rf"(?:{_LEAST}|{_OLD}|low(?:er)?|small(?:er)?|little|few|old(?:er)?|a)"
_DOWN_VI, _UP_VI = rf"(?:{_MOST_VI}|{_NEW_VI}|z)(?: nhat)?", rf"(?:{_LEAST_VI}|{_OLD_VI}|a)(?: nhat)?"
_TO, _TO_VI = r"(?: \w+)?(?: (?:down |up )?to (?:the )?| ?[-–→] ?)", r" ?(?:den|toi|xuong|len|ve|[-–→])(?: \w+)? ?"

# "largest first", "the cheapest ones last", "mới nhất lên đầu", "giá cao trước"
_FIRST = r"(?: \w+){0,2},? (?:first|on top|at the top)"
_LAST = r"(?: \w+){0,2},? (?:last|at the (?:bottom|end))(?= *(?:[,.;:!?]|$|and\b))"
_FRONT, _BACK = rf"(?:{_MOST}|{_NEW}|most \w+|high(?:er)?|larger?|big(?:ger)?|z)", rf"(?:{_LEAST}|{_OLD}|low(?:er)?|small(?:er)?)"
_BEFORE = r"truoc(?! (?:khi|ngay|thang|nam|\d))"
_TOP_VI = rf"(?: nhat(?: \w+){{0,2}} (?:{_BEFORE}|dau(?: tien)?|(?:len|o) (?:tren|dau)|tren (?:cung|dau))| {_BEFORE})"
_END_VI = r" nhat(?: \w+){0,2} (?:sau cung|(?:xuong |o )?cuoi(?! (?:thang|nam|tuan|quy|ngay|ky)))"


def _words(*patterns):
    return re.compile(r"(?<![\w-])(?:" + "|".join(patterns) + r")(?![\w-])")


# (descending, ascending), the clearest way to say it first.
_ORDER = (
    (_words(_DOWN + _TO + _UP, _DOWN_VI + _TO_VI + _UP_VI), _words(_UP + _TO + _DOWN, _UP_VI + _TO_VI + _DOWN_VI)),
    (_words("descending(?:ly)?|desc|decreasing(?:ly)?|(?:in )?reversed?(?: alphabetical)?(?: order)?",
            "giam dan|(?:chieu|thu tu) giam|(?:dao |thu tu )nguoc|nguoc lai"),
     _words("ascending(?:ly)?|asc|increasing(?:ly)?|(?<!reverse )(?<!reversed )alphabetical(?:ly)?",
            "tang dan|(?:chieu|thu tu) tang|bang chu cai")),
    (_words(_FRONT + _FIRST, _BACK + _LAST, rf"(?:{_MOST_VI}|{_NEW_VI})" + _TOP_VI, rf"(?:{_LEAST_VI}|{_OLD_VI})" + _END_VI),
     _words(_BACK + _FIRST, _FRONT + _LAST, rf"(?:{_LEAST_VI}|{_OLD_VI})" + _TOP_VI, rf"(?:{_MOST_VI}|{_NEW_VI})" + _END_VI)),
)
# These choose rows, such as the 3 highest. "At most 5" and "ít nhất 5" are comparisons.
MOST = rf"(?<!at )(?:{_MOST})|(?:{_MOST_VI}) nhat(?! (?:la )?[$\d])"
LEAST = rf"(?<!at )(?:{_LEAST})|(?:{_LEAST_VI}) nhat(?! (?:la )?[$\d])"
_CHOICE = (_words(MOST), _words(LEAST)), (_words("top", "dung dau"), _words("bottom", "dung cuoi"))
_TIME = ((_words(_NEW, rf"(?:{_NEW_VI}) nhat"), _words(_OLD, rf"(?:{_OLD_VI}) nhat")),)


def _found(levels, text):
    for down, up in levels:
        found = [name for name, pattern in (("desc", down), ("asc", up)) if pattern.search(text)]
        if found:
            return found[0] if len(found) == 1 else None


def folded(text):
    return " ".join(unaccented(text.casefold()).split())


def order(text, choosing=False, time=False):
    """"desc", "asc", or None if the request names no order or two of them. Mask quoted text first.
    `choosing`: only some rows are kept, so "the 3 lowest, highest first" is unclear. `time`: also take "newest" alone,
    which may be about a file."""
    text = folded(text)
    shown = _found(_ORDER, text)
    if shown:
        for pattern in (pattern for level in _ORDER for pattern in level):
            text = pattern.sub(",", text)  # "the top 3, lowest first" chooses with "top"
    chosen = _found((*_CHOICE, *(_TIME if time else ())), text)
    if choosing and shown and chosen and shown != chosen:
        raise ValueError("Say either which rows to keep or their order, for example the 3 lowest, lowest first.")
    return shown or chosen


def follows(text):
    """Whether this text begins with an order: " high to low and save it"."""
    text = re.sub(r"^(?:from|in|tu|theo) (?:the )?", "", folded(text))
    return any(pattern.match(text) for level in _ORDER for pattern in level)


def named(text):
    """Whether a request asks for an order at all."""
    text = folded(text)
    return any(pattern.search(text) for level in (*_ORDER, *_CHOICE) for pattern in level)
