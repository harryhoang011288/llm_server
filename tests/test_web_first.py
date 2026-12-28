"""Which websites of the wider web come first, and which never. And the ready lists of websites for a topic."""
import re
import threading
import time

import pytest

from llmserver import selfcheck, web_answers, web_crawler, web_first, web_head_start, web_settings, web_topics
from llmserver.web_index import SIZES, WebIndex, address
from llmserver.web_pages import Entry, clean_url


@pytest.mark.parametrize("host", ["www.xvideos.com", "x-x-x.tube", "sexy.vn:8080", "javdb.com", "www.njav.tv", "literotica.com", "vn.skokka.com", "www.bet365.com.au", "bet30.fans",
                                  "yesplay-casino.online", "slot88.example", "altogelseri.com", "www.jojobet10194.com", "nude.example"])
def test_unwanted(host):
    assert web_first.unwanted(host)


@pytest.mark.parametrize("host", ["www.essex.ac.uk", "middlesexcounty.com", "youtube.com", "kinhtexaydung.vn", "javascript.info", "www.java.com", "serviciosjava2.example", "alphabet.com",
                                  "tibet.example", "betterhealth.vic.gov.au", "milford.example", "www.ninjavan.co", "minhngoc.net.vn", "xoso.example", "vietlott.vn", "judiciary.example",
                                  "neurotic.example", "adultswim.com", "slotcars.example", "sussexyouth.example"])
def test_wanted(host):
    assert not web_first.unwanted(host)


def test_the_order_of_visits():
    both = ("vi", "en")
    order = ["vnexpress.net", "moh.gov.vn", "docs.example.com", "www.example.com", "login.example.com", "fr.example.com"]
    points = [web_first.places(host, both) for host in order]
    assert points == sorted(points) and web_first.places("fr.example.com", ()) == web_first.places("fr.com", both) == 0
    assert web_first.places("m.vnexpress.net", both) == web_first.places("www.vnexpress.net:443", both) == web_first.FIRST
    assert "vnexpress.net" not in web_first.start_list(("en",)) and set(web_first.start_list(())) > set(web_first.start_list(("vi",))) > {"vnexpress.net"}
    for host in web_first.start_list(()):
        assert web_first.listed(host) and not web_first.unwanted(host) and host == host.lower() and "/" not in host


def test_the_start_list_comes_first(tmp_path, monkeypatch):
    monkeypatch.setattr(web_crawler, "START_LIST", True)
    monkeypatch.setattr(web_crawler, "start_list", lambda languages: ["vnexpress.net", "britannica.com"])
    monkeypatch.setattr(web_crawler.web_head_start, "pages", lambda languages: [])
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    wide = index.sites()[0]
    index.db.executemany("INSERT INTO fame VALUES (?,?)", [("shop.example", 1000), ("example.org", 1000)])
    index.add_known(wide["id"], [Entry(f"https://{host}/") for host in ("shop.example", "login.example.org", "www.casino.example")], 0, wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.next_wide(wide)
    urls = [url for url, in index.db.execute("SELECT url FROM pages ORDER BY rank")]
    assert set(urls[:2]) == {"https://vnexpress.net/", "https://britannica.com/"} and urls[2:] == ["https://shop.example/", "https://login.example.org/"]
    assert index.fame("vnexpress.net") == (0, 400)


def test_topics_are_ready_lists_of_websites(tmp_path):
    for name, topic in web_topics.TOPICS.items():
        urls = [s["url"] for s in web_topics.websites([name])]
        assert topic.title and topic.about and 1000 < topic.pages <= len(urls) * SIZES[web_topics.SIZE][0] and len(urls) == len(set(urls)) > 4 and all(url == address(url) and not web_first.unwanted(url.split("/")[2]) for url in urls)
    index, one = WebIndex(str(tmp_path)), web_topics.websites(["programming"])[0]["url"]
    web_settings.apply(index, web_settings.clean({"topics": ["programming", "programming"], "sites": [{"url": one, "size": "large"}, "a.org"]}))
    sites = {s["url"]: s["size"] for s in index.sites()}
    assert sites[one] == "large" and set(sites) == {s["url"] for s in web_topics.websites(["programming"])} | {"https://a.org/"}
    web_settings.apply(index, web_settings.clean({"sites": ["a.org"]}))
    assert [s["url"] for s in index.sites() if not s["gone"]] == ["https://a.org/"]
    with pytest.raises(ValueError, match="small, medium or large"):
        web_settings.clean({"sites": [{"url": "a.org", "size": web_topics.SIZE}]})
    for bad in ("programming", ["cooking"], [["programming"]]):
        with pytest.raises(ValueError, match="work-vietnam and programming"):
            web_settings.clean({"topics": bad})


def test_a_topic_that_a_website_closes_is_no_fault_of_the_server(tmp_path):
    index = WebIndex(str(tmp_path))
    web_settings.apply(index, web_settings.clean({"topics": ["programming"], "sites": ["a.org"]}))
    index.set_options(alive=time.time())
    for site in index.sites()[:-1]:
        index.note(site["id"], "It turns visits away (error 403)")
    own = web_answers.OwnSearch(index)
    assert selfcheck.check_web_index(own)["status"] == "ok"
    index.note(index.sites()[-1]["id"], "It turns visits away (error 403)")
    assert "a.org: It turns visits away (error 403)." in selfcheck.check_web_index(own)["detail"]


def test_many_chosen_websites_leave_visits_for_the_wider_web(tmp_path, monkeypatch):
    """Dozens of chosen websites took every visit until all their pages were read, half a day at the normal speed."""
    monkeypatch.setattr(web_crawler, "PAUSE", 0)
    index = WebIndex(str(tmp_path))
    index.set_sites([{"url": f"https://a{n}.org/", "size": "medium"} for n in range(30)], wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.sites, wide = index.sites(), index.sites()[-1]
    crawler.add_lists(wide, [(web_crawler.TOP_LIST, "top", None)])
    with index.db:
        index.db.execute("UPDATE lists SET next_at=4e9")
    index.add_known(wide["id"], [Entry(f"https://b{n}.org/") for n in range(30)], 0, wide=True)
    given = [crawler.next_work()[1]["url"] for _ in range(30)]
    assert given.count("*") == 10
    crawler.options = {"paused": True}
    assert not crawler.next_work()


def test_a_new_index_begins_with_pages_that_answer_common_questions(tmp_path, monkeypatch):
    monkeypatch.setattr(web_crawler, "START_LIST", True)
    monkeypatch.setattr(web_crawler, "start_list", lambda languages: ["news.example"])
    pages = {"vi": ["https://a.org/vi-1", "https://a.org/vi-2", "https://docs.b.org/vi-3"], "en": ["https://a.org/en-1", "https://c.org/en-2"]}
    monkeypatch.setattr(web_crawler.web_head_start, "pages", lambda languages: [u for x in ("vi", "en") if x in languages for u in pages[x]])
    index = WebIndex(str(tmp_path))
    web_settings.apply(index, web_settings.clean({"wide": True, "languages": ["vi"], "sites": ["b.org"]}))
    chosen, wide = index.sites()
    index.add_known(wide["id"], [Entry(f"https://a.org/{n}") for n in range(99)], 1, wide=True)       # it is met already, with all the addresses that it may have
    with index.db:
        index.db.execute("UPDATE pages SET next_at=4e9, rank=999 WHERE url='https://a.org/1'")
        index.db.execute("UPDATE hosts SET pages=3 WHERE host='a.org'")      # and its share is read
    index.wanted_now([{"url": "https://d.org/needed", "title": "What somebody asked for"}])

    def order(crawler):
        crawler.options, crawler.sites = index.options(), index.sites()
        crawler.add_lists(wide, [(web_crawler.TOP_LIST, "top", None)])
        with index.db:
            index.db.execute("UPDATE lists SET next_at=4e9")
        crawler.refill(wide["id"], time.time())
        return [url for url, in index.db.execute("SELECT url FROM pages WHERE state=0 AND rank<-200 AND site=? ORDER BY rank", (wide["id"],))]
    crawler = web_crawler.Crawler(index, threading.Event())
    assert order(crawler) == ["https://d.org/needed", *pages["vi"][:2]]
    assert index.db.execute("SELECT site FROM pages WHERE url LIKE '%vi-3'").fetchone() == (chosen["id"],)
    crawler.ready, urls = {}, []
    while work := crawler.next_wide(wide):
        urls.append(work[3][1])
        crawler.ready = {}
    assert urls[:3] == ["https://d.org/needed", *pages["vi"][:2]] and "https://a.org/2" not in urls      # the share holds for all others
    # It is done once, and again for another language.
    with index.db:
        index.db.execute("DELETE FROM pages WHERE url LIKE '%vi-1'")
    assert order(web_crawler.Crawler(index, threading.Event())) == ["https://d.org/needed", "https://a.org/vi-2"]
    index.set_options(languages=["vi", "en"])
    assert order(web_crawler.Crawler(index, threading.Event())) == ["https://d.org/needed", *pages["vi"][:2], *pages["en"]]


def test_the_head_start_does_not_wait_for_other_websites(tmp_path):
    """Of a website with 70 of these pages only two were read, and then 200 others came first."""
    index = WebIndex(str(tmp_path))
    index.set_sites([], wide=True)
    wide = index.sites()[0]
    index.read_first([f"https://big.org/{n}" for n in range(30)])
    index.add_known(wide["id"], [Entry(f"https://other.org/{n}") for n in range(9)], 1, wide=True)
    crawler = web_crawler.Crawler(index, threading.Event())
    crawler.sites = index.sites()
    crawler.add_lists(wide, [(web_crawler.TOP_LIST, "top", None)])
    with index.db:
        index.db.execute("UPDATE lists SET next_at=4e9")
    crawler.refill(wide["id"], time.time())
    assert [host for _, _, host in crawler.waiting].count("big.org") == 20 and [host for _, _, host in crawler.waiting].count("other.org") == 2


def test_the_head_start_has_only_addresses():
    vietnamese, english, both = (web_head_start.pages(x) for x in (["vi"], ["en"], []))
    assert both[:2] == [vietnamese[0], english[0]] and set(both) == set(vietnamese) | set(english) and len(both) == len(set(both)) > 1000
    for url in both:
        host = url.split("/")[2]
        assert url == clean_url(url) and not web_first.unwanted(host) and "wikipedia" not in host and not re.search(r"[?&](?:key|token|session|sid)=", url)
