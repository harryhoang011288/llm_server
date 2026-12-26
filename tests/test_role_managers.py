"""Roles that manage documents or members for the admin: what they can do, and every way to reach for more."""
import json
import sqlite3
import time

import pytest

from conftest import FAKE_ENGINE, set_password
from llmserver import roles
from llmserver.accounts import Accounts, verify_password
from test_roles import NARROW, older
from test_search_models_kb import wait_indexed


@pytest.fixture
def accounts(tmp_path):
    db = Accounts(str(tmp_path / "accounts.db"))
    yield db
    db.close()


@pytest.fixture
def shop(accounts):
    """Staff and Guests, which Leads manage, and an Auditors role that they don't."""
    ids = {name: accounts.save_role(None, name)["id"] for name in ("Staff", "Guests", "Auditors")}
    ids["Leads"] = accounts.save_role(None, "Leads", manages={"members": [ids["Staff"], ids["Guests"]]})["id"]
    people = {name: accounts.create(name, name + "-password-1", role_id=ids.get(role))["id"] for name, role in
              (("lead", "Leads"), ("lead2", "Leads"), ("staff", "Staff"), ("guest", "Guests"), ("auditor", "Auditors"), ("own", None))}
    return accounts, ids, {**people, "admin": accounts.admin()["id"]}


# ---- the rules, without a server
def test_what_a_role_manages(accounts):
    nothing = {"documents": [], "members": []}
    staff = accounts.save_role(None, "Staff")
    assert staff["manages"] == nothing
    lead = accounts.save_role(None, "Leads", manages={"members": [staff["id"], staff["id"]], "documents": ["HR"]})
    ann = accounts.create("ann", "ann-password-1", role_id=lead["id"])
    assert lead["manages"] == ann["manages"] == Accounts.public(ann)["manages"] == {"documents": ["HR"], "members": [staff["id"]]}
    assert accounts.admin()["manages"] == nothing                           # an admin needs none
    assert accounts.save_role(lead["id"], name="Team leads", limits={"web": False})["manages"] == lead["manages"]   # left out: as it was
    assert accounts.save_role(lead["id"], manages={"documents": []})["manages"] == {"documents": [], "members": [staff["id"]]}
    assert accounts.get(ann["id"])["manages"] == {"documents": [], "members": [staff["id"]]}


@pytest.mark.parametrize("leave", [
    lambda db, uid, rid: db.update(uid, role_id=None), lambda db, uid, rid: db.delete_role(rid),
    lambda db, uid, rid: (db.update(uid, role="admin"), db.update(uid, role="member"))])
def test_managing_ends_with_the_role(accounts, leave):
    """The limits stay as the account's own, but what the role managed doesn't."""
    staff = accounts.save_role(None, "Staff")["id"]
    lead = accounts.save_role(None, "Leads", {"web": False}, {"members": [staff], "documents": ["HR"]})["id"]
    uid = accounts.create("ann", "ann-password-1", role_id=lead)["id"]
    leave(accounts, uid, lead)
    left = accounts.get(uid)
    assert left["manages"] == {"documents": [], "members": []} and not left["limits"]["web"] and left["role_id"] is None


@pytest.mark.parametrize("manages", [[], "all", 5, {"users": []}, {"members": "all"}, {"members": None}, {"members": [1]},
                                     {"documents": {}}, {"documents": [["HR"]]}, {"documents": ["\ud83d"]}, {"members": ["nobody"]}])
def test_refuses_what_it_does_not_understand(accounts, manages):
    role = accounts.save_role(None, "Leads")
    for rid, name in ((role["id"], None), (None, "Other")):
        with pytest.raises(ValueError):
            accounts.save_role(rid, name, None, manages)
    assert accounts.all_roles() == [role]


def test_nobody_manages_who_manages_members(shop):
    """Otherwise somebody could give another account, or a new one of their own, what they have themselves."""
    db, ids, _ = shop
    for rid, name, members in ((ids["Leads"], None, [ids["Leads"]]), (ids["Auditors"], None, [ids["Leads"]]),
                               (ids["Auditors"], None, [ids["Auditors"]]), (None, "New", [ids["Leads"]])):
        with pytest.raises(ValueError, match="only an admin can give it"):
            db.save_role(rid, name, manages={"members": members})
    # A role that starts to manage members leaves the lists, and so does one that is deleted.
    db.save_role(ids["Staff"], manages={"members": [ids["Auditors"]]})
    manages = lambda: next(r for r in db.all_roles() if r["id"] == ids["Leads"])["manages"]["members"]
    assert manages() == [ids["Guests"]]
    db.delete_role(ids["Guests"])
    assert manages() == []


def test_who_manages_documents_may_search_them(accounts):
    with pytest.raises(ValueError, match="also search them"):
        accounts.save_role(None, "Librarian", {"docs": False}, {"documents": ["HR"]})
    role = accounts.save_role(None, "Librarian", manages={"documents": ["HR", "Work"]})
    with pytest.raises(ValueError, match="also search them"):
        accounts.save_role(role["id"], limits={"docs": False})
    accounts.forget_collection("HR")                                    # deleted: a new one with its name is another one
    assert accounts.all_roles()[0]["manages"]["documents"] == ["Work"]


def changes(db, by, uid, ids):
    """Every change that a member who manages others could try on an account."""
    yield lambda: db.update(uid, by, username="hacked")
    yield lambda: db.update(uid, by, disabled=True)
    yield lambda: db.update(uid, by, role_id=ids["Staff"])
    yield lambda: db.set_password(uid, "a-new-password-1", by)
    yield lambda: db.set_second_step(uid, None, by=by)


@pytest.mark.parametrize("target", ["admin", "own", "auditor", "lead", "lead2", "nobody"])
def test_out_of_reach(shop, target):
    """Admins, members with limits of their own, other roles, themselves and each other."""
    db, ids, people = shop
    uid = people.get(target, "nobody")
    before = db.db.execute("SELECT * FROM users ORDER BY id").fetchall()
    for change in changes(db, people["lead"], uid, ids):
        with pytest.raises(PermissionError):
            change()
    assert db.db.execute("SELECT * FROM users ORDER BY id").fetchall() == before


def test_in_reach(shop):
    db, ids, people = shop
    db.set_second_step(people["guest"], {"secret": "x", "recovery": []})
    for change in changes(db, people["lead"], people["guest"], ids):
        change()
    guest = db.get(people["guest"])
    assert (guest["username"], guest["disabled"], guest["role_id"], guest["second_step"]) == ("hacked", True, ids["Staff"], False)
    # Whoever set the password knows it, so it is good for one sign-in: then the member chooses their own.
    assert guest["must_change"] and verify_password("a-new-password-1", guest["pw_hash"])
    db.set_password(guest["id"], "my-own-password-1")
    assert not db.get(guest["id"])["must_change"]


@pytest.mark.parametrize("role", ["Leads", "Auditors", None, "nobody", ["Staff"], {}, 5])
def test_only_the_picked_roles_can_be_given(shop, role):
    db, ids, people = shop
    role_id = ids.get(role, role) if isinstance(role, str) else role
    with pytest.raises(PermissionError):
        db.create("eve", "eve-password-1", role_id=role_id, by=people["lead"])
    with pytest.raises(PermissionError):
        db.update(people["guest"], people["lead"], role_id=role_id)
    assert db.by_name("eve") is None and db.get(people["guest"])["role_id"] == ids["Guests"]


@pytest.mark.parametrize("lose", [
    lambda db, ids, people: db.update(people["lead"], role_id=ids["Staff"]), lambda db, ids, people: db.update(people["lead"], disabled=True),
    lambda db, ids, people: db.delete(people["lead"]), lambda db, ids, people: db.delete_role(ids["Leads"]),
    lambda db, ids, people: db.save_role(ids["Leads"], manages={"members": []}),
    lambda db, ids, people: db.update(people["guest"], role="admin"), lambda db, ids, people: db.update(people["guest"], role_id=None)])
@pytest.mark.parametrize("n", range(5))
def test_asked_again_at_the_write(shop, lose, n):
    """The request was let in, and then an admin was quicker."""
    db, ids, people = shop
    change = list(changes(db, people["lead"], people["guest"], ids))[n]
    lose(db, ids, people)
    before = db.get(people["guest"])
    with pytest.raises(PermissionError):
        change()
    assert db.get(people["guest"]) == before


def test_starters_can_be_saved(accounts):
    for s in roles.STARTERS:
        made = accounts.save_role(None, **s)
        assert made["limits"] == s["limits"] and made["manages"] == roles.MANAGES and not made["limits"]["database"]
    assert [r["name"] for r in accounts.all_roles()] == ["Guest", "Staff"]


def test_update_and_rollback(tmp_path):
    """From the version that had roles without this, and back to it. Its own statements, as that version wrote them."""
    path = str(tmp_path / "accounts.db")
    first = Accounts(path)
    role = first.save_role(None, "Sales", NARROW)
    ann = first.create("ann", "ann-password-1", role_id=role["id"])
    first.close()
    old = sqlite3.connect(path)
    old.execute("ALTER TABLE roles DROP COLUMN manages")
    old.commit()
    old.close()
    new = Accounts(path)
    assert new.get(ann["id"]) == ann and new.all_roles() == [{**role, "members": 1}]
    lead = new.save_role(None, "Leads", manages={"members": [role["id"]]})
    boss = new.create("boss", "boss-password-1", role_id=lead["id"])
    new.close()

    old = sqlite3.connect(path)             # the older version changes both roles and adds one
    save = """INSERT INTO roles (id, name, limits, created) VALUES (?, ?, ?, ?)
              ON CONFLICT(id) DO UPDATE SET name = excluded.name, limits = excluded.limits"""
    for rid, name in ((role["id"], "Sales 2"), (lead["id"], "Leads 2"), ("abc", "Added")):
        old.execute(save, (rid, name, json.dumps(NARROW), time.time()))
        old.execute("UPDATE users SET limits = ? WHERE role_id = ?", (json.dumps(NARROW), rid))
    old.commit()
    old.close()
    again = Accounts(path)
    assert {r["name"]: r["manages"]["members"] for r in again.all_roles()} == {"Sales 2": [], "Leads 2": [role["id"]], "Added": []}
    assert again.get(boss["id"])["manages"]["members"] == [role["id"]]
    again.close()
    older(path)                             # the one before, without any roles
    last = Accounts(path)
    assert last.get(boss["id"])["manages"] == roles.MANAGES and last.get(boss["id"])["limits"] == NARROW
    last.close()


# ---- on a running server
class House:
    """A server with two collections and the roles Staff, Leads (manages Staff) and Librarian (manages Company)."""

    def __init__(self, s):
        self.s = s
        set_password(s, "admin-password-1")
        self.docs = {}
        for name in ("Company", "Private"):
            s.post("/api/kb/collections", json={"name": name}).raise_for_status()
            self.docs[name] = s.post("/api/kb/upload", data={"collection": name},
                                     files={"files": (name + ".txt", f"The {name} policy.".encode())}).raise_for_status().json()["added"][0]
        wait_indexed(s)
        self.roles, self.uids, self.pages, self.keys = {}, {}, {}, {}
        self.role("Staff")
        self.role("Leads", members=[self.roles["Staff"]])
        self.role("Librarian", documents=["Company"])
        for name, role in (("staff", "Staff"), ("lead", "Leads"), ("lib", "Librarian")):
            self.uids[name] = s.post("/api/users", json={"username": name, "password": name + "-password-1",
                                                         "role_id": self.roles[role]}).raise_for_status().json()["id"]
            self.pages[name] = s.login(name, name + "-password-1")
            key = s.post("/api/keys", json={"name": name, "user": self.uids[name]}).raise_for_status().json()["key"]
            self.keys[name] = s.remote(headers={"Authorization": "Bearer " + key})

    def role(self, name, **manages):
        self.roles[name] = self.s.post("/api/roles", json={"name": name, "manages": manages}).raise_for_status().json()["id"]

    def state(self):
        users = self.s.get("/api/users").json()
        docs = [{k: d[k] for k in ("id", "name", "collection", "size")} for d in self.s.get("/api/kb").json()["docs"]]
        return [{**u, "usage_today": 0} for u in users["users"]], users["roles"], docs, self.s.get("/api/keys").json()["keys"]

    def log(self):
        return [(e["username"], e["action"], e["about"]) for e in self.s.get("/api/users/log").json()["entries"]]


@pytest.fixture
def house(make_server):
    return House(make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--embed-model", "echo"))


def upload(client, collection, name="new.txt", prefix="/api"):
    return client.post(prefix + "/kb/upload", data={"collection": collection}, files={"files": (name, b"New text.")})


def test_a_document_manager(house):
    s, lib = house.s, house.pages["lib"]
    seen = lib.get("/app/v1/kb").json()
    assert [(c["name"], c["can_add"]) for c in seen["collections"]] == [("Company", True)]      # not shared, but theirs to look after
    assert (seen["can_edit"], seen["can_watch"]) == (False, False)
    added = upload(lib, "Company", prefix="/app/v1").raise_for_status().json()["added"][0]
    wait_indexed(s)
    assert lib.post("/v1/kb/search", json={"query": "New text"}).json()["results"]
    lib.post(f"/api/kb/docs/{added}/reindex").raise_for_status()
    wait_indexed(s)
    lib.delete(f"/api/kb/docs/{added}").raise_for_status()
    assert house.log()[:3] == [("lib", "Deleted a document", "new.txt"), ("lib", "Read a document again", "new.txt"),
                               ("lib", "Added documents", "Company: new.txt")]
    # Shared with everyone is still not theirs to change.
    s.client.patch("/api/kb/collections/Private", json={"shared": True}).raise_for_status()
    assert [(c["name"], c["can_add"]) for c in lib.get("/api/kb").json()["collections"]] == [("Company", True), ("Private", False)]
    assert upload(lib, "Private").status_code == 403


def test_a_document_manager_reaches_for_more(house):
    s, mine, other = house.s, house.docs["Company"], house.docs["Private"]
    before = house.state()
    staff = house.uids["staff"]
    everything = [("DELETE", f"kb/docs/{other}", None), ("POST", f"kb/docs/{other}/reindex", None), ("DELETE", "kb/docs/nobody", None),
                  ("POST", "kb/collections", {"name": "Mine", "shared": True}), ("PATCH", "kb/collections/Company", {"shared": True}),
                  ("PATCH", "kb/collections/Company", {"folder": "/etc"}), ("DELETE", "kb/collections/Company", None),
                  ("GET", "users", None), ("PATCH", f"users/{staff}", {"password": "a-new-password-1"}), ("GET", "roles", None),
                  ("PATCH", f"roles/{house.roles['Librarian']}", {"manages": {"documents": ["Company", "Private"]}}),
                  ("GET", "settings", None), ("GET", "keys", None), ("GET", "backups", None), ("GET", "monitor", None)]
    for method, path, body in everything:
        for prefix in ("/api/", "/app/v1/"):
            assert house.pages["lib"].request(method, prefix + path, json=body).status_code in (403, 404), (method, prefix + path)
    for collection in ("Private", "private", "company", "Company ", "../Company", "", "nobody"):
        assert upload(house.pages["lib"], collection).status_code in (400, 403, 422), collection
    # An app with their key manages nothing, and neither do other members.
    for client in (house.keys["lib"], house.pages["staff"], house.pages["lead"], house.keys["staff"]):
        assert upload(client, "Company").status_code == 403
        assert client.delete(f"/api/kb/docs/{mine}").status_code == 403
        assert client.post(f"/api/kb/docs/{mine}/reindex").status_code == 403
        assert not any(c["can_add"] for c in client.get("/api/kb").json()["collections"])
    assert upload(s.remote(), "Company").status_code == 401
    assert house.state() == before


def test_a_member_manager(house):
    s, lead, staff = house.s, house.pages["lead"], house.uids["staff"]
    seen = lead.get("/app/v1/users").json()
    assert [u["username"] for u in seen["users"]] == ["staff"] and seen["roles"] == [{"id": house.roles["Staff"], "name": "Staff"}]
    assert seen.keys() == {"users", "roles"}                                # no tools, collections or defaults of the server
    made = lead.post("/api/users", json={"username": "new", "password": "new-password-1", "role_id": house.roles["Staff"]}).raise_for_status().json()
    assert (made["role"], made["role_name"], made["must_change"]) == ("member", "Staff", True)
    first = s.login("new", "new-password-1")
    assert first.get("/api/users").status_code == 403 and first.get("/api/chats").json()["password_change_required"]
    first.post("/api/me/password", json={"current": "new-password-1", "new": "my-own-password-1"}).raise_for_status()
    first = s.login("new", "my-own-password-1")
    assert first.get("/api/chats").is_success
    lead.patch(f"/api/users/{made['id']}", json={"username": "newer", "password": "again-password-1", "disabled": False}).raise_for_status()
    assert first.get("/api/chats").status_code == 401                       # signed out by the new password
    lead.patch(f"/api/users/{staff}", json={"disabled": True}).raise_for_status()
    assert house.pages["staff"].get("/api/me").status_code == 401
    assert [e for e in house.log() if e[0] == "lead"] == [
        ("lead", "Changed an account", "staff: disabled"), ("lead", "Changed an account", "new: now called newer, new password"),
        ("lead", "Added an account", "new (Staff)")]


def test_a_member_manager_reaches_for_more(house):
    s, uids, rids = house.s, house.uids, house.roles
    uids["admin"] = next(u["id"] for u in s.get("/api/users").json()["users"] if u["role"] == "admin")
    uids["own"] = s.post("/api/users", json={"username": "own", "password": "own-password-1"}).json()["id"]
    uids["lead2"] = s.post("/api/users", json={"username": "lead2", "password": "lead2-password-1", "role_id": rids["Leads"]}).json()["id"]
    before = house.state()
    new = {"username": "eve", "password": "eve-password-1"}
    attempts = [("POST", "users", {**new, **more}) for more in (
        {}, {"role_id": None}, {"role_id": rids["Leads"]}, {"role_id": rids["Librarian"]}, {"role": "admin"}, {"role_id": [rids["Staff"]]},
        {"role": "admin", "role_id": rids["Staff"]}, {"role_id": rids["Staff"], "limits": {}}, {"role_id": rids["Staff"], "must_change": False})]
    attempts += [("PATCH", f"users/{uids[who]}", body) for who in ("admin", "own", "lib", "lead", "lead2") for body in (
        {"password": "a-new-password-1"}, {"second_step": False}, {"disabled": True}, {"disabled": False}, {"username": "x1"}, {"role_id": rids["Staff"]})]
    attempts += [("PATCH", f"users/{uids['staff']}", body) for body in (
        {"role": "admin"}, {"role_id": None}, {"role_id": None, "limits": {}}, {"limits": {"tokens_per_day": None}}, {"role_id": rids["Leads"]},
        {"role_id": rids["Librarian"]}, {"role_id": rids["Staff"], "role": "admin"}, {"password": "a-new-password-1", "role": "admin"})]
    attempts += [("DELETE", f"users/{uids['staff']}", None), ("GET", "users/log", None), ("GET", "roles", None), ("POST", "roles", {"name": "Mine"}),
                 ("PATCH", f"roles/{rids['Staff']}", {"limits": {"tokens_per_day": None}}), ("DELETE", f"roles/{rids['Staff']}", None),
                 ("POST", "keys", {"name": "mine", "user": uids["admin"]}), ("GET", "keys", None), ("GET", "settings", None),
                 ("POST", "kb/collections", {"name": "Mine"}), ("DELETE", f"kb/docs/{house.docs['Company']}", None)]
    for method, path, body in attempts:
        for prefix in ("/api/", "/app/v1/"):
            assert house.pages["lead"].request(method, prefix + path, json=body).status_code in (400, 403, 404), (method, prefix + path, body)
    # An app with their key, and members whose role manages something else or nothing.
    for client in (house.keys["lead"], house.pages["lib"], house.pages["staff"]):
        assert client.get("/api/users").status_code == 403
        assert client.post("/api/users", json={**new, "role_id": rids["Staff"]}).status_code == 403
        assert client.patch(f"/api/users/{uids['staff']}", json={"password": "a-new-password-1"}).status_code == 403
    assert house.state() == before
    assert s.login("staff", "staff-password-1").get("/api/me").is_success


def test_managing_ends_at_once(house):
    """The admin takes it away while their page is open. Nobody signs in again."""
    s, lead, lib = house.s, house.pages["lead"], house.pages["lib"]
    s.client.patch(f"/api/roles/{house.roles['Leads']}", json={"manages": {"members": []}}).raise_for_status()
    assert house.log()[0] == ("admin", "Changed a role", "Leads: what it manages")
    assert lead.get("/api/users").status_code == 403
    assert lead.patch(f"/api/users/{house.uids['staff']}", json={"disabled": True}).status_code == 403
    assert lib.get("/api/me").json()["user"]["manages"]["documents"] == ["Company"]
    s.client.patch(f"/api/users/{house.uids['lib']}", json={"role_id": None}).raise_for_status()
    assert upload(lib, "Company").status_code == 403 and lib.get("/api/kb").json()["collections"] == []


def test_a_collection_with_the_name_of_a_deleted_one(house):
    s, lib = house.s, house.pages["lib"]
    s.client.delete("/api/kb/collections/Company").raise_for_status()
    s.post("/api/kb/collections", json={"name": "Company"}).raise_for_status()
    assert upload(lib, "Company").status_code == 403 and lib.get("/api/kb").json()["collections"] == []
    rid = house.roles["Librarian"]
    r = s.client.patch(f"/api/roles/{rid}", json={"manages": {"documents": ["Company", "Later"]}})
    assert r.status_code == 400 and "no collection called Later" in r.json()["detail"]
    s.client.patch(f"/api/roles/{rid}", json={"manages": {"documents": ["Company"]}}).raise_for_status()
    assert upload(lib, "Company").is_success
