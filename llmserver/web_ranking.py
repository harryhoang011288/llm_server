"""Finds the best pages of the server's own web index for a query, and the parts of a page that answer it.

SQLite's word index gives candidates; the order comes from here. A page counts more when the rare words of the query stand in its
title, or close together in its text. A candidate that has too few of them is dropped, so a question that the index can't
answer finds nothing instead of something that only looks like it."""
import math
import re
import time
import unicodedata
from functools import lru_cache
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

from .grounding import identifiers, normalize, patterns, unaccented
from .web_pages import when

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
# Words that ask for something new. They choose the order by date and needn't stand on the page.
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


@lru_cache(maxsize=200_000)
def _marked(word):
    """(the word without accents, what tells it apart from other words with those letters). "hòa" and "hoà" are one word, "hoa" isn't."""
    marks = sorted(c for c in unicodedata.normalize("NFD", word) if unicodedata.combining(c))
    return _stem(unaccented(word)), "".join(marks) + "đ" * word.count("đ")


def _heard(text, query):
    """tokens(), with a "" in place of a word that only looks like one of the query without its accents: "bàn" isn't "bán"."""
    if not query.accented or text.isascii():
        return tokens(text)
    out = []
    for word in _TOKEN.findall(_LETTERS_ALONE.sub(r" \1 ", unicodedata.normalize("NFC", text).casefold())):
        plain, marks = _marked(word)
        out.append(plain if plain not in query.accented or marks in query.accented[plain] else "")
    return out


def tokens(text: str) -> list:
    """The words as they go into the index and as a query is compared with them: small letters, no accents, no plurals."""
    text = unaccented(text.casefold())
    for sign, word in _SIGNS:
        if sign in text:
            text = text.replace(sign, word)
    return [_stem(w) for w in _TOKEN.findall(_LETTERS_ALONE.sub(r" \1 ", text))]


class Query(NamedTuple):
    words: tuple                    # to look for, in their order
    accented: dict = {}             # if it has accents: word -> those it was typed with, "" for none
    recent: bool = False
    site: str = ""
    kind: str = ""                  # "pdf"
    after: Optional[float] = None
    before: Optional[float] = None
    joined: str = ""                # the words as one, as in the name of a website: "the gioi di dong" -> "thegioididong"
    exact: tuple = ()               # patterns for its numbers, versions and codes, which a page must have as they are


_OPERATOR = re.compile(r"(?<!\S)(site|filetype|after|before):(\S+)", re.I)


def read_query(text: str) -> Query:
    """The words of a query. It may hold site:, filetype:, after: and before:, as search engines know them."""
    asked = {k.lower(): v for k, v in _OPERATOR.findall(text)}
    text = _OPERATOR.sub(" ", text)[:400]
    plain, recent = _WHY.sub(" ", unaccented(text.casefold())), False
    if _NEW_PHRASES.search(plain):
        recent, plain = True, _NEW_PHRASES.sub(" ", plain)
    written = set(re.findall(r"[^\W_]+", normalize(text)))
    accented = {}
    if any(w != unaccented(w) for w in written):
        for word in written:
            letters, marks = _marked(word)
            accented.setdefault(letters, set()).add(marks)
    found = list(dict.fromkeys(tokens(plain)))
    if accented:
        common = frozenset(unaccented(w) for w in written & _COMMON_VI)
    else:
        names = {w.lower() for w in re.findall(r"(?<=\w )(?!I\b)[A-Z][a-z]*", text)}
        common = _COMMON_PLAIN | _COMMON - (_BOTH & names if any(w in _COMMON - _BOTH for w in found) else _BOTH)
    recent = recent or any(w in _NEW for w in found)
    words = [w for w in found if w not in _NEW and w not in common]
    if not words and not recent:
        words = found       # "The Who"
    end = when(asked.get("before"))
    return Query(tuple(words[:16]), accented, recent, asked.get("site", "").lower().strip("./"), asked.get("filetype", "").lower(),
                 when(asked.get("after")), end + 86400 if end else None,
                 "".join(found) if 2 <= len(found) <= 5 and len("".join(found)) >= 5 else "",
                 tuple(patterns(dict.fromkeys([*identifiers(normalize(text)), *re.findall(r"(?<!\S)\d+(?!\S)", normalize(text))]))))


class Candidate(NamedTuple):
    id: int
    url: str
    title: str
    near: str           # words of links to it
    about: str
    text: str           # "" for a page that was only seen as a link
    published: Optional[float]
    fetched: Optional[float]
    links: int
    depth: int
    address: str = ""   # the words in its address
    host: str = ""      # the name of its website
    fame: int = 70      # 0 for the most visited websites, 70 for one that isn't on their list
    local: bool = False     # its website is from a country of the languages that this index is for
    fixed: bool = False     # its text came from a file, and the page itself is never visited


def weights(words, total, found_in):
    """How much each word counts: a rare one more than one that many pages have. found_in: word -> number of pages."""
    return {w: math.log(1 + (total - found_in.get(w, 0) + .5) / (found_in.get(w, 0) + .5)) for w in words}


def share(words, has, weight):
    """How much of the query is among these words, from 0 to 1."""
    return sum(weight[w] for w in words if w in has) / (sum(weight.values()) or 1)


def titled(query: Query, c: Candidate, weight) -> float:
    """How much of the query its title says, from 0 to 1. A page is about its title; other words can stand there by the way."""
    return share(query.words, set(_heard(c.title or c.near, query)) | set(tokens(c.host)), weight)


def names_website(query: Query, c: Candidate) -> bool:
    """Whether the query is just the name of a website and this is its start page: "agribank" for www.agribank.com.vn."""
    if not query.words or urlsplit(c.url).path not in ("", "/"):
        return False
    host = tokens(c.host)
    return host == [query.joined] or set(host) == set(query.words)


def well_known(c: Candidate) -> bool:
    """Among the most visited websites, or on their list and from a country that this index is for."""
    return c.fame <= WELL_KNOWN or c.local and c.fame < UNLISTED


def windows(found, weight, width=40):
    """The best share of the query that stands within `width` words of a text, and where. found: its words."""
    places = [(i, w) for i, w in enumerate(found) if w in weight]
    if not places:
        return 0.0, 0
    total, best, at, first, inside, now = sum(weight.values()) or 1, 0.0, 0, 0, {}, 0.0
    for i, w in places:
        inside[w] = inside.get(w, 0) + 1
        now += weight[w] if inside[w] == 1 else 0
        while places[first][0] <= i - width:
            gone = places[first][1]
            inside[gone] -= 1
            now -= weight[gone] if not inside[gone] else 0
            first += 1
        if now > best + 1e-9:
            best, at = now, places[first][0]
    return best / total, at


def _pairs(words):
    return set(zip(words, words[1:]))


NEEDED = .6     # share of the query's words, by weight, that a page must have
HOME = 3        # the score of a website that is asked for by its name
WELL_KNOWN, UNLISTED = 26, 70     # web_index.FAME of the 100,000 most visited websites, and of one that isn't on their list
UNSURE = 1.5    # the most that a page without the query's numbers can get


def score(query: Query, c: Candidate, weight, now=None) -> float:
    """How well a page fits, from 0 to about 5. 0 if it doesn't have enough of the query.
    The numbers below fit 640 known questions in English and Vietnamese about 350,000 Wikipedia articles. On 500 others the
    right article was among the best six as often (TECHNICAL.md 9.3)."""
    now = now or time.time()
    age = (now - c.published) / 86400 if c.published else None
    fresh = math.exp(-max(age, 0) / 10) if age is not None else 0.0
    known = .04 * min(math.log1p(c.links), 5) + .004 * (70 - c.fame) - .02 * min(c.depth, 5)
    words, title, host = query.words, _heard(c.title, query), tokens(c.host)
    if not words:       # only "news today": the newest pages
        return fresh and fresh + known
    if names_website(query, c):
        # Somebody asks for that website. A well-known one comes before every page that only writes about it.
        return HOME + known + 3 * well_known(c) + c.local / 2
    near = _heard(c.near, query) + tokens(c.address)
    body = [*title, *near, *_heard(c.about, query), *_heard(c.text[:40_000], query)]
    named = set(title) | set(near) | set(host)
    if query.joined and query.joined in named:
        named |= set(words)
    has = share(words, named | set(body), weight)
    close = max(windows(body, weight)[0], share(words, named, weight))
    if has < NEEDED or close < NEEDED * .75:
        return 0.0
    # A title that says little else than what is asked: "Da Nang" for "da nang population", before "Hotels in Da Nang".
    says = {w for w in title or near if w not in _COMMON} - set(host)
    fits = len(says & set(words)) / len(says) if says else 0
    in_title = share(words, named, weight)
    pairs = _pairs(words)
    if pairs and len(title) > 1:    # "Hà Giang" isn't "Bắc Giang"
        own = [p for p in zip(title, title[1:]) if not set(p) <= set(host) | _COMMON]
        fits = fits / 2 + sum(p in pairs for p in own) / len(own) / 2 if own else fits
    side_by_side = len(pairs & _pairs(body)) / len(pairs) if pairs else in_title
    often = sum(weight[w] * n / (n + 1.2) for w in words if (n := min(body.count(w), 20))) / (sum(weight.values()) or 1)
    points = (.65 * often + .6 * share(words, set(body[:80]), weight) + .65 * windows(body, weight, 20)[0] + .6 * close + .45 * side_by_side
              + .3 * fits + .2 * fits * in_title + .3 * has + .15 * in_title + known)
    if query.recent:
        points += .9 * fresh
    if query.exact:     # iPhone 16 when somebody asks for iPhone 17: near, but never enough
        everything = normalize(f"{c.title} {c.near} {c.address} {c.about} {c.text[:40_000]}")
        if not all(p.search(everything) for p in query.exact):
            points = min(points * .7, UNSURE)
    return points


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


def worth(said, words, weight=None) -> list:
    """How much each piece of a page says about the words of a query: 0 for one without any. said: the words of each piece.
    weight: how rare the query's words are on the web."""
    # On a page about Da Nang most pieces name it. The pieces with the other words of the question say more.
    here = weights(words, len(said), {w: sum(w in piece for piece in said) for w in words})
    here = {w: (here[w] * (weight or {}).get(w, here[w])) ** .5 for w in words}
    total, out = sum(here.values()) or 1, []
    for i, piece in enumerate(said):
        often = sum(here[w] * n / (n + 1.2) for w in words if (n := piece.count(w))) / total
        found = share(words, set(piece), here)
        # What a page is about, it often says early.
        out.append(found and found + .3 * windows(piece, here, 12)[0] + .3 * often + .6 / (1 + i))
    return out


def joined(text: str, parts) -> str:
    """Pieces of a text in their order, with a mark where something is left out."""
    out, end = "", 0
    for a, b in sorted(parts):
        out += ("" if a <= end else " … ") + text[max(a, end):b]
        end = max(end, b)
    return out.strip()


def focus(text: str, words, room: int, weight=None) -> str:
    """At most `room` characters of a page: its beginning and the pieces that say most about the words, in their order."""
    if len(text) <= room:
        return text
    lead = min(200, room // 5)
    cut = pieces(text, max(200, min(450, room // 3)))
    points = worth([tokens(text[a:b]) for a, b in cut], words, weight)
    chosen, left = [(0, lead)], room - lead
    for n, _, (a, b) in sorted(((n, -a, (a, b)) for n, (a, b) in zip(points, cut)), reverse=True):
        a = max(a, lead)
        if n <= 0 or left < 120:
            break
        if b - a < 20:
            continue
        b = min(b, a + left - 3)
        chosen.append((a, b))
        left -= b - a + 3
    return joined(text, chosen)[:room]
