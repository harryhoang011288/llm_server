"""The server's own web index: which websites it visits, the pages it has read there and the addresses it has only seen,
in one SQLite file (<data>/search/index.db). web_crawler.py fills it, websearch.py asks it.

Three kinds of websites are in it: those that an admin chose, which are read deeply, the wider web (WIDE), where many
websites get a few pages each, the most visited ones first, and languages of Wikipedia, which come from a file (web_wikipedia.py).

A page is known (state 0: seen as a link or in a sitemap, found by the words of the link), read (1: found by its text), or
left out (2: gone, a copy, or it doesn't want to be found). Losing the file loses nothing that can't be fetched again, so
backups leave it out. The list of websites is in config.json."""
import json
import os
import sqlite3
import threading
import time
import zlib
from collections import Counter
from contextlib import suppress
from typing import List, Optional
from urllib.parse import urlsplit

from . import robots
from .web_first import listed, places, unwanted
from .web_pages import Entry, clean_url, for_readers, host_words, words_of
from .web_ranking import Candidate, NEEDED, UNLISTED, WELL_KNOWN, focus, names_website, read_query, score, titled, tokens, weights, well_known

KNOWN, READ, OUT = 0, 1, 2
# Pages read, addresses known. A topic has dozens of websites (web_topics.py).
SIZES = {"small": (300, 30_000), "medium": (3_000, 300_000), "large": (30_000, 8_000_000), "topic": (2_000, 20_000)}
WIDE = "*"          # the "website" that stands for the wider web
WIKIPEDIA = "wikipedia"     # the size of one that stands for a language of Wikipedia: "wikipedia:vi"
# How many people visit a website, as the list of the most visited ones says it (1000: among the first thousand) ->
# (its place in the order of visits, pages read there). Ten times as many addresses are known.
FAME = {1000: (0, 200), 5000: (6, 100), 10_000: (10, 60), 50_000: (20, 25), 100_000: (26, 15), 500_000: (45, 6), 1_000_000: (55, 3)}
UNKNOWN = (UNLISTED, 3)   # a website that isn't on the list
LISTED = 400        # pages of one on the start list (web_first.py)
WORDS = 1           # raise it when tokens() changes: the words are then indexed again at start
ROBOTS_KEEP = 86400
NEVER = 4e9
CANDIDATES = 60     # from each of the two word indexes
MANY = 150_000      # pages with a word, from which on it isn't looked for beside rarer ones
USED = -200         # the rank of a page that has answered a question
HEAD_START = -250   # of the first page that a new index reads. All of them stay below USED
SAME_HOST = 3       # results from one website, if others have some too

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (id INTEGER PRIMARY KEY, start TEXT UNIQUE, host TEXT, path TEXT, size TEXT, added REAL,
    note TEXT, seen REAL, gone INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS backup (day INTEGER, engine TEXT, outcome TEXT, searches INTEGER, PRIMARY KEY (day, engine, outcome)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hosts (host TEXT PRIMARY KEY, robots TEXT, robots_at REAL, fails INTEGER DEFAULT 0, wait_until REAL DEFAULT 0,
    known INTEGER DEFAULT 0, pages INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS fame (host TEXT PRIMARY KEY, visits INTEGER) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS names (url TEXT, name TEXT, PRIMARY KEY (url, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS lists (url TEXT PRIMARY KEY, site INTEGER, kind TEXT, next_at REAL, every REAL, changed REAL, etag TEXT, modified TEXT);
CREATE TABLE IF NOT EXISTS pages (id INTEGER PRIMARY KEY, url TEXT UNIQUE, site INTEGER, state INTEGER DEFAULT 0, depth INTEGER,
    rank REAL, title TEXT, near TEXT, about TEXT, published REAL, fetched REAL, next_at REAL, every REAL, tries INTEGER DEFAULT 0,
    links INTEGER DEFAULT 0, etag TEXT, modified TEXT, digest TEXT, body BLOB);
CREATE INDEX IF NOT EXISTS pages_todo ON pages(site, state, rank);
CREATE INDEX IF NOT EXISTS pages_again ON pages(site, state, next_at);
CREATE INDEX IF NOT EXISTS pages_new ON pages(published) WHERE published IS NOT NULL;
CREATE INDEX IF NOT EXISTS pages_copy ON pages(digest) WHERE digest IS NOT NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS read_words USING fts5(title, near, about, body, content='', tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS known_words USING fts5(near, content='', tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS read_vocabulary USING fts5vocab(read_words, 'row');
CREATE VIRTUAL TABLE IF NOT EXISTS known_vocabulary USING fts5vocab(known_words, 'row');
"""


class NoSites(Exception):
    """There is nothing to search yet."""


def address(text: str) -> str:
    """What an admin typed as a website, as the address to start from. Raises ValueError."""
    text = str(text or "").strip()
    url = clean_url(text if "://" in text else "https://" + text)
    host = urlsplit(url).hostname or ""
    if not url or "." not in host or not host.rsplit(".", 1)[-1].isalpha() and not os.environ.get("LLM_FETCH_ALLOW_PRIVATE"):
        raise ValueError(f"{text[:80] or 'An empty line'} is not the address of a website")
    return url


def scope(url: str):
    """(host without www., path that its pages start with)"""
    parts = urlsplit(url)
    path = parts.path if parts.path.endswith("/") else parts.path.rpartition("/")[0] + "/" if "." in parts.path.rpartition("/")[2] else parts.path
    return parts.netloc.removeprefix("www."), "" if path == "/" else path


def inside(url: str, host: str, path: str) -> bool:
    parts = urlsplit(url)
    return (parts.netloc == host or parts.netloc.endswith("." + host)) and (not path or (parts.path + "/").startswith(path.rstrip("/") + "/"))


class WebIndex:
    def __init__(self, folder: str):
        os.makedirs(folder, exist_ok=True)
        self.folder, self.path = folder, os.path.join(folder, "index.db")
        self.lock = threading.RLock()       # for writing; readers have connections of their own
        self._readers = threading.local()
        self._remembered, self._frequencies = 0, {}         # since when, and on how many pages the common words are
        self.db = self._open()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            self.db.commit()

    def _open(self):
        db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    def reader(self):
        """A connection for this thread, so a question doesn't wait while a page is stored."""
        if not getattr(self._readers, "db", None):
            self._readers.db = self._open()
        return self._readers.db

    # ------------------------------------------------------------------ websites
    def set_sites(self, sites: List[dict], wide: bool = False, wikipedia=()):
        """The websites from the settings. The pages of one that isn't among them any more are deleted by the crawler."""
        now = time.time()
        wanted = {s["url"]: s["size"] for s in sites}
        if wide:
            wanted[WIDE] = "large"
        wanted.update({f"{WIKIPEDIA}:{language}": WIKIPEDIA for language in wikipedia})
        with self.lock, self.db:
            self.db.execute("UPDATE sites SET gone=1")
            for url, size in wanted.items():
                host, path = scope(url) if "://" in url else ("", "")
                self.db.execute("INSERT INTO sites (start, host, path, size, added) VALUES (?,?,?,?,?) "
                                "ON CONFLICT(start) DO UPDATE SET size=excluded.size, gone=0", (url, host, path, size, now))

    def set_options(self, **options):
        """For the crawler, which is a process of its own: contact, paused, max_gb, speed, languages. And from it: how far it is in a file."""
        with self.lock, self.db:
            self.db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", [(k, json.dumps(v)) for k, v in options.items()])

    def options(self) -> dict:
        return {k: json.loads(v) for k, v in self.reader().execute("SELECT name, value FROM settings")}

    def count_search(self, engine: str, outcome: str):
        """Notes that the backup search engine answered a search, refused it or failed. Kept for a month, without what was searched."""
        day = int(time.time() // 86400)
        with suppress(sqlite3.OperationalError), self.lock, self.db:        # the crawler is storing something big: one search isn't counted
            self.db.execute("INSERT INTO backup VALUES (?,?,?,1) ON CONFLICT(day, engine, outcome) DO UPDATE SET searches=searches+1", (day, engine, outcome))
            self.db.execute("DELETE FROM backup WHERE day<?", (day - 31,))

    def searches(self, engine: str, days: int = 7) -> dict:
        """{"answered", "refused", "failed"}: the searches that the backup got in the last days, today included."""
        found = dict(self.reader().execute("SELECT outcome, SUM(searches) FROM backup WHERE engine=? AND day>? GROUP BY outcome", (engine, time.time() // 86400 - days)))
        return {outcome: found.get(outcome, 0) for outcome in ("answered", "refused", "failed")}

    def sites(self) -> List[dict]:
        rows = self.reader().execute("SELECT id, start, host, path, size, note, seen, gone FROM sites ORDER BY id").fetchall()
        return [dict(zip(("id", "url", "host", "path", "size", "note", "seen", "gone"), r)) for r in rows]

    def counts(self) -> dict:
        """{website id: (pages read, addresses known)}"""
        out = {}
        for site, state, n in self.reader().execute("SELECT site, state, COUNT(*) FROM pages GROUP BY site, state"):
            read, known = out.get(site, (0, 0))
            out[site] = (read + n * (state == READ), known + n * (state != OUT))
        return out

    def bytes(self) -> int:
        """What it holds. The file itself doesn't shrink, but what was deleted is used again."""
        db = self.reader()
        size, pages, free = (db.execute(f"PRAGMA {x}").fetchone()[0] for x in ("page_size", "page_count", "freelist_count"))
        return size * (pages - free)

    def note(self, site: int, text: Optional[str]):
        with self.lock, self.db:
            self.db.execute("UPDATE sites SET note=?, seen=? WHERE id=?", (text, time.time(), site))

    # ------------------------------------------------------------------ what a host allows
    def host(self, host: str):
        """(its rules or None if they aren't known or are too old, failed visits in a row, no visit before)"""
        row = self.reader().execute("SELECT robots, robots_at, fails, wait_until FROM hosts WHERE host=?", (host,)).fetchone()
        if not row:
            return None, 0, 0
        text, at, fails, wait = row
        fresh = text is not None and at and time.time() - at < ROBOTS_KEEP
        return robots.Rules(*_rules(text)) if fresh else None, fails, wait

    def set_rules(self, host: str, rules: robots.Rules, keep: float = ROBOTS_KEEP):
        with self.lock, self.db:
            self.db.execute("INSERT INTO hosts (host, robots, robots_at) VALUES (?,?,?) ON CONFLICT(host) DO UPDATE SET "
                            "robots=excluded.robots, robots_at=excluded.robots_at", (host, json.dumps(rules), time.time() - ROBOTS_KEEP + keep))

    def set_wait(self, host: str, fails: int, until: float):
        with self.lock, self.db:
            self.db.execute("INSERT INTO hosts (host, fails, wait_until) VALUES (?,?,?) ON CONFLICT(host) DO UPDATE SET "
                            "fails=excluded.fails, wait_until=excluded.wait_until", (host, fails, until))

    # ------------------------------------------------------------------ pages
    def _words(self, row, add: bool):
        """Puts a page's words into the index, or takes exactly the same ones out."""
        pid, state, url, title, near, about, body = row
        spoken = " ".join(tokens(said(near, url)))
        if state == READ:
            text = zlib.decompress(body).decode() if body else ""
            values = (" ".join(tokens(title or "")), spoken, " ".join(tokens(about or "")), " ".join(tokens(text)))
            table, names = "read_words", "title, near, about, body"
        elif state == KNOWN:
            values, table, names = (" ".join(tokens(title or "")) + " " + spoken,), "known_words", "near"
        else:
            return
        marks = ",".join("?" * len(values))
        if add:
            self.db.execute(f"INSERT INTO {table} (rowid, {names}) VALUES (?, {marks})", (pid, *values))
        else:
            self.db.execute(f"INSERT INTO {table} ({table}, rowid, {names}) VALUES ('delete', ?, {marks})", (pid, *values))

    _ROW = "SELECT id, state, url, title, near, about, body FROM pages WHERE id=?"

    def _change(self, pid: int, **values):
        """Changes a page, and its words with it. The caller holds the lock and commits."""
        old = self.db.execute(self._ROW, (pid,)).fetchone()
        if not old:
            return
        if old[1] == READ and values.get("state", READ) != READ:
            self._count([old[2]], pages=-1)
        self._words(old, False)
        self.db.execute(f"UPDATE pages SET {', '.join(k + '=?' for k in values)} WHERE id=?", (*values.values(), pid))
        self._words(self.db.execute(self._ROW, (pid,)).fetchone(), True)

    def _count(self, urls, known=0, pages=0):
        """How many addresses of a website are known and read decides whether more are taken. The caller holds the lock and commits."""
        self.db.executemany("UPDATE hosts SET known=max(known+?, 0), pages=max(pages+?, 0) WHERE host=?",
                            [(known * n, pages * n, host) for host, n in Counter(urlsplit(url).netloc for url in urls).items()])

    def add_known(self, site: int, found, depth: int, count_links: bool = False, wide: bool = False, languages=(), needed: bool = False) -> int:
        """found: [web_pages.Entry]. New ones wait for a visit; the words of a link are kept for known ones. Returns how many are new.
        needed: also of a website of the wider web that has its share of addresses."""
        now, new = time.time(), 0
        with self.lock, self.db:
            for url, words, about, published, changed in found:
                row = self.db.execute("SELECT id, state, near, title, published, depth FROM pages WHERE url=?", (url,)).fetchone()
                if row:
                    pid, state, near, title, day, before = row
                    if count_links:
                        self.db.execute("UPDATE pages SET links=links+1, rank=max(rank-1, -200) WHERE id=?", (pid,))
                    if state == KNOWN and words and (not near or len(near) < 60 and words.casefold() not in near.casefold()):
                        self._change(pid, near=f"{near} {words}".strip()[:200] if near else words)
                    if published and not day:
                        self.db.execute("UPDATE pages SET published=?, rank=rank-? WHERE id=?", (published, _newness(published, now), pid))
                    if depth < before:
                        self.db.execute("UPDATE pages SET depth=? WHERE id=?", (depth, pid))
                    continue
                rank = _rank(url, depth) - _newness(published or changed, now)
                if wide:
                    host = urlsplit(url).netloc
                    if unwanted(host):
                        continue
                    place, most = self.fame(host, self.db)
                    known = self.db.execute("SELECT known FROM hosts WHERE host=?", (host,)).fetchone()
                    if known and known[0] >= 10 * most and not needed and not _newness(published, now):
                        continue
                    # The first pages of many websites come before many pages of one.
                    rank += place + min(known[0] if known else 0, 100) / 2 + _far(host, languages) + places(host, languages)
                    self.db.execute("INSERT INTO hosts (host, known) VALUES (?, 1) ON CONFLICT(host) DO UPDATE SET known=known+1", (host,))
                cur = self.db.execute("INSERT INTO pages (url, site, state, depth, rank, near, about, published, links, next_at) VALUES (?,?,0,?,?,?,?,?,?,?)",
                                      (url, site, depth, rank, words or None, about or None, published, int(count_links),
                                       NEVER if wide and url.lower().endswith(".pdf") else None))     # found by its name, until somebody asks for it
                self._words((cur.lastrowid, KNOWN, url, None, words, about, None), True)
                new += 1
        return new

    def fame(self, host: str, db=None):
        """(place in the order of visits, pages to read there) for a website of the wider web."""
        if listed(host):
            return FAME[1000][0], LISTED
        host = host.removeprefix("www.")
        for name in (host, host.partition(".")[2]):     # a subdomain counts as its website
            if "." in name and (row := (db or self.reader()).execute("SELECT visits FROM fame WHERE host=?", (name,)).fetchone()):
                return FAME[row[0]]
        return UNKNOWN

    def website_named(self, query) -> bool:
        """Whether a query is just the name of a well-known website, such as "facebook" or "google maps"."""
        name = query.joined or (query.words[0] if len(query.words) == 1 else "")
        return bool(name) and any(self.fame(name + end)[0] <= WELL_KNOWN for end in (".com", ".vn", ".com.vn", ".org", ".net"))

    def read_there(self, host: str) -> int:
        row = self.reader().execute("SELECT pages FROM hosts WHERE host=?", (host,)).fetchone()
        return row[0] if row else 0

    def store(self, pid: int, page, every: float, etag=None, modified=None, digest=None):
        now = time.time()
        with self.lock, self.db:
            url, state = self.db.execute("SELECT url, state FROM pages WHERE id=?", (pid,)).fetchone() or ("", READ)
            if state != READ:
                self.db.execute("INSERT INTO hosts (host, pages) VALUES (?, 1) ON CONFLICT(host) DO UPDATE SET pages=pages+1", (urlsplit(url).netloc,))
            self._change(pid, state=READ, title=page.title, about=page.about, body=zlib.compress(page.text.encode(), 6) if page.text else None,
                         published=page.published or (self.db.execute("SELECT published FROM pages WHERE id=?", (pid,)).fetchone() or (None,))[0],
                         fetched=now, next_at=now + every, every=every, tries=0, etag=etag, modified=modified, digest=digest)

    def real_address(self, pid: int, url: str) -> Optional[int]:
        """A page turned out to have another address. Returns the page to store its text as, or None if that has been read already."""
        with self.lock, self.db:
            other = self.db.execute("SELECT id, state FROM pages WHERE url=?", (url,)).fetchone()
            if not other:
                self._change(pid, url=url)
                return pid
        self.leave_out(pid, time.time() + 60 * 86400)
        return other[0] if other[1] != READ else None

    def leave_out(self, pid: int, next_at: float):
        """Gone, a copy of another page, or not to be found. Looked at again at next_at."""
        with self.lock, self.db:
            self._change(pid, state=OUT, body=None, next_at=next_at, digest=None)

    # ------------------------------------------------------------------ articles from a file
    def put_articles(self, site: int, articles, names, now: float) -> int:
        """articles: [web_wikipedia.Article], names: [(address, another name of the article there)]. Returns the characters of new texts."""
        new = 0
        with self.lock, self.db:
            for url, title, text, revision in articles:
                pid, state, whose, etag = self.db.execute("SELECT id, state, site, etag FROM pages WHERE url=?", (url,)).fetchone() or (None,) * 4
                if state == READ and whose != site:
                    continue        # read on the website itself
                if state == READ and etag == revision:
                    self.db.execute("UPDATE pages SET fetched=? WHERE id=?", (now, pid))
                    continue
                values = {"site": site, "state": READ, "depth": 1, "rank": 0, "title": title, "body": zlib.compress(text.encode(), 6),
                          "fetched": now, "next_at": NEVER, "tries": 0, "etag": revision, "digest": None}
                if pid:
                    self._change(pid, **values)
                else:
                    pid = self.db.execute(f"INSERT INTO pages (url, {', '.join(values)}) VALUES (?{',?' * len(values)})", (url, *values.values())).lastrowid
                    self._words((pid, READ, url, title, None, None, values["body"]), True)
                new += len(text)
            self.db.executemany("INSERT OR IGNORE INTO names VALUES (?,?)", names)
        return new

    def other_names(self, most=300) -> int:
        """Gives articles the other names that put_articles() was told, some at a time. Returns how many are left."""
        with self.lock, self.db:
            rows = self.db.execute("SELECT url, group_concat(name, char(10)) FROM (SELECT url, name FROM names ORDER BY url, name LIMIT ?) GROUP BY url", (most,)).fetchall()
            for url, names in rows[:-1] if len(rows) > 1 else rows:         # the last one may go on
                page = self.db.execute("SELECT id, title, near FROM pages WHERE url=? AND state=? AND next_at=?", (url, READ, NEVER)).fetchone()
                if page:
                    near, there = "", {frozenset(tokens(page[1]))}
                    for name in sorted(names.split("\n"), key=len):
                        if (words := frozenset(tokens(name))) and words not in there and len(near) + len(name) < 300:
                            there.add(words)
                            near += f"{name}. "
                    if near.strip() != (page[2] or ""):
                        self._change(page[0], near=near.strip() or None)
                self.db.execute("DELETE FROM names WHERE url=?", (url,))
            return self.db.execute("SELECT EXISTS (SELECT 1 FROM names)").fetchone()[0]

    def delete_older(self, site: int, than: float, most=500) -> int:
        """Deletes pages of a website that weren't in the newest file any more. Returns how many."""
        with self.lock, self.db:
            rows = self.db.execute(self._ROW.replace("id=?", "site=? AND fetched<? LIMIT ?"), (site, than, most)).fetchall()
            for row in rows:
                self._words(row, False)
            self.db.executemany("DELETE FROM pages WHERE id=?", [(r[0],) for r in rows])
        return len(rows)

    def forget_text(self, pid: int, again: Optional[float] = None):
        """Makes room: the page stays known by its title. again: when it may be read once more."""
        with self.lock, self.db:
            title = self.db.execute("SELECT title, near, next_at FROM pages WHERE id=?", (pid,)).fetchone()
            self._change(pid, state=KNOWN, body=None, digest=None, near=(title[1] or title[0] or "")[:200] or None, rank=500, next_at=again or title[2])

    @staticmethod
    def _pages_of(db, host: str, columns: str, more: str = "", *values) -> list:
        """The pages of a host by their addresses, whichever website of the index they belong to."""
        return [row for start in (f"https://{host}/", f"http://{host}/") for row in db.execute(
            f"SELECT {columns} FROM pages WHERE url>=? AND url<? {more}", (start, start[:-1] + "0", *values))]      # "0" comes after "/"

    def forget_oldest(self, host: str, again: float):
        """A website of the wider web that has had its share: its oldest page makes room for its news. What a question needed stays."""
        old = self._pages_of(self.reader(), host, "ifnull(published, fetched), id", "AND state=? AND depth>0 AND rank>?", READ, USED)
        if old:
            self.forget_text(min(old)[1], again)

    def take_over(self, site: dict):
        """For a website that was just chosen: its pages that the wider web has met become its own, and its start page is read anew,
        because only a first visit follows the links, feeds and sitemaps."""
        now, sid, start = time.time(), site["id"], site["url"]
        with self.lock, self.db:
            wide = self.db.execute("SELECT id FROM sites WHERE start=?", (WIDE,)).fetchone()
            for host, in self.db.execute("SELECT host FROM hosts WHERE host=? OR host LIKE ?", (site["host"], "%." + site["host"])).fetchall() if wide else ():
                mine = [r for r in self._pages_of(self.db, host, "id, url, state, depth, published", "AND site=?", wide[0]) if inside(r[1], site["host"], site["path"])]
                self.db.executemany(f"UPDATE pages SET site=?, rank=?, next_at=CASE state WHEN {KNOWN} THEN NULL ELSE next_at END WHERE id=?",
                                    [(sid, _rank(url, depth) - _newness(day, now), pid) for pid, url, _, depth, day in mine])
                self._count([r[1] for r in mine], known=-1)
            if first := self.db.execute("SELECT id FROM pages WHERE url=?", (start,)).fetchone():
                self._change(first[0], site=sid, state=KNOWN, body=None, digest=None, depth=0, rank=0, next_at=None, tries=0)
        self.add_known(sid, [Entry(start)], 0)

    def wanted_now(self, results, used=()):
        """Pages that a question needed, also those that only the backup knew: the crawler reads them next, if their website
        is one that it visits. So this index has them the next time. used: pages whose text it had. They are the last to go when room is needed."""
        found = [Entry(u, r.get("title") or "") for r in results if (u := clean_url(r["url"]))]
        sites = [s for s in self.sites() if not s["gone"]]
        try:
            for entry in found:
                site = next((s for s in sites if s["url"] != WIDE and inside(entry.url, s["host"], s["path"])), None) or next(
                    (s for s in sites if s["url"] == WIDE), None)
                if site:
                    self.add_known(site["id"], [entry], 2, wide=site["url"] == WIDE, needed=True)
            with self.lock, self.db:
                self.db.executemany("UPDATE pages SET rank=-300, next_at=NULL WHERE url=? AND state=0", [(e.url,) for e in found])
                self.db.executemany(f"UPDATE pages SET rank={USED} WHERE url=? AND state={READ} AND rank>{USED}", [(url,) for url in used])
        except sqlite3.OperationalError:
            pass    # the crawler is storing something big

    def read_first(self, urls: List[str]):
        """Pages for a new index to begin with (web_head_start.py), in this order. Only those that questions needed come before them."""
        sites = [s for s in self.sites() if not s["gone"] and s["size"] != WIKIPEDIA]
        for at in range(0, len(urls), 200):       # a lot at a time: others write to the file, too
            ranks = []
            for i, url in enumerate(urls[at:at + 200], at):
                site = next((s for s in sites if s["url"] != WIDE and inside(url, s["host"], s["path"])), None) or next((s for s in sites if s["url"] == WIDE), None)
                if site:
                    self.add_known(site["id"], [Entry(url)], 2, wide=site["url"] == WIDE, needed=True)
                    ranks.append((HEAD_START + 40 * i / len(urls), url))
            with self.lock, self.db:
                self.db.executemany("UPDATE pages SET rank=min(rank, ?), next_at=NULL WHERE url=? AND state=0", ranks)

    def delete_some(self, site: int, most=500, state=None) -> int:
        """Deletes pages of a website, the least useful first. Returns how many."""
        with self.lock, self.db:
            rows = self.db.execute("SELECT id, state, url, title, near, about, body FROM pages WHERE site=?" + (
                f" AND state={int(state)} ORDER BY rank DESC" if state is not None else "") + " LIMIT ?", (site, most)).fetchall()
            for row in rows:
                self._words(row, False)
            self.db.executemany("DELETE FROM pages WHERE id=?", [(r[0],) for r in rows])
            self._count([r[2] for r in rows if r[1] == READ], pages=-1)
            if self.db.execute("SELECT start FROM sites WHERE id=?", (site,)).fetchone() == (WIDE,):
                self._count([r[2] for r in rows], known=-1)
            for table in ("read_words", "known_words"):     # the word lists only give their room back when they are merged
                self.db.execute(f"INSERT INTO {table} ({table}, rank) VALUES ('merge', 200)")
        return len(rows)

    def worst(self, site: int, state: int) -> Optional[float]:
        """The rank of its least useful page in this state."""
        row = self.reader().execute("SELECT rank FROM pages WHERE site=? AND state=? ORDER BY rank DESC LIMIT 1", (site, state)).fetchone()
        return row and row[0]

    def refresh_words(self):
        """After an update that reads words differently."""
        with self.lock:
            if self.db.execute("PRAGMA user_version").fetchone()[0] == WORDS:
                return
            with self.db:
                for table in ("read_words", "known_words"):
                    self.db.execute(f"INSERT INTO {table} ({table}) VALUES ('delete-all')")
                last = 0
                while rows := self.db.execute("SELECT id, state, url, title, near, about, body FROM pages WHERE id>? ORDER BY id LIMIT 500", (last,)).fetchall():
                    for row in rows:
                        self._words(row, True)
                    last = rows[-1][0]
                self.db.execute(f"PRAGMA user_version={WORDS}")

    # ------------------------------------------------------------------ is it in order?
    def test_itself(self, pages: int = 20) -> dict:
        """Looks for pages that are in it by their titles. {"at", "asked", "found", "ms": the slower half's time for one}"""
        import random
        db, asked, found, times = self.reader(), 0, 0, []
        last = db.execute("SELECT max(id) FROM pages").fetchone()[0] or 0
        for _ in range(3 * pages):
            row = db.execute("SELECT url, title FROM pages WHERE id>=? AND state=? AND length(title) BETWEEN 12 AND 90 AND body IS NOT NULL LIMIT 1",
                             (random.randint(0, last), READ)).fetchone()
            if not row or len(set(tokens(row[1]))) < 3:
                continue
            asked, start = asked + 1, time.monotonic()
            results = self.search(row[1])
            times.append(time.monotonic() - start)
            # Several pages can have one title, such as "Privacy policy".
            found += any(r["url"] == row[0] or r["title"].casefold() == row[1].casefold() for r in results)
            if asked >= pages:
                break
        return {"at": time.time(), "asked": asked, "found": found, "ms": round(1000 * sorted(times)[len(times) // 2]) if times else 0}

    def warm(self):
        """After a start, the first question would wait up to 7 seconds for the disk. So the file is read ahead if there is room for it in
        the memory, and some questions are asked."""
        try:
            with open("/proc/meminfo") as f:
                free = next(int(line.split()[1]) * 1024 for line in f if line.startswith("MemAvailable"))
            if self.bytes() < free / 3:
                with open(self.path, "rb") as f:
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_WILLNEED)
        except (OSError, AttributeError, StopIteration):
            pass        # Windows reads ahead by itself
        for question in ("news today", "tin tức hôm nay", "how to learn a new language at home", "dân số thành phố Hồ Chí Minh năm 2026", "price of gold",
                         "python list of files in a folder", "cách nấu ăn ngon cho gia đình", "who was the first president", "thủ tục đăng ký kinh doanh", "weather"):
            try:
                self.search(question)
            except (NoSites, sqlite3.Error):
                return

    # ------------------------------------------------------------------ search
    def search(self, text: str, n: int = 6, recent: bool = False) -> List[dict]:
        """The best pages for a query: [{title, url, snippet, page: its stored text, fetched, published}]. Raises NoSites."""
        db, query = self.reader(), read_query(text)
        query = query._replace(recent=query.recent or recent)
        if not db.execute("SELECT 1 FROM pages LIMIT 1").fetchone():
            raise NoSites("this server's own web index is still empty. An admin starts it under Settings, Tools and web search")
        found, languages = self._candidates(db, query), self.options().get("languages")
        for i, c in enumerate(found):
            host = urlsplit(c.url).netloc
            found[i] = c._replace(fame=0 if c.fixed else self.fame(host, db)[0], local=_far(host, languages) < 0)
        now = time.time()
        weight = self._weights(db, query.words)
        scored = [(score(query, c, weight, now), c) for c in found]
        scored = sorted((s for s in scored if s[0] > 0), key=lambda s: -s[0])
        out, hosts, later, seen = [], {}, [], set()
        for points, c in scored:
            if points < min(scored[0][0], 4) * .45:
                break       # much worse than the best: it only shares some words
            same = c.url.partition("://")[2].removeprefix("www.").rstrip("/")
            if same in seen or not c.text and same.partition("?")[0].rstrip("/") in seen:     # most likely a view of the page above
                continue
            seen.update((same, same.partition("?")[0].rstrip("/")) if c.text else (same,))
            host = urlsplit(c.url).netloc
            hosts[host] = hosts.get(host, 0) + 1
            (out if hosts[host] <= SAME_HOST or query.site else later).append((points, c))
        out = (out + later)[:n]
        return [{"title": c.title or c.near or words_of(c.url).capitalize() or urlsplit(c.url).netloc, "url": c.url,
                 "snippet": focus(c.about + "\n" + c.text if c.text else c.about, query.words, 400, weight), "weight": weight,
                 "page": c.text, "fetched": c.fetched, "published": c.published, "fixed": c.fixed, "score": round(points, 3),
                 "titled": round(titled(query, c, weight), 3), "named": names_website(query, c) and well_known(c)} for points, c in out]

    def _frequency(self, db, words, table):
        """On how many pages each word is. For a word of every tenth page SQLite needs 10 ms to say it, so that is remembered for some minutes."""
        known, vocabulary, out = self._frequencies, table.replace("words", "vocabulary"), {}
        for w in words:
            out[w] = known.get((table, w)) or next((n for n, in db.execute(f"SELECT doc FROM {vocabulary} WHERE term=?", (w,))), 0)
            if out[w] > 2000:
                known[table, w] = out[w]
        return out

    def _weights(self, db, words):
        """How rare each word is, among the pages or among the known addresses, wherever it's more common."""
        if time.time() - self._remembered > 600:
            self._remembered, self._frequencies = time.time(), {}
        out = {}
        for table in ("read_words", "known_words"):
            in_pages = {w: n for w, n in self._frequency(db, words, table).items() if n}
            for w, value in weights(words, max(_rows(db, table), 200, *in_pages.values()), in_pages).items():
                out[w] = min(value, out.get(w, value))
        return out

    def _candidates(self, db, query):
        limits, values = "", []
        if query.site:
            host, _, path = query.site.removeprefix("www.").partition("/")
            limits += " AND (p.url LIKE ? OR p.url LIKE ?)"
            values += [f"%://{host}/{path}%", f"%.{host}/{path}%"]
        for name, sign in (("after", ">="), ("before", "<")):
            if getattr(query, name):
                limits += f" AND p.published {sign} ?"
                values.append(getattr(query, name))
        limits += " AND lower(p.url) LIKE '%.pdf'" if query.kind == "pdf" else f" AND (p.state={READ} OR lower(p.url) NOT LIKE '%.pdf')"
        rows, fields = {}, "SELECT p.id, p.url, p.title, p.near, p.about, p.body, p.published, p.fetched, p.links, p.depth, p.next_at"

        def take(table, match, order, most=CANDIDATES):
            for row in db.execute(f"{fields} FROM {table} f "
                                  f"JOIN pages p ON p.id = f.rowid WHERE {table} MATCH ?{limits} ORDER BY {order} LIMIT ?", (match, *values, most)):
                rows.setdefault(row[0], row)
            return len(rows)
        if query.joined:
            take("read_words", f'near : "{query.joined}"', "p.depth, p.links DESC", 10)
            take("known_words", f'near : "{query.joined}"', "p.depth, p.links DESC", 10)
        if query.words:
            weight = self._weights(db, query.words)
            for table, order in (("read_words", "bm25(read_words, 8, 4, 3, 1)"), ("known_words", "bm25(known_words)")):
                frequency = self._frequency(db, query.words, table)
                # The rare words say most. A word that is on very many pages would only take long.
                there = sorted((w for w in query.words if frequency[w]), key=frequency.get)
                there = [w for i, w in enumerate(there) if not i or frequency[w] <= MANY]
                # A page needs NEEDED of the query. One without any of these rarest words can't have that, so SQLite needn't look at it.
                # That they stand in the search twice is good, too: they count more for the order.
                must, left = [], sum(weight[w] for w in query.words if frequency[w])
                if left < NEEDED * sum(weight.values()):
                    continue
                for w in sorted((w for w in query.words if frequency[w]), key=frequency.get):
                    if left >= NEEDED * sum(weight.values()):
                        must.append(w)
                        left -= weight[w]
                if there:
                    # Words side by side count as one more word: a Vietnamese word is often two of them, as in "dân số".
                    pairs = [f'"{a} {b}"' for a, b in zip(query.words, query.words[1:]) if a in there and b in there]
                    rest = " OR ".join([f'"{w}"' for w in there] + pairs)
                    needed = " OR ".join(f'"{w}"' for w in must)
                    take(table, f"({needed}) AND ({rest})", order)
        if query.recent:
            wanted = "AND p.id IN (SELECT rowid FROM read_words WHERE read_words MATCH ? UNION SELECT rowid FROM known_words WHERE known_words MATCH ?)" if query.words else ""
            match = [" AND ".join(f'"{w}"' for w in query.words)] * 2 if query.words else []
            for row in db.execute(f"{fields} FROM pages p "
                                  f"WHERE p.state!={OUT} AND p.published > ? {wanted}{limits} ORDER BY p.published DESC LIMIT ?",
                                  (time.time() - 30 * 86400, *match, *values, CANDIDATES)):
                rows.setdefault(row[0], row)
        return [Candidate(r[0], r[1], r[2] or "", r[3] or "", r[4] or "", zlib.decompress(r[5]).decode() if r[5] else "", *r[6:9], r[9] or 0,
                          words_of(r[1]), host_words(urlsplit(r[1]).netloc), fixed=bool(r[5]) and r[10] == NEVER) for r in rows.values()]


def _rows(db, table) -> int:
    """How many pages a word index has. SQLite keeps that number at the start of a record of its own (fts5, "averages"). Counting them reads
    megabytes from all over the file, which takes 16 seconds after a start with a slow disk."""
    row, n = db.execute(f"SELECT block FROM {table}_data WHERE id=1").fetchone(), 0
    for byte in (row and row[0] or b"")[:8]:
        n = n << 7 | byte & 127
        if byte < 128:
            break
    return n


def _rules(text):
    paths, delay, sitemaps, unwanted = json.loads(text)
    return tuple(map(tuple, paths)), delay, tuple(sitemaps), unwanted


def said(near, url):
    """The words that stand for a page without its text: those of links to it, of its address and of its website."""
    return f"{near or ''} {words_of(url)} {host_words(urlsplit(url).netloc)}"


def _rank(url, depth):
    """The order of visits, lowest first: what is close to the start page comes early."""
    parts = urlsplit(url)
    return depth * 10 + parts.path.count("/") * 2 + (15 if parts.query else 0) + (0 if for_readers(url) else 100) + (20 if parts.path.lower().endswith(".pdf") else 0)


def _newness(date, now):
    """How much earlier a new page is visited."""
    age = (now - date) / 86400 if date else 1000
    return 100 if age < 2 else 40 if age < 14 else 10 if age < 90 else 0


# Countries whose ending isn't the letters of their language. Endings such as .io, .ai and .tv are used by everybody.
_COUNTRY = {"vi": "vn", "ja": "jp", "ko": "kr", "zh": "cn", "sv": "se", "da": "dk", "cs": "cz", "el": "gr", "uk": "ua", "hi": "in", "he": "il"}
_EVERYBODY = frozenset("io ai co me tv fm to gg cc ly im is eu so sh gl vc".split())
_ENGLISH = frozenset("uk us ca au nz ie sg".split())


def _far(host, languages):
    """Earlier visits for the countries of the wanted languages, and later ones for others."""
    ending = host.partition(":")[0].rpartition(".")[2]
    if not languages or len(ending) != 2 or ending in _EVERYBODY or ending in _ENGLISH and "en" in languages:
        return 0
    return -45 if ending in {_COUNTRY.get(x, x) for x in languages} else 60
