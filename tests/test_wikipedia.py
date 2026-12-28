"""Wikipedia in the web index: its notation, its file part by part, stops and new editions, and what a question finds."""
import bz2
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fakes"))
from llmserver import web_answers, web_crawler, web_settings, web_wikipedia  # noqa: E402
from llmserver.web_index import KNOWN, READ, WebIndex  # noqa: E402
from llmserver.web_pages import Entry  # noqa: E402
from llmserver.wikitext import plain  # noqa: E402

LONG = " It is written about at length, because an article of one sentence is left out. Many people have read it, and some have changed it." * 3

# ---------------------------------------------------------------- the notation

HANOI = """{{Short description|Capital of Vietnam}}
{{Infobox settlement
| name = Hà Nội
| image_skyline = {{multiple image|image1=Hanoi.jpg}}
| official_name = City of Hanoi
| population_total = {{formatnum:8435700}}<ref name="pop">{{cite web|url=https://example.org|title=x}}</ref>
| population_as_of = 2022
| area_total_km2 = 3,359.82
| leader_name = [[Trần Sỹ Thanh]]
| established_date = {{Start date|1010|7|1}}
| seal = Emblem of Hanoi.svg
}}
'''Hanoi''' ({{lang|vi|Hà Nội}}; {{IPA-vi|hàː nôjˀ}}) is the [[capital city|capital]] of [[Vietnam]].<ref>A [[book]]</ref> It covers {{convert|3359.82|km2|sqmi}}.
[[File:Hanoi.jpg|thumb|250px|The [[Red River (Asia)|Red River]] at night]]
<!-- nothing to see -->
== History ==
* It was ''Thăng Long'' until 1831.
{| class="wikitable" style="text-align:center"
|+ Population
! Year !! People
|-
| 2009 || 6,448,837
|-
| style="color:red" | 2019 || 8,053,663
|}
See [https://example.org the city's own page].&nbsp;__NOTOC__
== References ==
{{reflist}}
A name nobody needs
[[Category:Capitals]]"""


def test_an_article_becomes_text():
    text, said = plain(HANOI)
    lines = text.split("\n")
    assert lines[0] == "Hanoi (Hà Nội) is the capital of Vietnam. It covers 3359.82 km2."
    for line in ("population total: 8435700", "population as of: 2022", "area total km2: 3,359.82", "leader name: Trần Sỹ Thanh", "established date: 1010-07-01",
                 "History", "It was Thăng Long until 1831.", "Population", "Year | People", "2009 | 6,448,837", "2019 | 8,053,663", "See the city's own page."):
        assert line in lines
    for gone in ("Hanoi.jpg", "svg", "cite", "example.org", "nothing to see", "Red River", "Category", "nobody needs", "{{", "}}", "[[", "'''", "<", "NOTOC"):
        assert gone not in text
    assert lines[1:3] == ["name: Hà Nội", "official name: City of Hanoi"] and said < len(text) - 100       # the figures come right after the first sentence


@pytest.mark.parametrize("source,text", [
    ("{{Birth date and age|1990|5|2}}", "1990-05-02"), ("{{ubl|One|Two [[x|three]]}}", "One, Two three"), ("{{nowrap|a b}} {{unknown thing|c}}", "a b"),
    ("{{cvt|5|to|7|km}} {{frac|1|2}}", "5 to 7 km 1/2"), ("[[Tập tin:A.png|nhỏ|Ảnh]]Sông [[Hồng (sông)|Hồng]]", "Sông Hồng"), ("[[:Category:X]]y", "y"),
    ("a<br/>b<ref>c</ref><ref name=d /> e", "a\nb e"), ("{{lang-en|Red River}}", "Red River"), ("[[en:Hanoi]][[Star Wars: Episode I]]", "Star Wars: Episode I"),
    ("Là ''Thủ đô''.\n== Tham khảo ==\nx", "Là Thủ đô."), ("5 &lt; 6 &amp; 7", "5 < 6 & 7"), ("{{{1|given}}}", "given"), ("", ""),
    ("{{Infobox x|a=1}}\n{|\n|}\nToo short.", "Too short."), ("(1809{{snd}}1865, 5{{ndash}}7, a{{·}}b)", "(1809 – 1865, 5–7, a · b)"),
])
def test_notation(source, text):
    assert plain(source)[0] == text


@pytest.mark.parametrize("source", ["{{" * 20_000, "[[" * 20_000, "{|" + "\n|a" * 50_000, "<ref>" * 20_000, "{{a|" * 5_000 + "}}" * 5_000, "[[a|" * 5_000 + "]]" * 5_000,
                                    "'" * 100_000, "{{Infobox x|a=" + "b|" * 50_000 + "}}", "<ref name=" * 20_000, "== a " * 20_000])
def test_broken_notation_takes_no_time(source):
    start = time.monotonic()
    plain(source)
    assert time.monotonic() - start < 3


# ---------------------------------------------------------------- the file

def page(title, text="", space=0, to="", revision=1):
    title, body = (x.replace("&", "&amp;").replace("<", "&lt;") for x in (title, text))
    redirect = f'<redirect title="{to}" />' if to else ""
    return (f"  <page>\n    <title>{title}</title>\n    <ns>{space}</ns>\n    <id>7</id>\n    {redirect}\n    <revision>\n      <id>{revision}</id>\n"
            f"      <text bytes=\"9\" xml:space=\"preserve\">{body}</text>\n    </revision>\n  </page>\n")


class Dump:
    """Wikipedia's file server, with one file made of compressed parts."""

    def __init__(self, *parts, edition="a"):
        self.asked, self.agents, self.answer = [], set(), 0
        self.put(*parts, edition=edition)
        dump = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                first, last = map(int, re.match(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
                dump.asked.append((self.path, first))
                dump.agents.add(self.headers["User-Agent"])
                body = dump.data[first:last + 1]
                self.send_response(dump.answer or (404 if "/viwiki/" not in self.path else 206 if body else 416))
                self.send_header("Content-Range", f"bytes {first}-{first + len(body) - 1}/{len(dump.data)}")
                self.send_header("ETag", dump.edition)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def put(self, *parts, edition):
        self.parts = [bz2.compress(p.encode()) for p in ("<mediawiki>\n", *parts, "</mediawiki>")]
        self.data, self.edition = b"".join(self.parts), edition


CITY = page("Hà Nội", "'''Hà Nội''' là thủ đô của [[Việt Nam]], có {{formatnum:8435700}} người." + LONG)
FIRST = [CITY + page("Thảo luận:Hà Nội", "x" * 900, space=1) + page("Hanoi", to="Hà Nội") + page("Bọ cánh cứng", "Một loài bọ."),
         page("Đà Nẵng (định hướng)", "'''Đà Nẵng''' có thể là: {{định hướng}}" + LONG) + page("Rock & Roll", "'''Rock & Roll''' is music." + LONG),
         page("Thăng Long", to="Hà Nội") + page("Sài Gòn", to="Not there") + page("Hà nội", to="Hà Nội") + page("Đà Nẵng", "'''Đà Nẵng''' là một thành phố." + LONG)]


@pytest.fixture
def dump(monkeypatch):
    dump = Dump(*FIRST)
    monkeypatch.setattr(web_wikipedia, "DUMPS", f"http://{dump.host}")
    monkeypatch.setattr(web_wikipedia, "PIECE", 300)
    monkeypatch.setenv("LLM_FETCH_ALLOW_PRIVATE", dump.host)
    yield dump
    dump.server.shutdown()
    dump.server.server_close()


@pytest.fixture
def index(tmp_path):
    index = WebIndex(str(tmp_path))
    index.set_sites([], wikipedia=["vi"])
    return index


def read(index, go_on=lambda rest: True, **more):
    web_wikipedia.read(index, index.sites()[0], "test-agent", go_on, **more)
    return index.options()["wikipedia:vi"]


def titles(index):
    return sorted(t for t, in index.reader().execute(f"SELECT title FROM pages WHERE state={READ}"))


def test_a_language_is_read(index, dump):
    state = read(index)
    assert titles(index) == ["Hà Nội", "Rock & Roll", "Đà Nẵng"] and state["read"] == 3 and state["finished"] and state["at"] == state["total"] == len(dump.data)
    assert dump.agents == {"test-agent"} and dump.asked[0] == ("/viwiki/latest/viwiki-latest-pages-articles-multistream.xml.bz2", 0)
    url, near = index.reader().execute("SELECT url, near FROM pages WHERE title='Hà Nội'").fetchone()
    assert url == "https://vi.wikipedia.org/wiki/H%C3%A0_N%E1%BB%99i" and near == "Hanoi. Thăng Long."     # "Hà nội" has the same words
    best = index.search("Thăng Long có bao nhiêu người")[0]
    assert best["title"] == "Hà Nội" and "8435700 người" in best["page"] and best["fixed"]
    assert not index.reader().execute("SELECT 1 FROM names").fetchone()


def test_it_goes_on_after_a_stop(index, dump):
    stops = 0
    while not read(index, lambda rest: False).get("finished"):
        stops += 1
        assert stops < 20
    assert stops > 3 and titles(index) == ["Hà Nội", "Rock & Roll", "Đà Nẵng"] and index.options()["wikipedia:vi"]["read"] == 3
    starts = [start for _, start in dump.asked]
    assert starts == sorted(starts)     # nothing twice from the beginning


def test_a_new_edition(index, dump):
    first = read(index)
    dump.asked.clear()
    assert read(index)["finished"] > first["finished"] and len(dump.asked) <= 2      # the same one: nothing to do
    dump.put(page("Hà Nội", "'''Hà Nội''' đã đổi." + LONG, revision=2) + page("Huế", "'''Huế''' là cố đô." + LONG), page("Rock & Roll", "not read again", revision=1), edition="b")
    before = index.reader().execute("SELECT id FROM pages WHERE title='Hà Nội'").fetchone()
    assert read(index)["read"] == 2 and titles(index) == ["Huế", "Hà Nội"]       # what isn't there any more is gone
    assert index.reader().execute("SELECT id FROM pages WHERE title='Hà Nội'").fetchone() == before
    assert index.search("Hà Nội đổi")[0]["page"].startswith("Hà Nội đã đổi") and not index.search("thành phố Đà Nẵng")
    # A new one that comes out while the old one is read: it begins again.
    dump.put(*FIRST, edition="c")
    read(index, lambda rest: False)
    dump.edition = "d"
    assert read(index) == {} and read(index)["finished"] and len(titles(index)) == 3


def test_what_was_read_on_the_website_stays(index, dump):
    index.set_sites([{"url": "https://vi.wikipedia.org/", "size": "small"}], wikipedia=["vi"])
    live, = (s["id"] for s in index.sites() if s["size"] == "small")
    index.add_known(live, [Entry("https://vi.wikipedia.org/wiki/H%C3%A0_N%E1%BB%99i"), Entry("https://vi.wikipedia.org/wiki/%C4%90%C3%A0_N%E1%BA%B5ng", "Đà Nẵng")], 1)
    pid, = index.reader().execute("SELECT id FROM pages WHERE url LIKE '%99i'").fetchone()
    index.store(pid, web_answers.read_page("<title>Hà Nội</title><p>Hôm nay ở Hà Nội</p>", "https://vi.wikipedia.org/"), 9e5)
    read(index)
    assert index.search("Hà Nội")[0]["page"].endswith("Hôm nay ở Hà Nội") and index.counts()[live] == (1, 1)
    assert index.reader().execute(f"SELECT COUNT(*) FROM pages WHERE state={KNOWN}").fetchone()[0] == 0        # what was only known has its text now


@pytest.mark.parametrize("answer,says", [(403, "contact"), (404, "no file"), (429, "to wait"), (500, "error (500)")])
def test_a_file_that_cannot_be_read(index, dump, answer, says):
    dump.answer = answer
    with pytest.raises(web_wikipedia.NotThere, match=re.escape(says)):
        read(index)


def test_a_damaged_file_and_too_little_room(index, dump):
    with pytest.raises(web_wikipedia.NotThere, match="more disk space: about"):
        read(index, room=1e-7)
    good, dump.data = dump.data, dump.data[:200] + b"x" * 500 + dump.data[700:]
    with pytest.raises(web_wikipedia.NotThere, match="damaged|no articles"):
        read(index)
    dump.data = good
    index.set_options(**{"wikipedia:vi": {}})
    assert read(index)["finished"]


@pytest.mark.parametrize("text,code", [("vi", "vi"), (" EN ", "en"), ("simple", "simple"), ("zh-yue", "zh-yue"), ("be-tarask", "be-tarask"), ("", 0), ("english", 0), ("../x", 0), ("a.b", 0)])
def test_languages(text, code):
    if code:
        assert web_settings.clean({"wikipedia": [text, text]})["wikipedia"] == [code]
    else:
        with pytest.raises(ValueError, match="Wikipedia"):
            web_settings.clean({"wikipedia": [text]})


# ---------------------------------------------------------------- the crawler and the whole server

def wait(done, seconds=20):
    end = time.time() + seconds
    while not done() and time.time() < end:
        time.sleep(.05)
    assert done()


def test_the_crawler_reads_it(tmp_path, dump, monkeypatch):
    monkeypatch.setattr(web_crawler, "PAUSE", 0)
    index, stop = WebIndex(str(tmp_path)), threading.Event()
    web_settings.apply(index, web_settings.clean({"wikipedia": ["vi", "en"], "speed": "fast"}))
    thread = threading.Thread(target=web_crawler.Crawler(index, stop).run)
    thread.start()
    try:
        wait(lambda: (index.options().get("wikipedia:vi") or {}).get("finished") and any(s["note"] for s in index.sites()))
        assert {s["url"]: s["note"] for s in index.sites()} == {"wikipedia:vi": None, "wikipedia:en": "There is no file for this language"}
        own = web_answers.OwnSearch(index)
        result = own.find("Hà Nội là thủ đô của nước nào", 6).results[0]
        dump.asked.clear()
        assert own.text(result).startswith("Hà Nội là thủ đô của Việt Nam") and not dump.asked      # the page itself isn't visited
        web_settings.apply(index, web_settings.clean({"wikipedia": ["en"]}))
        wait(lambda: not index.counts() and "wikipedia:vi" not in index.options())
    finally:
        stop.set()
        thread.join(10)


def test_an_admin_turns_it_on(make_server, dump):
    s = make_server("--model", "echo", env={"LLM_WIKIPEDIA_DUMPS": f"http://{dump.host}", "LLM_FETCH_ALLOW_PRIVATE": dump.host})
    assert s.post("/api/search", json={"wikipedia": ["nonsense"]}).status_code == 400
    assert s.post("/api/search", json={"wikipedia": ["VI"]}).json()["wikipedia"] == ["vi"]

    def files():
        return s.get("/api/search").json()["wikipedia_files"]
    wait(lambda: files() == [{"language": "vi", "read": 3, "note": None, "share": 1}], 40)
