"""What a question wants to know, whether a text says it, and that the backup is asked when the own index only seems to know."""
# ruff: noqa: F811
import re
import time

import pytest

from llmserver import web_wanted, websearch
from llmserver.web_pages import Entry
from llmserver.web_wanted import Said, says, wanted
from test_web_index import index, own, put, web  # noqa: F401  (fixtures)

DAY = 86400


@pytest.mark.parametrize("question, answer, other", [
    ("weather in London today", "Sunny, 12 °C", "Sunny, 12 people came"), ("thời tiết Huế ngày mai", "cao nhất 27 độ C", "27 người"),
    ("population of Singapore", "about 5.9 million people", "ranked 3rd in Asia"), ("dân số Hà Nội", "8.435.700 người", "30 quận, huyện"),
    ("lương tối thiểu vùng 2026", "vùng 1 là 5.310.000 đồng", "áp dụng từ 1/1/2026 ở vùng 1"), ("minimum wage in Germany", "13.90 euros an hour", "since 2015"),
    ("thuế suất thuế GTGT", "là 8%", "theo Luật số 48"), ("corporate tax rate Singapore", "is 17 percent", "since 2010"),
    ("tỷ giá euro hôm nay", "bán ra 30.512", "ngày 28"), ("EUR to USD", "1.0842", "28 December"),
    ("how tall is the Eiffel Tower", "It is 330 m high", "opened in 1889"), ("đỉnh Fansipan cao bao nhiêu mét", "3.143 mét", "từ năm 1909"),
    ("when did the Titanic sink", "in April 1912", "with 1,500 people"), ("Việt Nam gia nhập ASEAN năm nào", "ngày 28/7/1995", "là thành viên thứ 7"),
    ("how many bones does an adult have", "There are 206 bones", "Bones grow until 25"), ("một năm có bao nhiêu tuần", "có 52 tuần", "có 365 ngày"),
    ("how many planets are there", "eight planets", "planets move around the sun"), ("nghỉ phép năm bao nhiêu ngày", "được nghỉ 12 ngày", "theo Điều 113"),
    ("how long is the Great Wall of China", "21,196 km", "built over 2,000 winters"), ("how long does a passport take", "about 3 weeks", "costs 130 dollars"),
    ("thời hạn nộp tờ khai thuế", "ngày cuối cùng của tháng đầu", "theo mẫu 01"), ("gia vang hom nay", "152 trieu dong", "tang manh"),
])
def test_a_text_that_says_it(question, answer, other):
    needed = wanted(question).needed
    assert needed.search(web_wanted.unaccented(answer.casefold())) and not needed.search(web_wanted.unaccented(other.casefold()))


@pytest.mark.parametrize("question", ["who wrote Hamlet", "cách tính thuế từ tiền lương", "how to boil an egg", "python zip two lists", "giá trị của lao động", "gia dinh Nguyen Du",
                                      "điều kiện hưởng trợ cấp thất nghiệp", "thủ đô của Úc"])
def test_what_cannot_be_told(question):
    assert wanted(question) is None and says(question, [])


def test_near_the_words_and_from_today():
    weight = {"gia": 1, "vang": 3}
    near, far = "Giá vàng hôm nay là 152 triệu đồng.", "Giá vàng tăng mạnh. " + "Chuyện khác không liên quan gì cả. " * 60 + "Vé xem phim 90.000 đồng."
    question, now = "giá vàng hôm nay", time.time()
    assert says(question, [Said(near, weight, None)]) and not says(question, [Said(far, weight, None)])
    assert not says(question, [Said(near, weight, now - 3 * DAY)], now - DAY) and says(question, [Said(near, weight, now - 3600)], now - DAY)
    weight = {"gia": 1, "nha": 2, "hue": 3}
    assert says("giá nhà ở Huế", [Said("Giá nhà ở Huế là 30 triệu đồng.", weight, now - 30 * DAY)], now - DAY)      # not another one every day


def test_a_number_about_something_else():
    weight = {"population": 3, "singapore": 4}
    other = "Singapore has 43 billionaires with 160 billion dollars. " + "They live in large houses and have many cars. " * 10 + "The population is ageing."
    assert not says("population of Singapore", [Said(other, weight, None)])
    assert says("population of Singapore", [Said(other + " In June the population of Singapore was 6.11 million.", weight, None)])


def test_a_known_website_that_the_index_does_not_have(own, index):
    """ "facebook" asks for facebook.com, not for the best page about it."""
    put(index, "https://a.org/x", "Facebook video downloader", "Download any video from Facebook here. Facebook videos in HD. " * 9)
    assert own.find("facebook", 6).enough
    with index.lock, index.db:
        index.db.execute("INSERT INTO fame(host, visits) VALUES('facebook.com', 1000)")
    assert not own.find("facebook", 6).enough and own.find("facebook video downloader", 6).enough


def test_what_the_model_would_read_decides(own, index, monkeypatch):
    """The stored page had the number. The page as it is now doesn't, so the backup is asked after all, once."""
    put(index, "https://a.org/x", "How tall is the Hue tower", "The Hue tower is 37 metres tall and people like it. " * 9)
    monkeypatch.setattr(own, "text", lambda result, recent=False: "How tall is the Hue tower? People like how it looks. " * 30)
    assert own.find("How tall is the Hue tower?", 6).enough
    assert [r["source"] for r in websearch.web_search("How tall is the Hue tower?")] == ["duckduckgo", "index"] and own.asked == ["How tall is the Hue tower?"]
    monkeypatch.setitem(websearch.shared.SETTINGS, "search_backup", False)
    assert [r["source"] for r in websearch.web_search("How tall is the Hue tower?")] == ["index"] and len(own.asked) == 1


def test_a_backup_that_refused_is_not_asked_twice(own, index, monkeypatch):
    index.add_known(1, [Entry("https://a.org/closed", "Radiators in Hue")], 0)
    asked = []

    def down(query, **more):
        asked.append(query)
        raise websearch.SearchBlocked("a human check")
    monkeypatch.setattr(websearch, "search_backup", down)
    monkeypatch.setattr(own, "text", lambda result, recent=False: "")
    websearch.web_search("radiators Hue")
    assert asked == ["radiators Hue"]


def test_the_website_that_was_asked_for_stays_first(own, index, web):
    site = web({"/": (403, {}, "no")})
    monkey = {"title": "Lazada", "url": site.url + "/", "snippet": "", "page": "", "named": True, "source": "index", "weight": {}, "score": 6, "titled": 1}
    own.find = lambda query, n, recent=False: type(own).find(own, query, n, recent)._replace(results=[dict(monkey)], enough=True)
    got = websearch.web_search("lazada")
    assert [r["url"] for r in got] == [site.url + "/", "https://outside.org/x"] and site.asked.count("/") <= 1


@pytest.mark.parametrize("asked, query", [("google translate", "google translate"), ("Google Maps Hanoi", "Google Maps Hanoi"), ("google llama.cpp vulkan", "llama.cpp vulkan"),
                                          ("please google the weather in Hue", "the weather in Hue")])
def test_google_as_a_name(asked, query):
    assert websearch.clean_query(asked) == query


def test_every_rule_can_be_met():
    assert all(re.compile(needed.pattern) for _, needed, _ in web_wanted._KINDS)
