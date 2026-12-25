"""The second sign-in step (codes from an authenticator app) and the log of what admins change."""
import re
import sqlite3
import time

from conftest import set_password
from llmserver import audit, second_step
from llmserver.accounts import Accounts

PW = "admin-pass-1"


def now_code(secret, shift=0):
    return second_step.code(secret, int(time.time()) // 30 + shift)


def turn_on(client, password=PW):
    """Returns the secret, the code it used up and the recovery codes."""
    offer = client.post("/api/me/second-step/new").json()
    used = now_code(offer["secret"])
    r = client.post("/api/me/second-step", json={"secret": offer["secret"], "code": used, "current": password})
    assert r.status_code == 200, r.text
    if token := r.cookies.get("llm_session"):   # Secure, so httpx won't send it over http by itself
        client.cookies.clear()
        client.cookies.set("llm_session", token)
    return offer["secret"], used, r.json()["recovery"]


def sign_in(server, code=None, user="admin", password=PW):
    body = {"username": user, "password": password}
    return server.remote().post("/login", json=body | ({"code": code} if code is not None else {}))


def log(server):
    return [(e["username"], e["action"], e["about"]) for e in server.get("/api/users/log").json()["entries"]]


# ---- the codes themselves

def test_codes_match_the_standard():
    """RFC 6238, appendix B (the last six of its eight digits)."""
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    for t, want in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert second_step.code(secret, t // 30) == want


def test_a_code_works_once_and_only_around_its_time(monkeypatch):
    monkeypatch.setattr(second_step.time, "time", lambda: 30_000_000.0)
    secret, now = second_step.new_secret(), 1_000_000
    saved, codes = second_step.start(secret, now - 5)
    for shift, right in ((0, True), (-1, True), (1, True), (2, False), (-2, False)):
        assert bool(second_step.check(saved, second_step.code(secret, now + shift))) is right
    used = second_step.check(saved, " " + second_step.code(secret, now)[:3] + " " + second_step.code(secret, now)[3:])
    assert used and not second_step.check(used, second_step.code(secret, now))
    assert not second_step.check(used, second_step.code(secret, now - 1)) and second_step.check(used, second_step.code(secret, now + 1))
    for junk in ("", "12345", "１２３４５６", "é", "\udc00", "0" * 5000):
        assert not second_step.check(saved, junk)
    # A recovery code works once, however it's typed, and is never stored as it is.
    assert len(set(codes)) == 8 and not any(c in str(saved) for c in codes)
    left = second_step.check(saved, f" {codes[0].upper().replace('-', ' ')} ")
    assert len(left["recovery"]) == 7 and not second_step.check(left, codes[0]) and second_step.check(left, codes[1])


# ---- signing in

def test_signing_in_with_the_second_step(make_server):
    s = make_server("--model", "echo")
    set_password(s, PW)
    first, second = s.login("admin", PW), s.login("admin", PW)
    # It needs the password and a code that proves the app is set up.
    offer = first.post("/api/me/second-step/new").json()
    assert re.fullmatch(r"otpauth://totp/LLM%20Chat:admin\?secret=[A-Z2-7]{32}&issuer=LLM%20Chat", offer["link"])
    good = {"secret": offer["secret"], "code": now_code(offer["secret"]), "current": PW}
    for wrong in ({"current": "no"}, {"code": "000000"}, {"code": ""}, {"secret": "short"}, {"secret": "1" * 32}, {"secret": None}):
        assert first.post("/api/me/second-step", json=good | wrong).status_code == 400
    assert sign_in(s).status_code == 200
    secret, used, recovery = turn_on(first)
    assert first.get("/api/me").json()["user"]["second_step"] is True      # this device stays signed in
    assert second.get("/api/me").status_code == 401                        # the others don't
    assert s.get("/api/me").json()["user"]["second_step"] is True and secret not in s.get("/api/users").text

    asked = sign_in(s)
    assert asked.status_code == 401 and asked.json()["second_step"] is True and not asked.cookies
    wrong_password = sign_in(s, now_code(secret, 1), password="nope")
    assert wrong_password.status_code == 401 and "second_step" not in wrong_password.json()
    assert sign_in(s, used).status_code == 401                             # when it was turned on
    fresh = now_code(secret, 1)             # kept, not worked out again: the next half minute may start at any line here
    ok = sign_in(s, fresh)
    assert ok.status_code == 200 and ok.cookies.get("llm_session")
    assert sign_in(s, fresh).status_code == 401
    assert sign_in(s, recovery[0]).status_code == 200 and sign_in(s, recovery[0]).status_code == 401

    assert first.request("DELETE", "/api/me/second-step", json={"current": "no"}).status_code == 400
    assert first.request("DELETE", "/api/me/second-step", json={"current": PW}).status_code == 200
    assert sign_in(s).status_code == 200


def test_wrong_codes_lock_the_account_from_every_address(tmp_path):
    """A million codes can be tried from a thousand addresses, so the account has its own count."""
    db = Accounts(str(tmp_path / "accounts.db"))
    uid = db.admin()["id"]
    assert [db.start_attempt("code:" + uid) for _ in range(11)] == [True] * 10 + [False]
    db.close()


def test_the_way_back_in(make_server):
    """A member who lost the phone asks the admin; the admin sets a password on the PC."""
    s = make_server("--model", "echo")
    set_password(s, PW)
    maria = s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).json()
    turn_on(s.login("maria", "maria-password-1"), "maria-password-1")
    assert sign_in(s, user="maria", password="maria-password-1").json().get("second_step")
    admin = s.login("admin", PW)
    assert admin.patch("/api/users/" + maria["id"], json={"limits": {}}).json()["second_step"] is True
    assert admin.patch("/api/users/" + maria["id"], json={"second_step": False}).json()["second_step"] is False
    assert sign_in(s, user="maria", password="maria-password-1").status_code == 200

    turn_on(admin)
    own = admin.get("/api/me").json()["user"]["id"]
    assert admin.patch("/api/users/" + own, json={"second_step": False}).status_code == 400    # a stolen session can't
    set_password(s, "another-pass-1")
    assert sign_in(s, password="another-pass-1").status_code == 200


def test_keys_and_this_pc_need_no_code(make_server):
    s = make_server("--model", "echo")
    assert s.post("/api/me/second-step/new").status_code == 400            # there is no password yet
    set_password(s, PW)
    key = {"Authorization": "Bearer " + s.post("/api/keys", json={"name": "app"}).json()["key"]}
    turn_on(s)                                                              # on the PC, without the password
    assert s.get("/api/me").status_code == 200 and s.remote(headers=key).get("/v1/models").status_code == 200
    assert s.remote(headers=key).post("/api/me/second-step/new").status_code == 403
    assert s.remote(headers=key).request("DELETE", "/api/me/second-step", json={}).status_code == 403


# ---- the admin log

def test_every_change_an_admin_can_make_has_a_name(make_server):
    """A new endpoint must say what the log calls it, or that it changes nothing."""
    from llmserver.api_guard import ADMIN_PATHS
    paths = make_server("--model", "echo").get("/openapi.json").json()["paths"]
    changing = {(m.upper(), p.replace("/app/v1/", "/api/", 1)) for p, methods in paths.items() for m in methods if m != "get"
                and p.replace("/app/v1/", "/api/", 1).startswith((*ADMIN_PATHS, "/api/kb", "/api/me/"))}
    assert len(changing) > 15
    assert changing - set(audit.ACTIONS) == audit.READS
    assert set(audit.ACTIONS) - changing == {("POST", "/login")}


def test_the_log_says_who_changed_what(make_server):
    s = make_server("--model", "echo")
    set_password(s, PW)
    admin = s.login("admin", PW)
    maria = admin.post("/app/v1/users", json={"username": "maria", "password": "maria-password-1"}).json()
    everything = {"username": "maria", "role": "member", "disabled": False, "limits": maria["limits"]}
    admin.patch("/api/users/" + maria["id"], json=everything)                                      # changes nothing
    admin.patch("/api/users/" + maria["id"], json=everything | {"password": "maria-password-2", "limits": {"web": False}})
    member = s.login("maria", "maria-password-2")
    member.post("/api/me/password", json={"current": "maria-password-2", "new": "maria-password-3"})
    key = admin.post("/api/keys", json={"name": "calendar app", "user": maria["id"]}).json()["key"]
    admin.delete("/api/keys/" + admin.get("/api/keys").json()["keys"][0]["id"])
    admin.delete("/api/keys/nope")
    admin.post("/api/settings", json={"brave_api_key": "BSA-secret"})
    admin.post("/api/kb/collections", json={"name": "Manuals"})
    admin.post("/api/kb/upload", data={"collection": "Manuals"}, files=[("files", ("a.txt", b"hello"))])
    did = admin.get("/api/kb?collection=Manuals").json()["docs"][0]["id"]
    admin.delete("/api/kb/docs/" + did)
    admin.post("/api/users", json={"username": "x", "password": "short"})                         # refused
    admin.delete("/api/users/" + maria["id"])
    assert member.get("/api/users/log").status_code in (401, 403)
    assert log(s)[::-1] == [
        ("admin", "Signed in", ""), ("admin", "Added an account", "maria (member)"),
        ("admin", "Changed an account", "maria: limits, new password"), ("maria", "Changed their password", ""),
        ("admin", "Created an API key", "calendar app, for maria"), ("admin", "Deleted an API key", "calendar app"),
        ("admin", "Changed settings", "web search key set"), ("admin", "Added a document collection", "Manuals"),
        ("admin", "Added documents", "Manuals: a.txt"), ("admin", "Deleted a document", "a.txt"),
        ("admin", "Deleted an account", "maria")]
    everything = s.get("/api/users/log").text
    assert key not in everything and "BSA" not in everything and "password-" not in everything
    first = s.get("/api/users/log").json()["entries"][-2]
    assert first["ip"] and abs(first["t"] - time.time()) < 60
    assert [e["n"] for e in s.get(f"/api/users/log?before={first['n']}").json()["entries"]] == [first["n"] - 1]


def test_a_changed_engine_setting_is_logged_with_its_value(make_server):
    s = make_server("--model", "echo")
    s.post("/api/settings", json={"parallel": 3})
    s.post("/api/settings", json={"parallel": 3})
    assert log(s) == [("admin", "Changed settings", "parallel 3")]


def test_too_many_wrong_passwords_are_logged_once(make_server):
    s = make_server("--model", "echo")
    set_password(s, PW)
    db = sqlite3.connect(s.config.parent / "accounts.db")
    bad = s.remote()
    ip = bad.post("/login", json={"username": "typed-my-password-here", "password": "x"})
    assert ip.status_code == 401
    with db:
        db.execute("INSERT INTO login_failures SELECT ip, t FROM login_failures, (SELECT 1 UNION SELECT 2 UNION SELECT 3), (SELECT 1 UNION SELECT 2 UNION SELECT 3)")
    db.close()
    assert [bad.post("/login", json={"username": "typed-my-password-here", "password": "x"}).status_code for _ in range(3)] == [429] * 3
    assert log(s) == [("", "Sign-ins blocked after too many wrong passwords", "")]


def test_the_log_stays_small(tmp_path, monkeypatch):
    db = Accounts(str(tmp_path / "accounts.db"))
    monkeypatch.setattr(audit, "KEEP_ROWS", 3)
    for i in range(5):
        db.log_admin("admin", "1.2.3.4", "Changed settings", f"line {i}\nwith a break " + "x" * 500)
    assert [e["about"][:12] for e in db.admin_log()] == ["line 4 with ", "line 3 with ", "line 2 with "]
    assert max(len(e["about"]) for e in db.admin_log()) == 200
    monkeypatch.setattr(audit.time, "time", lambda now=time.time(): now + 366 * 86400)
    db.log_admin("admin", "1.2.3.4", "Changed settings", "a year later")
    assert [e["about"] for e in db.admin_log()] == ["a year later"]
    db.close()


def test_a_full_disk_does_not_undo_the_change(capsys):
    class Full:
        def log_admin(self, *args):
            raise sqlite3.OperationalError("database or disk is full")
    from types import SimpleNamespace as N
    request = N(method="POST", scope={"route": N(path="/api/backups")}, state=N(user={"username": "admin", "role": "admin"}))
    audit.record(Full(), request, 200, "1.2.3.4")
    assert "Couldn't write the admin log" in capsys.readouterr().out
