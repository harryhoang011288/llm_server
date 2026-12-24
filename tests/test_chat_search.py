"""Searching saved chats reads the stored words of each message, never holds up other requests, and stays right."""
import json
import threading
import time

import pytest

from llmserver import chat_store
from llmserver.accounts import Accounts


@pytest.fixture
def accounts(tmp_path):
    db = Accounts(str(tmp_path / "accounts.db"))
    yield db
    db.close()


def said(*texts, **more):
    return {"messages": [{"role": "user", "text": t} for t in texts], "updated": 5, **more}


def found(accounts, q, uid="u", **more):
    return [c["id"] for c in accounts.list_chats(uid, q, **more)]


def indexed(accounts):
    return accounts.reader.execute("SELECT COUNT(*) FROM chat_indexed").fetchone()[0]


def test_words_follow_every_change(accounts):
    accounts.put_chat("u", "a", said("Con ngựa vằn", "second", title="Sở thú"))
    assert found(accounts, "NGỰA") == found(accounts, "sở thú") == found(accounts, "cond") == ["a"] and not found(accounts, "ngựa", "v")
    accounts.put_chat("u", "a", said("Con mèo", title="Nhà"))
    assert found(accounts, "mèo") == ["a"] and not found(accounts, "ngựa") and not found(accounts, "second") and not found(accounts, "thú")
    accounts.delete_chat("u", "a")
    assert not found(accounts, "mèo") and not accounts.reader.execute("SELECT 1 FROM chat_words").fetchall()


def test_a_turn_adds_words_without_reading_the_chat_again(accounts):
    accounts.put_chat("u", "a", said("first words", "more"))
    with accounts.db:
        accounts.db.execute("BEGIN IMMEDIATE")
        chat, prefix = chat_store.load(accounts.db, "u", "a", tail=0)
        chat_store.write(accounts.db, "u", "a", {**chat, "messages": [{"answer": "a zebra"}]}, prefix=prefix)
    assert found(accounts, "zebra") == found(accounts, "first words") == ["a"] and indexed(accounts) == 1


def test_pictures_and_field_names_are_not_words(accounts):
    accounts.put_chat("u", "a", {"messages": [{"text": "look", "images": ["data:image/png;base64,ZEBRAzebra"],
                                              "files": [{"name": "a.csv", "text": "ĐIỆN ÁP", "url": "zebra"}]}]})
    assert not found(accounts, "zebra") and not found(accounts, "images") and found(accounts, "điện áp") == ["a"]


def test_chats_of_an_older_version_are_found_before_and_after_they_are_prepared(accounts):
    accounts.put_chat("u", "new", said("nothing here"))
    old = [("one", said("a zebra", title="T1")), ("two", said("plain", title="Zebra crossing")), ("three", said("plain"))]
    with accounts.db:
        accounts.db.executemany("INSERT INTO chats VALUES (?,'u',?,9,?)", [(i, c.get("title", ""), json.dumps(c)) for i, c in old])
        accounts.db.executemany("INSERT INTO chat_meta(user_id,id) VALUES ('u',?)", [(i,) for i, _ in old])
        accounts.db.execute("INSERT INTO chats VALUES ('broken','u','x',9,'{not json')")
        accounts.db.execute("INSERT INTO chat_meta(user_id,id) VALUES ('u','broken')")
    assert sorted(found(accounts, "zebra")) == ["one", "two"] and indexed(accounts) == 1
    assert accounts.index_chats(seconds=0) == 3      # one at a time when there is no time
    while accounts.index_chats():
        pass
    assert sorted(found(accounts, "zebra")) == ["one", "two"] and indexed(accounts) == 5


def test_an_edit_by_an_older_version_is_noticed(accounts):
    """After going back to an older version and forward again, its changes must be found."""
    accounts.put_chat("u", "a", said("before"))
    with accounts.db:
        accounts.db.execute("UPDATE chats SET updated=6 WHERE id='a'")
        accounts.db.execute("UPDATE chat_messages SET data=? WHERE id='a'", (json.dumps({"role": "user", "text": "behind"}),))
    assert found(accounts, "behind") == ["a"] and not found(accounts, "before")
    # A new turn must not mark the old words as current.
    with accounts.db:
        accounts.db.execute("BEGIN IMMEDIATE")
        chat, prefix = chat_store.load(accounts.db, "u", "a", tail=0)
        chat_store.write(accounts.db, "u", "a", {**chat, "messages": [{"answer": "zebra"}]}, prefix=prefix)
    assert found(accounts, "behind") == found(accounts, "zebra") == ["a"] and not found(accounts, "before")
    assert accounts.index_chats() == 0 and found(accounts, "behind") == ["a"] and not found(accounts, "before")


def test_a_search_holds_nobody_up(accounts):
    """Every request checks the account first, on the main connection."""
    accounts.put_chat("u", "a", said("x"))
    started, go_on, seen = threading.Event(), threading.Event(), []

    def slow(text, needle):
        started.set()
        go_on.wait(10)
        return 1
    accounts.reader.create_function("instr", 2, slow)
    search = threading.Thread(target=lambda: seen.extend(found(accounts, "x")))
    search.start()
    try:
        assert started.wait(10)
        begin = time.perf_counter()
        assert accounts.admin() and accounts.chat_count("u") == 1 and accounts.get_chat("u", "a")
        assert time.perf_counter() - begin < 1 and not seen
    finally:
        go_on.set()
        search.join(10)
    assert seen == ["a"]


def test_half_an_emoji_can_be_saved_and_searched(accounts):
    accounts.put_chat("u", "a", said("smile \ud83d here", title="odd \udc00"))
    assert found(accounts, "smile") == found(accounts, "odd") == ["a"]


def test_the_server_prepares_older_chats_by_itself(make_server):
    s = make_server("--model", "echo")
    s.client.put("/api/chats/a", json=said("a zebra")).raise_for_status()
    assert [c["id"] for c in s.get("/api/chats?q=ZEBRA").json()["chats"]] == ["a"]
