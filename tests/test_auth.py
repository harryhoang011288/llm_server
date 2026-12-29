"""Sign-in, API keys, members, limits, private chats, admin-only areas, usage stats."""
import contextlib
import json
import re
import sqlite3
import struct
import time

import httpx
import pytest

from conftest import FAKE_ENGINE, saved_summary, set_password


def test_only_this_pc_until_something_is_set_up(make_server):
    s = make_server("--model", "echo")
    assert s.get("/v1/models").status_code == 200           # this PC
    r = s.remote().get("/v1/models")
    assert r.status_code == 401 and "Only this PC" in r.json()["detail"]
    assert s.remote().get("/").status_code in (302, 307)    # web page -> sign-in


def test_a_forged_address_does_not_skip_the_sign_in(make_server):
    """With an older starlette, "Host: x/static/?" made every request look like one for a public file."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    for host in ("x/static/?", "x/login?", "x/static/#", "x/static/"):
        for path in ("/v1/models", "/api/users", "/api/me"):
            assert s.remote(headers={"Host": host}).get(path).status_code in (400, 401), (host, path)


def test_existing_password_becomes_admin(make_server):
    import importlib.util, sys
    from conftest import SERVER
    spec = importlib.util.spec_from_file_location("llm_server_mod", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    s = make_server("--model", "echo", config={"password_hash": mod.hash_password("old-pass-123")})
    assert s.remote().post("/login", json={"password": "old-pass-123"}).status_code == 200  # blank = admin
    assert s.remote().post("/login", json={"username": "admin", "password": "old-pass-123"}).status_code == 200
    assert s.remote().post("/login", json={"username": "admin", "password": "nope"}).status_code == 401


def test_the_shared_key_of_config_json_works(make_server):
    s = make_server("--model", "echo", config={"api_key": "shared-key-1"})
    for key, status in (("shared-key-1", 200), ("shared-key-2", 401)):
        assert s.remote(headers={"Authorization": "Bearer " + key}).get("/v1/models").status_code == status


def test_session_cookie_and_sign_out(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    c = s.login("admin", "admin-pass-1")
    assert c.get("/api/me").json()["user"]["role"] == "admin"
    assert s.remote(cookies={"llm_session": "x.0.9999999999.deadbeef"}).get("/api/me").status_code == 401
    r = c.post("/logout")
    assert 'llm_session=""' in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]  # flags must match
    c.cookies.clear()
    assert c.get("/api/me").status_code == 401
    assert "no-store" in s.get("/").headers.get("cache-control", "")


def test_signing_out_ends_the_session_and_only_that_one(make_server):
    """Not only the browser forgets its cookie. The account's other devices stay signed in."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    phone = s.login("admin", "admin-pass-1")
    time.sleep(1.1)         # two sign-ins within a second share a session
    laptop = s.login("admin", "admin-pass-1")
    copy = {"llm_session": phone.cookies["llm_session"]}
    assert s.remote(cookies=copy).get("/api/me").status_code == 200
    assert phone.post("/logout").status_code == 200
    assert s.remote(cookies=copy).get("/api/me").status_code == 401
    assert laptop.get("/api/me").status_code == 200
    for odd in ({}, {"llm_session": "x"}, {"llm_session": "x.0.9999999999.deadbeef"}, copy):
        assert s.remote(cookies=odd).post("/logout").status_code == 200


def test_sign_in_takes_only_json(make_server):
    """Other websites can send forms and plain text without being asked, but not JSON."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    right = b'{"username": "admin", "password": "admin-pass-1"}'
    for kind in ({}, {"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}):
        r = s.remote().post("/login", content=right, headers=kind)
        assert r.status_code == 415 and "set-cookie" not in r.headers, kind
    r = s.remote().post("/login", content=right, headers={"Content-Type": "Application/JSON; charset=utf-8"})
    assert r.status_code == 200 and "llm_session" in r.headers["set-cookie"]


def test_an_unknown_name_is_checked_like_a_known_one(tmp_path, monkeypatch):
    """Same answer, same work: neither tells which names exist."""
    import asyncio
    from llmserver import api_accounts
    from llmserver.accounts import Accounts, Auth
    from llmserver.api import build_app
    from llmserver.backends import EchoBackend
    from llmserver.stats import Stats

    accounts, real, checks = Accounts(tmp_path / "accounts.db"), api_accounts.verify_password, []
    accounts.set_password(accounts.admin()["id"], "admin-pass-1")
    accounts.update(accounts.create("maria", "maria-pass-12", "member")["id"], disabled=True)
    monkeypatch.setattr(api_accounts, "verify_password", lambda *a: checks.append(a) or real(*a))
    app = build_app(EchoBackend(), None, 4, 64, auth=Auth(None, None, None, accounts),
                    stats=Stats(str(tmp_path / "stats.db")))

    async def sign_in(name):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as c:
            return await c.post("/login", json={"username": name, "password": "maria-pass-12"})
    answers = [asyncio.run(sign_in(name)) for name in ("admin", "maria", "nobody")]
    assert {(r.status_code, r.text) for r in answers} == {(401, answers[0].text)} and len(checks) == 3


def test_page_files_are_served_and_revalidated(make_server):
    s = make_server("--model", "echo")
    page = s.get("/").text
    scripts = re.findall(r'<script src="(/static/app-[\w-]+\.js)"></script>', page)
    assert '<link rel="stylesheet" href="/static/app.css">' in page
    assert scripts[0] == "/static/app-core.js" and scripts[-1] == "/static/app-main.js" and len(scripts) > 5
    for path, kind in [(p, "javascript") for p in scripts] + [("/static/app.css", "css")]:
        r = s.remote().get(path)                       # needs no sign-in, like every static file
        assert r.status_code == 200 and kind in r.headers["content-type"], path
        assert r.headers.get("cache-control") == "no-cache", path   # updates never mix old and new files
    assert "function sendMessage()" in s.get("/static/app-send.js").text
    assert s.get("/static/vendor/marked.min.js").headers.get("cache-control") != "no-cache"


def test_home_screen_app_files(make_server):
    """The page can be installed as an app: manifest, icons and service worker need no sign-in, hold nothing
    private, and the service worker caches nothing (so an update never serves yesterday's scripts)."""
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-12")
    anon = s.remote()
    assert anon.get("/").status_code in (302, 307)          # the chat itself still needs a sign-in
    for page in (s.get("/").text, anon.get("/login").text):
        assert '<link rel="manifest" href="/manifest.webmanifest">' in page
        assert '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">' in page
    r = anon.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["start_url"] == "/" and m["scope"] == "/" and m["display"] == "standalone"
    sizes = {(i["sizes"], i["purpose"]) for i in m["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for src in [i["src"] for i in m["icons"]] + ["/static/apple-touch-icon.png"]:
        img = anon.get(src)
        assert img.status_code == 200 and img.headers["content-type"] == "image/png", src
        w, h = struct.unpack(">II", img.content[16:24])  # PNG header: width, height
        assert img.content[:8] == b"\x89PNG\r\n\x1a\n" and w == h and w >= 180, src
    for i in m["icons"]:
        w = struct.unpack(">I", anon.get(i["src"]).content[16:20])[0]
        assert i["sizes"] == f"{w}x{w}", i
    sw = anon.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["content-type"].startswith("text/javascript")
    assert sw.headers.get("cache-control") == "no-cache"     # browsers pick up a new one at once
    code = re.sub(r"//.*", "", sw.text)
    assert "caches" not in code and "cache.put" not in code and 'mode !== "navigate"' in code
    assert 'navigator.serviceWorker.register("/sw.js")' in s.get("/static/app-main.js").text


@pytest.mark.slow
def test_login_lockout(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    bad = s.remote(headers={"X-Forwarded-For": "10.9.9.9"})
    for _ in range(10):
        bad.post("/login", json={"username": "admin", "password": "wrong"})
    assert bad.post("/login", json={"username": "admin", "password": "admin-pass-1"}).status_code == 429
    assert s.remote(headers={"X-Forwarded-For": "10.9.9.8"}).post(
        "/login", json={"username": "admin", "password": "admin-pass-1"}).status_code == 200


def test_parallel_sign_ins_cannot_pass_the_lockout(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from llmserver.accounts import Accounts, LOCKOUT_FAILURES
    db = Accounts(tmp_path / "accounts.db")
    with ThreadPoolExecutor(20) as pool:
        assert sum(pool.map(lambda _: db.start_attempt("10.0.0.1"), range(60))) == LOCKOUT_FAILURES
    assert db.start_attempt("10.0.0.2")
    db.clear_failures("10.0.0.1")
    assert db.start_attempt("10.0.0.1")


def test_a_sign_in_forgets_only_its_own_wrong_passwords(make_server):
    """People behind one address share the count. Whoever gets in takes back their own typing errors, not the others'."""
    from concurrent.futures import ThreadPoolExecutor
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-12"})

    def sign_in(name, password):
        return s.remote(headers={"X-Forwarded-For": "10.9.9.7"}).post(
            "/login", json={"username": name, "password": password}).status_code

    with ThreadPoolExecutor(5) as pool:         # each wrong one takes a second
        assert set(pool.map(lambda name: sign_in(name, "wrong"), ["maria"] * 5 + ["admin"] * 4)) == {401}
    assert sign_in("Maria", "maria-pass-12") == 200
    with ThreadPoolExecutor(6) as pool:
        assert set(pool.map(lambda _: sign_in("admin", "wrong"), range(6))) == {401}
    assert sign_in("maria", "maria-pass-12") == 429


def test_the_count_of_an_older_version_goes_on(tmp_path):
    import sqlite3
    import time
    from llmserver.accounts import Accounts
    old = sqlite3.connect(tmp_path / "accounts.db")
    old.execute("CREATE TABLE login_failures (ip TEXT, t REAL)")
    old.executemany("INSERT INTO login_failures VALUES ('10.0.0.1', ?)", [(time.time(),)] * 9)
    old.commit()
    old.close()
    db = Accounts(tmp_path / "accounts.db")
    assert [db.start_attempt("10.0.0.1", "some-id") for _ in range(2)] == [True, False]
    db.close()


def test_sign_in_burst_checks_two_passwords_at_a_time(tmp_path, monkeypatch):
    import asyncio
    import threading
    import time
    from llmserver import api_accounts
    from llmserver.accounts import Accounts, Auth
    from llmserver.api import build_app
    from llmserver.backends import EchoBackend
    from llmserver.stats import Stats
    accounts = Accounts(tmp_path / "accounts.db")
    accounts.set_password(accounts.admin()["id"], "admin-pass-12")
    running, peak, checked, lock = 0, 0, 0, threading.Lock()

    def slow_check(*_):
        nonlocal running, peak, checked
        with lock:
            running += 1
            checked += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return False

    monkeypatch.setattr(api_accounts, "verify_password", slow_check)
    app = build_app(EchoBackend(), None, 4, 64, auth=Auth(None, None, None, accounts),
                    stats=Stats(str(tmp_path / "stats.db")))

    async def burst():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as c:
            return await asyncio.gather(*(c.post("/login", json={"username": "admin", "password": "x"})
                                          for _ in range(40)))
    codes = [r.status_code for r in asyncio.run(burst())]
    assert (codes.count(401), codes.count(429), checked, peak) == (10, 30, 10, 2)


@pytest.mark.parametrize("part", [
    {"title": "cake \ud83c"},
    {"messages": [{"role": "user", "text": "hi", "files": [{"name": "a.txt", "text": "cake \ud83c"}]}]},
    {"memory": {"version": 2, "text": "cake \ud83c"}},
])
def test_a_chat_with_half_an_emoji_can_be_saved_and_opened(make_server, part):
    """Older pages could cut a text in the middle of an emoji. A title like that could not be saved,
    and a chat with such a file preview or notes could never be opened again."""
    s = make_server("--model", "echo")
    chat = {"title": "party \U0001f389", "messages": [{"role": "user", "text": "\U0001f389"}], **part}
    assert s.client.put("/api/chats/c", content=json.dumps(chat)).status_code == 200    # half an emoji: \\ud83c
    whole = json.loads(json.dumps(chat).replace("cake \\ud83c", "cake "))
    assert s.get("/api/chats/c").json() == {**whole, "id": "c"}
    assert s.get("/api/chats").json()["chats"][0]["title"] == whole["title"]


def test_a_deleted_member_leaves_nothing_behind(make_server):
    """The uploaded files stayed on the disk until the server restarted, a week later at the earliest."""
    from llmserver.plan_store import PlanStore
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    clients = {}
    for name in ("maria", "john"):
        uid = s.post("/api/users", json={"username": name, "password": name + "-password-1"}).raise_for_status().json()["id"]
        c = clients[uid] = s.login(name, name + "-password-1")
        c.post("/v1/files/extract", files={"file": (name + ".txt", b"private")}, data={"keep": "true"}).raise_for_status()
        c.put("/api/chats/c", json={"title": name, "messages": []}).raise_for_status()
        plans = PlanStore(str(s.dir / "logs" / "stats.db"))
        plans.save(name, uid, {"text": "private"})
        plans.close()
    maria, john = clients
    for uid, text in ((john, "hi"), (maria, "private " * 400)):
        clients[uid].post("/app/v1/runs", json={"messages": [{"role": "user", "content": text}]}).raise_for_status()
    end = time.monotonic() + 10
    while (s.get("/health").json()["active"], s.get("/health").json()["served"]) != (1, 1):  # John's reply is done
        assert time.monotonic() < end
        time.sleep(.05)
    assert s.client.delete("/api/users/" + maria).json() == {"ok": True}
    assert s.get("/health").json()["active"] == 0  # the reply that was being written has stopped
    for db, table, column in (("logs/runs.db", "runs", "owner"), ("logs/plan-checkpoints.db", "plans", "owner"),
                              ("accounts.db", "chats", "user_id"), ("accounts.db", "chat_messages", "user_id")):
        with contextlib.closing(sqlite3.connect(s.dir / db)) as con:
            owners = {o for o, in con.execute(f"SELECT {column} FROM {table}")}
            assert maria not in owners and (table == "chat_messages" or john in owners), table
    names = [json.loads(p.read_text())["name"] for p in (s.dir / "files").rglob("*.json")]
    assert names == ["john.txt"] and len(list((s.dir / "files").rglob("*.bin"))) == 1


def test_oversized_requests_are_refused(make_server):
    s = make_server("--model", "echo")

    def body():
        for _ in range(65):
            yield b" " * (1 << 20)
    # No Content-Length: the bytes are counted as they arrive.
    for method, path in (("PUT", "/api/chats/big"), ("POST", "/v1/chat/completions"), ("POST", "/api/chat")):
        r = s.client.request(method, path, content=body(), headers={"Content-Type": "application/json"})
        assert r.status_code == 413 and "64 MB" in r.json()["detail"], path
    r = s.client.put("/api/chats/ok", content=b'{"messages": []}' + b" " * (41 << 20))
    assert r.status_code == 200
    # Adding many documents at once is not limited.
    files = [("files", (f"{i}.txt", b"x" * (23 << 20))) for i in range(3)]
    assert s.post("/api/kb/upload", data={"collection": "none"}, files=files).status_code != 413


def test_users_changed_at_the_same_time(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from llmserver.accounts import Accounts
    db = Accounts(tmp_path / "accounts.db")

    def attempt(change):
        try:
            change()
            return "ok"
        except ValueError as e:
            return str(e)
    with ThreadPoolExecutor(8) as pool:
        made = list(pool.map(lambda _: attempt(lambda: db.create("maria", "maria-pass-1", "admin")), range(8)))
        assert sorted(set(made)) == ["That username is taken", "ok"] and made.count("ok") == 1
        # Two admins removing each other must leave one.
        gone = list(pool.map(lambda u: attempt(lambda: db.update(u["id"], role="member")), db.all()))
    assert gone.count("ok") == 1 and db.admin()


def test_keys_are_read_only_when_the_settings_change(tmp_path, monkeypatch):
    from llmserver import accounts
    path = str(tmp_path / "config.json")
    accounts.write_json(path, {"session_secret": "ab" * 32, "api_keys": [{"id": "1", "hash": "x"}]})
    auth = accounts.Auth(path, None, None, accounts.Accounts(tmp_path / "accounts.db"))
    real, calls = accounts._load_json, []
    monkeypatch.setattr(accounts, "_load_json", lambda p: calls.append(p) or real(p))
    for _ in range(5):
        auth._reload()
    assert not calls and [k["id"] for k in auth.keys] == ["1"]
    accounts.update_json(path, lambda cfg: cfg.update(api_keys=[]))
    calls.clear()

    def locked(p):
        raise PermissionError(p)
    monkeypatch.setattr(accounts, "_load_json", locked)
    auth._reload()                       # another program holds the file: no error, tried again next time
    assert auth.keys
    monkeypatch.setattr(accounts, "_load_json", real)
    auth._reload()
    assert auth.keys == []


def test_api_keys(make_server):
    s = make_server("--model", "echo")
    key = s.post("/api/keys", json={"name": "VS Code"}).json()["key"]
    assert key not in s.config.read_text()                    # stored hashed
    app = s.remote(headers={"Authorization": f"Bearer {key}"})
    assert app.get("/v1/models").status_code == 200
    assert s.remote(headers={"X-API-Key": key}).get("/api/tags").status_code == 200
    assert app.post("/api/keys", json={"name": "evil"}).status_code == 403   # keys can't manage keys
    assert app.get("/api/users").status_code == 403
    kid = s.get("/api/keys").json()["keys"][0]["id"]
    s.client.delete(f"/api/keys/{kid}")
    assert app.get("/v1/models").status_code == 401


def test_settings_survive_changes_while_requests_arrive(make_server):
    """Every request re-reads config.json; a write must never let one see it half-written
    (that once replaced the whole file with a new session secret)."""
    import threading
    s = make_server()
    s.post("/api/keys", json={"name": "first"})
    before = json.loads(s.config.read_text())
    stop = threading.Event()

    def poll():
        with httpx.Client(base_url=s.url) as c:
            while not stop.is_set():
                c.get("/health")
    pollers = [threading.Thread(target=poll) for _ in range(4)]
    for t in pollers:
        t.start()
    try:
        for i in range(40):
            assert s.post("/api/keys", json={"name": f"app {i}"}).status_code == 200
    finally:
        stop.set()
        for t in pollers:
            t.join()
    after = json.loads(s.config.read_text())
    assert after["session_secret"] == before["session_secret"] and after["port"] == s.port
    assert len(after["api_keys"]) == 41


def test_sign_in_page_takes_only_small_requests(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-12")
    json_type = {"Content-Type": "application/json"}
    r = s.remote().post("/login", content=b'{"password": "' + b"x" * 2_000_000 + b'"}', headers=json_type)
    assert r.status_code == 413
    r = s.remote().post("/login", content=b"[1, 2]", headers=json_type)
    assert r.status_code == 401                                            # not an object: just a wrong sign-in
    bad = {"Cookie": "llm_session=a.b.c.\xe9".encode("latin-1"), "Authorization": "Bearer \xe9".encode("latin-1")}
    assert s.remote(headers=bad).get("/api/me").status_code == 401         # odd characters: not signed in


def test_other_websites_never_get_this_pcs_admin_access(make_server):
    """A web page open in a browser on this PC can send requests to 127.0.0.1. Only the
    server's own pages (and apps that aren't browsers) get the PC's admin trust."""
    s = make_server("--model", "echo")
    own, lh = s.url, f"http://localhost:{s.port}"
    # the chat page on this PC (same origin), and plain apps (no Origin)
    assert s.get("/api/users", headers={"Origin": own, "Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert s.post("/api/keys", json={"name": "ui"}, headers={"Origin": own}).status_code == 200
    assert s.get("/api/users", headers={"Host": f"localhost:{s.port}", "Origin": lh}).status_code == 200
    assert s.get("/api/me", headers={"Host": f"[::1]:{s.port}"}).json()["local"] is True
    assert s.get("/api/me").json()["local"] is True
    # a page on another site: by Origin, by Sec-Fetch-Site, or by DNS rebinding (its own Host name)
    attacks = [{"Origin": "https://evil.example"}, {"Origin": "null"},
               {"Origin": lh},                                  # not the origin it was sent to
               {"Origin": f"http://127.0.0.1:{s.port + 1}"},    # another local web app
               {"Origin": f"https://127.0.0.1:{s.port}"},
               {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"},
               {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"},
               {"Host": f"evil.example:{s.port}"},
               {"Host": f"evil.example:{s.port}", "Origin": f"http://evil.example:{s.port}"}]
    for h in attacks:
        r = s.post("/api/users", json={"username": "evil", "password": "evil-pass-123"}, headers=h)
        assert r.status_code == 403 and "other websites" in r.json()["detail"], (h, r.text)
        assert s.get("/api/users", headers=h).status_code == 403, h
        assert s.get("/v1/models", headers=h).status_code == 403, h
    assert "evil" not in [u["username"] for u in s.get("/api/users").json()["users"]]
    # a link or bookmark from another site may still open the chat page; rebinding gets sign-in
    nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert s.get("/", headers=nav).status_code == 200
    assert s.post("/api/keys", json={"name": "x"}, headers=nav).status_code == 403  # not a GET
    assert s.get("/", headers={"Host": f"evil.example:{s.port}"}).status_code in (302, 307)


def test_key_apps_on_other_websites_still_work(make_server):
    """CORS stays open for browser apps that send their own API key (no cookies)."""
    s = make_server("--model", "echo")
    key = s.post("/api/keys", json={"name": "Web app"}).json()["key"]
    h = {"Origin": "https://app.example", "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"}
    pre = s.client.options("/v1/chat/completions", headers={**h, "Access-Control-Request-Method": "POST",
                                                            "Access-Control-Request-Headers": "authorization"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == "*"
    r = s.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]},
               headers={**h, "Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    me = s.get("/api/me", headers={**h, "Authorization": f"Bearer {key}"}).json()
    assert me["local"] is False and me["via"] == "key"
    # a key never opens the admin areas, from this PC's browser or anywhere
    assert s.get("/api/users", headers={**h, "Authorization": f"Bearer {key}"}).status_code == 403
    assert s.remote(headers={"Authorization": f"Bearer {key}", "Origin": "https://app.example"}).get(
        "/v1/models").status_code == 200


@pytest.fixture
def family(make_server, docs):
    """A server with admin + member maria (2 msgs/day, no web/uploads/thinking, Family only) + tom."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--embed-model", "echo")
    set_password(s, "admin-pass-1")
    for c in ("Family", "Work"):
        s.post("/api/kb/collections", json={"name": c})
    with open(docs["recipe.md"], "rb") as f:
        s.post("/api/kb/upload", data={"collection": "Family"}, files={"files": ("recipe.md", f)})
    with open(docs["handbook.txt"], "rb") as f:
        s.post("/api/kb/upload", data={"collection": "Work"}, files={"files": ("handbook.txt", f)})
    r = s.post("/api/users", json={"username": "maria", "password": "maria-pass-1", "limits": {
        "messages_per_day": 2, "tokens_per_day": 100000, "web": False, "docs": True,
        "collections": ["Family"], "uploads": False, "thinking": False}})
    assert r.status_code == 200, r.text
    s.post("/api/users", json={"username": "tom", "password": "tom-pass-123"})
    return s


def test_member_permissions_and_limits(family, docs):
    s = family
    m = s.login("maria", "maria-pass-1")
    me = m.get("/api/me").json()
    assert me["user"]["role"] == "member" and me["usage_today"]["messages"] == 0
    assert m.post("/api/settings/check-update").status_code == 403
    for path in ("/api/models", "/api/keys", "/api/users", "/api/settings", "/api/connect"):
        assert m.get(path).status_code == 403, path
    with open(docs["handbook.txt"], "rb") as f:
        assert m.post("/api/kb/upload", data={"collection": "Family"}, files={"files": ("x.txt", f)}).status_code == 403
    kb = m.get("/api/kb").json()
    assert [c["name"] for c in kb["collections"]] == ["Family"] and not kb["can_edit"]
    # thinking forced off, web ignored
    s.stream("hi", client=m, web_search=True, chat_template_kwargs={"enable_thinking": True})
    req = s.engine_requests()[-1]
    assert req["template_kwargs"] == {"enable_thinking": False} and req["tools"] == []
    img = [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]
    assert m.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": img}]}).status_code == 403
    with open(docs["handbook.txt"], "rb") as f:
        assert m.post("/v1/files/extract", files={"file": ("h.txt", f)}).status_code == 403
    # summaries don't count; 2 messages/day
    path, body = saved_summary(m)
    assert s.post(path, json=body).status_code == 404  # Another account cannot summarize this chat.
    assert m.post(path, json=body).status_code == 200
    # The old header on a normal prompt still uses the second message.
    assert m.post("/v1/chat/completions", headers={"X-Purpose": "summary"},
                  json={"messages": [{"role": "user", "content": "two"}]}).status_code == 200
    r = s.chat("three", client=m)
    assert r.status_code == 429 and "limit of 2 messages" in r.json()["detail"]
    assert m.post("/api/chat", json={"stream": False, "messages": [{"role": "user", "content": "x"}]}).status_code == 429
    # admin sees usage per user; maria sees only hers
    by_user = {r["user"]: r["requests"] for r in s.get("/api/stats?days=1").json()["by_user"]}
    assert by_user.get("maria", 0) >= 3
    mine = m.get("/api/stats?days=1").json()
    assert mine["mine"] and {r["user"] for r in mine["by_user"]} == {"maria"}


def test_member_docs_limited_to_allowed_collections(family):
    s = family
    m = s.login("maria", "maria-pass-1")
    res = m.post("/v1/kb/search", json={"query": "vacation days"}).json()["results"]
    assert {r["collection"] for r in res} <= {"Family"}
    work_id = [d for d in s.get("/api/kb?collection=Work").json()["docs"]][0]["id"]
    assert m.get(f"/api/kb/file/{work_id}").status_code == 403
    s.stream("what is the vacation policy?", client=m, knowledge_base=True)
    req = s.engine_requests()[-1]
    assert "Family" in (req["system"] or "") and "Work" not in (req["system"] or "")


def test_attachment_search(tmp_path):
    from llmserver.accounts import Accounts
    db = Accounts(tmp_path / "search.db")
    db.put_chat("u", "one", {"messages": [{"files": [{"name": "a.csv", "text": "ĐIỆN ÁP"}]},
                                         {"canvas": {"text": "Report 31%"}}]})
    for term in ("a.csv", "điện áp", "31%"):
        assert db.list_chats("u", term)[0]["id"] == "one"
        assert not db.list_chats("v", term)
    assert not db.list_chats("u", "files")
    db.db.close()


def test_private_chats(family):
    s = family
    m, t = s.login("maria", "maria-pass-1"), s.login("tom", "tom-pass-123")
    m.put("/api/chats/c1", content=json.dumps({"title": "Maria secret", "updated": 1, "messages": [{"role": "user", "text": "banana"}]}))
    assert [c["title"] for c in m.get("/api/chats?q=banana").json()["chats"]] == ["Maria secret"]
    assert t.get("/api/chats").json()["chats"] == [] and t.get("/api/chats/c1").status_code == 404
    assert s.get("/api/chats").json()["chats"] == []          # admin doesn't see members' chats either


def test_disable_and_password_change(family):
    s = family
    t = s.login("tom", "tom-pass-123")
    tid = [u for u in s.get("/api/users").json()["users"] if u["username"] == "tom"][0]["id"]
    key = s.post("/api/keys", json={"name": "Tom laptop", "user": tid}).json()["key"]
    tk = s.remote(headers={"Authorization": f"Bearer {key}"})
    assert tk.get("/api/me").json()["user"]["username"] == "tom"   # key acts as its owner
    s.client.patch(f"/api/users/{tid}", json={"disabled": True})
    assert t.get("/api/me").status_code == 401 and tk.get("/api/me").status_code == 401
    m = s.login("maria", "maria-pass-1")
    other = s.login("maria", "maria-pass-1")
    r = m.post("/api/me/password", json={"current": "maria-pass-1", "new": "maria-pass-2"})
    assert r.status_code == 200
    m.cookies.clear()
    m.cookies.set("llm_session", r.cookies.get("llm_session"))  # fresh cookie for this device
    assert m.get("/api/me").status_code == 200        # this device stays signed in
    assert other.get("/api/me").status_code == 401    # other devices are signed out
    assert s.remote().post("/login", json={"username": "maria", "password": "maria-pass-1"}).status_code == 401
    admin_id = s.get("/api/me").json()["user"]["id"]
    assert s.client.delete(f"/api/users/{admin_id}").status_code == 400  # not yourself / last admin


def test_deleted_accounts_keys_stop_working(family):
    s = family
    tid = [u for u in s.get("/api/users").json()["users"] if u["username"] == "tom"][0]["id"]
    key = s.post("/api/keys", json={"name": "Tom phone", "user": tid}).json()["key"]
    s.client.put("/api/chats/mine", content=json.dumps({"title": "admin only", "updated": 1}))
    tk = s.remote(headers={"Authorization": f"Bearer {key}"})
    assert tk.get("/api/me").json()["user"]["username"] == "tom"
    assert s.client.delete(f"/api/users/{tid}").status_code == 200
    assert tk.get("/api/me").status_code == 401 and tk.get("/api/chats").status_code == 401   # never the admin
    listed = [k for k in s.get("/api/keys").json()["keys"] if k["name"] == "Tom phone"]
    assert listed[0]["user"] == "(deleted account)"


def test_an_admin_who_can_sign_in_always_remains(family):
    s = family
    boss = s.post("/api/users", json={"username": "boss", "password": "boss-pass-123", "role": "admin"}).json()
    admin_id = s.get("/api/me").json()["user"]["id"]
    assert s.client.patch(f"/api/users/{admin_id}", json={"disabled": True}).status_code == 200
    r = s.client.delete(f"/api/users/{boss['id']}")      # would leave only a disabled admin
    assert r.status_code == 400 and "last admin" in r.json()["detail"]


def test_organize_private_chats(family):
    maria = family.login("maria", "maria-pass-1")
    tom = family.login("tom", "tom-pass-123")
    for client, cid in [(maria, "a"), (maria, "b"), (tom, "a"), (tom, "c")]:
        assert client.put("/api/chats/" + cid, json={"title": cid, "updated": 1}).is_success
    url = "/api/chats"
    assert maria.patch(url, json={"ids": ["a", "c"], "favorite": True}).status_code == 404
    assert not maria.get(url + "?favorites=true").json()["chats"]
    for bad in ({"folder": " "}, {"folder": "x" * 65}, {"favorite": "false"}, {"user_id": "tom"}):
        assert maria.patch(url, json={"ids": ["a"], **bad}).status_code == 400
    assert maria.patch(url, json={"ids": ["a", "b"], "folder": " Work ", "favorite": True}).is_success
    assert tom.get(url).json()["folders"] == []
    assert not tom.get(url + "?favorites=true").json()["chats"]
    maria.put(url + "/a", json={"title": "Edited", "assistantId": "coder", "updated": 2})
    rows = maria.get(url + "?favorites=true&folder=Work").json()["chats"]
    assert len(rows) == 2 and rows[0]["assistantId"] == "coder"
    assert maria.patch(url, json={"ids": ["a"], "folder": "", "favorite": False}).is_success
    assert [c["id"] for c in maria.get(url + "?folder=").json()["chats"]] == ["a"]
    maria.delete(url + "/b")
    assert not maria.get(url).json()["folders"]


def test_legacy_chat_metadata(tmp_path):
    import sqlite3
    from llmserver.accounts import Accounts

    path = tmp_path / "accounts.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE chats (id TEXT, user_id TEXT, title TEXT, updated REAL, data TEXT, PRIMARY KEY(user_id,id))")
    db.executemany("INSERT INTO chats VALUES (?, 'u', 'Title', ?, ?)",
                   [(str(i), i, '{"assistantId":"old"}') for i in range(502)])
    db.commit()
    db.close()
    accounts = Accounts(path)
    accounts.organize_chats("u", ["0"], {"folder": "Archive", "favorite": True})
    accounts.db.close()
    accounts = Accounts(path)
    # Ordinary sidebar and organization operations must not read message content.
    def guard(action, table, column, *other):
        if action == sqlite3.SQLITE_READ and table == "chats" and column == "data":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    accounts.db.set_authorizer(guard)
    assert len(accounts.list_chats("u")) == 500
    assert accounts.list_chats("u", favorites=True)[0]["assistantId"] == "old"
    assert accounts.list_chats("u", folder="Archive")[0]["id"] == "0"
    accounts.organize_chats("u", ["0"], {"favorite": False})
    accounts.db.close()


def test_member_chat_storage_limit(tmp_path):
    import sqlite3
    from llmserver import turns
    from llmserver.accounts import Accounts
    from fastapi import HTTPException

    path = tmp_path / "accounts.db"
    accounts = Accounts(path)
    assert accounts.create("tom", "tom-password-1")["limits"]["chats_mb"] == 500   # the default
    uid = accounts.create("maria", "maria-password-1", limits={"chats_mb": 1})["id"]
    chat = lambda n: {"title": "t", "messages": [{"role": "user", "text": "x" * n}]}
    accounts.put_chat(uid, "a", chat(600_000))
    with pytest.raises(ValueError, match="limit of 1 MB"):
        accounts.put_chat(uid, "b", chat(600_000))
    assert accounts.get_chat(uid, "b") is None          # nothing half saved
    accounts.put_chat(uid, "b", chat(300_000))
    accounts.put_chat(accounts.admin()["id"], "big", chat(3_000_000))   # the admin has no limit

    # A new background turn is refused too, but a reply already being written is always saved.
    db = sqlite3.connect(tmp_path / "runs.db")
    db.execute("CREATE TABLE events(run TEXT, seq INTEGER, data TEXT)")
    db.execute("ATTACH DATABASE ? AS account", (str(path),))
    revision = accounts.get_chat(uid, "b")["revision"]
    ask = lambda rid, n: turns.begin(db, uid, "b", rid, None, revision, {"role": "user", "text": "x" * n}, None, False)
    with pytest.raises(HTTPException) as refused:
        ask("r1", 300_000)
    assert refused.value.status_code == 413 and "limit of 1 MB" in refused.value.detail
    db.rollback()
    ask("r2", 10)
    db.execute("INSERT INTO events VALUES('r2',1,?)", (json.dumps({"type": "text.delta", "text": "y" * 300_000}),))
    turns.finish(db, "r2", "completed")
    db.commit()
    db.close()
    full = accounts.get_chat(uid, "b")
    assert len(full["messages"][-1]["answer"]) == 300_000

    # Over the limit: shrinking works, growing doesn't, and deleting a chat makes room.
    with pytest.raises(ValueError):
        accounts.put_chat(uid, "c", chat(10))
    accounts.put_chat(uid, "b", {**full, "messages": full["messages"][:-1]})
    accounts.delete_chat(uid, "a")
    accounts.put_chat(uid, "c", chat(600_000))
    accounts.update(uid, limits={"chats_mb": None})     # no limit
    accounts.put_chat(uid, "d", chat(1_500_000))

    # Sizes of chats saved by an older version are filled in at start.
    sizes = "SELECT id, bytes FROM chat_meta WHERE user_id=? ORDER BY id"
    before = dict(accounts.db.execute(sizes, (uid,)).fetchall())
    accounts.db.execute("ALTER TABLE chat_meta DROP COLUMN bytes")
    accounts.db.commit()
    accounts.db.close()
    accounts = Accounts(path)
    after = dict(accounts.db.execute(sizes, (uid,)).fetchall())
    accounts.db.close()
    assert after.keys() == before.keys() and all(abs(after[c] - before[c]) < 100 for c in after)


def test_changing_a_password_has_a_guess_limit(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    for name in ("maria", "tom"):
        s.post("/api/users", json={"username": name, "password": name + "-password-1"}).raise_for_status()
    maria, tom = s.login("maria", "maria-password-1"), s.login("tom", "tom-password-1")
    change = lambda c, current: c.post("/api/me/password", json={"current": current, "new": "new-password-1"}).status_code
    assert [change(maria, "wrong") for _ in range(11)] == [400] * 10 + [429]
    assert change(maria, "maria-password-1") == 429     # not even the right one, until the lock ends
    assert change(tom, "wrong") == 400 and change(tom, "tom-password-1") == 200   # others aren't affected
    s.login("maria", "maria-password-1")                # signing in isn't locked by it


def test_key_creation_requires_valid_owner_when_supplied(make_server):
    s = make_server("--model", "echo")
    admin = s.get("/api/me").json()["user"]
    member = s.post("/api/users", json={"username": "reader", "password": "reader-test-123"}).json()
    for name, fields, owner in (("default", {}, admin), ("explicit", {"user": member["id"]}, member)):
        r = s.post("/api/keys", json={"name": name, **fields}).raise_for_status().json()
        assert (r["user"], r["username"]) == (owner["id"], owner["username"])
        with s.remote(headers={"X-API-Key": r["key"]}) as client:
            assert client.get("/api/me").json()["user"]["id"] == owner["id"]
    s.client.patch("/api/users/" + member["id"], json={"disabled": True}).raise_for_status()
    before = s.get("/api/keys").json()["keys"]
    for bad in (member["id"], "stale", None, "", []):
        assert s.post("/api/keys", json={"name": "invalid", "user": bad}).status_code == 400
    assert s.get("/api/keys").json()["keys"] == before


def test_a_name_and_a_password_in_vietnamese(make_server):
    """Windows' Vietnamese keyboard types an accent as a character of its own, a phone doesn't, and "đạt" was not "Đạt"."""
    import unicodedata
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-12")
    loose = lambda text: unicodedata.normalize("NFD", text)
    for name, password in (("Đạt", "mật khẩu của Đạt"), (loose("Hiền.Trần"), loose("mật khẩu của Hiền"))):
        r = s.post("/api/users", json={"username": name, "password": password})
        assert r.status_code == 200, r.text
        for typed in (name, loose(name), unicodedata.normalize("NFC", name), name.upper(), name.lower()):
            assert s.remote().post("/login", json={"username": typed, "password": password}).status_code == 200, typed
        assert s.remote().post("/login", json={"username": name, "password": unicodedata.normalize("NFC", password)}).status_code == 200
        assert s.remote().post("/login", json={"username": name, "password": loose(password)}).status_code == 200
        assert s.post("/api/users", json={"username": name.upper(), "password": password}).json()["detail"] == "That username is taken"


def test_a_password_kept_by_an_older_version(tmp_path):
    import hashlib
    import unicodedata
    from llmserver.accounts import verify_password
    typed = unicodedata.normalize("NFD", "mật khẩu của tôi")
    kept = "pbkdf2$" + "00" * 16 + "$" + hashlib.pbkdf2_hmac("sha256", typed.encode(), bytes(16), 240_000).hex()
    assert verify_password(typed, kept) and not verify_password("mật khẩu khác", kept) and not verify_password("\ud800", kept)
