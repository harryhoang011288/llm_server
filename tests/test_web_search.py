"""How often DuckDuckGo answers this server is counted, shown to admins, and an answer says when a search is missing. The web index of older builds goes."""
import json
import threading
import types

import pytest
from conftest import Server

from llmserver import lookups, selfcheck, state, websearch
from llmserver.search_counts import SearchCounts


@pytest.fixture
def searches(tmp_path, monkeypatch):
    """Counting waits for nobody. Here the test waits for it."""
    counts = SearchCounts(str(tmp_path / "stats.db"))
    monkeypatch.setattr(counts, "count", counts.add, raising=False)
    monkeypatch.setattr(state, "SEARCHES", counts)
    monkeypatch.setitem(state.SETTINGS, "brave_api_key", "")
    monkeypatch.setattr(websearch, "DDG_RETRY_PAUSE", 0)
    monkeypatch.setattr(websearch, "fetch_page_text", lambda url: "")
    counts.asked = []

    def answers(error=None):
        def ddg(query, **kw):
            counts.asked.append(query)
            if error and (not isinstance(error, tuple) or error[0] in query):
                raise error[1] if isinstance(error, tuple) else error
            return [{"title": "From outside", "url": "https://outside.org/x", "snippet": "Said by others"}]
        monkeypatch.setattr(websearch, "search_ddg", ddg)
    counts.answers = answers
    answers()
    return counts


def reads(results):
    """What the model reads, and what the page shows."""
    numbers, event = iter(range(1, 99)), {}
    lookup = lookups.WebSearch.__new__(lookups.WebSearch)
    lookup.reply = types.SimpleNamespace(number=lambda: next(numbers), policy=None)
    steps = lookup.read(results, event, 1)
    while True:
        try:
            next(steps)
        except StopIteration as e:
            return e.value[0], event


def test_searches_are_counted(searches):
    websearch.search_one("one")
    searches.answers(websearch.SearchBlocked("a check"))
    with pytest.raises(websearch.SearchBlocked):
        websearch.search_one("two")
    searches.answers(ValueError("no answer"))
    with pytest.raises(ValueError):
        websearch.search_one("three")
    assert searches.asked == ["one", "two", "two", "three"]        # after a check it is asked once more, and that is one search
    assert searches.days("duckduckgo") == {"answered": 1, "refused": 1, "failed": 1} and not any(searches.days("brave").values())
    with searches._open() as db, db:
        db.execute("UPDATE searches SET day=day-7 WHERE outcome='refused'")
        db.execute("UPDATE searches SET day=day-40 WHERE outcome='failed'")
    assert searches.days("duckduckgo") == {"answered": 1, "refused": 0, "failed": 0} and searches.days("duckduckgo", 8)["refused"] == 1
    searches.add("duckduckgo", "answered")
    with searches._open() as db:
        rows = db.execute("SELECT * FROM searches").fetchall()
    assert len(rows) == 2 and "one" not in str(rows)       # a month is kept, without what was searched


def test_brave_and_what_takes_its_place(searches, monkeypatch):
    monkeypatch.setitem(state.SETTINGS, "brave_api_key", "a key")
    monkeypatch.setattr(websearch, "search_brave", lambda *a, **kw: [{"title": "B", "url": "https://b.org/", "snippet": ""}])
    assert websearch.search_one("one")[0]["source"] == "brave"

    def broken(*a, **kw):
        raise ValueError("a wrong key")
    monkeypatch.setattr(websearch, "search_brave", broken)
    assert websearch.search_one("two")[0]["source"] == "duckduckgo"
    assert searches.days("brave") == {"answered": 1, "refused": 0, "failed": 1} and searches.days("duckduckgo")["answered"] == 1


def test_a_busy_or_missing_database_costs_no_search(tmp_path, monkeypatch):
    counts = SearchCounts(str(tmp_path / "nowhere" / "stats.db"))
    counts.count("duckduckgo", "answered")
    [t.join(9) for t in threading.enumerate() if t.name == "search-count"]
    assert counts.days("duckduckgo") == {"answered": 0, "refused": 0, "failed": 0}


@pytest.mark.parametrize("error,said", [(websearch.SearchBlocked("a check"), "DuckDuckGo turned this search away"), (ValueError("x"), "couldn't be asked")])
def test_the_answer_says_when_one_of_two_searches_is_missing(searches, error, said):
    two = [{"q": q, "plain": q} for q in ("the weather on Mars", "price of a valve")]
    content, event = reads(websearch.web_search(two))
    assert "Said by others" in content and "Note:" not in content and not event
    searches.answers(("valve", error))
    content, event = reads(websearch.web_search(two))
    assert "Said by others" in content and said in content and "incomplete" in content and event["note"].startswith("One of the searches is missing: ")
    searches.answers(error)
    with pytest.raises(type(error)):
        websearch.web_search(two)


def test_a_dated_search_that_finds_nothing_is_tried_without_the_date(searches, monkeypatch):
    asked = []
    monkeypatch.setattr(websearch, "search_one", lambda q: asked.append(q) or ([] if "2026" in q else [{"title": "T", "url": "https://a.org/", "snippet": "s"}]))
    assert len(websearch.web_search([{"q": "news December 2026", "plain": "news"}])) == 1 and asked == ["news December 2026", "news"]


def test_the_self_check_tells_an_admin(searches):
    def check():
        return selfcheck.check_web_search(searches)
    assert check() is None and selfcheck.check_web_search(None) is None
    for outcome in ("answered", "refused", "refused"):
        searches.add("duckduckgo", outcome)
    assert check()["status"] == "ok" and "answered 1 of 3" in check()["detail"]        # too few to say
    searches.add("duckduckgo", "refused")
    assert check()["status"] == "warn" and "prove that it is a human" in check()["detail"] and "Brave" in check()["fix"]
    for _ in range(9):
        searches.add("duckduckgo", "failed")
    assert check()["status"] == "warn" and "couldn't be reached" in check()["detail"]


def test_the_index_of_older_builds_goes(tmp_path):
    """Its files and its settings, and nothing else that lies there."""
    for name, more in (("a", None), ("b", "notes.txt")):
        folder = tmp_path / name / "search"
        folder.mkdir(parents=True)
        for file in filter(None, ("index.db", "index.db-wal", "index.db-shm", "crawler.lock", more)):
            (folder / file).write_text("x")
        s = Server(tmp_path / name, ["--model", "echo"], config={"web_index": {"wide": True}, "brave_api_key": "k"})
        try:
            settings = s.get("/api/settings").json()
            assert settings["search_provider"] == "brave" and settings["searches_week"] == {"answered": 0, "refused": 0, "failed": 0}
            assert s.get("/api/search").status_code == 404
            config = json.loads(s.config.read_text())
            assert "web_index" not in config and config["brave_api_key"] == "k"
        finally:
            s.stop()
        assert [f.name for f in folder.iterdir()] == ["notes.txt"] if more else not folder.exists()
