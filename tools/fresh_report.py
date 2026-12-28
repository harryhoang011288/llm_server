"""Test branch only: what an hour of visits brought, how the index learns from questions, and what a repaired rule would add.
fresh_report.py report | learn MINUTES | scripts"""
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent), str(Path(__file__).parent.parent / "tests")]
from llmserver import web_first, web_scripts, websearch
from llmserver.web_crawler import CrawlerProcess, agent, rules_for
from llmserver.web_index import KNOWN, OUT, READ, WebIndex
from llmserver.web_text import FULL_PAGE, html_to_text

index = WebIndex("data/search")
db = index.reader()


def report():
    print("pages by state (0 known, 1 read, 2 left out):", dict(db.execute("SELECT state, COUNT(*) FROM pages GROUP BY state")))
    hosts = {h: (p, k, f, r) for h, p, k, f, r in db.execute("SELECT host, pages, known, fails, robots FROM hosts")}
    met = {h: v for h, v in hosts.items() if v[0]}
    full = [h for h, v in met.items() if v[0] >= index.fame(h)[1]]
    closed = [h for h, v in met.items() if v[1] >= 10 * index.fame(h)[1]]
    print(f"websites with pages read: {len(met)}. At their share of pages: {len(full)}. No new address of them is taken any more: {len(closed)}")
    start = web_first.start_list(("vi", "en"))
    found = {}
    for name in start:
        mine = [(h, v) for h, v in hosts.items() if h.removeprefix("www.") == name or h.endswith("." + name)]
        pages, fails, robots = sum(v[0] for _, v in mine), max([v[2] or 0 for _, v in mine], default=0), any(v[3] and ('["/", false]' in v[3] or v[3].endswith("true]")) for _, v in mine)
        found[name] = (pages, "read" if pages else "robots.txt says no, or can't be read" if robots else "turned away or can't be reached" if fails else "no visit yet" if not mine else "nothing read")
    print("start list:", Counter(v[1] for v in found.values()))
    print("  pages:", sorted(((n, v[0]) for n, v in found.items() if v[0]), key=lambda x: -x[1]))
    for why in sorted({v[1] for v in found.values()} - {"read"}):
        print(f"  {why}:", ", ".join(n for n, v in found.items() if v[1] == why))
    day = time.time() - 86400
    print("pages of the last day by state:", dict(db.execute("SELECT state, COUNT(*) FROM pages WHERE published>? GROUP BY state", (day,))),
          "put off for longer than 30 days:", db.execute("SELECT COUNT(*) FROM pages WHERE published>? AND state=0 AND next_at>?", (day, time.time() + 30 * 86400)).fetchone()[0])
    print("put off because the website has had its share:", db.execute("SELECT COUNT(*) FROM pages WHERE state=0 AND rank>900").fetchone()[0])
    print("read pages with next to no text:", db.execute("SELECT SUM(length(body)<150 OR body IS NULL), COUNT(*) FROM pages WHERE state=1").fetchone())
    print("feeds and sitemaps:", db.execute("SELECT kind, COUNT(*), SUM(every IS NOT NULL) FROM lists GROUP BY kind").fetchall())
    print("its own test:", index.test_itself(60))


def learn(minutes):
    """The questions are asked with DuckDuckGo's kept answers. What the index lacked is read next, as on a server. Then keep_search.py asks again without DuckDuckGo."""
    import keep_search as ks
    import pickle
    kept = {"backup": {}, "text": {}}
    for f in sorted(Path("kept").glob("*.pickle")):
        one = pickle.loads(f.read_bytes())
        for k in kept:
            kept[k].update(one[k])

    def search(query, **region):
        found = kept["backup"].get(query)
        if not isinstance(found, list):
            raise RuntimeError("blocked")
        return [dict(r) for r in found]
    websearch.search_backup, websearch.fetch_page_text, websearch.PAGES_GRACE = search, lambda url: kept["text"].get(("live", url), ""), .2
    ks.own.text = lambda r, recent=False: r.get("page") or ""
    wanted = {}

    def remember(results):
        lacks = [r for r in results if not r.get("page")]
        index.wanted_now(lacks, [r["url"] for r in results if r.get("page") and r.get("text") and not r.get("fixed")])
        for r in lacks:
            wanted[ks.websearch.__dict__.get("clean", lambda u: u)(r["url"])] = r["url"]
    ks.own.remember = remember
    files = ks.FILES if "old" not in sys.argv else ks.FILES.rpartition(",")[0]       # what others ask later is asked for the first time then
    for kind, question, needed in ks.questions(ks.KINDS, 0, files):
        try:
            websearch.web_search(ks.plan_of(question))
        except Exception:
            pass
    from llmserver.web_pages import clean_url
    urls = {u for w in wanted.values() if (u := clean_url(w))}
    state = lambda: Counter({None: "not taken"}.get(s := (db.execute("SELECT state FROM pages WHERE url=?", (u,)).fetchone() or [None])[0], s) for u in urls)
    print(f"pages that the questions needed and the index hadn't read: {len(urls)} of {len(wanted)} addresses. By state:", dict(state()))
    index.set_options(paused=False, speed="normal")
    crawler, end = CrawlerProcess(index), time.monotonic() + minutes * 60
    crawler.start()
    while time.monotonic() < end and db.execute("SELECT COUNT(*) FROM pages WHERE state=0 AND rank<=-270 AND (next_at IS NULL OR next_at<?)", (time.time(),)).fetchone()[0]:
        time.sleep(10)
        if int(time.monotonic()) % 60 < 10:
            print(dict(state()), flush=True)
    crawler.close()
    index.set_options(paused=True)
    print(f"after {(minutes * 60 - (end - time.monotonic())) / 60:.0f} minutes of visits:", dict(state()))


def short():
    """Pages with little text, and as many others, read again: one of a website. What the old rules for a page's text lose, and why."""
    import importlib.util
    from llmserver import web_text
    spec = importlib.util.spec_from_file_location("llmserver.old_text", "try/old_web_text.py")
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    name = agent()

    def pick(more, n):
        rows = db.execute(f"SELECT url FROM pages WHERE state=1 AND {more} ORDER BY id").fetchall()
        return list({urlsplit(u).netloc: u for u, in rows}.values())[:n]

    def get(url):
        try:
            if not rules_for(index, url, name).allow(url):
                return None
            r = websearch.safe_get(url, {"User-Agent": name}, 10, max_bytes=2_000_000, allow=lambda to: rules_for(index, to, name).allow(to))
            return r.text if r.status_code == 200 and "html" in r.headers.get("content-type", "html") else None
        except Exception:
            return None
    every = re.compile(r"<(script|style|noscript|svg|head)\b.*?</\1\s*>|<[^>]*>", re.S | re.I)
    for label, urls in (("little text", pick("(body IS NULL OR length(body)<150)", 700)), ("others", pick("length(body)>600", 300))):
        with ThreadPoolExecutor(24) as pool:
            pages = [(u, t) for u, t in zip(urls, pool.map(get, urls)) if t]
        rows, spent = [], [0, 0]
        for u, t in pages:
            t0 = time.perf_counter(); a = len(old.page_text(t))
            t1 = time.perf_counter(); b = len(web_text.page_text(t))
            spent[0] += t1 - t0; spent[1] += time.perf_counter() - t1
            rows.append((u, a, b, len(" ".join(every.sub(" ", t).split())), len(t), t))
        print(f"== {label}: {len(pages)} of {len(urls)} pages came. 200 characters or more: {sum(r[1] >= 200 for r in rows)} before, {sum(r[2] >= 200 for r in rows)} now. "
              f"All text together: {sum(r[1] for r in rows)} before, {sum(r[2] for r in rows)} now. Seconds: {spent[0]:.1f}, {spent[1]:.1f}")
        print("  more now:", [(urlsplit(u).netloc, a, b) for u, a, b, *_ in rows if b > a + 100][:60])
        print("  less now:", [(urlsplit(u).netloc, a, b) for u, a, b, *_ in rows if b < a - 100][:60])
        left = [(urlsplit(u).netloc, b, full, size, Counter(m.lower() for m in re.findall(r"<(form|main|article|nav|footer|h1|p|frame|iframe|noscript|template)\b", t, re.I)).most_common(7)) for u, a, b, full, size, t in rows if b < 200 and full > 600]
        print(f"  still little, but the page has text ({len(left)}):")
        for row in left[:70]:
            print("   ", *row)


def visits(minutes):
    """The crawler as on a server, for so long. Then what became of the topics' websites and of the head start. visits MIN [topics]"""
    from llmserver import web_settings, web_topics
    topics = list(web_topics.TOPICS) if "topics" in sys.argv else []
    settings = {"wide": True, "topics": topics, "languages": ["vi", "en"], "speed": "fast" if "fast" in sys.argv else "normal", "max_gb": 5}
    web_settings.apply(index, web_settings.clean(settings))
    visited = lambda: db.execute("SELECT COUNT(*) FROM pages WHERE state!=0").fetchone()[0]
    before = visited()
    try:
        from llmserver import web_head_start
        head = web_head_start.pages(["vi", "en"])
    except ImportError:
        head = []
    from llmserver.web_index import WIDE

    def states(urls):
        out = Counter()
        for at in range(0, len(urls), 500):
            some = urls[at:at + 500]
            out.update(dict(db.execute(f"SELECT state, COUNT(*) FROM pages WHERE url IN ({','.join('?' * len(some))}) GROUP BY state", some).fetchall()))
        return dict(out)
    crawler, begun = CrawlerProcess(index), time.monotonic()
    crawler.start()
    while time.monotonic() - begun < minutes * 60 and visited() - before < 19_000:       # never more than 20,000 pages in a test
        time.sleep(60)
        chosen = db.execute("SELECT COUNT(*) FROM pages WHERE state=1 AND site!=(SELECT id FROM sites WHERE start='*')").fetchone()[0]
        print(round((time.monotonic() - begun) / 60), "min", dict(db.execute("SELECT state, COUNT(*) FROM pages GROUP BY state")), "of topics", chosen, "head start", states(head), f"{index.bytes() / 1e6:.0f} MB", flush=True)
    crawler.close()
    index.set_options(paused=True)
    for site in index.sites():
        if site["url"] != WIDE and not site["gone"]:
            n = dict(db.execute("SELECT state, COUNT(*) FROM pages WHERE site=? GROUP BY state", (site["id"],)))
            size = db.execute("SELECT AVG(length(body)) FROM pages WHERE site=? AND state=1", (site["id"],)).fetchone()[0] or 0
            print(f"  {site['url']}: {n.get(READ, 0)} read, {n.get(OUT, 0)} left out, {n.get(KNOWN, 0)} known, {size / 1000:.1f} KB. {site['note'] or ''}")
    for url in head:
        state = (db.execute("SELECT state, body IS NOT NULL, rank FROM pages WHERE url=?", (url,)).fetchone() or (None, 0, 0))
        if state[0] != READ or not state[1]:
            print("NOT READ", state[0], round(state[2]), url)


def drop():
    """What visits() does to the index before its first visit: the websites that were chosen for the first test go. For a fair comparison."""
    from llmserver import web_settings
    web_settings.apply(index, web_settings.clean({"wide": True, "topics": [], "languages": ["vi", "en"], "speed": "normal", "max_gb": 5}))
    index.set_options(paused=True)
    for site in index.sites():
        if site["gone"]:
            n = 0
            while deleted := index.delete_some(site["id"], 500):
                n += deleted
            with index.db:
                index.db.execute("DELETE FROM sites WHERE id=?", (site["id"],))
            print("dropped", site["url"], n)
    print(dict(db.execute("SELECT state, COUNT(*) FROM pages GROUP BY state")))


# Well-known websites about two topics, written down before looking at any answer.
DEEP = """https://luatvietnam.vn/ https://thuvienphapluat.vn/ https://xaydungchinhsach.chinhphu.vn/ https://baochinhphu.vn/ https://lawnet.vn/ https://luathoangphi.vn/
https://ebh.vn/ https://hethongphapluat.com/ https://ketoanthienung.net/ https://www.w3schools.com/ https://www.geeksforgeeks.org/ https://www.sqlservertutorial.net/
https://www.mssqltips.com/ https://exceljet.net/ https://support.microsoft.com/en-us/ https://docs.docker.com/ https://git-scm.com/ https://realpython.com/ https://linuxize.com/
https://www.postgresql.org/""".split()


def deep(minutes):
    """The websites of two topics are read in depth."""
    from llmserver import web_settings
    from llmserver.web_index import WIDE
    before = [{"url": s["url"], "size": s["size"]} for s in index.sites() if s["url"] != WIDE and not s["gone"]]
    web_settings.apply(index, web_settings.clean({"wide": True, "sites": before + [{"url": u, "size": "large"} for u in DEEP], "languages": ["vi", "en"], "speed": "normal", "max_gb": 20}))
    crawler, end = CrawlerProcess(index), time.monotonic() + minutes * 60
    crawler.start()
    cut, begun = False, time.monotonic()
    while time.monotonic() < end:
        time.sleep(60)
        minute = round((time.monotonic() - begun) / 60)
        if "cut" in sys.argv and minute in (20, 24):        # four minutes without names of websites, as when a router starts again
            import subprocess
            subprocess.run(["sudo", "mv", *(("/etc/resolv.conf", "/etc/resolv.off") if minute == 20 else ("/etc/resolv.off", "/etc/resolv.conf"))], check=True)
            cut = minute == 20
        print(minute, "cut" if cut else "", dict(db.execute("SELECT state, COUNT(*) FROM pages GROUP BY state")), "texts", db.execute("SELECT COUNT(*) FROM pages WHERE body IS NOT NULL").fetchone()[0],
              "offline", index.options().get("offline"), "chosen", db.execute("SELECT COUNT(*) FROM pages WHERE state=1 AND site!=(SELECT id FROM sites WHERE start='*')").fetchone()[0], flush=True)
    crawler.close()
    index.set_options(paused=True)
    for site in index.sites():
        n = dict(db.execute("SELECT state, COUNT(*) FROM pages WHERE site=? GROUP BY state", (site["id"],)))
        print(f"  {site['url']}: {n.get(READ, 0)} read, {n.get(OUT, 0)} left out, {n.get(KNOWN, 0)} known. {site['note'] or ''}")
    print(f"{index.bytes() / 1e6:.0f} MB")


def scripts():
    """Pages without text, read again: what the rule for strings with a backslash in them loses."""
    rows = db.execute("SELECT url FROM pages WHERE state=1 AND (body IS NULL OR length(body)<150) ORDER BY id").fetchall()
    urls = list({urlsplit(u).netloc: u for u, in rows}.values())[:500]
    old, new, name = web_scripts._STRING, re.compile(r'"((?:[^"\\]|\\.){24,20000})"'), agent()

    def get(url):
        try:
            if not rules_for(index, url, name).allow(url):
                return None
            r = websearch.safe_get(url, {"User-Agent": name}, 10, max_bytes=2_000_000, allow=lambda to: rules_for(index, to, name).allow(to))
            return r.text if r.status_code == 200 and "html" in r.headers.get("content-type", "html") else None
        except Exception:
            return None
    with ThreadPoolExecutor(24) as pool:
        pages = [(u, t) for u, t in zip(urls, pool.map(get, urls)) if t]
    size = {}
    for label, rule in (("now", old), ("repaired", new)):
        web_scripts._STRING = rule
        size[label] = [len(web_scripts.text_in_scripts(t)) for _, t in pages]
    print(f"{len(rows)} read pages have next to no text, {len(urls)} websites asked again, {len(pages)} came. Their own text is still short: {sum(len(html_to_text(t, main=True)) < FULL_PAGE for _, t in pages)}")
    for label, n in size.items():
        print(f"  {label}: {sum(x >= FULL_PAGE for x in n)} pages have at least {FULL_PAGE} characters in their scripts, {sum(n)} characters in all")
    print("  gained most:", sorted(((b - a, urlsplit(u).netloc) for (u, _), a, b in zip(pages, size["now"], size["repaired"])), reverse=True)[:12])


if __name__ == "__main__":        # the crawler's process loads this file too
    {"report": report, "scripts": scripts, "learn": lambda: learn(float(sys.argv[2])), "deep": lambda: deep(float(sys.argv[2])), "visits": lambda: visits(float(sys.argv[2])), "short": short, "drop": drop}[sys.argv[1]]()
