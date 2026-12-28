"""The web index's visits when something goes wrong or goes on for months: no connection, a full disk, a website that was met before, and its news."""
import json
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fakes"))
from fake_sites import html  # noqa: E402
from test_web_index import crawl, found, pages, put, web  # noqa: E402, F401

from llmserver import robots, selfcheck, web_answers, web_crawler, web_scripts, web_settings, websearch  # noqa: E402
from llmserver.web_index import KNOWN, OUT, READ, UNKNOWN, USED, WIDE, WebIndex  # noqa: E402
from llmserver.web_pages import Entry, Page  # noqa: E402
from llmserver.web_text import page_text  # noqa: E402

NOW = "%a, %d %b %Y %H:%M:%S GMT"
TEXT = "Something that people read here. " * 9


@pytest.fixture
def wide(tmp_path):
    """An index of the wider web alone, and its crawler."""
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.sites = index.sites()
    crawler.add_lists(crawler.sites[0], [(web_crawler.TOP_LIST, "top", None)])
    with index.db:
        index.db.execute("UPDATE lists SET next_at=4e9")
    return index, crawler, crawler.sites[0]


def rows(index, columns, more=""):
    return index.reader().execute(f"SELECT {columns} FROM pages {more}").fetchall()


def test_without_a_connection_nothing_is_lost(tmp_path, web, monkeypatch):  # noqa: F811
    """An hour without internet deleted the text of each page that was due, and kept a website's feed away for a month."""
    monkeypatch.setattr(web_crawler, "LOOK_AGAIN", .2)
    monkeypatch.setattr(web_crawler, "START_LIST", False)
    one = web({"/": html("One", "The first website.", [("/a", "All about apples")], '<link rel=alternate type="application/rss+xml" href="/feed">'),
               "/a": html("Apples", "Apples are red or green."), "/feed": "<rss></rss>"})
    two = web({"/": html("Two", "The second website.")})
    settings = {"sites": [one.url, two.url]}
    index = crawl(tmp_path, settings, until=lambda i: len(pages(i, READ)) == 3 and "/feed" in one.asked)
    with index.lock, index.db:
        index.db.execute("UPDATE pages SET next_at=1")
        index.db.execute("UPDATE lists SET next_at=1")
        index.db.execute("UPDATE hosts SET robots_at=1")
    before, asked, resolve = rows(index, "url, state, body, next_at, rank, tries"), len(one.asked), websearch.resolve_public

    def cut(host, port):
        raise websearch.UnknownHost(f"can't resolve {host}")
    for module in (websearch, web_crawler):
        monkeypatch.setattr(module, "resolve_public", cut)
    stop = threading.Event()
    crawler = web_crawler.Crawler(index, stop)
    thread = threading.Thread(target=crawler.run)
    thread.start()
    try:
        end = time.time() + 10
        while time.time() < end and not index.options().get("offline"):
            time.sleep(.05)
        time.sleep(.5)
        assert rows(index, "url, state, body, next_at, rank, tries") == before and len(one.asked) == asked
        assert index.reader().execute("SELECT MAX(next_at) FROM lists WHERE kind='feed'").fetchone() == (1,)
        assert all(s["note"] is None for s in index.sites())
        said = selfcheck.check_web_index(web_answers.OwnSearch(index))
        assert said["status"] == "warn" and "No website can be reached. The last one answered just now." in said["detail"]
        for module in (websearch, web_crawler):
            monkeypatch.setattr(module, "resolve_public", resolve)
        while time.time() < end and (index.options().get("offline") or rows(index, "1", "WHERE next_at=1")):
            time.sleep(.05)
        assert index.options()["offline"] is None and not rows(index, "1", "WHERE next_at=1") and len(pages(index, READ)) == 3
    finally:
        stop.set()
        thread.join(15)


def test_one_website_that_does_not_answer_keeps_its_pages(tmp_path, web, monkeypatch):  # noqa: F811
    site, other = web({"/": html("Start", links=[("/a", "A page")]), "/a": html("Page A")}), web({"/": html("Other")})
    settings = {"sites": [site.url, other.url]}
    index = crawl(tmp_path, settings, until=lambda i: len(pages(i, READ)) == 3)

    def again(done):
        with index.lock, index.db:
            index.db.execute("UPDATE pages SET next_at=1")
            index.db.execute("UPDATE hosts SET robots_at=1, wait_until=0")
        crawl(tmp_path, settings, until=done)
    site.pages["/robots.txt"] = (503, {}, "busy")
    again(lambda i: i.sites()[0]["note"])
    assert index.sites()[0]["note"] == "Its robots.txt couldn't be read yet" and len(pages(index, READ)) == 3
    assert site.asked.count("/") == site.asked.count("/a") == 1        # nothing was read while its rules aren't known
    site.pages["/robots.txt"] = (200, {}, "User-agent: *\nDisallow: /")
    again(lambda i: len(pages(i, READ)) == 1)       # a refusal is one
    assert index.sites()[0]["note"] == "Its robots.txt doesn't allow visits"


def test_a_name_that_nobody_knows(tmp_path, web, monkeypatch):  # noqa: F811
    site = web({"/": html("Start", links=[("http://gone.example/", "A website that is gone")])})
    index = crawl(tmp_path, {"sites": [site.url, "http://gone.example/"]}, until=lambda i: i.sites()[1]["note"])
    assert index.sites()[1]["note"] == "It can't be reached" or index.sites()[1]["note"] == "Its robots.txt couldn't be read yet"
    assert index.options().get("offline") is None and len(pages(index, READ)) == 1


def test_a_website_that_the_wider_web_has_met_is_read_at_once(tmp_path, web, monkeypatch):  # noqa: F811
    """Its start page had been read and wasn't due for a week, so a website that an admin added got no page until then."""
    site = web({"/": html("Start", links=[(f"/p{n}", f"Page number {n}") for n in range(6)], head='<link rel=alternate type="application/rss+xml" href="/feed">'),
                "/feed": f"<rss><item><title>Fresh news about pears</title><link>/news</link><pubDate>{time.strftime(NOW, time.gmtime())}</pubDate></item></rss>",
                "/news": html("Fresh news about pears"), "/other/x": html("Elsewhere"), **{f"/p{n}": html(f"Page {n}", f"About number {n}.") for n in range(6)}})
    site.pages["/feed"] = site.pages["/feed"].replace("/news", site.url + "/news")
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    index.add_known(1, [Entry(site.url + "/"), Entry(site.url + "/p0"), Entry(site.url + "/p1")], 0, wide=True)
    index.store(1, Page("Start", "", TEXT), 7 * 86400)
    with index.lock, index.db:      # the wider web had put one off for three months
        index.db.execute("UPDATE pages SET next_at=?, rank=1000 WHERE url LIKE '%/p0'", (time.time() + 9e6,))
    index = crawl(tmp_path, {"wide": True, "sites": [site.url]}, until=lambda i: len(pages(i, READ)) == 8)
    assert index.counts()[2] == (8, 8) and index.counts().get(1, (0, 0))[0] == 0
    assert index.reader().execute("SELECT known, pages FROM hosts WHERE host=?", (site.host,)).fetchone() == (0, 8)
    # Started again, it doesn't read everything once more.
    asked = len(site.asked)
    crawl(tmp_path, {"wide": True, "sites": [site.url]}, until=lambda i: True)
    assert len(site.asked) == asked


def test_only_the_chosen_part_moves(wide):
    index, _, _ = wide
    urls = ["https://docs.a.org/x", "https://a.org/docs/1", "https://a.org/shop", "http://www.a.org/docs/2", "https://aa.org/docs/3", "https://a.org.example/docs/4"]
    index.add_known(1, [Entry(u) for u in urls], 1, wide=True)
    web_settings.apply(index, web_settings.clean({"wide": True, "sites": ["a.org/docs/"]}))
    index.take_over(next(s for s in index.sites() if s["url"] != WIDE))
    assert {u for u, in rows(index, "url", "WHERE site=2")} == {"https://a.org/docs/", "https://a.org/docs/1", "http://www.a.org/docs/2"}


def test_a_website_gets_the_number_of_a_removed_one(tmp_path, web):  # noqa: F811
    first, second = web({"/": html("First")}), web({"/": html("Second")})
    index, stop = WebIndex(str(tmp_path)), threading.Event()
    thread = threading.Thread(target=web_crawler.Crawler(index, stop).run)
    thread.start()
    try:
        for site in (first, None, second):
            web_settings.apply(index, web_settings.clean({"sites": [site.url] if site else []}))
            end = time.time() + 12
            while time.time() < end and not (len(pages(index, READ)) == 1 if site else not index.sites()):
                time.sleep(.05)
        assert [s["id"] for s in index.sites()] == [1] and second.asked
    finally:
        stop.set()
        thread.join(10)


def test_what_a_question_needs_is_taken_from_any_website(wide):
    index, _, site = wide
    index.add_known(site["id"], [Entry(f"https://blog.org/{n}", "Some words") for n in range(99)], 1, wide=True)
    assert index.reader().execute("SELECT known FROM hosts").fetchone() == (10 * UNKNOWN[1],)
    index.wanted_now([{"url": "https://blog.org/the-answer", "title": "The answer"}])
    assert rows(index, "state, rank", "WHERE url LIKE '%the-answer'") == [(KNOWN, -300)]


def test_news_is_read_when_a_website_has_had_its_share(wide):
    """After its share of pages, the news of a website of the wider web waited for 90 days."""
    index, crawler, site = wide
    share, now = UNKNOWN[1], time.time()
    for n in range(share + 1):
        put(index, f"https://paper.org/{n}", f"Story number {n}", TEXT + str(n), age=100 + n, site=site["id"])
    with index.lock, index.db:
        index.db.execute("UPDATE pages SET rank=?, next_at=4e9 WHERE url LIKE '%/3'", (USED,))       # it has answered a question
    index.add_known(site["id"], [Entry("https://paper.org/old", "An old story")], 1, wide=True)
    index.add_known(site["id"], [Entry("https://paper.org/storm", "Storm hits the coast", published=now - 3600)], 1, wide=True)
    work = crawler.next_wide(site)
    assert work[3][1] == "https://paper.org/storm" and crawler.next_wide(site) is None
    index.forget_oldest("paper.org", now + 9e6)
    assert rows(index, "url, state, rank", "WHERE state=0 AND url LIKE '%paper.org/2'") == [("https://paper.org/2", KNOWN, 500)]       # the oldest but the one that was needed
    assert found(index, "story number 2")[0] == "2" and index.read_there("paper.org") == share


def test_a_website_that_lost_addresses_takes_new_ones(wide):
    index, _, site = wide
    for n in range(2):
        put(index, f"https://small.org/{n}", f"Page {n}", TEXT + str(n), site=site["id"])
    more = [Entry(f"https://small.org/x{n}") for n in range(99)]
    taken = index.add_known(site["id"], more, 1, wide=True)
    assert taken == 10 * UNKNOWN[1] and index.add_known(site["id"], [Entry("https://small.org/new")], 1, wide=True) == 0
    index.delete_some(site["id"], 500, KNOWN)
    assert index.add_known(site["id"], [Entry("https://small.org/new")], 1, wide=True) == 1
    assert index.read_there("small.org") == 2
    index.leave_out(1, 0)
    assert index.read_there("small.org") == 1 and rows(index, "state", "WHERE id=1") == [(OUT,)]


def test_new_links_of_a_start_page(wide):
    index, crawler, site = wide
    index.add_known(site["id"], [Entry("https://home.org/"), Entry("https://home.org/known-before", "This one is known already")], 0, wide=True)
    links = (("https://home.org/known-before", "This one is known already"), ("https://home.org/a", "Menu"),
             *((f"https://home.org/n{n}", f"A new article about something, number {n}") for n in range(40)))
    crawler.links(site, Page("Home", links=links), 0, False, False, "", 86400)
    assert len(rows(index, "1", "WHERE url LIKE '%/n%' AND published>0")) == web_crawler.NEW_LINKS and not rows(index, "1", "WHERE url LIKE '%/a'")
    crawler.links(site, Page("Home", links=(("https://home.org/later", "What is new since last month"),)), 0, False, False, "", 30 * 86400)
    assert rows(index, "published", "WHERE url LIKE '%/later'") == [(None,)]        # nobody knows since when


def test_a_disk_that_others_fill_costs_no_pages(wide, monkeypatch):
    """With less than 2 GB free, pages were deleted until none was left, although that doesn't free a byte."""
    index, crawler, site = wide
    put(index, "https://a.org/1", "Worth keeping", TEXT, site=site["id"])
    monkeypatch.setattr(web_crawler.shutil, "disk_usage", lambda folder: shutil._ntuple_diskusage(10**12, 10**12 - 10**9, 10**9))
    crawler.look_at_disk()
    assert crawler.full and not crawler.too_big


def test_a_full_index_only_takes_better_pages(wide, monkeypatch):
    index, crawler, site = wide
    for n, rank in enumerate((50, 80)):
        put(index, f"https://a{n}.org/", f"Page {n}", TEXT + str(n), site=site["id"])
        with index.lock, index.db:
            index.db.execute("UPDATE pages SET rank=? WHERE url=?", (rank, f"https://a{n}.org/"))
    for n, rank in enumerate((20, 79, 81, 200)):
        index.add_known(site["id"], [Entry(f"https://b{n}.org/")], 0, wide=True)
        with index.lock, index.db:
            index.db.execute("UPDATE pages SET rank=? WHERE url=?", (rank, f"https://b{n}.org/"))
    crawler.nearly_full = True
    seen = []
    while work := crawler.next_wide(site):
        seen.append(work[3][1])
        crawler.busy.add(work[0])
    assert seen == ["https://b0.org/", "https://b1.org/"]
    crawler.trim()      # what is worse than the worst page goes first
    assert not rows(index, "1", "WHERE state=0") and len(rows(index, "1", "WHERE state=1")) == 2
    crawler.trim()
    assert not rows(index, "1", "WHERE state=1")


def test_the_crawler_is_started_again_after_an_error(tmp_path):
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    crawler, runs, sites, looks = web_crawler.CrawlerProcess(index), [], index.sites, []

    def failing():
        looks.append(1)
        if len(looks) == 1:
            raise OSError("the disk can't be read")
        return sites()
    index.sites, crawler._run = failing, lambda: runs.append(1)
    crawler.start()
    end = time.time() + 10
    while time.time() < end and not runs:
        time.sleep(.05)
    assert runs and crawler._thread.is_alive()
    crawler.close()


@pytest.mark.parametrize("text", ['He said "hello" to all the people who were standing there', "Giá vàng hôm nay tăng mạnh lên mức cao nhất từ trước tới nay",
                                  "The first line of this text here\nThe second line of this text here"])
@pytest.mark.parametrize("escaped", [True, False])
def test_text_in_scripts_with_a_backslash(text, escaped):
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"text": text}}, ensure_ascii=escaped)}</script>'
    assert web_scripts.text_in_scripts(page) == text


def test_rules_that_were_not_read_are_no_refusal():
    assert not robots.NOTHING.allow("https://a.org/") and not robots.NOTHING.allow("https://a.org/x?y=1")
    everything = robots.parse("User-agent: *\nDisallow: /")
    assert everything != robots.NOTHING and not everything.allow("https://a.org/x")


def test_two_parts_of_one_website_take_turns(tmp_path, monkeypatch):
    """The first part got every visit until it was read to its end, a day for a long documentation."""
    monkeypatch.setattr(web_crawler, "PAUSE", .05)
    index = WebIndex(str(tmp_path))
    index.set_sites([{"url": f"https://docs.org/{part}/", "size": "medium"} for part in ("css", "html", "js")])
    crawler, given = web_crawler.Crawler(index, threading.Event()), []
    crawler.sites = index.sites()
    for site in crawler.sites:
        index.add_known(site["id"], [Entry(f"{site['url']}{n}") for n in range(9)], 1)
    while len(given) < 12:
        if work := crawler.next_work():
            given.append(work[1]["id"])
            crawler.put_off(work[3][0], 0, time.time() + 99)
        time.sleep(.01)
    assert {given.count(s["id"]) for s in crawler.sites} == {4}


@pytest.mark.parametrize("page,wanted,unwanted", [
    # ASP.NET puts all of a page into a form, with the state of the page at its start.
    (f'<body><form method="post" id="aspnetForm"><input type="hidden" name="__VIEWSTATE" value="{"x" * 900}"><div>Menu</div><h1>Bảng lương</h1><p>{TEXT * 6}</p></form></body>', TEXT.strip(), "Menu"),
    (f'<body><form id="form1"><div>{TEXT * 3}</div></form><p>The foot of the page</p></body>', TEXT.strip(), "VIEWSTATE"),
    (f'<body><form action="/search"><label>Search this website</label><select><option>All countries</select></form><h1>News</h1><p>{TEXT * 6}</p></body>', TEXT.strip(), "Search this website"),
    (f'<body><h1>News</h1><p>{TEXT * 6}</p><form><p>Leave your address and get our letter every week</p></form></body>', TEXT.strip(), "Leave your address"),
    (f'<body><h1>News</h1><p>{TEXT * 6}</p><select><option>Albania<option>Algeria</select></body>', TEXT.strip(), "Algeria"),
])
def test_text_in_a_form(page, wanted, unwanted):
    text = page_text(page)
    assert wanted in text and unwanted not in text


def test_a_page_of_forms_takes_no_time():
    began = time.monotonic()
    page_text("<form>" * 200_000 + "<p>Text</p></form>")
    page_text("<form><h1>" * 100_000 + "</form>" * 100_000)
    assert time.monotonic() - began < 3
