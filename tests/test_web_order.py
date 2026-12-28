"""The pages of the own index in the order of what they are about, with the knowledge base's embedding model."""
import time

import pytest
from test_web_index import index, own, put  # noqa: F401
from test_web_parts import meaning

from llmserver import web_parts, websearch

QUESTION = "why does the old bridge in Hue shake"
WORDS = "The old bridge in Hue is on many postcards. People say the old bridge in Hue does shake hands with history. "
ANSWER = "Heavy lorries set the old bridge in Hue swinging, so it does shake. "


@pytest.fixture
def bridges(own):  # noqa: F811
    """Eight pages that share the question's words, and one that says it: it comes last by its words."""
    for n in range(8):
        put(own.index, f"https://w{n}.org/", f"Why the old bridge in Hue, number {n}", WORDS * 6 + f"Postcard {n}.")
    put(own.index, "https://answer.org/", "Traffic and vibrations", "Engineers have measured it. " * 9 + ANSWER * 2)
    assert "https://answer.org/" not in [r["url"] for r in own.find(QUESTION, 6).results]
    return own


def test_a_page_that_says_it_comes_up(bridges, monkeypatch):
    found = bridges.find(QUESTION, 6)._replace(enough=False)
    assert bridges.in_order(QUESTION, found) == found.results       # no embedding model
    calls = []
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries", calls=calls))
    ordered = bridges.in_order(QUESTION, found)
    assert ordered[0]["url"] == "https://answer.org/" and len(ordered) == 6 and [r["url"] for r in ordered[1:]] == [r["url"] for r in found.results[:5]]
    assert calls[0][0] == [QUESTION] and all(len(t) < 800 for _, texts in calls for t in texts)       # the best part of each page, not all of it
    monkeypatch.setitem(websearch.shared.SETTINGS, "search_backup", False)
    assert "https://answer.org/" in [r["url"] for r in websearch.web_search(QUESTION)[:2]] and bridges.asked == []


def test_the_page_that_is_trusted_stays_the_first(bridges, monkeypatch):
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries"))
    found = bridges.find(QUESTION, 6)
    ordered = bridges.in_order(QUESTION, found._replace(enough=True))
    assert [r["url"] for r in ordered[:2]] == [found.results[0]["url"], "https://answer.org/"] and len(ordered) == 6


def test_it_does_not_decide_whether_the_index_is_enough(bridges, monkeypatch):
    before = bridges.find(QUESTION, 6)
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries"))
    assert bridges.find(QUESTION, 6) == before


def test_words_decide_when_the_model_is_slow_or_fails(bridges, monkeypatch):
    found = bridges.find(QUESTION, 6)
    monkeypatch.setattr(web_parts, "LONGEST", .2)
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries", seconds=1))
    began = time.monotonic()
    assert bridges.in_order(QUESTION, found) == found.results and time.monotonic() - began < .8

    def broken(questions, texts):
        raise ValueError("gone")
    monkeypatch.setattr(web_parts, "model", lambda: broken)
    assert bridges.in_order(QUESTION, found) == found.results


@pytest.mark.parametrize("question,recent", [("latest old bridge in Hue", False), ("old bridge in Hue", True), ("old bridge in Hue 2019", False)])
def test_dates_and_versions_decide_themselves(bridges, monkeypatch, question, recent):
    calls = []
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries", calls=calls))
    found = bridges.find(question, 6, recent)
    assert bridges.in_order(question, found) == found.results and not calls


def test_it_is_not_asked_when_the_backup_answers(bridges, monkeypatch):
    calls = []
    monkeypatch.setattr(web_parts, "model", lambda: meaning("Heavy lorries", calls=calls))
    monkeypatch.setattr(web_parts, "choose", lambda questions, pages, room, embed: {})
    assert websearch.web_search("how much does the old bridge in Hue cost")[0]["source"] == "duckduckgo" and not calls
