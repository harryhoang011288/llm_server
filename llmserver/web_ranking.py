"""The words of a question, and the pieces of a page that say most about them (web_parts.py)."""
import math
import re
from functools import lru_cache

from .grounding import normalize, unaccented

# Left out of a query: they are on every page.
_COMMON = frozenset(
    "a an the of to in on at for from by with and or is are was were be been do doe did does how what when where who whom whose which why "
    "it its this that these those there can could will would should i you we they he she my your our me us about into than then "
    "have has had not vs versus please tell find show give much many".split())
# Those that are Vietnamese words too, as in Hội An, Cần Thơ, Mỹ and Đồ Sơn. They stay in a query that has no other word of these,
# and with a capital letter inside a sentence: "What can I do in Hoi An?"
_BOTH = frozenset("an be can do i me my so to us".split())
_COMMON_VI = frozenset("là gì nào ở của có và cho bao nhiêu các những một thì được bị với từ đến tại trong khi nếu như này đó do ai "
                       "hay hoặc tôi bạn mình về ra vào sẽ đã đang rồi mà rằng".split())
# Typed without accents, only those that can't be taken for another word: "ban" can be "bán", or English.
_COMMON_PLAIN = frozenset("gi nao cua nhieu cac nhung duoc voi hoac neu nhu dang rang".split())
# Words that ask for something new. They needn't stand on the page.
_NEW = frozenset("news new newest latest today tonight current currently now recent recently breaking headline yesterday "
                 "upcoming".split())
_NEW_PHRASES = re.compile(r"\b(?:tin tuc|tin moi|moi nhat|hom nay|hom qua|tuan nay|thang nay|nam nay|hien nay|hien tai|gan day|bay gio|"
                          r"this (?:week|month|year)|right now)\b")
_WHY = re.compile(r"\b(?:tai|vi) sao\b(?= *\w)")        # "sao" alone is a star
_SIGNS = (("c++", " cpp "), ("c#", " csharp "), ("f#", " fsharp "), (".net", " dotnet "))
_TOKEN = re.compile(r"[^\W_]+")
_LETTERS_ALONE = re.compile(r"([\u3040-\u30ff\u3400-\u9fff])")     # Chinese and Japanese are written without spaces


@lru_cache(maxsize=50_000)
def _stem(word):
    """English plurals only: "versions" -> "version". More would mix up Vietnamese words."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def tokens(text: str) -> list:
    """The words as they are compared: small letters, no accents, no plurals."""
    text = unaccented(text.casefold())
    for sign, word in _SIGNS:
        if sign in text:
            text = text.replace(sign, word)
    return [_stem(w) for w in _TOKEN.findall(_LETTERS_ALONE.sub(r" \1 ", text))]


_OPERATOR = re.compile(r"(?<!\S)(?:site|filetype|after|before):\S+", re.I)


def question_words(text: str) -> tuple:
    """The words of a question that a page about it has, in their order."""
    text = _OPERATOR.sub(" ", text)[:400]
    plain, recent = _WHY.sub(" ", unaccented(text.casefold())), False
    if _NEW_PHRASES.search(plain):
        recent, plain = True, _NEW_PHRASES.sub(" ", plain)
    written = set(re.findall(r"[^\W_]+", normalize(text)))
    found = list(dict.fromkeys(tokens(plain)))
    if any(w != unaccented(w) for w in written):
        common = frozenset(unaccented(w) for w in written & _COMMON_VI)
    else:
        names = {w.lower() for w in re.findall(r"(?<=\w )(?!I\b)[A-Z][a-z]*", text)}
        common = _COMMON_PLAIN | _COMMON - (_BOTH & names if any(w in _COMMON - _BOTH for w in found) else _BOTH)
    words = [w for w in found if w not in _NEW and w not in common]
    if not words and not recent and not any(w in _NEW for w in found):
        words = found       # "The Who"
    return tuple(words[:16])


def weights(words, total, found_in):
    """How much each word counts: a rare one more than one that many pieces have. found_in: word -> number of pieces."""
    return {w: math.log(1 + (total - found_in.get(w, 0) + .5) / (found_in.get(w, 0) + .5)) for w in words}


def share(words, has, weight):
    """How much of the question is among these words, from 0 to 1."""
    return sum(weight[w] for w in words if w in has) / (sum(weight.values()) or 1)


def windows(found, weight, width):
    """The best share of the question that stands within `width` words of a text. found: its words."""
    places = [(i, w) for i, w in enumerate(found) if w in weight]
    if not places:
        return 0.0
    total, best, first, inside, now = sum(weight.values()) or 1, 0.0, 0, {}, 0.0
    for i, w in places:
        inside[w] = inside.get(w, 0) + 1
        now += weight[w] if inside[w] == 1 else 0
        while places[first][0] <= i - width:
            gone = places[first][1]
            inside[gone] -= 1
            now -= weight[gone] if not inside[gone] else 0
            first += 1
        best = max(best, now)
    return best / total


def pieces(text: str, size: int = 450) -> list:
    """(start, end) of pieces of whole lines and sentences, about `size` characters long."""
    parts, start = [], 0
    for m in re.finditer(r"\n|(?<=[.!?])\s", text):
        if m.end() - start >= size:
            parts.append((start, m.end()))
            start = m.end()
    parts.append((start, len(text)))
    # A table or list without sentences can be one very long piece.
    return [(i, min(i + 2 * size, b)) for a, b in parts for i in range(a, b, 2 * size)]


def worth(said, words) -> list:
    """How much each piece of a page says about the words of a question: 0 for one without any. said: the words of each piece."""
    # On a page about Da Nang most pieces name it. The pieces with the other words of the question say more.
    here = weights(words, len(said), {w: sum(w in piece for piece in said) for w in words})
    total, out = sum(here.values()) or 1, []
    for i, piece in enumerate(said):
        often = sum(here[w] * n / (n + 1.2) for w in words if (n := piece.count(w))) / total
        found = share(words, set(piece), here)
        # What a page is about, it often says early.
        out.append(found and found + .3 * windows(piece, here, 12) + .3 * often + .6 / (1 + i))
    return out


def joined(text: str, parts) -> str:
    """Pieces of a text in their order, with a mark where something is left out."""
    out, end = "", 0
    for a, b in sorted(parts):
        out += ("" if a <= end else " … ") + text[max(a, end):b]
        end = max(end, b)
    return out.strip()
