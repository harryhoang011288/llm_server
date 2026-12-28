"""Visits websites for the server's own web index, in a process of its own with low priority.

Two of three visits go to the websites that an admin chose, one by one or as a topic (web_topics.py). The others, and all when nothing
is due there, go to the wider web: it starts from a public list of the million most visited websites, reads a few pages of each,
those in the wanted languages first, and goes on along their links.

It goes slowly on purpose: one page at a time from each website, PAUSE seconds apart or as far apart as its robots.txt asks,
and only what robots.txt allows. It says what it is. A website that turns it away, asks for a human or answers "too many
requests" is left alone for longer each time. Feeds are read every half hour, start pages hourly at first, other pages again
after days or weeks, depending on how often they change."""
import hashlib
import io
import multiprocessing
import os
import shutil
import socket
import sqlite3
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from urllib.parse import urljoin, urlsplit

from . import robots, web_head_start, web_wikipedia
from .extract import FileError
from .web_first import listed, start_list, unwanted
from .web_index import FAME, KNOWN, OUT, READ, ROBOTS_KEEP, SIZES, USED, WIDE, WIKIPEDIA, WebIndex, inside
from .web_pages import Entry, clean_url, for_readers, is_pdf, other_language, read_list, read_page, read_pdf, unpacked
from .websearch import PDF, PDF_BYTES, BlockedAddress, UnknownHost, resolve_public, safe_get

PAUSE = float(os.environ.get("LLM_CRAWL_PAUSE", 2))     # seconds between two visits to one host
SPEEDS = {"slow": (4, 30), "normal": (16, 150), "fast": (64, 900)}       # visits at the same time, and in a minute
# What people with Chrome visit most, made monthly from Google's public Chrome UX Report (CC BY-SA 4.0). It is only a list of
# names: no question is ever sent there.
TOP_LIST = os.environ.get("LLM_TOP_LIST", "https://raw.githubusercontent.com/zakird/crux-top-lists/main/data/global/current.csv.gz")
START_LIST = os.environ.get("LLM_START_LIST", "on") == "on"     # web_first.py. The tests turn it off: they visit nobody
MOST_BYTES = 3_000_000
HOUR, DAY = 3600, 86400
PAGE = "SELECT id, url, state, depth, every, etag, modified, digest, tries, published, rank FROM pages "
WAITS = (60, 600, HOUR, 6 * HOUR, DAY, 7 * DAY)         # after the 1st, 2nd ... visit in a row that a host turned away
FREE_BYTES = 2_000_000_000                              # left on the disk at least
FEED_AGAIN, FRONT_AGAIN = HOUR / 2, HOUR
NEWS = 3 * DAY          # a page is news for so long: it is read although its website has all the pages it may have
NEW_LINKS = 20          # of a start page of the wider web that is read again, at most
LOOK_AGAIN = 20         # seconds until a server without a connection tries again
TEST_FIRST, TEST_AGAIN = 600, 6 * HOUR      # when the index looks for some of its own pages, and how often
WIKIPEDIA_AGAIN, WIKIPEDIA_SHARE = 30 * DAY, .7         # a new file comes every month. How much of the index's room its articles may take
RESTS = {"slow": 3, "normal": .5, "fast": 0}            # between two parts of it, as a multiple of the time that one takes
# What stands on a page that wants to see a human first. Such a page is never worked around.
CHECKS = ("just a moment", "attention required", "access denied", "are you a robot", "are you human", "pardon our interruption",
          "verify you are human", "security check", "ddos-guard", "one more step")


def agent(contact: str = "") -> str:
    """How the server introduces itself. Some sites, such as Wikipedia, only let programs in that name a contact."""
    return f"Mozilla/5.0 (compatible; {robots.NAME}/1.0" + (f"; +{contact}" if contact else "") + ")"


def rules_for(index: WebIndex, url: str, user_agent: str, timeout: float = 10) -> robots.Rules:
    """What the host of this address allows, from the index or asked for now. Nothing, if it can't be asked."""
    parts = urlsplit(url)
    rules, _, _ = index.host(parts.netloc)
    if rules is not None:
        return rules
    rules, keep = robots.NOTHING, HOUR / 4      # the standard: as long as it can't be read, nothing is allowed
    try:
        r = safe_get(f"{parts.scheme}://{parts.netloc}/robots.txt", {"User-Agent": user_agent}, timeout, max_bytes=robots.MAX_BYTES)
        if r.status_code == 200:
            rules, keep = robots.parse(r.text), ROBOTS_KEEP
        elif 400 <= r.status_code < 500 and r.status_code != 429:   # there is none
            rules, keep = robots.EVERYTHING, ROBOTS_KEEP
    except Exception:       # no such host, no answer, a private address
        keep = 60
    index.set_rules(parts.netloc, rules, keep)
    return rules


def reachable(host: str) -> bool:
    """Whether a connection to this website opens. Nothing is asked there."""
    name, _, port = host.partition(":")
    try:
        socket.create_connection((resolve_public(name, int(port or 443)), int(port or 443)), 3).close()
        return True
    except (OSError, BlockedAddress) as e:
        return isinstance(e, ConnectionRefusedError)


def turned_away(response) -> bool:
    """A refusal, or a page that asks whether somebody is human."""
    if response.status_code in (401, 403, 407, 429, 451, 503) or response.headers.get("cf-mitigated"):
        return True
    start = response.text[:3000].lower() if response.status_code in (200, 202) and len(response.content) < 30_000 else ""
    title = start.partition("<title")[2].partition("</title")[0]
    return any(words in title for words in CHECKS)


class Crawler:
    """The visits. One of these runs at a time for an index."""

    def __init__(self, index: WebIndex, stop: threading.Event):
        self.index, self.stop = index, stop
        self.options, self.sites = {}, []
        self.full = self.too_big = self.nearly_full = False
        self.ready = {}         # host -> when it may be visited again
        self.busy = set()       # websites, and hosts of the wider web, with a visit under way
        self.turn = {}          # website -> number of visits so far
        self.looks = 0          # for the next thing to do
        self.idle = {}          # website -> when to look for work there again, and
        self.last = {}          # when it last had some
        self.waiting = deque()  # the next pages of the wider web, and
        self.queued = set()     # what is in there
        self.same = Counter()   # host -> pages there that were the same without what follows the "?" of their address
        self.refilled = 0
        self.lock = threading.Lock()
        self.reading = threading.Semaphore(3)   # Python reads one page at a time anyway, and each takes many times its size in memory
        self.answered = deque(maxlen=3)         # websites that answered last
        self.no_connection = None               # since when nobody can be reached
        self.looked_out, self.looking = 0.0, threading.Lock()

    @property
    def agent(self):
        return agent(self.options.get("contact") or "")

    @property
    def languages(self):
        return tuple(self.options.get("languages") or ())

    # ------------------------------------------------------------------ what to do next
    def run(self):
        self.index.refresh_words()
        looked = trimmed = 0
        tested = time.time() - TEST_AGAIN + TEST_FIRST
        next_visit = 0.0
        with ThreadPoolExecutor(max(n for n, _ in SPEEDS.values()), "visit") as pool:
            while not self.stop.is_set():
                now = time.time()
                if now - looked > 2:
                    self.options, self.sites, looked = self.index.options(), self.index.sites(), now
                    self.look_at_disk()
                    if now - (self.options.get("alive") or 0) > 60 or (self.options.get("offline") or None) != self.no_connection:
                        self.index.set_options(alive=now, full=self.full, offline=self.no_connection)
                    if len(self.ready) > 50_000:
                        self.ready = {h: t for h, t in list(self.ready.items()) if t > now}
                if now - tested > TEST_AGAIN and self.index.sites():
                    tested = now
                    threading.Thread(target=self.test, daemon=True, name="web-test").start()
                if self.too_big and now - trimmed > 1:
                    trimmed = now
                    self.trim()
                at_once, a_minute = SPEEDS.get(self.options.get("speed"), SPEEDS["normal"])
                work = None
                if self.no_connection:
                    if now - self.looked_out > LOOK_AGAIN and not self.looking.locked():
                        pool.submit(self.offline)
                elif len(self.busy) < at_once and now >= next_visit:
                    work = self.next_work()
                if work:
                    key, site, *job = work
                    next_visit = max(next_visit, now - 1) + 60 / a_minute * (PAUSE > 0)
                    with self.lock:
                        self.busy.add(key)
                    pool.submit(self.do, key, site, *job)
                else:
                    self.stop.wait(min(.2, max(.01, next_visit - now)) if PAUSE else .01)

    def test(self):
        """Notes for the self-check whether pages in the index are found (selfcheck.py)."""
        try:
            self.index.set_options(test=self.index.test_itself())
        except Exception as e:
            print(f"Web index: its test failed: {type(e).__name__}: {e}", flush=True)
            self.index.set_options(test={"at": time.time(), "asked": 0, "found": 0, "ms": 0, "problem": f"{type(e).__name__}: {e}"[:200]})

    def do(self, key, site, work, *args):
        try:
            work(site, *args)
        except Offline:
            pass        # the page stays as it is
        except sqlite3.OperationalError as e:       # e.g. a full disk
            print(f"Web index: {e}", flush=True)
            self.stop.wait(5)
        except Exception as e:
            print(f"Web index: a visit to {site['url']} failed: {type(e).__name__}: {e}", flush=True)
            if work == self.visit:      # not again at once
                self.later(args[0][0], args[0][2], args[0][8], time.time())
        finally:
            with self.lock:
                self.busy.discard(key)

    def next_work(self):
        """(what is busy with it, website, what to do, its arguments), or None. Of three visits, two go to chosen websites and one to the
        wider web. Dozens of chosen ones, as with a topic, would keep it and the pages that questions need waiting for half a day."""
        now, paused = time.time(), self.options.get("paused")
        wide = next((s for s in self.sites if s["url"] == WIDE and not s["gone"] and not paused), None)
        self.looks += 1
        if wide and self.looks % 3 == 0 and (work := self.next_wide(wide)):
            return work
        # Two parts of one website share its pauses: the one that has waited for longer goes first.
        for site in sorted(self.sites, key=lambda s: (self.idle.get(s["id"], 0), self.last.get(s["id"], 0))):
            if site["gone"]:
                if site["id"] not in self.busy:
                    return site["id"], site, self.clear
            elif paused or site is wide:
                continue
            elif site["size"] == WIKIPEDIA:     # one language at a time
                if self.idle.get(site["id"], 0) <= now and not any(s["id"] in self.busy for s in self.sites if s["size"] == WIKIPEDIA):
                    self.idle[site["id"]] = now + 5
                    if now - ((self.options.get(site["url"]) or {}).get("finished") or 0) > WIKIPEDIA_AGAIN:
                        return site["id"], site, self.read_wikipedia
            elif site["id"] not in self.busy and self.idle.get(site["id"], 0) <= now and (work := self.next(site)):
                return site["id"], site, *work
        return wide and self.next_wide(wide)

    def next(self, site):
        """(what to do, its arguments) for a chosen website now, or None."""
        now, db, sid = time.time(), self.index.reader(), site["id"]
        turn = self.turn[sid] = self.turn.get(sid, 0) + 1
        if turn == 1 and db.execute("SELECT site FROM pages WHERE url=?", (site["url"],)).fetchone() != (sid,):
            self.index.take_over(site)
        lists = db.execute("SELECT url, kind, etag, modified, every FROM lists WHERE site=? AND next_at<=? "
                           "ORDER BY kind='feed' DESC, changed DESC LIMIT 1", (sid, now)).fetchone()
        again = next((r for state in (READ, OUT) if (r := db.execute(PAGE + "WHERE site=? AND state=? AND next_at<=? ORDER BY next_at LIMIT 1",
                                                                     (sid, state, now)).fetchone())), None)
        read = db.execute("SELECT COUNT(*) FROM pages WHERE site=? AND state=?", (sid, READ)).fetchone()[0]
        # A website that has all its pages still gets its news: the oldest page makes room.
        new = None if self.full else db.execute(PAGE + "WHERE site=? AND state=? AND (next_at IS NULL OR next_at<=?) " + (
            "" if read < SIZES[site["size"]][0] else f"AND published>{now - 3 * DAY} ") + "ORDER BY rank LIMIT 1", (sid, KNOWN, now)).fetchone()
        # They take turns, so a website of a thousand sitemaps gets its first pages soon too.
        due = [(self.visit, new), (self.read_list, lists), (self.visit, again)]
        for work in due[turn % 3:] + due[:turn % 3]:
            if not work[1]:
                continue
            host = urlsplit(work[1][0] if work[0] == self.read_list else work[1][1]).netloc
            wait = max(self.ready.get(host, 0), self.index.host(host)[2])
            if wait <= now:
                self.ready[host] = self.idle[sid] = now + PAUSE
                self.last[sid] = now
                return work
            self.idle[sid] = min(wait, now + 5)
            return None
        self.idle[sid] = now + min(1, PAUSE)
        return None

    def next_wide(self, wide):
        """The next page of the wider web whose host is free."""
        now = time.time()
        for _ in range(2):
            for _ in range(len(self.waiting)):
                work, row, host = self.waiting.popleft()
                if host in self.busy or self.ready.get(host, 0) > now:
                    self.waiting.append((work, row, host))
                    continue
                self.queued.discard(row[0])
                _, _, wait = self.index.host(host)
                if wait > now:      # another day
                    if work == self.visit:
                        self.put_off(row[0], 60, wait)
                    continue
                if work == self.visit and row[2] == KNOWN and row[-1] >= USED and now - (row[-2] or 0) > NEWS and self.had_its_share(host):
                    self.put_off(row[0], 1000, now + 90 * DAY)
                    continue
                self.ready[host] = now + PAUSE
                return host, wide, work, row
            if now - self.refilled < min(1, PAUSE):
                return None
            self.refilled = now
            self.refill(wide["id"], now)
        return None

    def had_its_share(self, host):
        return self.index.read_there(host) >= self.index.fame(host)[1]

    def refill(self, sid, now):
        """More pages of the wider web to choose from. Two of a host at most: the others can go meanwhile. Of those that questions need
        or that a new index begins with, more, because this is only called again when all have had their turn."""
        db, there = self.index.reader(), Counter(host for _, _, host in self.waiting)

        def add(work, row, url, most=2):
            host = urlsplit(url).netloc
            if row[0] in self.queued or host in self.busy or there[host] >= most:
                return 0
            there[host] += 1
            self.queued.add(row[0])
            self.waiting.append((work, row, host))
            return 1
        if not db.execute("SELECT 1 FROM lists WHERE site=? AND kind='top'", (sid,)).fetchone():
            self.add_lists({"id": sid}, [(TOP_LIST, "top", None)])
            if START_LIST:
                self.index.add_known(sid, [Entry(f"https://{host}/") for host in start_list(self.languages)], 0, wide=True, languages=self.languages)
        # Also in an index from before this list, or when another language is wanted: what it has read already stays as it is.
        if START_LIST and self.options.get("head_start") != (edition := " ".join([web_head_start.EDITION, *self.languages])):
            self.index.read_first(web_head_start.pages(self.languages))
            self.index.set_options(head_start=edition)
            self.options["head_start"] = edition
        for row in db.execute("SELECT url, kind, etag, modified, every FROM lists WHERE site=? AND next_at<=? ORDER BY kind='top' DESC, next_at LIMIT 100", (sid, now)):
            add(self.read_list, row, row[0])
        for state in (READ, OUT):
            for row in db.execute(PAGE + "WHERE site=? AND state=? AND next_at<=? ORDER BY next_at LIMIT 100", (sid, state, now)):
                add(self.visit, row, row[1])
        added, seen = 0, 0
        # In a full index a page takes the place of another, so it must be more useful than that. Else visits would go on for ever.
        better = self.index.worst(sid, READ) if self.nearly_full else None
        while not self.full and added < 200 and seen < 10_000:      # a news website can have hundreds that come first
            rows = db.execute(PAGE + "WHERE site=? AND state=? AND (next_at IS NULL OR next_at<=?) AND rank<? ORDER BY rank LIMIT 2000 OFFSET ?",
                              (sid, KNOWN, now, 1e9 if better is None else better, seen)).fetchall()
            added += sum(add(self.visit, row, row[1], 20 if row[-1] < USED else 2) for row in rows)
            seen += 2000
            if len(rows) < 2000:
                break

    def put_off(self, pid, places, until):
        with self.index.lock, self.index.db as db:
            db.execute("UPDATE pages SET rank=rank+?, next_at=? WHERE id=?", (places, until, pid))

    def look_at_disk(self):
        try:
            size, free = self.index.bytes(), shutil.disk_usage(self.index.folder).free
        except OSError:
            size = free = 0
        self.too_big, self.nearly_full = size > self.most_bytes, size > .97 * self.most_bytes
        self.full = self.too_big or 0 < free < FREE_BYTES       # the file doesn't shrink, so deleting pages wouldn't help a disk that others fill

    @property
    def most_bytes(self):
        return float(self.options.get("max_gb") or 5) * 1e9

    def trim(self):
        """The index has all the room it may take: the least useful addresses and pages of the wider web go."""
        wide = next((s["id"] for s in self.sites if s["url"] == WIDE), None)
        known, read = (self.index.worst(wide, state) if wide else None for state in (KNOWN, READ))
        if known is not None and (read is None or known >= read):
            self.index.delete_some(wide, 2000, KNOWN)
        elif read is not None:
            self.index.delete_some(wide, 500, READ)

    # ------------------------------------------------------------------ is it the website, or this server?
    def offline(self, but="") -> bool:
        """Whether nobody can be reached: no website that answered before, except the one that failed just now. That failure then says
        nothing about its website, and visits stop until somebody answers again."""
        with self.looking:
            if time.time() - self.looked_out > (LOOK_AGAIN if self.no_connection else 3):
                others = [h for h in self.answered if h != but] or [h for h, in self.index.reader().execute(
                    "SELECT host FROM hosts WHERE pages>0 AND fails=0 AND host!=? LIMIT 3", (but,))] or (start_list(self.languages)[:3] if START_LIST else [])
                found = not others or any(reachable(h) for h in others)
                self.looked_out = time.time()
                if found and self.no_connection:
                    print("Web index: websites can be reached again", flush=True)
                elif not found and not self.no_connection:
                    print("Web index: nobody can be reached, so visits wait for a connection", flush=True)
                self.no_connection = None if found else self.no_connection or self.looked_out
            return self.no_connection is not None

    def failed(self, host, about):
        """What to raise when a host doesn't answer. It is left alone for a while, longer each time."""
        if self.offline(host):
            self.index.set_rules(host, robots.NOTHING, 0)       # not known
            return Offline()
        _, fails, _ = self.index.host(host)
        self.index.set_wait(host, fails + 1, time.time() + WAITS[min(fails, 4)])
        return Away(about, fails)

    # ------------------------------------------------------------------ one visit
    def get(self, site, url, etag=None, modified=None):
        """The answer. Raises Refused if this host doesn't allow it, Away if it doesn't answer or turns the visit away, and Offline."""
        host = urlsplit(url).netloc
        rules = rules_for(self.index, url, self.agent)
        self.ready[host] = time.time() + max(PAUSE, rules.delay or 0)
        if rules == robots.NOTHING:
            raise self.failed(host, UNREAD)
        if not rules.allow(url):
            raise robots_refused(rules)
        headers = {"User-Agent": self.agent, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.5",
                   **({"If-None-Match": etag} if etag else {}), **({"If-Modified-Since": modified} if modified else {})}

        def may_go(to):     # a chosen start page may be a part of the website that has moved: its links count, and lead on
            there = site["url"] == WIDE or inside(to, site["host"], "" if url == site["url"] else site["path"])
            allowed = there and rules_for(self.index, to, self.agent)
            if allowed == robots.NOTHING:
                raise ConnectionError(UNREAD)
            return there and allowed.allow(to)
        try:
            r = safe_get(url, headers, timeout=15, max_bytes=PDF_BYTES if PDF.search(url) else MOST_BYTES, allow=may_go)
        except Exception as e:
            if isinstance(e, BlockedAddress) and not isinstance(e, UnknownHost):
                raise
            raise self.failed(host, "It can't be reached") from e
        self.ready[host] = time.time() + max(PAUSE, rules.delay or 0)
        if host not in self.answered:
            self.answered.append(host)
        _, fails, _ = self.index.host(host)
        if turned_away(r):
            try:
                asked = float(r.headers.get("retry-after", 0))
            except ValueError:
                asked = 0
            self.index.set_wait(host, fails + 1, time.time() + max(WAITS[min(fails, len(WAITS) - 1)], min(asked, 7 * DAY)))
            raise Away("It wants to see a human first, or turns programs away", fails)
        if fails:
            self.index.set_wait(host, 0, 0)
        return r

    def visit(self, site, page):
        pid, url, state, depth, every, etag, modified, digest, tries, *_ = page
        now, sid, front, wide = time.time(), site["id"], url == site["url"], site["url"] == WIDE
        host, asked = urlsplit(url).netloc, "?" in url
        if asked and state != READ and self.same[host] >= 3:
            url, asked = url.partition("?")[0], False
            pid = self.index.real_address(pid, url)
            if pid is None:
                return None     # it has been read already
        try:
            r = self.get(site, url, etag if state == READ else None, modified if state == READ else None)
        except Refused as e:
            if wide and depth == 0:     # it can still be found by its name
                if state == READ:
                    self.index.forget_text(pid)
                return self.put_off(pid, 100, now + 7 * DAY)
            self.index.leave_out(pid, now + 7 * DAY)
            return self.index.note(sid, str(e)) if front else None
        except BlockedAddress as e:     # not a public address, or it leads away from this website
            self.index.leave_out(pid, now + 30 * DAY)
            return self.index.note(sid, "It can't be visited: " + str(e)) if front else None
        except Away as e:
            if wide and depth == 0 and state != READ:
                return self.put_off(pid, 100, now + 7 * DAY)
            if not wide and (front or e.args[1] > 1):       # one page that fails says nothing about its website
                self.index.note(sid, e.args[0])
            return self.later(pid, state, tries, now)
        if is_pdf(r):       # in a process of its own
            return self.read_pdf(site, r, pid, state, every, digest)
        with self.reading:
            return self.read(site, r, pid, url, state, depth, every, digest, tries, host, asked)

    def read(self, site, r, pid, url, state, depth, every, digest, tries, host, asked):
        """What a visit brought: the page is stored, or it is left out."""
        now, sid, front, wide = time.time(), site["id"], url == site["url"], site["url"] == WIDE
        if r.status_code == 304:
            return self.again(pid, min(every * 1.5, 60 * DAY), now)
        if front and r.status_code != 200:
            self.index.note(sid, f"Its start page answers with an error ({r.status_code})")
        if r.status_code in (404, 410):
            return self.index.leave_out(pid, now + 60 * DAY)
        if r.status_code != 200:
            return self.later(pid, state, tries, now)
        kind = r.headers.get("content-type", "text/html").lower()
        if "html" not in kind and "text/plain" not in kind:
            return self.index.leave_out(pid, now + 90 * DAY)
        final = clean_url(r.url_final) or url
        found = read_page(r.text, final)
        directives = found.robots + "," + ",".join(r.headers.get_list("x-robots-tag"))
        if wide and (found.adult or unwanted(urlsplit(final).netloc) or other_language(found, self.languages)):
            return self.index.leave_out(pid, now + 180 * DAY)
        own, home = final, urlsplit(url).path == "/"
        if found.canonical and urlsplit(found.canonical).path != "/" and (
                urlsplit(found.canonical).netloc == urlsplit(final).netloc if wide else inside(found.canonical, site["host"], site["path"])):
            own = found.canonical
        if asked:
            self.same[host] = self.same[host] + 1 if own == url.partition("?")[0] else -1000
        first = state == KNOWN
        self.links(site, found, depth, first, front, directives, every)
        if own != url and not front:
            pid = self.index.real_address(pid, own)
            if pid is None:
                return None
        if robots.keeps_out(directives) and not front:
            return self.index.leave_out(pid, now + 30 * DAY)
        mark = hashlib.sha1(found.text.encode()).hexdigest()
        if len(found.text) >= 200 and self.index.reader().execute("SELECT 1 FROM pages WHERE digest=? AND id!=?", (mark, pid)).fetchone():
            return self.index.leave_out(pid, now + 60 * DAY)
        if every is None:
            old = found.published and now - found.published > 30 * DAY
            every = (FRONT_AGAIN if front else 60 * DAY if old else (45 if not home else 1 if listed(host) else 7) * DAY if wide else
                     DAY if depth <= 1 and not found.published else 14 * DAY)
        elif state == READ:
            every = min(every * 1.5, DAY if front else 60 * DAY) if mark == digest else max(every / 2, 2 * DAY if wide else FRONT_AGAIN)
        if not wide:
            self.make_room(site)
        elif first and self.had_its_share(host):
            self.index.forget_oldest(host, now + 90 * DAY)
        self.index.store(pid, found, every, r.headers.get("etag"), r.headers.get("last-modified"), mark)
        if front:
            self.index.note(sid, None if found.links or len(found.text) >= 200 else "Its start page is put together by JavaScript, and has no links to follow")

    def read_pdf(self, site, r, pid, state, every, digest):
        now, mark = time.time(), hashlib.sha1(r.content).hexdigest()
        if state == READ and mark == digest:
            return self.again(pid, min((every or DAY) * 1.5, 60 * DAY), now)
        try:
            found = None if r.truncated or robots.keeps_out(",".join(r.headers.get_list("x-robots-tag"))) else read_pdf(r.content)
        except FileError:
            found = None
        copy = self.index.reader().execute("SELECT 1 FROM pages WHERE digest=? AND id!=?", (mark, pid)).fetchone()
        if copy or not found or site["url"] == WIDE and (found.adult or other_language(found, self.languages)):
            return self.index.leave_out(pid, now + 180 * DAY)
        if len(found.text) < 200:       # a scan: it stays known by its name
            return self.put_off(pid, 1000, now + 180 * DAY)
        if site["url"] != WIDE:
            self.make_room(site)
        near = self.index.reader().execute("SELECT near FROM pages WHERE id=?", (pid,)).fetchone()[0]
        self.index.store(pid, found._replace(title=found.title or near or ""), 60 * DAY, r.headers.get("etag"), r.headers.get("last-modified"), mark)

    def links(self, site, found, depth, first, front, directives, every=None):
        """Notes where a page leads to. every: how long ago it was read before."""
        sid, now, wide = site["id"], time.time(), site["url"] == WIDE
        if front:
            wanted = [(u, "feed") for u in found.feeds] + [(u, "sitemap") for u in rules_for(self.index, site["url"], self.agent).sitemaps
                                                           or (urljoin(site["url"], "/sitemap.xml"),)]
            self.add_lists(site, [(u, kind, None) for u, kind in wanted if inside(u, site["host"], "")])
        if robots.no_follow(directives):
            return
        if wide:
            if first and not self.full:
                if depth == 0 and found.feeds and self.index.fame(urlsplit(found.feeds[0]).netloc)[0] <= FAME[50_000][0]:
                    self.add_lists(site, [(found.feeds[0], "feed", None)])
                self.index.add_known(sid, [Entry(u, words) for u, words in found.links], depth + 1, count_links=True, wide=True, languages=self.languages)
            elif depth == 0 and not self.full:      # what is new on it since the day before yesterday is news
                new = [Entry(u, words, published=now if every and every <= 2 * DAY else None) for u, words in self.unmet(found.links) if len(words.split()) >= 4]
                self.index.add_known(sid, new[:NEW_LINKS], 1, wide=True, languages=self.languages, needed=True)
            return
        if depth >= 8:
            return
        within = [link for link in found.links if inside(link[0], site["host"], site["path"])]
        if self.same[urlsplit(site["url"]).netloc] >= 3:    # what follows the "?" makes no other page there
            within = list({u.partition("?")[0]: words for u, words in reversed(within)}.items())[::-1]
        # What is new on a start page that was read before is news, also where nothing says its date.
        new = {u for u, _ in self.unmet(within)} if front and not first else ()
        self.index.add_known(sid, [Entry(u, words, published=now if u in new and len(words.split()) >= 4 else None) for u, words in within], depth + 1, count_links=first)
        beyond = next((s["id"] for s in self.sites if s["url"] == WIDE and not s["gone"]), None)
        if beyond and first and not self.full:
            self.index.add_known(beyond, [Entry(u, words) for u, words in found.links if not inside(u, site["host"], "")],
                                 1, count_links=True, wide=True, languages=self.languages)

    def unmet(self, links):
        """Those links whose pages the index doesn't know."""
        known = {u for u, in self.index.reader().execute(f"SELECT url FROM pages WHERE url IN ({','.join('?' * len(links))})", [u for u, _ in links])}
        return [link for link in links if link[0] not in known]

    def later(self, pid, state, tries, now):
        """A visit that failed. After the third one a page counts as gone."""
        if tries >= 2 and state != READ:
            return self.index.leave_out(pid, now + 30 * DAY)
        with self.index.lock, self.index.db as db:
            db.execute("UPDATE pages SET tries=tries+1, rank=rank+30, next_at=? WHERE id=?", (now + DAY * (tries + 1), pid))

    def again(self, pid, every, now):
        with self.index.lock, self.index.db as db:
            db.execute("UPDATE pages SET fetched=?, next_at=?, every=?, tries=0 WHERE id=?", (now, now + every, every, pid))

    def make_room(self, site):
        """For a website that has all the pages it may have: the oldest one gives up its text."""
        db = self.index.reader()
        most = SIZES[site["size"]][0]
        if db.execute("SELECT COUNT(*) FROM pages WHERE site=? AND state=?", (site["id"], READ)).fetchone()[0] >= most:
            row = db.execute("SELECT id FROM pages WHERE site=? AND state=? AND depth>0 ORDER BY ifnull(published, fetched), links LIMIT 1", (site["id"], READ)).fetchone()
            if row:
                self.index.forget_text(row[0])

    # ------------------------------------------------------------------ feeds and sitemaps
    def add_lists(self, site, found):
        """found: [(address, "feed" or "sitemap", when it changed)]. One that changed is read again."""
        now = time.time()
        with self.index.lock, self.index.db as db:
            for url, kind, changed in found[:2000]:
                db.execute("INSERT INTO lists (url, site, kind, next_at, changed) VALUES (?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET "
                           "next_at=CASE WHEN excluded.changed > ifnull(changed, 0) THEN excluded.next_at ELSE next_at END, "
                           "changed=ifnull(excluded.changed, changed)", (url, site["id"], kind, now, changed))

    def read_list(self, site, entry):
        url, kind, etag, modified, every = entry
        now, wide = time.time(), site["url"] == WIDE
        if kind == "top":
            return self.read_top(site, url)
        least = (2 * HOUR if wide else FEED_AGAIN) if kind == "feed" else HOUR if "news" in url.lower() else 7 * DAY
        every, r, entries, maps = every or least, None, [], []
        try:
            r = self.get(site, url, etag, modified)
            if r.status_code == 200:
                with self.reading:
                    entries, maps = read_list(r.content, url)
            elif r.status_code != 304:
                least = 30 * DAY if r.status_code in (404, 410) else DAY
        except (Refused, BlockedAddress):
            least = 30 * DAY
        except Away:
            least = HOUR
        if maps:
            least = min(least, DAY)
            self.add_lists(site, [(u, "sitemap", changed) for u, changed in maps if inside(u, site["host"], "") and "image" not in u and "video" not in u])
        new = self.take(site, entries, 1 if kind == "feed" else 3)
        # A feed with news is read more often, one without less.
        every = max(least, every / 2) if new or kind != "feed" else min(every * 1.5, DAY)
        with self.index.lock, self.index.db as db:
            db.execute("UPDATE lists SET next_at=?, every=?, etag=?, modified=? WHERE url=?",
                       (now + max(every, least), every, r and r.headers.get("etag"), r and r.headers.get("last-modified"), url))

    def take(self, site, entries, depth):
        """The addresses of a feed or sitemap. Returns how many are new."""
        now, sid = time.time(), site["id"]
        if site["url"] == WIDE:
            return self.index.add_known(sid, [e for e in entries[:50] if for_readers(e.url)], depth, wide=True, languages=self.languages)
        rules = rules_for(self.index, site["url"], self.agent)
        entries = [e for e in entries if inside(e.url, site["host"], site["path"]) and for_readers(e.url) and (rules == robots.NOTHING or rules.allow(e.url))]
        if sum(1 for e in entries if e.changed and now - e.changed < 2 * DAY) > max(20, len(entries) / 2):
            entries = [e._replace(changed=None) for e in entries]     # the whole sitemap was made anew: that says nothing
        entries.sort(key=lambda e: -(e.published or e.changed or 0))
        known = self.index.reader().execute("SELECT COUNT(*) FROM pages WHERE site=? AND state=?", (sid, KNOWN)).fetchone()[0]
        room = SIZES[site["size"]][1] - known
        if room < len(entries):       # what is new comes in, and as many of the least useful go
            self.index.delete_some(sid, min(len(entries) - max(room, 0), 5000), KNOWN)
            room = max(room, 0) + 5000
        if self.full and depth > 1:
            room = 0
        new = 0
        for i in range(0, min(room, len(entries)), 500):
            if self.stop.is_set():
                break
            new += self.index.add_known(sid, entries[i:min(i + 500, room)], depth)
        return new

    def read_top(self, site, url):
        """The list of the most visited websites: lines of "https://www.example.com,1000"."""
        now = time.time()
        try:
            r = safe_get(url, {"User-Agent": self.agent}, timeout=30, max_bytes=60_000_000)
            data = unpacked(r.content) if r.status_code == 200 else b""
        except Exception as e:
            if self.offline(urlsplit(url).netloc):
                raise Offline() from e
            print(f"Web index: the list of websites can't be read: {e}", flush=True)
            data = b""
        most = min(1_100_000, int(self.most_bytes / 5000))      # a small index has no room for all their names

        def websites():     # the most visited ones first. One at a time, because a million of them take hundreds of MB
            for line in islice(io.BytesIO(data), most):
                start, _, visits = line.decode("utf-8", "replace").strip().partition(",")
                if visits.isdigit() and int(visits) in FAME and (start := clean_url(start)) and not unwanted(urlsplit(start).netloc):
                    yield start, int(visits)
        with self.index.lock, self.index.db as db:
            db.executemany("INSERT INTO fame VALUES (?,?) ON CONFLICT(host) DO UPDATE SET visits=min(visits, excluded.visits)",
                           ((urlsplit(start).netloc.removeprefix("www."), visits) for start, visits in websites()))
        found, more = False, websites()
        while part := list(islice(more, 1000)):
            if self.stop.is_set():
                return
            found = True
            self.index.add_known(site["id"], [Entry(u) for u, _ in part], 0, wide=True, languages=self.languages)
            self.stop.wait(.02)     # let others write in between
        self.index.note(site["id"], None if found else "The list of the most visited websites couldn't be read. It is tried again every hour")
        with self.index.lock, self.index.db as db:
            db.execute("UPDATE lists SET next_at=? WHERE url=?", (now + (30 * DAY if found else HOUR), url))

    def read_wikipedia(self, site):
        """Goes on in the file of a language, for as long as it is wanted."""
        def go_on(rest):
            now = next((s for s in self.sites if s["id"] == site["id"]), site)
            return not self.stop.wait(min(rest, 10)) and not self.options.get("paused") and not now["gone"]
        others = sum(web_wikipedia.gigabytes(self.options.get(s["url"]) or {}) for s in self.sites if s["size"] == WIKIPEDIA and s["id"] != site["id"])
        try:
            web_wikipedia.read(self.index, site, self.agent, go_on, RESTS.get(self.options.get("speed"), 1), self.most_bytes / 1e9 * WIKIPEDIA_SHARE - others)
            self.index.note(site["id"], None)
        except web_wikipedia.NotThere as e:
            self.index.note(site["id"], str(e))
            self.idle[site["id"]] = time.time() + HOUR

    def clear(self, site):
        """Deletes a website that was taken off the list, a part at a time."""
        if self.index.delete_some(site["id"]):
            return
        with self.index.lock, self.index.db as db:
            db.execute("DELETE FROM lists WHERE site=?", (site["id"],))
            db.execute("DELETE FROM sites WHERE id=? AND gone=1", (site["id"],))
            db.execute("DELETE FROM settings WHERE name=?", (site["url"],))     # how far it was in a file
            self.turn.pop(site["id"], None)     # the next website may get its number
            self.idle.pop(site["id"], None)
            if site["url"] == WIDE:     # turned on again, it starts from nothing
                db.execute("UPDATE hosts SET known=0, pages=0")
                self.waiting.clear()
                self.queued.clear()


class Away(Exception):
    """The host can't be reached or turned the visit away: (a text for the admin, how many visits before this one failed)."""


class Offline(Exception):
    """This server has no connection, so nothing was learned about the page."""


class Refused(Exception):
    """robots.txt doesn't allow it."""


UNREAD = "Its robots.txt couldn't be read yet"


def robots_refused(rules):
    return Refused("It doesn't want to be used by an AI search (robots.txt)" if rules.unwanted else "Its robots.txt doesn't allow visits")


# ---------------------------------------------------------------------- the process
def _work(folder, control):
    """In the crawler's own process, until the server closes its end of the pipe."""
    import ctypes
    if os.name == "nt":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)     # below normal
    else:
        os.nice(10)
        try:    # glibc gives each thread memory of its own and rarely takes it back
            ctypes.CDLL(None).mallopt(-8, 2)
        except (OSError, AttributeError):
            pass
    stop = threading.Event()

    def listen():
        try:
            control.recv_bytes()
        except (EOFError, OSError):
            pass
        stop.set()
    threading.Thread(target=listen, daemon=True).start()
    # While an update hands over, two servers run for a moment. Only one of them visits websites.
    lock = sqlite3.connect(os.path.join(folder, "crawler.lock"), timeout=0, isolation_level=None)
    while not stop.is_set():
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            stop.wait(2)
            continue
        Crawler(WebIndex(folder), stop).run()
    lock.close()


class CrawlerProcess:
    """Keeps the crawler running while there is a website to visit."""

    def __init__(self, index: WebIndex):
        self.index = index
        self.pid = None
        self._stop, self._thread = threading.Event(), threading.Thread(target=self._supervise, name="web-crawler", daemon=True)

    def start(self):
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(6)

    def _supervise(self):
        delay = 1
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                if not self.index.sites():
                    self._stop.wait(1)
                    continue
                self._run()
            except Exception as e:      # also a disk that can't be read for a moment
                print(f"The web index's crawler stopped: {type(e).__name__}: {e}", flush=True)
            delay = 1 if time.monotonic() - started > 300 else min(delay * 2, 300)
            self._stop.wait(delay)

    def _run(self):
        ctx = multiprocessing.get_context("spawn")
        ours, theirs = ctx.Pipe()
        proc = ctx.Process(target=_work, args=(self.index.folder, theirs), name="web-crawler", daemon=True)
        proc.start()
        theirs.close()
        self.pid = proc.pid
        try:
            while proc.is_alive() and not self._stop.wait(.25):
                pass
        finally:
            self.pid = None
            ours.close()        # it ends when it sees this
            proc.join(4)
            if proc.is_alive():
                proc.kill()
                proc.join(1)
