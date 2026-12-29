"""The texts of a Word or PowerPoint file to translate, and the translations put back in their places."""
import re
import unicodedata
from bisect import bisect_right
from collections import Counter
from itertools import accumulate

from llmserver.word_text import W, all_paragraphs, pieces
from ._weekdays import days
from ._word import put

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_LOOK = {W + name for name in ("b", "i", "u", "strike", "caps", "smallCaps", "color", "highlight", "rStyle", "vertAlign")}
# These stay as they are between two texts: tabs, line breaks, and the dots or lines to write on.
_FIXED = re.compile(r"[\t\n\v]+|[._…-]{4,}|…+")
_ADDRESS = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+\.\w+")
_CLOCK = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s?([ap])\.?m\b", re.I)  # 5 PM, 2:30 p.m.
_LABEL_ENDS = re.compile(r"[.:;!?)–-]\s*$")
# Numbers that another language writes as a word: "ngày 15 tháng 8" is "August 15".
_WORDS = {word: str(n) for line in (
    "january february march april may june july august september october november december",
    "jan feb mar apr may jun jul aug sep oct nov dec",
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "januar februar märz april mai juni juli august september oktober november dezember",
    "one two three four five six seven eight nine ten eleven twelve",
    "first second third fourth fifth sixth seventh eighth ninth tenth",
    "một hai ba bốn - sáu bảy tám chín mười", "nhất both - tư", "i ii iii iv - vi vii viii ix") for n, word in enumerate(line.split(), 1)}


def paragraphs(file):
    """Each paragraph as [(element, its text, how it looks, whether it is a link)]."""
    if hasattr(file, "slides"):
        for slide in file.slides:
            for p in slide_paragraphs(slide.shapes):
                yield list(slide_pieces(p._p))
        return
    for p in all_paragraphs(file):
        links = {t for link in p.iter(W + "hyperlink") for t in link.iter()}
        yield [(node, text, word_look(node), node in links) for node, text in pieces(p, [])]


def slide_paragraphs(shapes):
    for shape in shapes:
        if shape.has_text_frame:
            yield from shape.text_frame.paragraphs
        elif shape.has_table:
            for cell in shape.table.iter_cells():
                if not cell.is_spanned:
                    yield from cell.text_frame.paragraphs
        elif hasattr(shape, "shapes"):
            yield from slide_paragraphs(shape.shapes)


def word_look(node):
    properties = node.getparent().find(W + "rPr")
    return frozenset((c.tag, c.get(W + "val")) for c in (() if properties is None else properties) if c.tag in _LOOK)


def slide_pieces(paragraph):
    for child in paragraph:
        text = child.find(A + "t")
        if child.tag == A + "r" and text is not None:
            look = child.find(A + "rPr")
            link = look is not None and look.find(A + "hlinkClick") is not None
            fill = None if look is None else look.find(A + "solidFill/*")
            yield (text, text.text or "", (link, *(None if look is None else look.get(k) for k in "biu"),
                                           None if fill is None else fill.get("val")), link)
        elif child.tag in (A + "br", A + "fld"):
            yield child, "\v", None, False  # a slide number or a date updates itself


def spans(found):
    """Where the texts to translate are in a paragraph. A label in bold is one of its own: "Article 1." or "Party A:"."""
    whole = "".join(text for _, text, *_ in found)
    cuts, at = [0], 0
    for (_, text, look, _), (*_, following, _) in zip(found, found[1:]):
        at += len(text)
        if look != following and (_LABEL_ENDS.search(whole[:at]) or re.match(r"\s*[:–-]", whole[at:])):
            cuts.append(at)
    for a, b in zip(cuts, [*cuts[1:], len(whole)]):
        for start, end in zip([a, *(m.end() for m in _FIXED.finditer(whole, a, b))],
                              [*(m.start() for m in _FIXED.finditer(whole, a, b)), b]):
            text = whole[start:end]
            start += len(text) - len(text.lstrip(" \xa0:;,.–-"))
            text = whole[start:end].rstrip()
            if re.search(r"[^\W\d_]", text) and not _ADDRESS.fullmatch(text):
                yield start, start + len(text)


def texts(file):
    """The texts to translate, in their order."""
    out = []
    for found in paragraphs(file):
        whole = "".join(text for _, text, *_ in found)
        out += [whole[a:b] for a, b in spans(found)]
    return out


def fill(file, translations):
    """Put the translations in the places of the texts, each in the look of the longest part of its original."""
    left = iter(translations)
    for found in paragraphs(file):
        old = [text for _, text, *_ in found]
        new, ends = list(old), [0, *accumulate(map(len, old))]
        for a, b, text in reversed([(a, b, one_line(next(left))) for a, b in spans(found)]):
            i, j = bisect_right(ends, a) - 1, bisect_right(ends, b - 1) - 1
            before, after = new[i][:a - ends[i]], new[j][b - ends[j]:]
            new[i:j + 1] = place([(old[k][max(a - ends[k], 0):b - ends[k]], found[k][3]) for k in range(i, j + 1)], text)
            new[i] = before + new[i]
            new[j] += after
        for (node, *_), text, was in zip(found, new, old):
            if text != was and node.tag == A + "t":
                node.text = text
            elif text != was:
                put(node, text)


def place(parts, text):
    """The new texts of the parts [(text, whether it is a link)]. A link keeps its place if its words are still there."""
    for i, (link, is_link) in enumerate(parts):
        if is_link and text.count(link.strip() or text) == 1:
            before, after = text.split(link.strip())
            if (i or not before.strip()) and (i + 1 < len(parts) or not after.strip()):
                return [*place(parts[:i], before), link, *place(parts[i + 1:], after)]
    longest = max(range(len(parts)), key=lambda i: (not parts[i][1], len(parts[i][0])), default=0)
    return [text if i == longest else "" for i in range(len(parts))]


def one_line(text):
    return " ".join(text.split())


def same_numbers(text, new):
    """Whether a translation has all the numbers and weekdays of its text. Months and small numbers can turn into words."""
    text, new = (unicodedata.normalize("NFC", t) for t in (text, new))
    (named, maybe), (saved, possible) = days(text), days(new)
    if maybe and saved - maybe or possible and named - possible:
        return False  # "thứ 2" became Tuesday, or Monday became "thứ ba"
    was, has = ({str(n) for n in found} for found in (maybe, possible))
    return _same(text, new, was, has) or _same(_day_hours(text), _day_hours(new), was, has)


def _day_hours(text):
    """2:30 PM as 14:30."""
    return _CLOCK.sub(lambda m: f"{int(m[1]) % 12 + 12 * (m[3] in 'pP')}:{m[2] or '00'}", text)


def _same(text, new, was, has):
    (old, words), (now, others) = numbers(text), numbers(new)
    was, has = was | words, has | others
    if any(sorted(a) == sorted(b) for a in old.keys() - now.keys() for b in now.keys() - old.keys()):
        return False  # 5/8 became 8/5
    old, now = (Counter(n for group in groups.elements() for n in group) for groups in (old, now))
    return (old - now).keys() <= has and (now - old).keys() <= was


def numbers(text):
    """The numbers in a text as groups of digits, 1.200.000 as (1, 200, 000), and the numbers it has as words."""
    text = re.sub(r"(?<=\d)[:h]00\b", "", text)  # 8h is 8:00
    groups = Counter(tuple(n.lstrip("0") or "0" if len(n) < 3 else n for n in re.split(r"[.,/]", found))
                     for found in re.findall(r"\d+(?:[.,/]\d+)*", text))
    return groups, {_WORDS[word] for word in re.findall(r"[^\W\d_]+", text.lower()) if word in _WORDS}
