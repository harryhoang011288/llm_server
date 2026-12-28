"""Wikipedia in the server's own web index, from the files that Wikipedia itself offers every month for uses like this.

Its pages aren't visited one by one: there are millions, and Wikipedia wants a contact from programs that do. The file of a language
(<language>wiki-latest-pages-articles-multistream.xml.bz2) is a row of small compressed parts with about a hundred pages each. They are
read one after the other, so nothing big is stored, and after a stop it goes on with the next part."""
import bz2
import html
import os
import re
import time
from typing import NamedTuple
from urllib.parse import quote

from .web_index import WIKIPEDIA
from .web_pages import clean_url
from .websearch import safe_get
from .wikitext import plain

DUMPS = os.environ.get("LLM_WIKIPEDIA_DUMPS", "https://dumps.wikimedia.org")
SITE = WIKIPEDIA + ":"      # "wikipedia:vi" stands for one language among the websites of the index
PIECE = 4_000_000           # bytes asked for at a time
LEAST = 200                 # characters: many articles are one sentence that a program made, about a beetle or a village
BYTES = 1.4                 # in the index, for each character of an article
_PAGE = re.compile(r"<page>(.*?)</page>", re.S)
_TITLE, _SPACE, _REVISION = re.compile(r"<title>(.*?)</title>", re.S), re.compile(r"<ns>(-?\d+)</ns>"), re.compile(r"<revision>\s*<id>(\d+)</id>")
_REDIRECT, _TEXT = re.compile(r'<redirect title="([^"]*)"'), re.compile(r"<text\b[^>]*(?<!/)>(.*?)</text>", re.S)
_MEANINGS = re.compile(r"\{\{\s*(?:disambig|disambiguation|định hướng|trang định hướng|hndis|geodis|dab|begriffsklärung|homonymie)\s*[|}]|"
                       r"\{\{[^{}|]{0,40}(?:disambiguation|định hướng)\s*[|}]", re.I)


class Article(NamedTuple):
    url: str
    title: str
    text: str
    revision: str


class NotThere(Exception):
    """The file can't be read, or there is no room for it. Its text goes to the admin."""


def language(text: str) -> str:
    """A language as Wikipedia writes it in its addresses: vi, en, simple, zh-yue. Raises ValueError."""
    code = str(text or "").strip().lower()
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2,12}){0,2}|simple", code):
        raise ValueError("Give the languages of Wikipedia as in its addresses, such as vi, en or simple")
    return code


def file_of(code: str) -> str:
    name = code.replace("-", "_") + "wiki"
    return f"{DUMPS}/{name}/latest/{name}-latest-pages-articles-multistream.xml.bz2"


def address(code: str, title: str) -> str:
    return clean_url(f"https://{code}.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='/:(),!*~')}")


def pages(xml: str, code: str):
    """The articles of a part of the file, and (name, title of the article) for each other name of one."""
    for page in _PAGE.findall(xml):
        title, space = _TITLE.search(page), _SPACE.search(page)
        if not title or space and space[1] != "0":
            continue
        title = html.unescape(title[1])
        if other := _REDIRECT.search(page):
            yield title, html.unescape(other[1])
            continue
        source, revision = _TEXT.search(page), _REVISION.search(page)
        raw = html.unescape(source[1]) if source else ""
        if len(raw) < LEAST or _MEANINGS.search(raw[:3000]) or _MEANINGS.search(raw[-600:]):
            continue
        try:
            (text, said), url = plain(raw), address(code, title)
        except Exception as e:      # people write these by hand, in every way there is
            print(f"Web index: an article of Wikipedia can't be read, {title}: {type(e).__name__}: {e}", flush=True)
            continue
        if url and said >= LEAST:
            yield Article(url, title, text, revision[1] if revision else "")


class File:
    """The file on Wikipedia's server, from a part on."""

    def __init__(self, url: str, user_agent: str, at: int = 0, version: str = ""):
        self.url, self.agent = url, user_agent
        self.at, self.version, self.total = at, version, 0     # where the next part starts, and which edition of the file that is about

    def fetch(self, start: int) -> bytes:
        """The next piece. b"" at the end."""
        if self.total and start >= self.total:
            return b""
        headers = {"User-Agent": self.agent, "Range": f"bytes={start}-{start + PIECE - 1}", "Accept-Encoding": "identity"}
        try:
            r = safe_get(self.url, headers, timeout=60, max_bytes=PIECE)
        except Exception as e:
            raise NotThere(f"Wikipedia's file can't be reached: {type(e).__name__}") from e
        if r.status_code == 416 and self.version:
            return b""
        if r.status_code != 206:
            raise NotThere({404: "There is no file for this language", 403: "Wikipedia turns this server away. It may want a contact: fill it in below",
                            429: "Wikipedia asks this server to wait"}.get(r.status_code, f"Wikipedia's server answered with an error ({r.status_code})"))
        total = int(r.headers.get("content-range", "").rpartition("/")[2] or 0)
        version = f"{r.headers.get('etag') or r.headers.get('last-modified') or ''} {total}"
        if version != self.version:
            if start:       # this month's came out in between
                raise NewFile()
            self.version = version
        self.total = total
        return r.content

    def parts(self):
        """(text, where the next part starts) for each part, from self.at on."""
        start, waiting, reader, out = self.at, b"", bz2.BZ2Decompressor(), []
        while True:
            data = waiting or self.fetch(start)
            if not data:
                return
            if not waiting:
                start += len(data)
            waiting = b""
            try:
                out.append(reader.decompress(data))
            except (OSError, EOFError) as e:
                raise NotThere("Wikipedia's file is damaged") from e
            if reader.eof:
                waiting = reader.unused_data
                self.at = start - len(waiting)
                text, reader, out = b"".join(out).decode("utf-8", "replace"), bz2.BZ2Decompressor(), []
                yield text, self.at


class NewFile(Exception):
    """The file was replaced by a newer one while it was read."""


def gigabytes(state: dict, whole: bool = False) -> float:
    """The room that the articles read so far take in the index, or all of them, as far as that can be told."""
    share = state["at"] / state["total"] if whole and state.get("total") and state.get("at") else 1
    return state.get("characters", 0) * BYTES / share / 1e9


def read(index, site: dict, user_agent: str, go_on, rest: float = 0, room: float = 1e9):
    """Reads on in the file of a language and stores its articles. go_on(seconds): waits that long and says whether to go on.
    rest: how long to wait after each part, as a multiple of the time it took. room: the gigabytes that its articles may take.
    Ends when the file is through or it is told to stop: the next call goes on there. Raises NotThere."""
    name = site["url"]
    code, before = name.removeprefix(SITE), index.options().get(name) or {}
    # After a month it is read again. What hasn't changed since then only gets a new date.
    state = {"at": 0, "version": "", "total": 0, "read": 0, "characters": 0, "started": time.time()} if before.get("finished") or not before else before
    if gigabytes(state) > room:
        raise NotThere(f"Its articles need more disk space: about {gigabytes(state, True):.1f} GB of the index")
    file = File(file_of(code), user_agent, state["at"], state["version"])
    try:
        for text, at in file.parts():
            if before.get("finished") and before["version"] == file.version:    # there is no newer one yet
                return index.set_options(**{name: {**before, "finished": time.time()}})
            begun, articles, names = time.monotonic(), [], []
            for found in pages(text, code):
                if isinstance(found, Article):
                    articles.append(found)
                elif url := address(code, found[1]):
                    names.append((url, found[0]))
            index.put_articles(site["id"], articles, names, state["started"])
            state = {**state, "at": at, "version": file.version, "total": file.total, "read": state["read"] + len(articles),
                     "characters": state["characters"] + sum(len(a.text) for a in articles)}
            index.set_options(**{name: state})
            if not go_on((time.monotonic() - begun) * rest):
                return
            if gigabytes(state) > room:
                raise NotThere(f"Its articles need more disk space: about {gigabytes(state, True):.1f} GB of the index")
    except NewFile:
        return index.set_options(**{name: {}})
    if not state["read"]:
        raise NotThere("There are no articles in Wikipedia's file")
    while index.other_names() or index.delete_older(site["id"], state["started"]):
        if not go_on(0):
            return
    index.set_options(**{name: {**state, "finished": time.time()}})
