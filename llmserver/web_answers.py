"""What the server's own web index says to a question: the best pages, whether that is enough, and their text as it is now.

websearch.py asks this first, through shared.OWN_SEARCH, and somebody else's search engine only if it isn't enough."""
import threading
import time
from typing import List, NamedTuple
from urllib.parse import urlsplit

from .web_crawler import agent, rules_for, turned_away
from .web_index import NoSites, WebIndex
from .web_pages import read_page
from .web_ranking import HOME, focus, read_query
from .websearch import FULL_PAGE, safe_get

# The best page is enough with this score, if its title has so much of the question or it is that much before the next one.
GOOD, TITLED, AHEAD = 2.6, .5, .4
NEW_DAYS = 3                # for a question about something new, one of the best three is at most this old
KEPT, KEPT_NEW = 6 * 3600, 600      # seconds for which a stored text is taken instead of reading the page again (for news)


class Found(NamedTuple):
    results: List[dict]     # [{title, url, snippet, source: "index", ...}]
    enough: bool
    problem: str = ""       # why there can't be any


def enough(found: List[dict], recent: bool, now=None) -> bool:
    """Whether nobody else need be asked."""
    now = now or time.time()
    if found and found[0]["score"] >= HOME and urlsplit(found[0]["url"]).path in ("", "/"):
        return True     # the start page of a website that was asked for: it is read as it is now
    if not found or recent and not any(now - (r.get("published") or 0) < NEW_DAYS * 86400 for r in found[:3]):
        return False
    best, second = found[0]["score"], found[1]["score"] if found[1:] else 0
    return best >= GOOD and (found[0]["titled"] >= TITLED or best - second >= AHEAD)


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
        return Found([dict(r, source="index", words=asked.words) for r in found], enough(found, recent))

    def text(self, result: dict, recent: bool = False) -> str:
        """A page's text: as it is now if its website allows the visit, else as it was stored."""
        stored = result.get("page") or ""
        if stored and time.time() - (result.get("fetched") or 0) < (KEPT_NEW if recent else KEPT):
            return stored
        try:
            name = agent(self.index.options().get("contact") or "")

            def allowed(url):
                return rules_for(self.index, url, name, timeout=3).allow(url)
            if not allowed(result["url"]):
                return stored
            r = safe_get(result["url"], headers={"User-Agent": name}, timeout=6, max_bytes=2_000_000, allow=allowed)
            if r.status_code != 200 or turned_away(r) or "html" not in r.headers.get("content-type", "html"):
                return stored
            page = read_page(r.text, r.url_final)
        except Exception:
            return stored
        if len(page.text) < FULL_PAGE:      # it needs JavaScript
            return stored or page.about
        result["title"], result["published"] = page.title or result["title"], page.published or result.get("published")
        return page.text

    @staticmethod
    def parts(result: dict, text: str, room: int) -> str:
        """What of a long page says something about the question."""
        return focus(text, result["words"], room, result.get("weight"))

    def remember(self, results: List[dict]):
        """Has the crawler read what a question needed and the index only knew by name, or not at all."""
        wanted = [r for r in results if not r.get("page")]
        if wanted:
            threading.Thread(target=self.index.wanted_now, args=(wanted,), daemon=True, name="web-remember").start()
