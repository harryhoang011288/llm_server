"""The Knowledge page: watched folders, sharing with members, links to replaced files, and what is left out."""
import os
import sqlite3
import time

import pytest

from conftest import set_password
from llmserver import folders
from llmserver.api_requests import allowed_collections
from llmserver.knowledge import KnowledgeBase
from llmserver import state


@pytest.fixture
def kb(tmp_path):
    kb = KnowledgeBase(tmp_path / "kb", None)
    kb.create_collection("Work")
    yield kb
    kb.db.close()


def put(path, text, age=60):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (time.time() - age, time.time() - age))


def look(kb, folder):
    if "Work" not in kb.folders():
        kb.change_collection("Work", folder=str(folder))
    result = folders.check(kb, "Work", kb.folders()["Work"])
    kb.queue.join()
    return result


def names(kb):
    return sorted(d["name"] for d in kb.docs())


def test_a_collection_follows_a_folder(kb, tmp_path):
    folder = tmp_path / "Hồ sơ"
    put(folder / "Giá.txt", "Giá bán là 5 đồng.")
    put(folder / "2026" / "Hợp đồng.md", "Thời hạn thuê là hai năm.")
    for name in ("~$Giá.docx", ".hidden.txt", ".git/config.txt", "desktop.ini", "phim.avi", "empty.txt"):
        put(folder / name, "" if name == "empty.txt" else "x")
    kb.add_file("Work", "By hand.txt", b"This one was uploaded in the page.")
    kb.change_collection("Work", folder=str(folder))
    assert kb.folders() == {"Work": os.path.realpath(folder)}
    state = look(kb, folder)
    assert names(kb) == ["2026 - Hợp đồng.md", "By hand.txt", "Giá.txt"]
    assert (state["files"], state["skipped"], state["skipped_names"], state["problem"]) == (2, 2, ["empty.txt", "phim.avi"], None)
    assert "hai năm" in kb.search("thời hạn thuê")[0]["text"]
    # Only what changed is read again, and not while it may still be written.
    before = {d["name"]: d["id"] for d in kb.docs()}
    put(folder / "Giá.txt", "Giá bán là 6 đồng.", age=0)
    look(kb, folder)
    assert "5 đồng" in kb.search("giá bán")[0]["text"]
    put(folder / "Giá.txt", "Giá bán là 6 đồng.", age=30)
    look(kb, folder)
    assert "6 đồng" in kb.search("giá bán")[0]["text"]
    assert {d["name"]: d["id"] for d in kb.docs()}["2026 - Hợp đồng.md"] == before["2026 - Hợp đồng.md"]
    # A deleted document stays away until its file changes. A deleted file takes its document along.
    kb.delete_doc(before["2026 - Hợp đồng.md"])
    look(kb, folder)
    assert names(kb) == ["By hand.txt", "Giá.txt"]
    (folder / "Giá.txt").unlink()
    look(kb, folder)
    assert names(kb) == ["By hand.txt"]
    kb.change_collection("Work", folder=None)
    assert not kb.folders() and not kb.watched("Work") and names(kb) == ["By hand.txt"]


def test_a_file_that_is_there_already_is_not_read_again(kb, tmp_path):
    folder = tmp_path / "docs"
    put(folder / "a.txt", "The same words as before.")
    did = kb.add_file("Work", "a.txt", (folder / "a.txt").read_bytes())
    kb.queue.join()
    look(kb, folder)
    put(folder / "a.txt", "The same words as before.", age=30)   # saved again without a change
    look(kb, folder)
    assert [d["id"] for d in kb.docs()] == [did] and kb.watched("Work")
    put(folder / "a.txt", "Other words than before..", age=20)
    look(kb, folder)
    assert "Other" in kb.search("words")[0]["text"] and len(kb.docs()) == 1


def test_a_folder_that_is_away_takes_nothing_out(kb, tmp_path):
    folder = tmp_path / "drive"
    put(folder / "a.txt", "The first file of the drive.")
    put(folder / "b" / "b.txt", "The second file of the drive.")
    look(kb, folder)
    folder.rename(tmp_path / "away")
    assert "can't be reached" in look(kb, folder)["problem"] and len(kb.docs()) == 2
    folder.mkdir()   # the place where the drive would be
    assert "empty now" in look(kb, folder)["problem"] and len(kb.docs()) == 2
    folder.rmdir()
    (tmp_path / "away").rename(folder)
    if os.name == "posix" and os.geteuid():
        (folder / "b").chmod(0)
        assert "Can't read" in look(kb, folder)["problem"] and len(kb.docs()) == 2
        (folder / "b").chmod(0o755)
    assert look(kb, folder)["problem"] is None and len(kb.docs()) == 2


def test_another_folder_chosen_during_a_look(kb, tmp_path):
    for name in ("old", "new"):
        put(tmp_path / name / f"{name}.txt", f"The file of the {name} folder.")
    kb.change_collection("Work", folder=str(tmp_path / "new"))
    folders.check(kb, "Work", str(tmp_path / "old"))   # still under way
    assert not kb.watched("Work")
    look(kb, tmp_path / "new")
    assert names(kb) == ["new.txt", "old.txt"] and list(kb.watched("Work")) == ["new.txt"]


def test_folders_that_cannot_be_followed(kb, tmp_path):
    for folder in ("notes", str(tmp_path / "missing"), str(tmp_path), str(tmp_path / "kb" / "files")):
        with pytest.raises(ValueError, match="no such folder|its own files"):
            kb.change_collection("Work", folder=folder)
    with pytest.raises(ValueError, match="Unknown collection"):
        kb.change_collection("Nothing", shared=True)


def test_links_lead_to_the_current_version(kb):
    old = kb.add_file("Work", "Plan.txt", b"The plan of this year is short.")
    kb.queue.join()
    new = kb.add_file("Work", "Plan.txt", b"The plan of next year is long.")
    kb.queue.join()
    assert new != old and kb.find_doc(old) == kb.find_doc(new) and kb.find_doc(old)[:2] == ("Plan.txt", "Work")
    with open(kb.doc_file(old)[0], "rb") as f:
        assert b"next year" in f.read()
    kb.delete_doc(new)
    with pytest.raises(ValueError):
        kb.find_doc(old)
    last = kb.add_file("Work", "Plan.txt", b"The plan was uploaded again.")
    kb.queue.join()
    assert kb.find_doc(old) == kb.find_doc(new) == kb.find_doc(last)
    kb.delete_collection("Work")
    assert not kb.db.execute("SELECT COUNT(*) FROM former_docs").fetchone()[0]


def test_rows_that_are_left_out_are_named(kb, monkeypatch):
    from test_library import sheet
    data = sheet(["Mã", "Giá"], *([f"SP{n}", n] for n in range(5100)))
    kb.add_file("Work", "Dài.xlsx", data)
    kb.add_file("Work", "Ngắn.xlsx", sheet(["Mã", "Giá"], ["SP1", 5]))
    kb.queue.join()
    notes = {d["name"]: d["note"] for d in kb.docs()}
    assert notes["Dài.xlsx"].startswith("Only the first 5,000 rows of the sheet “Sheet”") and notes["Ngắn.xlsx"] is None


def test_members_see_what_is_shared(kb, monkeypatch):
    monkeypatch.setattr(state, "KB", kb)
    member = {"role": "member", "limits": {"docs": True, "collections": None}}
    with kb.lock, kb.db as db:
        db.execute("INSERT INTO collections VALUES ('Before', 0)")   # made by an older version: everybody could see it
    assert allowed_collections(member) == ["Before"] and allowed_collections({"role": "admin"}) == ["Before", "Work"]
    kb.change_collection("Work", shared=True)
    assert allowed_collections(member) == ["Before", "Work"]
    kb.change_collection("Work", shared=False)
    assert allowed_collections({**member, "limits": {"docs": True, "collections": ["Work"]}}) == ["Work"]   # picked for them
    kb.delete_collection("Work")
    kb.create_collection("Work", shared=True)
    assert allowed_collections(member) == ["Before", "Work"]


def test_an_older_version_still_works_on_the_data(kb):
    """After an undone update. It names two columns when it adds a collection."""
    path = os.path.join(kb.dir, "knowledge.db")
    db = sqlite3.connect(path)
    db.execute("INSERT INTO collections VALUES (?, ?)", ("Old", 1.0))
    db.execute("INSERT INTO docs (id, collection, name, path, size, added, status) VALUES ('x', 'Old', 'a.txt', '', 1, 1, 'queued')")
    db.execute("DELETE FROM docs WHERE id = 'x'")
    db.commit()
    db.close()


def test_through_the_server(make_server, tmp_path):
    s = make_server("--model", "echo")
    folder = tmp_path / "Shared files"
    put(folder / "Hours.txt", "The shop opens at nine.")
    s.post("/api/kb/collections", json={"name": "Work"}).raise_for_status()
    set_password(s, "a-long-password")
    s.post("/api/users", json={"username": "ana", "password": "another-password", "role": "member"}).raise_for_status()
    admin, ana = (s.login(name, word) for name, word in (("admin", "a-long-password"), ("ana", "another-password")))
    assert ana.get("/api/kb").json()["collections"] == []
    # Signed in from elsewhere, an admin may share a collection, but not have the server read a folder.
    path = "/api/kb/collections/Work"
    assert admin.patch(path, json={"shared": True}).status_code == 200
    assert admin.patch(path, json={"folder": str(folder)}).status_code == 403 and not admin.get("/api/kb").json()["can_watch"]
    assert ana.patch(path, json={"shared": False}).status_code == 403
    for bad in ({"shared": "yes"}, {"folder": 5}, {"folder": "relative"}):
        assert s.client.patch(path, json=bad).status_code == 400, bad
    assert s.client.patch("/api/kb/collections/None", json={"shared": True}).status_code == 400
    assert s.client.patch(path, json={"folder": str(folder)}).status_code == 200
    end = time.time() + 20
    while time.time() < end and not [d for d in s.get("/api/kb").json()["docs"] if d["status"] == "ready"]:
        time.sleep(.1)
    mine, theirs = s.get("/api/kb").json(), ana.get("/api/kb").json()
    assert mine["can_watch"] and mine["collections"][0]["folder"]["path"] == os.path.realpath(folder) and mine["collections"][0]["folder"]["files"] == 1
    assert theirs["docs"][0]["name"] == "Hours.txt" and theirs["collections"][0]["folder"] is None
    log = [(e["action"], e["about"]) for e in s.get("/api/users/log").json()["entries"]]
    assert any("shared with members" in str(about) for _, about in log) and any("follows " in str(about) for _, about in log)
