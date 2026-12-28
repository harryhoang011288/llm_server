"""What the server's own web index says to a question: the best pages, whether that is enough, and their text as it is now.

websearch.py asks this first, through shared.OWN_SEARCH, and somebody else's search engine only if it isn't enough."""
import re
import threading
import time
from typing import List, NamedTuple

from .grounding import unaccented
from .web_crawler import agent, rules_for, turned_away
from .web_index import NoSites, WebIndex
from .web_pages import is_pdf, read_page, read_pdf
from .web_ranking import read_query, tokens, windows
from .web_text import FULL_PAGE
from .websearch import PDF, PDF_BYTES, safe_get

# The best page is enough with this score, if its title has so much of the question or it is that much before the next one.
GOOD, TITLED, AHEAD = 3.0, .5, .4
READ_ALREADY = .5           # and if this many of the pages found have been read: the rest is only known by its links
# What a question wants to know -> what must stand near its words on the best page. Else that page is about it, but doesn't say it.
_WANTED = [(re.compile(asked), re.compile(needed)) for asked, needed in (
    (r"\b(?:weather|forecast|temperature|thoi tiet|nhiet do)\b", r"\d ?(?:°|º|˚|do c\b|degrees|celsius|fahrenheit|c\b|f\b)"),
    (r"\b(?:nam nao|(?:what|which) year|when (?:was|were|did))\b", r"\b[12]\d{3}\b"),
    (r"\b(?:how (?:many|much|tall|high|long|far|old|big|large|deep|fast|heavy|hot|cold)|bao nhieu|bao xa|bao lau|gia|ty gia|lai suat|dan so|"
     r"price|cost|exchange rate|interest rate|population|height|distance)\b", r"\d"))]
NEW_DAYS = 3                # for a question about something new, one of the best three is at most this old
KEPT, KEPT_NEW = 6 * 3600, 600      # seconds for which a stored text is taken instead of reading the page again (for news)


class Found(NamedTuple):
    results: List[dict]     # [{title, url, snippet, source: "index", ...}]
    enough: bool
    problem: str = ""       # why there can't be any


def says_it(question: str, result: dict) -> bool:
    """Whether the page has the kind of thing that a question wants, near its words: a year, a temperature, a number."""
    needed = next((need for asked, need in _WANTED if asked.search(unaccented(question.casefold()))), None)
    if not needed or not result.get("page"):
        return True
    text = unaccented(result["page"].casefold())
    parts = [text[i:i + 700] for i in range(0, min(len(text), 40_000), 350)]
    weight = {w: result["weight"][w] for w in result["words"]}
    shares = [windows(tokens(part), weight)[0] for part in parts]
    best = max(shares, default=0)
    return any(needed.search(part) for part, has in zip(parts, shares) if has >= .8 * best)


def enough(question: str, found: List[dict], recent: bool, now=None) -> bool:
    """Whether nobody else need be asked."""
    now = now or time.time()
    if found and found[0]["named"]:
        return True     # the start page of a website that was asked for: it is read as it is now
    if not found or recent and not any(now - (r.get("published") or 0) < NEW_DAYS * 86400 for r in found[:3]):
        return False
    if sum(bool(r["page"]) for r in found) < READ_ALREADY * len(found):
        return False
    best, second = found[0]["score"], found[1]["score"] if found[1:] else 0
    return best >= GOOD and (found[0]["titled"] >= TITLED or best - second >= AHEAD) and says_it(question, found[0])


class OwnSearch:
    def __init__(self, index: WebIndex):
        self.index = index

    def find(self, query: str, n: int, recent: bool = False) -> Found:
        """`recent`: the question is about something new, also where the query doesn't say so."""
        asked = read_query(query)
        recent = recent or asked.recent
        try:
            found = self.index.search(query, n, recent)
        except NoSites as e:
            return Found([], False, str(e))
        except Exception as e:      # e.g. a damaged file: the backup still works
            print(f"The web index can't be searched: {type(e).__name__}: {e}", flush=True)
            return Found([], False, "this server's own web index can't be searched right now")
        found = [dict(r, source="index", words=asked.words) for r in found]
        return Found(found, enough(query, found, recent))

    def text(self, result: dict, recent: bool = False) -> str:
        """A page's text: as it is now if its website allows the visit, else as it was stored."""
        stored = result.get("page") or ""
        if stored and (result.get("fixed") or time.time() - (result.get("fetched") or 0) < (KEPT_NEW if recent else KEPT)):
            return stored
        try:
            name = agent(self.index.options().get("contact") or "")

            def allowed(url):
                return rules_for(self.index, url, name, timeout=3).allow(url)
            if not allowed(result["url"]):
                return stored
            r = safe_get(result["url"], headers={"User-Agent": name}, timeout=6, max_bytes=PDF_BYTES if PDF.search(result["url"]) else 2_000_000, allow=allowed)
            pdf = is_pdf(r)
            if r.status_code != 200 or turned_away(r) or pdf and r.truncated or not pdf and "html" not in r.headers.get("content-type", "html"):
                return stored
            page = read_pdf(r.content) if pdf else read_page(r.text, r.url_final)
        except Exception:
            return stored
        if len(page.text) < FULL_PAGE:      # it needs JavaScript
            return stored or page.about
        result["title"], result["published"] = page.title or result["title"], page.published or result.get("published")
        return page.text

    def remember(self, results: List[dict]):
        """Has the crawler read what a question needed and the index only knew by name, or not at all. What it had is kept longer."""
        wanted, used = [r for r in results if not r.get("page")], [r["url"] for r in results if r.get("page") and r.get("text") and not r.get("fixed")]
        if wanted or used:
            threading.Thread(target=self.index.wanted_now, args=(wanted, used), daemon=True, name="web-remember").start()
