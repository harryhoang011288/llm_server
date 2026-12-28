"""What the server's own web index says to a question: the best pages, whether that is enough, and their text as it is now.

websearch.py asks this first, through shared.OWN_SEARCH, and somebody else's search engine only if it isn't enough."""
import threading
import time
from typing import List, NamedTuple

from .web_crawler import agent, rules_for, turned_away
from .web_index import NoSites, WebIndex
from .web_pages import is_pdf, read_page, read_pdf
from .web_ranking import focus, read_query
from .web_text import FULL_PAGE
from .web_wanted import Said, elsewhere, says
from .websearch import PDF, PDF_BYTES, safe_get

# The best page is enough with this score, if its title has so much of the question or it is that much before the next one.
GOOD, TITLED, AHEAD = 3.0, .5, .4
READ_ALREADY = .5           # and if this many of the pages found have been read: the rest is only known by its links
NEW_DAYS = 3                # for a question about something new, one of the best three is at most this old
TODAY = 36 * 3600           # seconds: an older price of gold isn't the one of today
CANDIDATES = 24             # pages that are put in order by what they are about
MEANING = 4                 # how much that counts beside score() (a cosine is between 0 and 1). With 8, everyday questions lost more than they gained
KEPT, KEPT_NEW = 6 * 3600, 600      # seconds for which a stored text is taken instead of reading the page again (for news)


class Found(NamedTuple):
    results: List[dict]     # [{title, url, snippet, source: "index", ...}]
    enough: bool
    problem: str = ""       # why there can't be any
    more: List[dict] = []   # the next best, for in_order()


def enough(question: str, found: List[dict], recent: bool, now=None) -> bool:
    """Whether nobody else need be asked."""
    now = now or time.time()
    if found and found[0]["named"]:
        return True     # the start page of a website that was asked for: it is read as it is now
    if not found or recent and not any(now - (r.get("published") or 0) < NEW_DAYS * 86400 for r in found[:3]):
        return False
    if sum(bool(r["page"]) for r in found) < READ_ALREADY * len(found) or elsewhere(question, f"{found[0]['title']} {found[0]['url']}"):
        return False
    best, second = found[0]["score"], found[1]["score"] if found[1:] else 0
    return best >= GOOD and (found[0]["titled"] >= TITLED or best - second >= AHEAD) and (
        not found[0]["page"] or answered([question], found[:1], [found[0]["page"]], now))


def answered(questions: List[str], results: List[dict], texts: List[str], now=None) -> bool:
    """Whether these texts of pages from the index have the kind of thing that the questions want: a price, a year, a number."""
    now = now or time.time()
    for question in questions:
        words = read_query(question).words
        said = [Said(text, {w: r["weight"].get(w, 1) for w in words}, r.get("published")) for r, text in zip(results, texts)]
        if not says(question, said, now - TODAY):
            return False
    return True


class OwnSearch:
    answered = staticmethod(answered)

    def __init__(self, index: WebIndex):
        self.index = index

    def find(self, query: str, n: int, recent: bool = False) -> Found:
        """`recent`: the question is about something new, also where the query doesn't say so."""
        asked = read_query(query)
        recent = recent or asked.recent
        try:
            found = self.index.search(query, max(n, CANDIDATES), recent)
        except NoSites as e:
            return Found([], False, str(e))
        except Exception as e:      # e.g. a damaged file: the backup still works
            print(f"The web index can't be searched: {type(e).__name__}: {e}", flush=True)
            return Found([], False, "this server's own web index can't be searched right now")
        found = [dict(r, source="index", words=asked.words) for r in found]
        found, more = found[:n], [] if recent or asked.exact else found[n:]     # the date of a page or a version decides then, not what it is about
        if self.index.website_named(asked) and not (found and found[0]["named"]):
            return Found(found, False)      # what is on its start page isn't known, only what others say about it
        return Found(found, enough(query, found, recent), more=more)

    def in_order(self, question: str, found: Found) -> List[dict]:
        """The results, with the embedding model's opinion of what they are about: a page that says it in other words comes up, and one that only
        shares the words goes down. The page for which the index is trusted stays the first. As the index found them if there is no such model, it
        takes too long, or a website was asked for."""
        from . import web_parts
        results, embed = found.results, web_parts.model()
        if not embed or not found.more or not results or results[0]["named"]:
            return results
        pages = {r["url"]: r for r in [*results, *found.more]}
        near = web_parts.compare([question], list(pages), [f"{r['title']}\n{focus(r['page'], r['words'], 600, r['weight']) if r['page'] else r['snippet']}" for r in pages.values()], embed)
        if not near:
            return results
        least = min(near[0].values())
        best = sorted(pages.values(), key=lambda r: -r["score"] - MEANING * near[0].get(r["url"], least))
        return ([results[0], *(r for r in best if r["url"] != results[0]["url"])] if found.enough else best)[:len(results)]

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

    def count(self, engine: str, outcome: str):
        """How the backup search engine answered. Not in the way of the search: the crawler may be writing."""
        threading.Thread(target=self.index.count_search, args=(engine, outcome), daemon=True, name="web-count").start()

    def remember(self, results: List[dict]):
        """Has the crawler read what a question needed and the index only knew by name, or not at all. What it had is kept longer."""
        wanted, used = [r for r in results if not r.get("page")], [r["url"] for r in results if r.get("page") and r.get("text") and not r.get("fixed")]
        if wanted or used:
            threading.Thread(target=self.index.wanted_now, args=(wanted, used), daemon=True, name="web-remember").start()
