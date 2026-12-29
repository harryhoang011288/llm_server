"""Named roles: access that an admin sets once for several members, at every way into the server."""
import asyncio
import json
import sqlite3
import threading
import time

import pytest

from conftest import FAKE_ENGINE, FAKES, set_password
from llmserver import roles
from llmserver.accounts import Accounts
from test_app_runs import frames
from test_office_mcp import connect
from test_search_models_kb import wait_indexed
from test_sql_server import GIVEN

NARROW = {"messages_per_day": 5, "tokens_per_day": 900, "chats_mb": 1, "web": False, "docs": False, "uploads": False,
          "thinking": False, "database": False, "collections": ["Company"], "tools": ["calculator"]}


@pytest.fixture
def accounts(tmp_path):
    db = Accounts(str(tmp_path / "accounts.db"))
    yield db
    db.close()


# ---- the rules, without a server
def test_everyone_in_a_role_has_its_limits(accounts):
    sales = accounts.save_role(None, " Kinh  doanh ", NARROW)
    assert sales["name"] == "Kinh doanh" and sales["limits"] == NARROW and sales["members"] == 0
    lan = accounts.create("lan", "lan-password-1", role_id=sales["id"])
    minh = accounts.create("minh", "minh-password-1")
    assert (lan["role"], lan["role_id"], lan["role_name"], lan["limits"]) == ("member", sales["id"], "Kinh doanh", NARROW)
    assert (minh["role_id"], minh["role_name"], minh["limits"]) == (None, None, roles.DEFAULT_LIMITS)
    assert accounts.update(minh["id"], role_id=sales["id"])["limits"] == NARROW
    # A change reaches everyone who has the role and nobody else. What it leaves out stays.
    ben = accounts.create("ben", "ben-password-12")
    changed = accounts.save_role(sales["id"], limits={"web": True})
    assert changed["limits"] == {**NARROW, "web": True} and changed["members"] == 2 and changed["name"] == "Kinh doanh"
    assert all(accounts.get(u["id"])["limits"] == changed["limits"] for u in (lan, minh))
    assert accounts.get(ben["id"])["limits"] == roles.DEFAULT_LIMITS
    assert accounts.save_role(sales["id"], name="Bán hàng")["limits"] == changed["limits"]
    assert accounts.by_name("lan")["role_name"] == "Bán hàng"


def test_nobody_gains_access_by_leaving_a_role(accounts):
    """Not by leaving it, not when it is deleted, and not when an admin becomes a member again."""
    role = accounts.save_role(None, "Guests", NARROW)
    people = [accounts.create(name, name + "-password-1", role_id=role["id"])["id"] for name in ("ann", "bob", "cat")]
    left = accounts.update(people[0], role_id=None)
    assert left["role_id"] is None and left["limits"] == NARROW
    boss = accounts.update(people[1], role="admin")
    assert boss["role_id"] is None and boss["limits"] == {}
    back = accounts.update(people[1], role="member")
    assert back["role_id"] is None and back["limits"] == NARROW
    assert accounts.delete_role(role["id"])["members"] == 1
    assert accounts.all_roles() == []
    kept = accounts.get(people[2])
    assert kept["role_id"] is None and kept["limits"] == NARROW
    assert accounts.update(people[2], limits={"web": True})["limits"]["web"]      # its own from now on


def test_a_role_and_own_limits_do_not_mix(accounts):
    role = accounts.save_role(None, "Guests", NARROW)
    ann = accounts.create("ann", "ann-password-1", role_id=role["id"])["id"]
    with pytest.raises(ValueError, match="come from the role Guests"):
        accounts.update(ann, limits={"web": True})
    with pytest.raises(ValueError, match="come from the role Guests"):
        accounts.create("bob", "bob-password-1", limits={"web": True}, role_id=role["id"])
    accounts.update(ann, limits=dict(NARROW))                   # an open page of the version before sends them back unchanged
    assert accounts.get(ann)["role_id"] == role["id"] and accounts.by_name("bob") is None
    own = accounts.update(ann, role_id=None, limits={**NARROW, "web": True})
    assert own["role_id"] is None and own["limits"]["web"]
    for bad in ("nobody", "", 5, ["x"], {"id": role["id"]}):
        with pytest.raises(ValueError, match="Role not found"):
            accounts.update(ann, role_id=bad)
    for change in (lambda: accounts.update(ann, role="admin", role_id=role["id"]),
                   lambda: accounts.update(accounts.admin()["id"], role_id=role["id"]),
                   lambda: accounts.create("eve", "eve-password-1", role="admin", role_id=role["id"])):
        with pytest.raises(ValueError, match="An admin has no limits"):
            change()
    assert accounts.get(ann)["role"] == "member" and accounts.by_name("eve") is None


def test_the_last_admin_stays(accounts):
    role = accounts.save_role(None, "Guests", NARROW)
    boss = accounts.admin()["id"]
    for change in ({"role": "member", "role_id": role["id"]}, {"role": "member"}, {"disabled": True}):
        with pytest.raises(ValueError, match="last admin"):
            accounts.update(boss, **change)
    accounts.create("two", "two-password-12", role="admin")
    assert accounts.update(boss, role="member", role_id=role["id"])["limits"] == NARROW


@pytest.mark.parametrize("limits", [
    {"websearch": False}, {"web": "false"}, {"web": 0}, {"web": None}, {"messages_per_day": 0}, {"messages_per_day": -1},
    {"messages_per_day": "5"}, {"tokens_per_day": True}, {"tokens_per_day": float("nan")}, {"chats_mb": float("inf")},
    {"tools": "calculator"}, {"tools": [1]}, {"collections": {}}, {"collections": ["\ud83d"]}, [], "all", 5])
def test_a_role_refuses_what_it_does_not_understand(accounts, limits):
    """A typo must not quietly give everyone in the role more than the admin meant."""
    role = accounts.save_role(None, "Guests", NARROW)
    ann = accounts.create("ann", "ann-password-1", role_id=role["id"])["id"]
    for rid, name in ((role["id"], None), (None, "Other")):
        with pytest.raises(ValueError):
            accounts.save_role(rid, name, limits)
    assert accounts.get(ann)["limits"] == NARROW and accounts.all_roles() == [{**role, "members": 1}]


@pytest.mark.parametrize("name", ["", "  ", None, 5, "x" * 41, "Admin", "MEMBER", "admin\u200b", "a\x00b", "\ud83d"])
def test_names_of_roles(accounts, name):
    with pytest.raises(ValueError):
        accounts.save_role(None, name)
    assert accounts.all_roles() == []


def test_two_roles_cannot_look_the_same(accounts):
    one = accounts.save_role(None, "Kế toán")
    for same in ("KẾ TOÁN", "Ke\u0302\u0301 toa\u0301n", " kế   toán"):     # capitals, accents typed one by one, spaces
        with pytest.raises(ValueError, match="already a role"):
            accounts.save_role(None, same)
    other = accounts.save_role(None, "Văn phòng")
    with pytest.raises(ValueError, match="already a role"):
        accounts.save_role(other["id"], "kế toán")
    assert accounts.save_role(one["id"], "KẾ TOÁN")["name"] == "KẾ TOÁN"      # its own name in other letters
    assert [r["name"] for r in accounts.all_roles()] == ["KẾ TOÁN", "Văn phòng"]
    for change in (lambda: accounts.save_role("nobody", "x"), lambda: accounts.delete_role("nobody")):
        with pytest.raises(LookupError):
            change()


def older(path):
    """The database as the version before roles left it."""
    db = sqlite3.connect(path)
    db.executescript("DROP TABLE roles; ALTER TABLE users DROP COLUMN role_id;")
    db.close()


def test_an_older_database_keeps_everyones_access(tmp_path):
    path = str(tmp_path / "accounts.db")
    db = Accounts(path)
    db.create("own", "own-password-12", limits=NARROW)
    db.create("plain", "plain-password-1")
    db.create("boss", "boss-password-1", role="admin")
    db.db.execute("""INSERT INTO users(id, username, role, created, limits) VALUES('old', 'old', 'member', 1, '{"web": false}')""")
    db.db.commit()
    before = db.all()
    db.close()
    older(path)
    for _ in range(2):      # the update, and an ordinary start after it
        db = Accounts(path)
        assert db.all() == before and db.all_roles() == []
        db.close()


def test_after_a_rollback(tmp_path):
    """An older version knows no roles. It goes by the same limits, and what an admin changed with it counts."""
    path = str(tmp_path / "accounts.db")
    db = Accounts(path)
    role = db.save_role(None, "Guests", {**NARROW, "web": True})
    same, less, boss = (db.create(name, name + "-password-1", role_id=role["id"])["id"] for name in ("same", "less", "boss"))
    db.close()
    old = sqlite3.connect(path)
    saved = dict(old.execute("SELECT id, limits FROM users"))
    assert json.loads(saved[same]) == {**NARROW, "web": True}
    old.execute("UPDATE users SET limits=? WHERE id=?", (json.dumps(NARROW), less))
    old.execute("UPDATE users SET role='admin' WHERE id=?", (boss,))
    old.commit()
    old.close()
    db = Accounts(path)
    assert db.get(same)["role_id"] == role["id"]
    assert (db.get(less)["role_id"], db.get(less)["limits"]) == (None, NARROW)      # web isn't handed back
    assert db.get(boss)["role_id"] is None
    assert db.all_roles()[0]["members"] == 1
    db.close()


def test_forgetting_a_collection_keeps_the_role(tmp_path):
    db = Accounts(str(tmp_path / "accounts.db"))
    role = db.save_role(None, "Sales", {**NARROW, "collections": ["Company", "HR"]})
    ann = db.create("ann", "ann-password-1", role_id=role["id"])["id"]
    ben = db.create("ben", "ben-password-1")["id"]                      # goes by what is shared
    db.forget_collection("HR")
    db.close()
    db = Accounts(str(tmp_path / "accounts.db"))                        # at start, whoever doesn't match their role leaves it
    assert db.get(ann)["role_id"] == role["id"] and db.get(ann)["limits"] == {**NARROW, "collections": ["Company"]}
    assert db.get(ben)["limits"] == roles.DEFAULT_LIMITS
    db.close()


def test_a_change_to_a_role_is_all_or_nothing(accounts):
    role = accounts.save_role(None, "Guests", NARROW)
    ann = accounts.create("ann", "ann-password-1", role_id=role["id"])["id"]
    accounts.db.execute("CREATE TRIGGER full BEFORE UPDATE ON users BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    accounts.db.commit()
    with pytest.raises(sqlite3.Error):
        accounts.save_role(role["id"], "Friends", {"web": True})
    accounts.db.execute("DROP TRIGGER full")
    accounts.db.commit()
    assert accounts.all_roles() == [{**role, "members": 1}] and accounts.get(ann)["limits"] == NARROW


# ---- on a running server
class Team:
    """A server with a role, a member who has it, and how that member comes in: the page and an app's key."""

    def __init__(self, server, limits=None):
        self.server = server
        set_password(server, "admin-password-1")
        self.role = server.post("/api/roles", json={"name": "Sales", "limits": limits or {}}).raise_for_status().json()
        self.uid = self.add("lan", role_id=self.role["id"])
        self.page = server.login("lan", "lan-password-1")
        self.key = server.post("/api/keys", json={"name": "app", "user": self.uid}).raise_for_status().json()["key"]
        self.app = server.remote(headers={"Authorization": "Bearer " + self.key})

    def add(self, name, **access):
        return self.server.post("/api/users", json={"username": name, "password": name + "-password-1",
                                                    **access}).raise_for_status().json()["id"]

    def allow(self, **limits):
        """The admin changes the role. Nobody signs in again."""
        self.server.client.patch("/api/roles/" + self.role["id"], json={"limits": limits}).raise_for_status()

    def offered(self, client, path, question, **options):
        """Include tools the plan executes locally without a model call."""
        before = len(self.server.engine_requests())
        events = frames(client.post(path, json={"messages": [{"role": "user", "content": question}],
                                               "stream": True, **options}))
        assert events and not any("error" in e for e in events)
        offered = {name for r in self.server.engine_requests()[before:] for name in r["tools"]}
        return offered | {s["tool"] for e in events if (s := e.get("search")) and "tool" in s}

    def mcp(self, work, query=""):
        async def session():
            async with connect(self.server, {"Authorization": "Bearer " + self.key}, query) as s:
                return await work(s)
        return asyncio.run(session())


def chat_doors(team, content="hi", picture=None, **options):
    """The same message through the page, the OpenAI addresses and the Ollama ones."""
    parts = [{"type": "text", "text": content}, {"type": "image_url", "image_url": {"url": "data:image/png;base64," + picture}}] if picture else content
    messages = [{"role": "user", "content": parts}]
    think = options.get("chat_template_kwargs", {}).get("enable_thinking")
    ollama = {"stream": False, **({"think": think} if think is not None else {})}
    yield "page", team.page.post("/app/v1/chat/completions", json={"messages": messages, **options})
    yield "openai", team.app.post("/v1/chat/completions", json={"messages": messages, **options})
    if not picture:
        yield "responses", team.app.post("/v1/responses", json={"input": content})
    yield "ollama chat", team.app.post("/api/chat", json={
        "messages": [{"role": "user", "content": content, **({"images": [picture]} if picture else {})}], **ollama})
    yield "ollama generate", team.app.post("/api/generate", json={"prompt": content, **({"images": [picture]} if picture else {}), **ollama})


@pytest.fixture
def team(make_server, fake_search):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--embed-model", "echo", env={"DDG_ENDPOINT": fake_search.url + "/ddg"})
    for collection, text in (("Company", "Vacation policy: every employee gets 25 days."), ("Private", "Salary policy: between 4000 and 5200.")):
        s.post("/api/kb/collections", json={"name": collection, "shared": collection == "Company"}).raise_for_status()
        s.post("/api/kb/upload", data={"collection": collection}, files={"files": (collection + ".txt", text.encode())}).raise_for_status()
    wait_indexed(s)
    return Team(s)


def test_only_an_admin_manages_roles(make_server):
    team = Team(make_server("--model", "echo"), NARROW)
    s, rid = team.server, team.role["id"]
    other = s.post("/api/roles", json={"name": "Everything"}).raise_for_status().json()
    admin_key = s.post("/api/keys", json={"name": "admin app"}).json()["key"]
    before = s.get("/api/users").json()
    attempts = [("PATCH", f"users/{team.uid}", {"role_id": other["id"]}), ("PATCH", f"users/{team.uid}", {"role_id": None, "limits": {}}),
                ("PATCH", f"users/{team.uid}", {"role": "admin"}), ("POST", "users", {"username": "eve", "password": "eve-password-1", "role": "admin"}),
                ("GET", "roles", None), ("POST", "roles", {"name": "Mine"}), ("PATCH", f"roles/{rid}", {"limits": {"web": True}}),
                ("PATCH", f"roles/{rid}", {"name": "Bosses"}), ("DELETE", f"roles/{rid}", None)]
    visitors = {"the page": team.page, "their app": team.app, "an admin's app": s.remote(headers={"Authorization": "Bearer " + admin_key})}
    for method, path, body in attempts:
        for prefix in ("/api/", "/app/v1/", "/api//", "/API/"):
            for who, client in visitors.items():
                assert client.request(method, prefix + path, json=body).status_code in (403, 404, 405), (who, method, prefix + path)
        assert s.remote().request(method, "/api/" + path, json=body).status_code == 401
    # Nor through what a member may write about their own account.
    assert team.page.post("/api/me/password", json={"current": "lan-password-1", "new": "lan-password-2", "role_id": other["id"],
                                                    "limits": {}, "role": "admin"}).status_code == 200
    after = s.get("/api/users").json()
    assert [{**u, "usage_today": 0} for u in after["users"]] == [{**u, "usage_today": 0} for u in before["users"]]
    assert after["roles"] == before["roles"] == s.get("/api/roles").json()["roles"]


def test_what_an_admin_sees_and_sends(make_server):
    team = Team(make_server("--model", "echo"), NARROW)
    s, rid = team.server, team.role["id"]
    me = team.page.get("/api/me").json()["user"]
    assert (me["role"], me["role_name"], me["limits"]) == ("member", "Sales", NARROW)
    listed = s.get("/api/users").json()
    assert listed["roles"] == [{**team.role, "members": 1}]
    assert next(u for u in listed["users"] if u["username"] == "lan")["role_id"] == rid
    assert s.post("/api/roles", json={"name": "sales"}).status_code == 400
    assert s.post("/api/roles", json={"limits": {}}).status_code == 400
    assert s.client.patch(f"/api/roles/{rid}", json={"limits": {"wbe": True}}).status_code == 400
    assert s.client.patch("/api/roles/nobody", json={"name": "x"}).status_code == 404
    assert s.client.delete("/api/roles/nobody").status_code == 404
    assert s.client.patch(f"/api/users/{team.uid}", json={"limits": {"web": True}}).status_code == 400
    assert s.client.patch(f"/api/users/{team.uid}", json={"role_id": "nobody"}).status_code == 400
    assert team.page.get("/api/me").json()["user"] == me
    s.client.patch(f"/api/roles/{rid}", json={"name": "Sales team", "limits": {"web": True}}).raise_for_status()
    s.client.patch(f"/api/roles/{rid}", json={"name": "Sales team"}).raise_for_status()                # the same again
    s.client.patch(f"/api/users/{team.uid}", json={"role_id": None}).raise_for_status()
    s.client.delete(f"/api/roles/{rid}").raise_for_status()
    log = [(e["action"], e["about"]) for e in s.get("/api/users/log").json()["entries"]]
    assert log[:3] == [("Deleted a role", "Sales team"), ("Changed an account", "lan: no role"),
                       ("Changed a role", "Sales: now called Sales team, limits, for 1 member")]
    assert ("Added an account", "lan (Sales)") in log and ("Added a role", "Sales") in log


def test_thinking(team):
    asked = {"enable_thinking": True}
    for allowed in (True, False):
        team.allow(thinking=allowed)
        for door, reply in chat_doors(team, chat_template_kwargs=asked):
            assert reply.status_code == 200, (door, reply.text)
            sent = team.server.engine_requests()[-1]["template_kwargs"]
            assert sent == ({"enable_thinking": allowed} if door != "responses" or not allowed else None), door


def test_web(team):
    """Web search, and every tool that opens the web, whoever asks for it by name."""
    web_tools = {"read_url", "convert_currency"}
    for allowed in (True, False):
        team.allow(web=allowed)
        assert (web_tools & {t["name"] for t in team.page.get("/api/tools").json()["tools"]}) == (web_tools if allowed else set())
        for client, path in ((team.page, "/app/v1/chat/completions"), (team.app, "/v1/chat/completions")):
            for question, name in (("the news", "web_search"), ("read https://example.com", "read_url"), ("5 USD in EUR", "convert_currency")):
                for wanted in (True, [name]):
                    offered = team.offered(client, path, question, web_search=True, server_tools=wanted)
                    assert (name in offered) == allowed, (path, name, wanted, offered)
                    assert allowed or not offered & {"web_search", *web_tools}, (path, offered)


def test_documents(team):
    doc = {d["collection"]: d["id"] for d in team.server.get("/api/kb").json()["docs"]}

    def found():
        """The collections that each way in finds something in."""
        search = lambda client: {r["collection"] for r in client.post("/v1/kb/search", json={"query": "policy", "k": 20}).raise_for_status().json()["results"]}

        async def tool(s):
            if "search_knowledge_base" not in {t.name for t in (await s.list_tools()).tools}:
                return set()
            reply = await s.call_tool("search_knowledge_base", {"query": "policy"})
            return {p["collection"] for p in reply.structured_content["data"]["passages"]}

        opened = {name for name, did in doc.items() if team.page.get("/api/kb/file/" + did).status_code == 200}
        listed = {c["name"] for c in team.page.get("/api/kb").json()["collections"]}
        for client, path in ((team.page, "/app/v1/chat/completions"), (team.app, "/v1/chat/completions")):
            for wanted in (True, ["Company", "Private"]):
                client.post(path, json={"messages": [{"role": "user", "content": "the policy?"}], "knowledge_base": wanted}).raise_for_status()
                last = team.server.engine_requests()[-1]
                used = {name for name, words in (("Company", "Vacation"), ("Private", "Salary")) if words in (last["tool_text"] or "")}
                assert used == listed, (path, wanted)
        ways = [search(team.page), search(team.app), team.mcp(tool), opened, listed]
        assert all(w == ways[0] for w in ways), ways
        return listed
    assert found() == {"Company"}                       # what is shared with members
    team.allow(collections=["Private"])
    assert found() == {"Private"}
    team.allow(collections=[])
    assert found() == set()
    team.allow(collections=["Company", "Private"])
    assert found() == {"Company", "Private"}
    team.allow(docs=False)
    assert found() == set()


def test_a_collection_with_the_name_of_a_deleted_one(team):
    """Whoever could search the old one can't search the new one, by their role or by limits of their own."""
    s = team.server
    team.allow(collections=["Private", "Company"])
    team.add("own", limits={"web": False, "collections": ["Private"]})
    team.add("early", limits={"collections": ["Later", "Company"]})     # left over from one that an older version deleted
    pages = {"lan": team.page, **{name: s.login(name, name + "-password-1") for name in ("own", "early")}}
    seen = lambda: {who: [c["name"] for c in page.get("/api/kb").json()["collections"]] for who, page in pages.items()}
    assert seen() == {"lan": ["Company", "Private"], "own": ["Private"], "early": ["Company"]}
    s.client.delete("/api/kb/collections/Private").raise_for_status()
    for name, text in (("Private", b"New salaries."), ("Later", b"Later secrets.")):
        s.post("/api/kb/collections", json={"name": name}).raise_for_status()
        s.post("/api/kb/upload", data={"collection": name}, files={"files": ("new.txt", text)}).raise_for_status()
    wait_indexed(s)
    assert seen() == {"lan": ["Company"], "own": [], "early": ["Company"]}
    assert not team.app.post("/v1/kb/search", json={"query": "New salaries", "collections": ["Private"]}).json().get("results")
    users = {u["username"]: u for u in s.get("/api/users").json()["users"]}
    assert users["own"]["limits"]["collections"] == [] and users["own"]["limits"]["web"] is False
    # The role and its members still agree, so a restart keeps them in it, and they can be picked again.
    assert users["lan"]["limits"] == s.get("/api/roles").json()["roles"][0]["limits"] and users["lan"]["role_name"] == "Sales"
    team.allow(collections=["Private"])
    assert seen()["lan"] == ["Private"]
    # A name that is taken changes nothing.
    assert s.post("/api/kb/collections", json={"name": "Private"}).status_code == 400
    assert seen()["lan"] == ["Private"]


def test_uploads(team):
    picture = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    file = lambda: {"file": ("a.txt", b"alpha"), "keep": (None, "true")}
    kept = team.page.post("/app/v1/files/extract", files=file()).raise_for_status().json()["id"]
    turn = {"message": "read it", "attachment_ids": [kept]}
    names = lambda: team.mcp(lambda s: s.list_tools())
    assert len(names().tools) > 5
    team.allow(uploads=False)
    assert team.page.post("/app/v1/files/extract", files=file()).status_code == 403
    assert team.app.post("/v1/files/extract", files=file()).status_code == 403
    assert team.page.post("/app/v1/conversations/c1/runs", json=turn).status_code == 403
    for door, reply in chat_doors(team, picture=picture):
        assert reply.status_code == 403 and "can't send images" in reply.text, (door, reply.text)
    assert {t.name for t in names().tools} == {"search_knowledge_base"}         # and none of the Office tools
    refused = team.mcp(lambda s: s.call_tool("find_files", {}))
    assert refused.is_error and refused.structured_content["error"]["code"] == "PERMISSION_DENIED"
    team.allow(uploads=True)
    assert team.page.post("/app/v1/conversations/c1/runs", json=turn).status_code == 202


def test_tools(team):
    questions = {"calculator": "what is 6*7?", "get_datetime": "what time is it?", "convert_units": "5 miles in km"}

    def check(*allowed):
        """In each way in, the model is only ever shown what the role allows, also when a request names more."""
        for client, path in ((team.page, "/app/v1/chat/completions"), (team.app, "/v1/chat/completions")):
            for name, question in questions.items():
                for wanted in (True, [*questions]):
                    offered = team.offered(client, path, question, server_tools=wanted)
                    assert (name in offered) == (name in allowed) and not (questions.keys() & offered) - set(allowed), (path, name, wanted, offered)
    listed = lambda: {t["name"] for t in team.page.get("/api/tools").json()["tools"]}
    office = lambda: {t.name for t in team.mcp(lambda s: s.list_tools()).tools} - {"search_knowledge_base"}
    assert questions.keys() <= listed() and len(office()) > 10
    check(*questions)
    team.allow(tools=["get_datetime", "find_files"])
    assert listed() == {"get_datetime", "find_files"} and office() == {"find_files"}
    check("get_datetime")
    for query, name in (("", "create_document"), ("?tools=classic", "write_excel")):
        refused = team.mcp(lambda s: s.call_tool(name, {}), query)
        assert refused.is_error and refused.structured_content["error"]["code"] == "PERMISSION_DENIED", name
    team.allow(tools=[])
    assert listed() == set() and office() == set()
    check()


def test_sql_server_tables(make_server):
    """Off in a new role. The switch alone decides, whatever the list of tools says."""
    team = Team(make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"PYTHONPATH": str(FAKES / "driver")}))
    team.server.client.put("/api/database", json=GIVEN).raise_for_status()
    question = 'tool:query_database {"operation": "total", "table": "Orders", "column": "Total"}'

    def check(allowed):
        listed = {t["name"] for t in team.page.get("/api/tools").json()["tools"]}
        assert ("query_database" in listed) == allowed
        for client, path in ((team.page, "/app/v1/chat/completions"), (team.app, "/v1/chat/completions")):
            for wanted in (True, ["query_database"]):
                offered = team.offered(client, path, question, server_tools=wanted)
                assert ("query_database" in offered) == allowed, (path, wanted, offered)
        assert "query_database" not in {t.name for t in team.mcp(lambda s: s.list_tools()).tools}
    assert team.role["limits"]["database"] is False
    check(False)
    team.allow(database=True, tools=[])
    check(True)
    team.allow(database=False, tools=None)
    check(False)
    team.allow(tools=["query_database"])
    check(False)


def test_messages_per_day(team):
    team.allow(messages_per_day=5)
    for door, reply in chat_doors(team):
        assert reply.status_code == 200, (door, reply.text)
    for door, reply in chat_doors(team):
        assert reply.status_code == 429 and "limit of 5 messages" in reply.text, (door, reply.text)
    assert team.page.post("/app/v1/conversations/c1/runs", json={"message": "one more"}).status_code == 429
    team.allow(messages_per_day=6)
    assert team.server.chat("one more", client=team.page).status_code == 200


def test_tokens_per_day(team):
    team.allow(tokens_per_day=10)
    for door, reply in chat_doors(team, "a long question " * 20):
        assert reply.status_code == 429, (door, reply.text)
    words = "many words to turn into numbers " * 5
    for path, body in (("/v1/embeddings", {"input": words}), ("/api/embed", {"input": words}), ("/api/embeddings", {"prompt": words}),
                       ("/v1/kb/search", {"query": words})):
        assert team.app.post(path, json=body).status_code == 429, path
    found = team.mcp(lambda s: s.call_tool("search_knowledge_base", {"query": words}))
    assert found.structured_content["error"]["code"] == "QUOTA_EXCEEDED"


def test_room_for_chats(make_server):
    team = Team(make_server("--model", "echo"), {"chats_mb": 1})
    chat = {"title": "t", "messages": [{"role": "user", "text": "x" * 700_000}]}
    assert team.page.put("/api/chats/a", json=chat).status_code == 200
    assert "limit of 1 MB" in team.page.put("/api/chats/b", json=chat).text
    team.allow(chats_mb=3)
    assert team.page.put("/api/chats/b", json=chat).status_code == 200
    team.allow(chats_mb=1)
    revision = team.page.get("/app/v1/conversations/b").json()["revision"]
    assert team.page.post("/app/v1/conversations/b/runs", json={"message": "x" * 100, "expected_revision": revision}).status_code == 413


@pytest.mark.parametrize("change", ["changed", "deleted", "taken away"])
def test_while_a_reply_is_running(team, change):
    """The reply that is being written ends as it began, and is saved. The next request goes by the new access."""
    team.allow(tools=["calculator"])
    narrow = {**NARROW, "tokens_per_day": 90_000}
    started = team.page.post("/app/v1/conversations/c1/runs", json={"message": "pause:2", "server_tools": True}).raise_for_status().json()
    streamed = {}
    reading = threading.Thread(target=lambda: streamed.update(text=team.server.stream("pause:2", client=team.app)[0]))
    reading.start()
    time.sleep(1)
    if change == "changed":
        team.allow(**narrow)
        expected = narrow
    elif change == "deleted":
        team.server.client.delete("/api/roles/" + team.role["id"]).raise_for_status()
        expected = {**roles.DEFAULT_LIMITS, "tools": ["calculator"]}
    else:
        team.server.client.patch(f"/api/users/{team.uid}", json={"role_id": None, "limits": narrow}).raise_for_status()
        expected = narrow
    assert team.page.get("/api/me").json()["user"]["limits"] == team.app.get("/api/me").json()["user"]["limits"] == expected
    reading.join(20)
    assert streamed["text"] == "started, finished"
    end = time.time() + 15
    while (run := team.page.get("/app/v1/runs/" + started["run_id"]).json())["status"] in ("queued", "running") and time.time() < end:
        time.sleep(0.1)
    assert run["status"] == "completed"
    assert team.page.get("/app/v1/conversations/c1").json()["messages"][-1]["answer"] == "started, finished"
    team.app.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}], "max_tokens": 20,
                                                "chat_template_kwargs": {"enable_thinking": True}}).raise_for_status()
    assert team.server.engine_requests()[-1]["template_kwargs"] == {"enable_thinking": expected["thinking"]}


def test_disabled_and_deleted_members(team):
    s = team.server
    s.client.patch(f"/api/users/{team.uid}", json={"disabled": True}).raise_for_status()
    team.allow(messages_per_day=None)                    # a change to the role lets nobody back in
    s.client.patch(f"/api/users/{team.uid}", json={"role_id": team.role["id"]}).raise_for_status()
    assert team.page.get("/api/me").status_code == team.app.get("/api/me").status_code == 401
    assert s.remote().post("/login", json={"username": "lan", "password": "lan-password-1"}).status_code == 401
    s.client.patch(f"/api/users/{team.uid}", json={"disabled": False}).raise_for_status()
    assert team.app.get("/api/me").json()["user"]["role_name"] == "Sales"
    s.client.delete(f"/api/users/{team.uid}").raise_for_status()
    assert team.app.get("/api/me").status_code == 401
    assert s.get("/api/roles").json()["roles"][0]["members"] == 0


def test_a_key_can_only_narrow_the_role(team):
    """A key for fewer things has those and the role's limits, never more than either."""
    made = team.server.post("/api/keys", json={"name": "chat only", "user": team.uid, "scopes": ["generation:create"]}).json()["key"]
    only = team.server.remote(headers={"Authorization": "Bearer " + made})
    ask = {"messages": [{"role": "user", "content": "hi"}]}
    assert only.post("/v1/chat/completions", json=ask).status_code == 200
    assert only.post("/v1/kb/search", json={"query": "policy"}).status_code == 403
    assert only.post("/v1/chat/completions", json={**ask, "server_tools": True}).status_code == 403
    every = team.server.post("/api/keys", json={"name": "all", "user": team.uid,
                                                "scopes": team.server.get("/api/keys").json()["scopes"]}).json()["key"]
    every = team.server.remote(headers={"Authorization": "Bearer " + every})
    team.allow(tools=[], docs=False, uploads=False)
    assert every.get("/api/me").status_code == 403                      # not something a key with chosen permissions reads
    assert every.post("/v1/kb/search", json={"query": "policy"}).json()["results"] == []
    assert every.post("/v1/files/extract", files={"file": ("a.txt", b"x")}).status_code == 403
    assert every.post("/mcp", json={}).status_code == 403
    every.post("/v1/chat/completions", json={**ask, "server_tools": True}).raise_for_status()
    assert team.server.engine_requests()[-1]["tools"] == []
