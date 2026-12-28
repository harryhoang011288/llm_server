"""Which websites of the wider web come first, and which never."""
import threading

import pytest

from llmserver import web_crawler, web_first
from llmserver.web_index import WebIndex
from llmserver.web_pages import Entry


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
