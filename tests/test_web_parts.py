"""What the model reads of the pages that a search found: by words, and by meaning with an embedding model."""
import threading
import time

import pytest

from llmserver import state, web_parts, websearch
from llmserver.web_ranking import pieces

FILLER = "The committee met on several occasions and wrote down what was said by everybody there. "


def page(text, title="A page"):
    return {"title": title, "text": text}


def meaning(near, seconds=0, calls=None):
    """An embedding model for which the texts with `near` are close to every question."""
    def embed(questions, texts):
        if calls is not None:
            calls.append((questions, texts))
        time.sleep(seconds)
        return [[1, 0]] * len(questions) + [[1, 0] if near in t else [0, 1] for t in texts]
    return embed


def test_short_pages_are_kept_whole():
    assert web_parts.choose(["x"], {0: page("One."), 2: page("Two.")}, 100) == {0: "One.", 2: "Two."}


def test_the_best_pieces_of_all_pages():
    pages = {0: page(FILLER * 60 + "Nothing here."), 1: page(FILLER * 30 + "The bridge is 420 metres long and was opened in 1932. " + FILLER * 30), 3: page("The bridge. " + FILLER * 60)}
    chosen = web_parts.choose(["how long is the bridge metres"], pages, 1500)
    assert "420 metres" in chosen[1] and sum(map(len, chosen.values())) <= 1500 + 3 * len(chosen)
    assert list(chosen) == sorted(chosen) and chosen[1].startswith("…")      # its beginning is left out
    for i, text in chosen.items():
        assert all(part.strip(" …") in pages[i]["text"] for part in text.split(" … "))


def test_a_table_stays_together():
    table = "League table\nPos | Team | Points\n" + "".join(f"{i} | Club number {i} | {90 - i}\n" for i in range(1, 41))
    pages = {0: page(FILLER * 40 + "\n" + table + FILLER * 40), 1: page((FILLER * 4 + "The league is out. ") * 12)}
    near = meaning("Pos | Team")
    whole = web_parts.choose(["league table"], pages, 2500, near)[0]
    assert whole.count("Club number") == 40 and "Pos | Team" in whole
    # A question that wants no list also gets the best of other pages.
    assert web_parts.choose(["who leads the league"], pages, 2500, near)[0].count("Club number") < 40
    assert web_parts.rows(table[:400]) and not web_parts.rows(FILLER * 5) and not web_parts.rows("One line.")


@pytest.mark.parametrize("question, wanted", [("Premier League table", True), ("các tỉnh của Việt Nam", True), ("bảng giá điện", True), ("list of G20 countries", True),
                                             ("who wrote Hamlet", False), ("dân số Đà Nẵng", False)])
def test_which_questions_want_a_list(question, wanted):
    assert bool(web_parts._LIST.search(question)) is wanted


def test_meaning_finds_other_words():
    pages = {0: page("How tall is the tower? " + FILLER * 60), 1: page(FILLER * 40 + "It rises 324 metres above the ground. " + FILLER * 40)}
    question = ["how tall is the tower"]
    assert "324" not in str(web_parts.choose(question, pages, 900))
    calls = []
    assert "324 metres" in web_parts.choose(question, pages, 900, meaning("324", calls=calls))[1]
    assert calls[0][0] == question and not any(asked for asked, _ in calls[1:]) and all(t.startswith("A page\n") for _, texts in calls for t in texts)      # the question is read once


def test_two_questions_share_the_room():
    pages = {0: page("Hanoi has 8 million people. " * 100 + FILLER * 20), 1: page(FILLER * 30 + "Hue has 1 million people. " + FILLER * 30)}
    chosen = web_parts.choose(["people in Hanoi", "people in Hue"], pages, 1200)
    assert "Hanoi has 8" in chosen[0] and "Hue has 1" in chosen[1]


@pytest.mark.parametrize("embed,says", [(lambda q, t: 1 / 0, "ZeroDivisionError"), (lambda q, t: [], ""), (lambda q, t: [[0, 0]] * (len(q) + len(t)), "")])
def test_a_model_that_fails_changes_nothing(embed, says, capsys):
    pages = {0: page("The bridge. " + FILLER * 60), 1: page(FILLER * 30 + "The bridge is 420 metres long. " + FILLER * 30)}
    assert web_parts.choose(["bridge metres"], pages, 1000, embed) == web_parts.choose(["bridge metres"], pages, 1000)
    assert says in capsys.readouterr().out


def test_a_slow_model_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(web_parts, "LONGEST", .3)
    pages, held, start = {0: page("The bridge. " + FILLER * 60)}, threading.Event(), time.monotonic()
    assert "The bridge." in web_parts.choose(["bridge"], pages, 1000, lambda q, t: held.wait(20))[0]
    held.set()
    assert time.monotonic() - start < 5
    # One that is only slow has read the best pieces when the time is over.
    monkeypatch.setattr(web_parts, "SECONDS", .1)
    monkeypatch.setattr(web_parts, "AT_ONCE", 1)
    calls = []
    web_parts.choose(["bridge"], pages, 1000, meaning("x", .06, calls))
    assert 1 <= len(calls) < len(pieces(pages[0]["text"]))


def test_the_embedding_model_of_the_server(monkeypatch):
    class Embedder:
        name, status = "nomic-embed-text.gguf", "ok"

        def embed(self, texts):
            return texts
    base = type("KB", (), {"embedder": Embedder()})()
    monkeypatch.setattr(state, "KB", base)
    assert web_parts.model()(["q"], ["t"]) == ["search_query: q", "search_document: t"]
    base.embedder.status = "loading"
    assert web_parts.model() is None
    base.embedder = None
    assert web_parts.model() is None
    monkeypatch.setattr(state, "KB", None)
    assert web_parts.model() is None


def test_a_web_search_uses_it(monkeypatch):
    texts = {"https://a.org/": "Menu. " + FILLER * 60, "https://b.org/": FILLER * 40 + "It rises 324 metres above the ground. " + FILLER * 40}
    monkeypatch.setattr(state, "OWN_SEARCH", None)
    monkeypatch.setattr(websearch, "search_backup", lambda q: [{"title": u, "url": u, "snippet": "s", "source": "duckduckgo"} for u in texts])
    monkeypatch.setattr(websearch, "fetch_page_text", texts.get)
    monkeypatch.setattr(web_parts, "model", lambda: meaning("324"))
    found = websearch.web_search("how tall is the tower")
    assert "324 metres" in found[1]["text"] and sum(len(r.get("text", "")) for r in found) < websearch.PAGES_TEXT + 50
