"""The web index over months and with many people: many questions at once, a full disk, its own test, and what an admin reads about it."""
import threading
import time

import pytest

from llmserver import selfcheck, web_answers, web_crawler, web_index, web_settings
from llmserver.web_index import KNOWN, READ, WIDE, WebIndex
from llmserver.web_pages import Entry, Page

WORDS = "river mountain bridge castle garden market museum harbour station library theatre stadium airport temple island forest desert valley tower palace".split()


def put(index, url, title, text, site=1):
    index.add_known(site, [Entry(url)], 1)
    pid, = index.reader().execute("SELECT id FROM pages WHERE url=?", (url,)).fetchone()
    index.store(pid, Page(title, "", text), 9e5)


@pytest.fixture
def index(tmp_path):
    """400 pages: "The old castle garden number 87"."""
    index = WebIndex(str(tmp_path))
    index.set_sites([{"url": "https://a.org/", "size": "small"}], wide=True)
    for n in range(400):
        a, b = WORDS[n % 20], WORDS[(n // 20 + n + 1) % 20]
        put(index, f"https://a.org/{n}", f"The old {a} {b} number {n}", f"People visit the {a} and the {b} in summer. Its number is {n}. " * 5, site=2 if n >= 200 else 1)
    return index


def test_many_questions_at_once(index):
    wrong, made = [], []
    open_ = index._open
    index._open = lambda: made.append(1) or open_()

    def ask(n):
        found = index.search(f"old {WORDS[n % 20]} {WORDS[(n // 20 + n + 1) % 20]} number {n}")
        if not found or found[0]["url"] != f"https://a.org/{n}":
            wrong.append(n)
    for start in range(0, 60, 12):
        threads = [threading.Thread(target=ask, args=(n,)) for n in range(start, start + 12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert not wrong and len(made) <= 12 and len(index._spare) <= web_index.SPARE        # connections are used again
    with index.reading() as db, index.reading() as same:
        assert db is same is index.reader()


def test_pages_without_the_rare_words_are_not_looked_at(index):
    asked = []
    with index.reading() as db:
        class Watched:
            def execute(self, sql, *values):
                asked.append(values[0][0] if "MATCH ?" in sql else "")
                return db.execute(sql, *values)
        index._readers.db = Watched()
        assert index.search("old castle number 87 summer")[0]["url"] == "https://a.org/87"
        index._readers.db = db
    match = next(a for a in asked if a.startswith("("))
    needed, _, rest = match.partition(") AND (")
    assert '"87"' in needed and '"old"' not in needed and '"old"' in rest
    assert not index.search("castle unicorn zebra")       # most of it is nowhere


def test_a_new_word_is_found_at_once(index):
    assert not index.search("quokka")
    put(index, "https://a.org/new", "Quokka", "The quokka lives in Australia. " * 9)
    assert index.search("quokka")[0]["url"] == "https://a.org/new"


def test_what_answers_questions_is_kept(index):
    own = web_answers.OwnSearch(index)
    with index.lock, index.db:
        index.db.execute("UPDATE pages SET rank=id")
    result = own.find("old castle number 387 summer", 3).results[0]
    own.remember([{**result, "text": "its text"}])
    end = time.time() + 5
    while time.time() < end and index.reader().execute("SELECT rank FROM pages WHERE url=?", (result["url"],)).fetchone()[0] != web_index.USED:
        time.sleep(.02)
    wide, = (s["id"] for s in index.sites() if s["url"] == WIDE)
    while index.counts()[wide][0] > 20:
        index.delete_some(wide, 20, READ)
    assert index.reader().execute("SELECT 1 FROM pages WHERE url=?", (result["url"],)).fetchone()
    assert not index.reader().execute("SELECT 1 FROM pages WHERE url='https://a.org/388'").fetchone()


def test_it_tests_itself(index, tmp_path):
    test = index.test_itself()
    assert test["asked"] == test["found"] == 20 and time.time() - test["at"] < 60
    index.warm()
    assert index._counted[1] == 400
    with index.lock, index.db:      # its words are lost
        index.db.execute("INSERT INTO read_words (read_words) VALUES ('delete-all')")
    assert index.test_itself()["found"] == 0
    empty = WebIndex(str(tmp_path / "empty"))
    empty.warm()
    assert empty.test_itself()["asked"] == 0


def test_the_crawler_tests_it(index, monkeypatch):
    monkeypatch.setattr(web_crawler, "TEST_FIRST", 0)
    web_settings.apply(index, web_settings.clean({"sites": ["a.org"], "paused": True}))
    stop = threading.Event()
    thread = threading.Thread(target=web_crawler.Crawler(index, stop).run)
    thread.start()
    end = time.time() + 20
    while time.time() < end and not index.options().get("test"):
        time.sleep(.05)
    stop.set()
    thread.join(10)
    assert index.options()["test"]["found"] == 20 and time.time() - index.options()["alive"] < 60 and index.options()["full"] is False


def test_what_an_admin_reads(index, tmp_path):
    own = web_answers.OwnSearch(index)

    def check(**options):
        index.set_options(**options)
        return selfcheck.check_web_index(own)
    assert selfcheck.check_web_index(None) is None and selfcheck.check_web_index(web_answers.OwnSearch(WebIndex(str(tmp_path / "new")))) is None
    good = check(alive=time.time(), max_gb=5, test={"at": time.time(), "asked": 20, "found": 19, "ms": 60})
    assert good["status"] == "ok" and good["detail"] == "0.0 of 5 GB used. It found 19 of 20 of its own pages by their titles, in 0.1 s each (just now)."
    assert "takes the place" not in good["detail"] and "take the place" in check(full=True)["detail"]
    assert check(alive=time.time() - 7200)["status"] == "warn" and "for 2 hours" in check()["detail"]
    assert check(paused=True)["status"] == "ok"
    index.note(1, "It can't be reached")
    assert "a.org: It can't be reached." in check(paused=False, alive=time.time())["detail"]
    assert "damaged" in check(test={"at": time.time(), "asked": 20, "found": 3, "ms": 60})["fix"]
    assert "disk I/O" in check(test={"at": time.time(), "asked": 0, "found": 0, "ms": 0, "problem": "disk I/O error"})["detail"]
    index.sites = lambda: 1 / 0
    assert check()["status"] == "fail"


def test_known_addresses_count_too(index):
    index.add_known(2, [Entry(f"https://b.org/{n}", "A quokka photo") for n in range(5)], 1, wide=False)
    assert index.search("quokka photo")[0]["page"] == "" and index.counts()[2][1] == 205 and KNOWN == 0
