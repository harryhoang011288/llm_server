"""When the search engine behind the own index turns this server away: it is counted, shown to admins, and the answer says so."""
import types

import pytest
from test_web_index import index, own, put  # noqa: F401

from llmserver import lookups, selfcheck, state, web_answers, websearch

RADIATOR = "To bleed a radiator, turn off the heating pump and open the valve slowly. "


@pytest.fixture
def at_once(own, monkeypatch):  # noqa: F811
    """Counting waits for nobody. Here the test waits for it."""
    monkeypatch.setattr(web_answers.OwnSearch, "count", lambda self, *said: self.index.count_search(*said))
    monkeypatch.setattr(websearch, "DDG_RETRY_PAUSE", 0)

    def answers(error):
        def ddg(query, **kw):
            own.asked.append(query)
            raise error
        monkeypatch.setattr(websearch, "search_ddg", ddg)
    own.fails = answers
    return own


def reads(results):
    """What the model reads, and what the page shows."""
    numbers, event = iter(range(1, 99)), {}
    reply = types.SimpleNamespace(number=lambda: next(numbers), policy=None)
    lookup = lookups.WebSearch.__new__(lookups.WebSearch)
    lookup.reply = reply
    steps = lookup.read(results, event, 1)
    while True:
        try:
            next(steps)
        except StopIteration as e:
            return e.value[0], event


def test_searches_are_counted(at_once):
    websearch.search_backup("one")
    at_once.fails(websearch.SearchBlocked("a check"))
    with pytest.raises(websearch.SearchBlocked):
        websearch.search_backup("two")
    at_once.fails(ValueError("no answer"))
    with pytest.raises(ValueError):
        websearch.search_backup("three")
    assert at_once.asked == ["one", "two", "two", "three"]        # after a check it is asked once more, and that is one search
    assert at_once.index.searches("duckduckgo") == {"answered": 1, "refused": 1, "failed": 1} and not any(at_once.index.searches("brave").values())
    with at_once.index.db:
        at_once.index.db.execute("UPDATE backup SET day=day-7 WHERE outcome='refused'")
        at_once.index.db.execute("UPDATE backup SET day=day-40 WHERE outcome='failed'")
    assert at_once.index.searches("duckduckgo") == {"answered": 1, "refused": 0, "failed": 0} and at_once.index.searches("duckduckgo", 8)["refused"] == 1
    at_once.index.count_search("duckduckgo", "answered")
    assert at_once.index.db.execute("SELECT COUNT(*) FROM backup").fetchone() == (2,)       # a month is kept
    assert "one" not in str(at_once.index.db.execute("SELECT * FROM backup").fetchall())


def test_brave_and_what_takes_its_place(at_once, monkeypatch):
    monkeypatch.setitem(state.SETTINGS, "brave_api_key", "a key")
    monkeypatch.setattr(websearch, "search_brave", lambda *a, **kw: [{"title": "B", "url": "https://b.org/", "snippet": ""}])
    assert websearch.search_backup("one")[0]["source"] == "brave"

    def broken(*a, **kw):
        raise ValueError("a wrong key")
    monkeypatch.setattr(websearch, "search_brave", broken)
    assert websearch.search_backup("two")[0]["source"] == "duckduckgo"
    assert at_once.index.searches("brave") == {"answered": 1, "refused": 0, "failed": 1} and at_once.index.searches("duckduckgo")["answered"] == 1


@pytest.mark.parametrize("error,said", [(websearch.SearchBlocked("a check"), "DuckDuckGo turned this search away"), (ValueError("x"), "couldn't be asked")])
@pytest.mark.parametrize("question", ["how much does it cost to bleed a radiator", "what year to bleed a radiator"])
def test_the_answer_says_that_the_backup_refused(at_once, error, said, question):
    put(at_once.index, "https://a.org/pump", "How to bleed a radiator", RADIATOR * 5)
    at_once.fails(error)
    content, event = reads(websearch.web_search(question))
    assert "open the valve" in content and said in content and "only from this server's own web index" in content and said in event["note"]


def test_the_answer_says_so_when_a_page_has_changed(at_once, monkeypatch):
    """The stored page was enough. The page as it is now isn't, so the backup is asked after all, and refuses."""
    put(at_once.index, "https://a.org/pump", "What it costs to bleed a radiator", "It costs $50 to bleed a radiator. " + RADIATOR * 5)
    assert at_once.find("how much does it cost to bleed a radiator", 6).enough
    monkeypatch.setattr(web_answers.OwnSearch, "text", lambda self, result, recent=False: RADIATOR * 5)
    at_once.fails(websearch.SearchBlocked("a check"))
    content, event = reads(websearch.web_search("how much does it cost to bleed a radiator"))
    assert at_once.asked and "open the valve" in content and "turned this search away" in event["note"]


def test_nothing_is_said_when_it_answered_or_was_not_needed(at_once):
    put(at_once.index, "https://a.org/pump", "How to bleed a radiator", RADIATOR * 5)
    for question in ("price of a radiator valve in Hue", "how to bleed a radiator"):
        content, event = reads(websearch.web_search(question))
        assert "Note:" not in content and not event
    at_once.fails(websearch.SearchBlocked("a check"))
    content, event = reads(websearch.web_search("how to bleed a radiator"))
    assert "open the valve" in content and not event


def test_one_of_two_searches_is_refused(at_once, monkeypatch):
    def ddg(query, **kw):
        if "valve" in query:
            raise websearch.SearchBlocked("a check")
        return [{"title": "From outside", "url": "https://outside.org/x", "snippet": "Said by others"}]
    monkeypatch.setattr(websearch, "search_ddg", ddg)
    got = websearch.web_search([{"q": q, "plain": q} for q in ("the weather on Mars", "price of a valve")])
    assert [r["source"] for r in got] == ["duckduckgo"] and "turned this search away" in got.missing
    content, event = reads(got)
    assert "Said by others" in content and "own web index" not in content and event["note"].startswith("One of the searches is missing: DuckDuckGo")


def test_the_self_check_tells_an_admin(at_once):
    check = lambda wanted=True: selfcheck.check_backup_search(at_once, wanted)      # noqa: E731
    assert check() is None and selfcheck.check_backup_search(None) is None
    for outcome in ("answered", "refused", "refused"):
        at_once.index.count_search("duckduckgo", outcome)
    assert check()["status"] == "ok" and "answered 1 of 3" in check()["detail"]        # too few to say
    at_once.index.count_search("duckduckgo", "refused")
    assert check()["status"] == "warn" and "prove that it is a human" in check()["detail"] and "Brave" in check()["fix"]
    assert "only your own web index answers" in check()["detail"] and check(False) is None
    at_once.index.set_sites([])
    assert "found nothing" in check()["detail"]
    for _ in range(9):
        at_once.index.count_search("duckduckgo", "failed")
    assert check()["status"] == "warn" and "couldn't be reached" in check()["detail"]
