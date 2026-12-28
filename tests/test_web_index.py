"""The server's own web index: what websites allow, what their pages say, the visits, the order of results, and when the backup is asked."""
import gzip
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fakes"))
from conftest import FAKE_ENGINE, set_password  # noqa: E402
from fake_sites import Site, html  # noqa: E402
from llmserver import robots, state, web_answers, web_crawler, web_index, web_pages, web_ranking, web_settings, websearch  # noqa: E402
from llmserver.web_index import KNOWN, READ, UNKNOWN, WIDE, WebIndex  # noqa: E402
from llmserver.web_pages import Entry, Page  # noqa: E402

DAY = 86400


# ---------------------------------------------------------------- what a website allows

ROBOTS = """# for everybody
User-agent: OtherBot
Disallow: /

User-agent: *
User-agent: Another
Disallow: /private
Allow: /private/open
Disallow: /*.pdf$
Disallow: /*?sort=
Crawl-delay: 7
Sitemap: https://example.org/map.xml
"""


@pytest.mark.parametrize("path,allowed", [
    ("/", True), ("/news", True), ("/private", False), ("/private/x", False), ("/private/open/x", True),
    ("/a/b.pdf", False), ("/a/b.pdf?x=1", True), ("/list?sort=up", False), ("/list?page=2", True), ("/%70rivate/x", False),
])
def test_robots_txt(path, allowed):
    rules = robots.parse(ROBOTS)
    assert rules.allow("https://example.org" + path) is allowed
    assert (rules.delay, rules.sitemaps) == (7, ("https://example.org/map.xml",))


def test_robots_txt_for_this_server_and_for_ai_searches():
    mine = robots.parse("User-agent: llm-server-search/1.0\nDisallow: /no\n\nUser-agent: *\nDisallow: /")
    assert mine.allow("https://a.org/yes") and not mine.allow("https://a.org/no")
    for signal, allowed in (("search=yes,ai-train=no", True), ("search=yes, ai-input=no", False), ("search=no", False)):
        assert robots.parse(f"User-Agent: *\nContent-Signal: {signal}\nAllow: /").allow("https://a.org/") is allowed
    assert robots.parse("").allow("https://a.org/") and robots.parse("<html>Not found</html>").allow("https://a.org/x")
    start = time.monotonic()
    assert robots.parse("User-agent: *\nDisallow: /" + "*a" * 300 + "*b").allow("https://a.org/" + "a" * 280)
    assert time.monotonic() - start < 1         # a rule of many * can't hold it up
    assert robots.keeps_out("index, NoIndex") and robots.keeps_out("nosnippet") and not robots.keeps_out("index,follow,max-snippet:-1")


# ---------------------------------------------------------------- what a page says

@pytest.mark.parametrize("url,clean", [
    ("https://www.Example.org:443/a//b?utm_source=x&id=3#top", "https://www.example.org/a/b?id=3"),
    ("https://example.org/index.html", "https://example.org/"), ("../c", "https://example.org/c"), ("//other.org/x", "https://other.org/x"),
    ("mailto:a@b.c", ""), ("javascript:void(0)", ""), ("https://user:pw@example.org/", ""), ("https://example.org/a.jpg", ""),
    ("https://example.org/a.pdf", "https://example.org/a.pdf"), ("https://example.org/a/b/a/b/a/b", ""), ("https://example.org/?a=1&b=2&c=3", ""),
    ("http://[bad", ""), ("https://example.org/" + "x" * 400, ""),
])
def test_addresses_have_one_spelling(url, clean):
    assert web_pages.clean_url(url, "https://example.org/x/y") == clean


def test_a_page_is_read():
    page = web_pages.read_page("""<!doctype html><html lang="vi-VN"><head><title>Giá vàng &amp; bạc</title>
        <meta name="description" content="Giá hôm nay"><meta content="2026-12-24T10:00:00+07:00" property="article:published_time">
        <link rel="canonical" href="/gia-vang"><link rel=alternate type="application/rss+xml" href="/rss"></head>
        <body><a href="/a">Bài một hai</a><a href="/b" rel="nofollow">Quảng cáo</a><a href="/c"><img alt=x> Xem thêm</a><a href="/login">Vào</a>
        <a href="#x">Trên</a><main><h1>Giá vàng</h1>Vàng tăng.</main></body></html>""", "https://example.org/gia?id=1")
    assert (page.title, page.about, page.language, page.canonical) == ("Giá vàng & bạc", "Giá hôm nay", "vi", "https://example.org/gia-vang")
    assert page.feeds == ("https://example.org/rss",) and "Vàng tăng." in page.text
    assert page.links == (("https://example.org/a", "Bài một hai"), ("https://example.org/c", ""))      # "Xem thêm" says nothing
    assert time.strftime("%Y-%m-%d %H", time.gmtime(page.published)) == "2026-12-24 03"
    start = time.monotonic()
    web_pages.read_page("<a href='x'" * 100_000 + "<a>" * 100_000, "https://example.org/")
    assert time.monotonic() - start < 5


def test_feeds_and_sitemaps_are_read():
    feed = """<rss><channel><title>News</title><item><title><![CDATA[Bão số 9 & mưa]]></title><link>https://a.org/1</link>
        <pubDate>Thu, 24 Dec 2026 10:00:00 +0700</pubDate><description>&lt;b&gt;Mưa&lt;/b&gt; lớn</description></item>
        <item><title>Broken<link>https://a.org/x</item></channel></rss>"""
    entries, maps = web_pages.read_list(feed.encode(), "https://a.org/rss")
    assert entries[0][:3] == ("https://a.org/1", "Bão số 9 & mưa", "Mưa lớn") and entries[0].published and not maps
    atom = '<feed><entry><title>One</title><link href="https://a.org/one"/><updated>2026-12-20T00:00:00Z</updated></entry></feed>'
    assert web_pages.read_list(atom.encode(), "https://a.org/")[0][0].url == "https://a.org/one"
    index = b"<sitemapindex><sitemap><loc>https://a.org/s1.xml</loc><lastmod>2026-12-01</lastmod></sitemap></sitemapindex>"
    assert web_pages.read_list(index, "https://a.org/")[1][0][0] == "https://a.org/s1.xml"
    urls = gzip.compress(b"<urlset><url><loc>https://a.org/p</loc><lastmod>2026-12-01</lastmod></url></urlset>")
    entry = web_pages.read_list(urls, "https://a.org/")[0][0]
    assert entry.url == "https://a.org/p" and entry.changed and not entry.published    # not the day it was written
    assert len(web_pages.unpacked(gzip.compress(b"0" * 70_000_000))) == web_pages.MAX_UNPACKED


def test_words_in_an_address():
    assert web_pages.words_of("https://a.vn/kinh-te/gia-vang-hom-nay-4829312.html") == "gia vang hom nay"
    assert web_pages.words_of("https://vi.wikipedia.org/wiki/%C4%90%C3%A0_N%E1%BA%B5ng") == "Đà Nẵng"
    assert web_pages.host_words("www.minhngoc.net.vn") == "minhngoc" and web_pages.host_words("docs.python.org") == "docs python"
    assert web_pages.read_page("<title>Free sex videos</title>", "https://a.org/").adult and not web_pages.read_page("<title>Sex education in schools</title>", "https://a.org/").adult


@pytest.mark.parametrize("text,seconds", [("2026-12-24", 1798070400), ("2026-12-24T07:00:00+07:00", 1798070400), ("Thu, 24 Dec 2026 00:00:00 GMT", 1798070400),
                                          ("", None), ("soon", None), ("2099-01-01", None), ("2026-13-45", None)])
def test_dates(text, seconds, monkeypatch):
    class Clock(web_pages.datetime):
        @classmethod
        def now(cls, zone=None):
            return cls(2026, 12, 27, tzinfo=zone)
    monkeypatch.setattr(web_pages, "datetime", Clock)
    assert web_pages.when(text) == seconds


# ---------------------------------------------------------------- the order of results

@pytest.fixture
def index(tmp_path):
    index = WebIndex(str(tmp_path / "search"))
    index.set_sites([{"url": "https://a.org/", "size": "small"}])
    yield index


def put(index, url, title, text="", age=None, about="", links=0, site=1):
    """A page as if it had been visited; without text one that is only known by a link."""
    published = time.time() - age * DAY if age is not None else None
    index.add_known(site, [Entry(url, title if not text else "", about, published)], 1)
    pid, = index.reader().execute("SELECT id FROM pages WHERE url=?", (url,)).fetchone()
    if text:
        index.store(pid, Page(title, about, text, published), DAY)
    with index.lock, index.db:
        index.db.execute("UPDATE pages SET links=? WHERE id=?", (links, pid))
    return pid


def found(index, query, **kw):
    return [r["url"].rpartition("/")[2] for r in index.search(query, **kw)]


def test_the_best_page_comes_first(index):
    for n in range(30):
        put(index, f"https://a.org/other{n}", f"Notes {n}", f"The city of number {n} has a population that nobody counted. " * 5)
    put(index, "https://a.org/hotels", "Hotels in Da Nang", "Hotels near the beach. Da Nang has many visitors. Its population isn't said here. " * 5)
    put(index, "https://a.org/danang", "Đà Nẵng", "Đà Nẵng là một thành phố. Population: 1,220,000 people in 2024. " * 3)
    put(index, "https://a.org/link", "Population statistics of Da Nang by year")
    best = found(index, "Da Nang population")
    assert best[0] == "danang" and "link" in best and not any(x.startswith("other") for x in best)
    assert "1,220,000" in next(r for r in index.search("population of Da Nang") if r["url"].endswith("danang"))["snippet"]
    assert found(index, "zebra crossing rules") == []       # nothing, rather than something that shares a word


def test_vietnamese_with_and_without_accents(index):
    put(index, "https://a.org/ban", "Bàn ghế gỗ", "Bàn gỗ và ghế gỗ cho phòng khách. " * 10)
    put(index, "https://a.org/sale", "Nhà bán ở Hà Nội", "Nhà bán giá tốt ở quận Ba Đình. " * 10)
    put(index, "https://a.org/hoa", "Hoà Bình", "Tỉnh Hoà Bình có hồ thuỷ điện lớn. " * 10)
    assert found(index, "nhà bán")[0] == "sale" and "ban" not in found(index, "nhà bán")
    assert found(index, "nha ban ha noi")[0] == "sale"
    assert found(index, "tỉnh Hòa Bình") == ["hoa"]         # the accent stands on the other letter
    assert web_ranking.read_query("bảng giá vàng hôm nay là bao nhiêu").words == ("bang", "gia", "vang")
    assert web_ranking.read_query("giá vàng hôm nay").recent and not web_ranking.read_query("giá vàng").recent


@pytest.mark.parametrize("query, words", [
    ("Vịnh Hạ Long thuộc tỉnh nào", "vinh ha long thuoc tinh"), ("Hội An", "hoi an"), ("du lịch Mỹ", "du lich my"),      # words that English has too
    ("can tho", "can tho"), ("What can I do in Hoi An?", "hoi an"), ("What is the population of Can Tho?", "population can tho"),
    ("Tại sao trời xanh?", "troi xanh"), ("How do I reset my phone", "reset phone"), ("Who is the king of Norway?", "king norway"), ("The Who", "the who"),
])
def test_words_that_do_not_matter_are_left_out(query, words):
    assert " ".join(web_ranking.read_query(query).words) == words


def test_numbers_must_be_on_the_page(index):
    put(index, "https://a.org/16", "iPhone 16 price in Vietnam", "The iPhone 16 costs 22 million dong in Vietnam. " * 8)
    assert index.search("iPhone 16 price Vietnam")[0]["score"] > web_answers.GOOD
    assert all(r["score"] <= web_ranking.UNSURE for r in index.search("iPhone 17 price Vietnam"))


def test_operators_and_news(index):
    put(index, "https://a.org/docs/new", "Release notes", "Version 5 of the tool was released with many fixes. " * 6, age=1)
    put(index, "https://b.org/old", "Release notes of the tool", "Version 4 of the tool was released with many fixes. " * 6, age=900)
    put(index, "https://b.org/manual.pdf", "Manual of the tool, release 5")
    assert found(index, "latest tool release")[0] == "new" and index.search("latest tool release")[0]["score"] > index.search("tool release")[0]["score"]
    assert found(index, "tool release site:b.org") == ["old"]
    assert found(index, "tool release filetype:pdf") == ["manual.pdf"]
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 100 * DAY))
    assert found(index, f"tool release after:{day}") == ["new"] and found(index, f"tool release before:{day}") == ["old"]
    assert found(index, "tin tức hôm nay") == ["new"]       # nothing but "news today": what is newest


def test_a_website_is_found_by_its_name(index):
    index.set_sites([{"url": "https://a.org/", "size": "small"}], wide=True)
    wide, = [s["id"] for s in index.sites() if s["url"] == WIDE]
    index.add_known(wide, [Entry("https://www.thegioinhanong.com/"), Entry("https://crm.thegioinhanong.com/"), Entry("https://saigonbooks.com.vn/")], 0, wide=True)
    for query in ("thegioinhanong", "thế giới nhà nông", "the gioi nha nong"):
        assert index.search(query)[0]["url"] == "https://www.thegioinhanong.com/"
    assert index.search("saigonbooks")[0]["score"] >= web_ranking.HOME
    # Others write about it, more and better. It still comes first, if it is well known.
    put(index, "https://a.org/tgnn", "Máy cày Thế Giới Nhà Nông", "Thế Giới Nhà Nông bán máy cày. Mua ở Thế Giới Nhà Nông trả góp. " * 9)
    assert index.search("the gioi nha nong")[0]["url"] == "https://a.org/tgnn"
    with index.db:
        index.db.execute("INSERT INTO fame VALUES ('thegioinhanong.com', 5000)")
    assert [r["url"] for r in index.search("the gioi nha nong")[:2]] == ["https://www.thegioinhanong.com/", "https://a.org/tgnn"]


def test_a_website_of_this_country_comes_first(own, index):
    index.set_sites([{"url": "https://a.org/", "size": "small"}], wide=True)
    index.set_options(languages=["vi", "en"])
    wide, = [s["id"] for s in index.sites() if s["url"] == WIDE]
    names = ["www.lazada.com.ph", "www.lazada.vn", "www.agribank.com.vn", "smallshop.net"]
    index.add_known(wide, [Entry(f"https://{n}/") for n in names], 0, wide=True)
    with index.db:
        index.db.executemany("INSERT INTO fame VALUES (?, ?)", [("lazada.com.ph", 5000), ("lazada.vn", 5000), ("agribank.com.vn", 500_000)])
    put(index, "https://a.org/bank", "Agribank", "Agribank có lãi suất mới. Agribank là ngân hàng lớn. " * 9)
    assert index.search("lazada")[0]["url"] == "https://www.lazada.vn/" and index.search("agribank")[0]["url"] == "https://www.agribank.com.vn/"
    assert own.find("lazada", 6).enough and own.find("agribank", 6).enough
    assert not own.find("smallshop", 6).enough       # nobody knows whether that is the one


def test_a_website_that_turns_programs_away_is_found_by_its_name(tmp_path, web, monkeypatch):
    site = web({"/robots.txt": "User-agent: *\nDisallow: /", "/": html("Shop")})
    away = web({"/": (403, {}, "no")})
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    index.add_known(index.sites()[0]["id"], [Entry(site.url + "/"), Entry(away.url + "/")], 0, wide=True)
    crawl(tmp_path, {"wide": True}, until=lambda i: "/robots.txt" in site.asked and "/" in away.asked)
    assert site.asked == ["/robots.txt"]
    assert not index.reader().execute("SELECT 1 FROM pages WHERE state!=0").fetchone()


def test_the_part_of_a_page_that_answers():
    text = "Intro line. " * 40 + "The boiling point is 100 degrees. " + "Filler sentence here. " * 300
    part = web_ranking.focus(text, ("boiling", "point"), 900)
    assert len(part) <= 900 and part.startswith("Intro line.") and "The boiling point is 100 degrees." in part
    assert web_ranking.focus("short", ("x",), 100) == "short"
    assert len(web_ranking.focus("a" * 50_000, ("b",), 500)) <= 500


def test_words_leave_the_index_with_their_page(index):
    pid = put(index, "https://a.org/x", "Quokka", "The quokka is a small animal of Australia. " * 9)
    index.forget_text(pid)
    assert index.search("quokka")[0]["page"] == "" and index.search("quokka Australia animal") == []
    index.leave_out(pid, 0)
    put(index, "https://a.org/y", "Else", "Another page about other things. " * 9)
    assert index.search("quokka") == []
    for table in ("read_words", "known_words"):     # the words that are left fit the pages that are left
        index.db.execute(f"INSERT INTO {table} ({table}) VALUES ('integrity-check')")
    index.db.execute("PRAGMA user_version=0")
    index.refresh_words()                           # as after an update that reads words differently
    assert found(index, "page about other things") == ["y"]


# ---------------------------------------------------------------- the visits

@pytest.fixture
def web(monkeypatch):
    """Makes websites that the crawler may visit although they are on this machine."""
    sites, hosts = [], []

    def make(pages=None, allowed=True):
        site = Site(pages)
        sites.append(site)
        if allowed:
            hosts.append(site.host)
        monkeypatch.setenv("LLM_FETCH_ALLOW_PRIVATE", ",".join(hosts))
        return site
    monkeypatch.setattr(web_crawler, "PAUSE", 0)
    monkeypatch.setattr(web_crawler, "TOP_LIST", "http://127.0.0.1:9/none")
    yield make
    for site in sites:
        site.close()


def crawl(folder, settings, until=None, seconds=20):
    """Runs the crawler until `until(index)` is true, or there is nothing left to visit."""
    index = WebIndex(str(folder))
    web_settings.apply(index, web_settings.clean(settings))
    stop = threading.Event()
    thread = threading.Thread(target=web_crawler.Crawler(index, stop).run)
    thread.start()

    def rest():
        now = time.time()
        return (index.reader().execute("SELECT COUNT(*) FROM pages WHERE state=0 AND (next_at IS NULL OR next_at<=?)", (now,)).fetchone()[0]
                + index.reader().execute("SELECT COUNT(*) FROM lists WHERE next_at<=?", (now,)).fetchone()[0])
    end, quiet = time.time() + seconds, 0
    try:
        while time.time() < end and quiet < 5:
            time.sleep(.1)
            done = until(index) if until else index.counts() and not rest()
            quiet = quiet + 1 if done else 0
    finally:
        stop.set()
        thread.join(10)
    assert not thread.is_alive()
    return index


def pages(index, state):
    return sorted(u.partition("/")[2].partition("/")[2].partition("/")[2] for u, in index.reader().execute("SELECT url FROM pages WHERE state=?", (state,)))


def test_a_website_is_visited_as_it_allows(tmp_path, web):
    site, other = web(), web({"/": html("Elsewhere")})
    site.pages = {
        "/robots.txt": (200, {"Content-Type": "text/plain"}, f"User-agent: *\nDisallow: /secret\nSitemap: {site.url}/map.xml"),
        "/": html("Start", "Welcome to the start page.", [("/a", "All about apples"), ("/secret/x", "Secret things"), ("/moved", "An old address"),
                                                         ("/away", "Leads away"), (other.url + "/", "Another website"), ("/hidden", "Hidden one"), ("/gone", "Gone page")],
                  f'<link rel="alternate" type="application/rss+xml" href="{site.url}/feed">'),
        "/a": html("Apples", "Apples are red or green, and grow on trees.", [("/copy", "The same again")]),
        "/copy": html("Apples", "Apples are red or green, and grow on trees.", [("/copy", "The same again")]),
        "/moved": (301, {"Location": "/new"}, ""), "/new": html("New address", "This page has moved here."),
        "/away": (302, {"Location": other.url + "/"}, ""),
        "/hidden": html("Hidden", head='<meta name="robots" content="noindex">'),
        "/map.xml": f"<urlset><url><loc>{site.url}/from-the-map</loc></url><url><loc>{site.url}/secret/y</loc></url></urlset>",
        "/from-the-map": html("On the map", "Only the sitemap leads here."),
        "/feed": f"<rss><item><title>Fresh news about pears</title><link>{site.url}/pears</link><pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime())}</pubDate></item></rss>",
        "/pears": html("Pears", "Pears are back in the shops this week."),
    }
    index = crawl(tmp_path, {"sites": [{"url": site.url, "size": "small"}]})
    assert pages(index, READ) == ["", "a", "from-the-map", "new", "pears"]
    assert not any(p.startswith("/secret") for p in site.asked) and other.asked == []
    assert site.asked[0] == "/robots.txt" and site.asked.count("/robots.txt") == 1
    assert all("llm-server-search/1.0" in a and "@" not in a for a in site.agents)      # it says what it is
    assert found(index, "fresh pears news") == ["pears"] and found(index, "apples green trees") == ["a"]
    assert index.sites()[0]["note"] is None
    # What robots.txt keeps out is known by its link only, and isn't read when somebody asks either.
    own = web_answers.OwnSearch(index)
    assert own.text({"url": site.url + "/secret/x", "title": "Secret"}) == "" and "/secret/x" not in site.asked


def test_only_below_the_given_path(tmp_path, web):
    site = web({"/docs/3/": html("Docs", links=[("/docs/3/intro.html", "Introduction to it"), ("/docs/2/old", "Old docs"), ("/shop", "A shop")]),
                "/docs/3/intro.html": html("Introduction"), "/docs/2/old": html("Old"), "/shop": html("Shop")})
    index = crawl(tmp_path, {"sites": [site.url + "/docs/3/"]})
    assert pages(index, READ) == ["docs/3/", "docs/3/intro.html"] and "/shop" not in site.asked


@pytest.mark.parametrize("answer", [(403, {}, "no"), (429, {"Retry-After": "7200"}, "slow down"),
                                    (200, {}, "<title>Just a moment...</title>"), (503, {"cf-mitigated": "challenge"}, "x")])
def test_a_website_that_turns_programs_away_is_left_alone(tmp_path, web, answer):
    site = web({"/": answer})
    index = crawl(tmp_path, {"sites": [site.url]}, until=lambda i: i.host(site.host)[1] == 1)
    _, fails, wait = index.host(site.host)
    assert fails == 1 and site.asked.count("/") == 1 and pages(index, READ) == []
    assert wait > time.time() + (7000 if answer[0] == 429 else 50)
    index.set_wait(site.host, 1, 0)
    with index.db:
        index.db.execute("UPDATE pages SET next_at=0")
        index.db.execute("UPDATE hosts SET fails=2")
    index = crawl(tmp_path, {"sites": [site.url]}, until=lambda i: i.host(site.host)[1] == 3)
    assert "turns programs away" in index.sites()[0]["note"] and index.host(site.host)[2] > time.time() + 500


def test_private_addresses_are_never_visited(tmp_path, web):
    router = web({"/": html("Router", "The admin page of the router at home.")}, allowed=False)
    site = web({"/": html("Start", links=[("/jump", "Jump somewhere")]), "/jump": (302, {"Location": router.url + "/"}, "")})
    index = crawl(tmp_path, {"sites": [site.url, router.url], "wide": True}, until=lambda i: len(pages(i, READ)) == 1 and "/jump" in site.asked)
    assert router.asked == [] and index.search("router admin") == []


def test_news_makes_room_and_a_removed_website_goes(tmp_path, web, monkeypatch):
    monkeypatch.setitem(web_index.SIZES, "small", (3, 100))
    old = {f"/old{n}": html(f"Old story number {n}", f"Something that happened long ago, number {n}.",
                            head='<meta property="article:published_time" content="2020-01-01">') for n in range(6)}
    site = web({"/": html("Paper", links=[(p, f"Old story number {p[4:]}") for p in old], head='<link rel=alternate type="application/rss+xml" href="/rss">'), **old})
    index = crawl(tmp_path, {"sites": [{"url": site.url, "size": "small"}]}, until=lambda i: len(pages(i, READ)) == 3)
    site.pages["/rss"] = (f"<rss><item><title>Storm hits the coast</title><link>{site.url}/storm</link>"
                          f"<pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime())}</pubDate></item></rss>")
    site.pages["/storm"] = html("Storm hits the coast", "A storm hit the coast this morning.")
    with index.db:
        index.db.execute("UPDATE lists SET next_at=0")
    index = crawl(tmp_path, {"sites": [{"url": site.url, "size": "small"}]}, until=lambda i: "storm" in pages(i, READ))
    assert len(pages(index, READ)) == 3 and "" in pages(index, READ)        # an old story gave up its text ...
    assert len(found(index, "old story")) >= 3                              # ... and is still known by its name
    index = crawl(tmp_path, {"sites": []}, until=lambda i: not i.sites())
    assert index.counts() == {}
    with pytest.raises(web_index.NoSites):
        index.search("storm")


def test_a_page_is_looked_at_again(tmp_path, web):
    site = web({"/": (200, {"ETag": '"1"'}, html("Prices", "The price is 5 dong today."))})
    index = crawl(tmp_path, {"sites": [site.url]})

    def again():
        with index.db:
            index.db.execute("UPDATE pages SET next_at=0")
        count = len(site.asked)
        return crawl(tmp_path, {"sites": [site.url]}, until=lambda i: len(site.asked) > count)
    before, = index.reader().execute("SELECT every FROM pages").fetchone()
    index = again()
    assert index.reader().execute("SELECT every FROM pages").fetchone()[0] > before     # nothing new: less often
    site.pages["/"] = (200, {"ETag": '"2"'}, html("Prices", "The price is 6 dong today."))
    index = again()
    assert "6 dong" in index.search("price dong")[0]["page"] and index.reader().execute("SELECT every FROM pages").fetchone()[0] <= before


def test_the_wider_web_starts_from_the_most_visited_websites(tmp_path, web, monkeypatch):
    big, small, foreign, lists = web(), web(), web(), web()
    big.pages = {"/": html("Big site", "Everybody comes here.", [("/one", "Its first story"), (small.url + "/deep", "A page on the small site")]), "/one": html("Story one")}
    small.pages = {"/": html("Small site", "Few people come here."), "/deep": html("Deep page", "This page is about walnuts.")}
    foreign.pages = {"/": html("Fremde Seite", "Das ist auf Deutsch.").replace("lang='en'", "lang='de'")}
    listed = "origin,rank\n" + "".join(f"{url},{n}\n" for url, n in ((small.url, 1000000), (big.url, 1000), (foreign.url, 5000), ("https://www.xnxx.example", 1000)))
    lists.pages = {"/top.csv.gz": (200, {"Content-Type": "application/gzip"}, gzip.compress(listed.encode()))}
    monkeypatch.setattr(web_crawler, "TOP_LIST", lists.url + "/top.csv.gz")
    index = crawl(tmp_path, {"wide": True, "languages": ["en", "vi"]}, until=lambda i: len(pages(i, READ)) == 4)
    assert found(index, "walnuts") == ["deep"] and index.search("small site")[0]["url"].startswith(small.url)
    assert foreign.asked and foreign.url + "/" not in [u for u, in index.reader().execute("SELECT url FROM pages WHERE state=1")]
    assert index.reader().execute("SELECT COUNT(*) FROM pages WHERE url LIKE '%xnxx%'").fetchone()[0] == 0
    assert index.fame(big.host)[0] < index.fame(small.host)[0] < index.fame("unknown.example")[0]
    # Turned off, everything of it goes.
    index = crawl(tmp_path, {"wide": False}, until=lambda i: not i.sites())
    assert index.counts() == {}


def test_addresses_of_the_same_page_are_visited_once(tmp_path, web):
    """learn.microsoft.com links each page as ?view=sql-server-ver17, and the page says that it is the same without it."""
    site = web({"/": html("Start", links=[(f"/p{n}?view=v{n % 3}", f"Page number {n}") for n in range(12)])})
    for n in range(12):
        site.pages[f"/p{n}"] = html(f"Page {n}", f"About number {n}.", head=f'<link rel="canonical" href="/p{n}">', links=[(f"/p{m}?view=v{m % 3}", "x y") for m in range(12)])
        for v in range(3):
            site.pages[f"/p{n}?view=v{v}"] = site.pages[f"/p{n}"]
    index = crawl(tmp_path, {"sites": [site.url]})
    assert index.counts()[1] == (13, 13)
    assert sum("?view" in path for path in site.asked) <= 4 and all(site.asked.count(f"/p{n}") <= 1 for n in range(12))


def test_a_queue_of_many_websites(tmp_path):
    """A website with hundreds of new pages doesn't hold up the others, and no page is in the queue twice."""
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    wide = index.sites()[0]
    news = time.time()
    index.add_known(wide["id"], [Entry(f"https://news.org/{n}", "News", published=news) for n in range(300)], 1, wide=True)
    index.add_known(wide["id"], [Entry(f"https://w{n}.org/") for n in range(20)], 0, wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.add_lists(wide, [(web_crawler.TOP_LIST, "top", None)])
    with index.db:
        index.db.execute("UPDATE lists SET next_at=4e9")
    hosts, pages = [], []
    while work := crawler.next_wide(wide):
        crawler.busy.add(work[0])
        hosts.append(work[0])
        pages.append(work[3][0])
    assert sorted(hosts) == sorted(["news.org", *(f"w{n}.org" for n in range(20))])       # one of each while they are busy
    crawler.busy.clear()
    crawler.ready.clear()
    assert crawler.next_wide(wide)[3][0] not in pages


def test_a_page_that_breaks_the_reader_is_not_read_again_at_once(tmp_path, web, monkeypatch):
    site = web({"/": html("Start", links=[("/bad", "A bad page"), ("/good", "A good page")]), "/bad": html("Bad"), "/good": html("Good")})
    read = web_crawler.read_page
    monkeypatch.setattr(web_crawler, "read_page", lambda text, url: read(text, url) if "bad" not in url else 1 / 0)
    index = crawl(tmp_path, {"sites": [site.url]})
    assert site.asked.count("/bad") == 1 and index.counts()[1] == (2, 3)


def test_the_index_keeps_to_its_disk_space(tmp_path):
    index = WebIndex(str(tmp_path))
    web_settings.apply(index, web_settings.clean({"wide": True, "sites": ["a.org"]}))
    chosen, wide = (next(s["id"] for s in index.sites() if s["url"] == url) for url in ("https://a.org/", WIDE))
    put(index, "https://a.org/keep", "Worth keeping", "The text of a page that was worth it. " * 9, site=chosen)
    index.add_known(wide, [Entry(f"https://c{n}.org/{'x' * 100}-{n}") for n in range(3500)], 3, wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.options, crawler.sites = {"max_gb": 9e-4}, index.sites()       # 0.9 MB
    crawler.look_at_disk()
    assert crawler.full
    crawler.trim()
    crawler.trim()
    crawler.look_at_disk()
    assert not crawler.full and found(index, "worth keeping") == ["keep"]


def test_the_wider_web_can_be_cleared_and_filled_again(tmp_path):
    index = WebIndex(str(tmp_path))
    crawler = web_crawler.Crawler(index, threading.Event())
    pages = [Entry(f"https://a.org/{n}", f"Page {n}") for n in range(60)]
    for _ in range(2):
        index.set_sites([], wide=True)
        wide = index.sites()[0]
        assert index.add_known(wide["id"], pages, 1, wide=True) == 10 * UNKNOWN[1]      # its share
        index.set_sites([])
        while index.sites():
            crawler.clear(index.sites()[0])
        assert not index.counts()


# ---------------------------------------------------------------- answers, and the backup

@pytest.fixture
def own(index, monkeypatch):
    own = web_answers.OwnSearch(index)
    monkeypatch.setattr(state, "OWN_SEARCH", own)
    monkeypatch.setitem(state.SETTINGS, "brave_api_key", "")
    monkeypatch.setitem(state.SETTINGS, "search_backup", True)
    asked = []

    def ddg(query, **kw):
        asked.append(query)
        return [{"title": "From outside", "url": "https://outside.org/x", "snippet": "Said by others"}]
    monkeypatch.setattr(websearch, "search_ddg", ddg)
    monkeypatch.setattr(websearch, "fetch_page_text", lambda url: "")
    own.asked = asked
    return own


def test_the_own_index_answers_first(own, index):
    put(index, "https://a.org/pump", "How to bleed a radiator", "To bleed a radiator, turn off the heating pump and open the valve slowly. " * 5)
    got = websearch.web_search("how to bleed a radiator")
    assert own.asked == [] and got[0]["source"] == "index" and "open the valve" in got[0]["text"] and got[0]["snippet"] == ""
    got = websearch.web_search("price of a radiator valve in Hue")         # its pages say too little about that
    assert own.asked == ["price of a radiator valve in Hue"] and got[0]["source"] == "duckduckgo"


def test_old_pages_are_not_enough_for_news(own, index):
    put(index, "https://a.org/old", "Flood in Hue", "The flood in Hue reached the old town. " * 9, age=300)
    plan = websearch.plan_queries({"queries": ["latest flood Hue"]}, web_pages.datetime(2026, 12, 27))
    got = websearch.web_search(plan)
    assert own.asked == ["latest flood Hue December 2026"] and [r["source"] for r in got] == ["duckduckgo", "index"]
    put(index, "https://a.org/new", "Flood in Hue is over", "The flood in Hue is over since this morning. " * 9, age=.2)
    own.asked.clear()
    assert websearch.web_search(plan)[0]["url"] == "https://a.org/new" and own.asked == []


def test_a_page_about_something_else_is_not_enough(own, index):
    """Many pages mention the president. That is no answer to who it is."""
    for n in range(5):
        put(index, f"https://a.org/{n}", f"Visit number {n}", f"The president of France came to town {n}. The president of France said a few words. " * 5)
    assert not own.find("president of France", 6).enough
    put(index, "https://a.org/who", "List of presidents of France", "The president of France since 2017 is Emmanuel Macron. " * 9)
    assert own.find("president of France", 6).enough


def test_a_page_only_known_by_a_link_is_not_enough(own, index):
    index.add_known(1, [Entry(f"https://a.org/{n}", "Bleed a radiator at home") for n in range(3)], 1)
    assert index.search("bleed a radiator at home") and not own.find("bleed a radiator at home", 6).enough


@pytest.mark.parametrize("question,without,answer", [
    ("Việt Nam gia nhập ASEAN năm nào", "Việt Nam gia nhập ASEAN và thúc đẩy hợp tác trong khu vực. ", "Việt Nam gia nhập ASEAN ngày 28/7/1995. "),
    ("weather in Hue today", "The weather in Hue today is on everybody's mind after 3 storms. ", "The weather in Hue today is 27 °C. "),
    ("How tall is the Hue tower?", "The Hue tower is very tall and people like how the tower looks. ", "The Hue tower is 37 metres tall. "),
])
def test_a_page_without_the_figure_is_not_enough(own, index, question, without, answer):
    put(index, "https://a.org/x", question, without * 9, age=.1)
    assert not own.find(question, 6).enough
    put(index, "https://a.org/x", question, without * 9 + answer, age=.1)
    assert own.find(question, 6).enough


@pytest.mark.parametrize("question", ["thời tiết Cần Thơ ngày mai", "thoi tiet can tho", "dự báo thời tiết Cần Thơ cuối tuần này", "weather in Can Tho this weekend", "nhiệt độ Cần Thơ hôm nay"])
def test_the_weather_of_another_place_is_not_enough(own, index, question):
    """Every page of a weather website has the names of all places in its menu. The one of Phú Thọ was enough for a question about Cần Thơ."""
    menu = "Thời tiết Hà Nội. Thời tiết Cần Thơ. Thời tiết Phú Thọ. Nhiệt độ. Weather this weekend. "
    put(index, "https://a.org/phu-tho", "Dự báo thời tiết Phú Thọ hôm nay", menu * 5 + "Ngày mai 10 °C, cuối tuần này 12 °C. " * 3, age=.1)
    assert index.search(question) and not own.find(question, 6).enough
    put(index, "https://a.org/can-tho", "Dự báo thời tiết Cần Thơ hôm nay | Weather", menu * 5 + "Ngày mai 24 °C, cuối tuần này 25 °C. " * 3, age=.1)
    found = own.find(question, 6)
    assert found.enough and found.results[0]["url"].endswith("/can-tho")


def test_the_backup_can_be_off(own, index, monkeypatch):
    monkeypatch.setitem(state.SETTINGS, "search_backup", False)
    with pytest.raises(websearch.NothingToSearch, match="still empty"):
        websearch.web_search("anything at all")
    put(index, "https://a.org/x", "Radiators", "All about radiators in old houses. " * 9)
    assert websearch.web_search("quantum chromodynamics") == [] and own.asked == []
    assert websearch.web_search("radiators in houses")[0]["source"] == "index"


def test_what_the_index_found_stays_when_the_backup_fails(own, index, monkeypatch):
    put(index, "https://a.org/x", "Radiators", "All about radiators and their repair in old houses of Hue. " * 9)

    def down(*a, **k):
        raise websearch.SearchBlocked("a human check")
    monkeypatch.setattr(websearch, "search_ddg", down)
    monkeypatch.setattr(websearch, "DDG_RETRY_PAUSE", 0)
    assert [r["source"] for r in websearch.web_search("radiators repair cost Hue")] == ["index"]
    with pytest.raises(websearch.SearchBlocked):
        websearch.web_search("something else entirely")


def test_a_page_is_read_as_it_is_now(own, index, web, monkeypatch):
    monkeypatch.setitem(state.SETTINGS, "search_backup", False)
    site = web({"/gold": html("Gold price", "Gold costs 152 million dong now."), "/refuses": (403, {}, "no")})
    index.add_known(1, [Entry(site.url + "/gold", "Gold price today in dong")], 1)
    assert "152 million" in websearch.web_search("gold price dong")[0]["text"]     # it was only known by a link
    old = {"url": site.url + "/refuses", "title": "Gold", "page": "Stored text about gold. " * 20, "fetched": time.time() - 9 * DAY, "source": "index"}
    assert own.text(old) == old["page"]                                             # refused: as it was stored
    count = len(site.asked)
    assert own.text({**old, "fetched": time.time() - 60}) == old["page"] and len(site.asked) == count    # just read
    site.pages["/robots.txt"] = "User-agent: *\nDisallow: /"
    index.set_rules(site.host, robots.parse(site.pages["/robots.txt"]))
    assert own.text({"url": site.url + "/gold", "title": "Gold"}) == ""             # not allowed any more


def test_a_page_that_does_not_open_is_not_enough(own, index, web):
    site = web({"/gold": (403, {}, "no")})
    put(index, "https://a.org/x", "Gold price in dong", "The gold price in dong is 152 million. " * 9)
    index.db.execute("UPDATE pages SET links=links+50")
    index.add_known(1, [Entry(site.url + "/gold", "Gold price dong")], 0)
    assert own.find("gold price dong", 6).enough
    assert [r["source"] for r in websearch.web_search("gold price dong")] == ["duckduckgo", "index"] and own.asked == ["gold price dong"]


def test_the_index_learns_from_the_backup(own, index):
    index.set_sites([{"url": "https://a.org/", "size": "small"}], wide=True)
    put(index, "https://a.org/x", "Something", "Some text about something. " * 20)
    websearch.web_search("a question for others")
    end = time.time() + 5
    while time.time() < end and not index.reader().execute("SELECT 1 FROM pages WHERE url='https://outside.org/x' AND rank=-300").fetchone():
        time.sleep(.05)
    assert index.reader().execute("SELECT near, state FROM pages WHERE url='https://outside.org/x'").fetchone() == ("From outside", KNOWN)
    index.set_sites([{"url": "https://a.org/", "size": "small"}])       # without the wider web it only visits what was chosen
    index.wanted_now([{"url": "https://second.org/y", "title": "Second"}])
    assert not index.reader().execute("SELECT 1 FROM pages WHERE url LIKE 'https://second%'").fetchone()


# ---------------------------------------------------------------- settings, and the whole server

def test_settings_are_checked():
    good = web_settings.clean({"sites": ["example.org", {"url": "https://docs.python.org/3/", "size": "large"}], "languages": ["VI", "en", "vi"], "contact": "me@example.org"})
    assert good["sites"] == [{"url": "https://example.org/", "size": "medium"}, {"url": "https://docs.python.org/3/", "size": "large"}]
    assert good["languages"] == ["vi", "en"] and good["backup"] is True and good["wide"] is False
    for bad in ({"sites": ["not a site"]}, {"sites": ["localhost"]}, {"sites": ["192.168.1.1"]}, {"sites": [{"url": "a.org", "size": "huge"}]}, {"max_gb": 0}, {"max_gb": "5"},
                {"speed": "warp"}, {"languages": ["english"]}, {"contact": "x; evil)"}, {"wide": "yes"}, {"colour": 1}, []):
        with pytest.raises(ValueError):
            web_settings.clean(bad if bad else [1])


def tool_texts(server):
    return [r["tool_text"] for r in server.engine_requests() if r.get("tool_text")]


def test_a_chat_uses_the_own_index(make_server, fake_search):
    site = Site({"/": html("Llama news", links=[("/release", "llama.cpp release b12345 is out")])})
    site.pages["/release"] = html("llama.cpp latest release", "The latest llama.cpp release is b12345. It came out this morning.",
                                  head=f'<meta property="article:published_time" content="{time.strftime("%Y-%m-%d")}">')
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"DDG_ENDPOINT": fake_search.url + "/ddg", "BRAVE_ENDPOINT": fake_search.url + "/brave", "LLM_CRAWL_PAUSE": "0",
                         "LLM_TOP_LIST": "http://127.0.0.1:9/none", "LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{fake_search.port},{site.host}"})
    try:
        def ask():
            _, events = s.stream("any news on llama.cpp?", web_search=True)
            return next(e["search"] for e in events if e.get("search", {}).get("status") == "done")
        assert s.get("/api/search").json()["known"] == 0 and ask()["results"][0]["source"] == "duckduckgo"     # nothing changes before an admin starts it
        r = s.post("/api/search", json={"add": {"url": site.url, "size": "small"}})
        assert r.status_code == 200, r.text
        end = time.time() + 30
        while s.get("/api/search").json()["read"] < 2 and time.time() < end:
            time.sleep(.3)
        status = s.get("/api/search").json()
        assert status["read"] == 2 and status["sites"][0]["url"] == site.url + "/" and status["bytes"] > 0
        done = ask()
        assert [r["source"] for r in done["results"]] == ["index"] and done["results"][0]["title"] == "llama.cpp latest release"
        assert "b12345" in tool_texts(s)[-1] and f"Date: {time.strftime('%Y-%m-%d')}" in tool_texts(s)[-1]
        # The settings are in config.json, the pages aren't.
        assert json.loads(s.config.read_text())["web_index"]["sites"] == [{"url": site.url + "/", "size": "small"}]
        assert os.path.exists(s.dir / "search" / "index.db")
        assert s.post("/api/search", json={"add": {"url": "nonsense"}}).status_code == 400
        assert s.post("/api/search", json={"speed": "warp"}).status_code == 400
        assert s.post("/api/search", json={"topics": ["cooking"]}).status_code == 400
        lists = {t["id"]: t for t in s.get("/api/search").json()["topic_lists"]}
        assert {"work-vietnam", "programming"} == set(lists) and not any(t["on"] or t["read"] for t in lists.values()) and lists["programming"]["gb"] > 0
        # Without the index, and with the backup off, the model is told that it can't search.
        s.post("/api/search", json={"remove": site.url + "/", "backup": False}).raise_for_status()
        while s.get("/api/search").json()["known"] and time.time() < end + 30:
            time.sleep(.3)
        _, events = s.stream("any news on llama.cpp?", web_search=True)
        assert "still empty" in json.dumps(events)
        set_password(s, "admin-password-1")
        s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).raise_for_status()
        maria = s.login("maria", "maria-password-1")
        assert maria.get("/api/search").status_code == maria.post("/api/search", json={"backup": True}).status_code == 403
    finally:
        site.close()


def test_a_damaged_index_does_not_stop_the_server(make_server, tmp_path):
    folder = tmp_path / "broken"
    (folder / "search").mkdir(parents=True)
    (folder / "search" / "index.db").write_bytes(b"this is not a database" * 100)
    from conftest import Server
    s = Server(folder, ["--model", "echo"])
    try:
        assert s.get("/api/search").status_code == 409 and "web index is off" in s.log()
    finally:
        s.stop()


# ---------------------------------------------------------------- PDFs, JavaScript, and what an admin is told

def make_pdf(*lines, title=None):
    from reportlab.pdfgen import canvas
    import io
    out = io.BytesIO()
    pdf = canvas.Canvas(out, invariant=1)
    if title:
        pdf.setTitle(title)
    for i, line in enumerate(lines):
        pdf.drawString(40, 800 - 14 * i, line)
    pdf.save()
    return out.getvalue()


PDF = {"Content-Type": "application/pdf"}


def test_a_pdf_is_read(tmp_path, web, monkeypatch):
    price = make_pdf("Price list of the walnut farm", *["A bag of walnuts costs 12 dollars in the shop."] * 9, title="report_final.doc")
    site = web({"/": html("Start", links=[("/prices.pdf", "Prices 2026"), ("/scan.pdf", "A scan of the statutes"), ("/broken.pdf", "Broken"), ("/copy.pdf", "The same")]),
                "/prices.pdf": (200, PDF, price), "/copy.pdf": (200, PDF, price), "/scan.pdf": (200, PDF, make_pdf()), "/broken.pdf": (200, PDF, b"%PDF-1.4 nothing")})
    index = crawl(tmp_path, {"sites": [site.url]}, until=lambda i: len(site.asked) >= 7 and set(pages(i, KNOWN)) <= {"scan.pdf"}, seconds=40)
    best = index.search("walnuts bag costs")[0]
    assert best["title"] == "Price list of the walnut farm" and "12 dollars" in best["page"]
    assert index.search("scan of the statutes filetype:pdf")[0]["url"].endswith("/scan.pdf") and not index.search("scan of the statutes")     # only known by its name
    # A question reads it as it is now, from the index and from a result of the backup.
    site.pages["/prices.pdf"] = (200, PDF, make_pdf("Price list", *["A bag of walnuts costs 15 dollars now."] * 9))
    own = web_answers.OwnSearch(index)
    assert "15 dollars" in own.text({**best, "fetched": 0}) and "15 dollars" in websearch.fetch_page_text(best["url"])
    monkeypatch.setattr(websearch, "PDF_BYTES", 500)
    monkeypatch.setattr(web_answers, "PDF_BYTES", 500)
    assert "12 dollars" in own.text({**best, "fetched": 0}) and websearch.fetch_page_text(best["url"]) == ""        # too long: what is stored has to do


def test_a_page_of_javascript(tmp_path, web):
    text = "The museum opens at nine in the morning. " * 8
    app = "<html><head><title>Museum</title></head><body><div id=root></div>%s</body></html>"
    site = web({"/": html("Start", links=[("/museum", "The museum"), ("/empty", "Another app")]),
                "/museum": app % f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"page": {"body": text, "class": "flex px-4 items-center text-sm font-bold"}})}</script>',
                "/empty": app % "<noscript>You need to enable JavaScript to run this app.</noscript><script>start({a: 1})</script>"})
    index = crawl(tmp_path, {"sites": [site.url]})
    best = index.search("museum opens morning")[0]
    assert best["page"] == text.strip() and "opens at nine" in websearch.fetch_page_text(site.url + "/museum")
    assert websearch.fetch_page_text(site.url + "/empty") == ""


@pytest.mark.parametrize("answer,note", [
    ((403, {"cf-mitigated": "challenge"}, "<title>Just a moment...</title>"), "It wants to see a human first, or turns programs away"),
    ((500, {}, "x"), "Its start page answers with an error (500)"), ((404, {}, "x"), "Its start page answers with an error (404)"),
    ("<title>App</title><div id=root></div>", "Its start page is put together by JavaScript, and has no links to follow"),
    (html("Fine", "All is well."), None)])
def test_an_admin_is_told_why_a_website_has_no_pages(tmp_path, web, answer, note):
    site = web({"/": answer})
    index = crawl(tmp_path, {"sites": [site.url]}, until=lambda i: "/" in site.asked and (i.sites()[0]["note"] == note or not note))
    assert index.sites()[0]["note"] == note


def test_a_chosen_part_that_has_moved(tmp_path, web):
    """support.microsoft.com/en-us/office/ sends its visitors to /en-us/microsoft-365/, which has the links."""
    site = web({"/en/office/": (302, {"Location": "/en/new/"}, ""), "/en/new/": html("Help", links=[("/en/office/a", "Page A"), ("/en/other", "Not chosen")]), "/en/office/a": html("Page A")})
    index = crawl(tmp_path, {"sites": [site.url + "/en/office/"]}, until=lambda i: len(pages(i, READ)) == 2)
    assert index.sites()[0]["note"] is None and "/en/other" not in site.asked


def test_a_view_of_a_page_is_not_shown_beside_it(index):
    put(index, "https://a.org/merge", "MERGE statement", "How the MERGE statement joins two tables. " * 9)
    index.add_known(1, [Entry("https://a.org/merge?view=sql-17", "MERGE statement"), Entry("https://a.org/other?view=sql-17", "MERGE statement, part two")], 1)
    assert [r["url"] for r in index.search("MERGE statement")] == ["https://a.org/merge", "https://a.org/other?view=sql-17"]
