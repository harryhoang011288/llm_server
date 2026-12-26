"""Server mode: public HTTPS through a reverse proxy (Caddy) on its own port, internet hardening,
GPU presets, backups, the data folder and the supervisor as a Windows service's program."""
import json
import os
import pathlib
import signal
import sqlite3
import subprocess
import sys
import time
import zipfile

import httpx
import pytest

from conftest import IS_WIN, SERVER, free_port, set_password, wait_http
from test_ops import install_dir, run_supervisor, state, wait_for  # noqa: F401  (fixture + helpers)

PUBLIC = {"Host": "chat.example.com"}  # what Caddy passes on (it keeps the original Host)


def proxied(server, port, ip="203.0.113.7", headers=None, cookies=None) -> httpx.Client:
    """A client that comes in the way Caddy does: on the proxy port, with X-Forwarded-For."""
    h = {**PUBLIC, "X-Forwarded-For": ip, **(headers or {})}
    return httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=h, cookies=cookies, timeout=60)


def public_server(make_server, name=None, config=None):
    pp = free_port()
    s = make_server("--model", "echo", "--proxy-port", pp, "--public-url", "https://chat.example.com",
                    name=name, config=config)
    return s, pp


def test_proxy_port_never_gets_this_pcs_admin_trust(make_server):
    s, pp = public_server(make_server)
    assert s.get("/v1/models").status_code == 200                 # on the VM itself: admin
    # However the proxy is set up (even one that drops X-Forwarded-For and rewrites Host to
    # 127.0.0.1), requests on its port are never "this PC".
    for headers in ({}, {"Host": "127.0.0.1"}, {"Host": f"localhost:{pp}"}):
        c = httpx.Client(base_url=f"http://127.0.0.1:{pp}", headers=headers, timeout=30)
        r = c.get("/v1/models")
        assert r.status_code == 401, (headers, r.text)
        assert c.get("/api/me").status_code == 401
        assert c.post("/api/keys", json={"name": "x"}).status_code == 401
    assert proxied(s, pp).get("/").status_code in (302, 307)      # web page -> sign-in


def test_proxied_sign_in_keys_and_secure_cookie(make_server):
    s, pp = public_server(make_server)
    set_password(s, "a-long-admin-pass")
    c = proxied(s, pp)
    r = c.post("/login", json={"username": "admin", "password": "a-long-admin-pass"})
    assert r.status_code == 200 and r.json()["must_change"] is False
    assert "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    token = r.cookies.get("llm_session")
    me = proxied(s, pp, cookies={"llm_session": token}).get("/api/me").json()
    assert me["user"]["role"] == "admin" and me["local"] is False and me["via"] == "session"
    key = s.post("/api/keys", json={"name": "app"}).json()["key"]
    app = proxied(s, pp, headers={"Authorization": f"Bearer {key}"})
    assert app.get("/v1/models").status_code == 200
    assert app.post("/api/keys", json={"name": "evil"}).status_code == 403
    conn = s.get("/api/connect").json()
    assert conn["public_url"] == "https://chat.example.com"


def test_twelve_character_minimum(make_server):
    s = make_server("--model", "echo")
    r = s.post("/api/users", json={"username": "kim", "password": "elevenchars"})
    assert r.status_code == 400 and "12" in r.json()["detail"]
    assert s.post("/api/users", json={"username": "kim", "password": "twelve-chars"}).status_code == 200
    out = subprocess.run([sys.executable, str(SERVER), "set-password", "--config", str(s.config)],
                         env={**os.environ, "LLM_NEW_PASSWORD": "short-pw-1"}, capture_output=True, text=True)
    assert out.returncode != 0 and "12" in (out.stderr + out.stdout)


def _short_password_server(make_server, public: bool):
    import importlib.util
    spec = importlib.util.spec_from_file_location("llm_server_mod2", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    cfg = {"password_hash": mod.hash_password("old-pw-9ch")}  # from before the 12-character rule
    if public:
        return public_server(make_server, config=cfg)
    return make_server("--model", "echo", config=cfg), None


def test_short_old_password_must_be_changed_on_a_public_server(make_server):
    s, pp = _short_password_server(make_server, public=True)
    c = proxied(s, pp)
    r = c.post("/login", json={"username": "admin", "password": "old-pw-9ch"})
    assert r.status_code == 200 and r.json()["must_change"] is True
    c = proxied(s, pp, cookies={"llm_session": r.cookies.get("llm_session")})
    blocked = c.get("/api/chats")
    assert blocked.status_code == 403 and blocked.json()["password_change_required"]
    assert blocked.headers.get("x-password-change") == "1"
    assert c.get("/", follow_redirects=False).headers["location"] == "/login?change=1"
    assert c.get("/api/me").json()["user"]["must_change"] is True
    assert c.post("/api/me/password", json={"current": "old-pw-9ch", "new": "too-short"}).status_code == 400
    r = c.post("/api/me/password", json={"current": "old-pw-9ch", "new": "a-much-longer-password"})
    assert r.status_code == 200
    c = proxied(s, pp, cookies={"llm_session": r.cookies.get("llm_session")})
    assert c.get("/api/chats").status_code == 200
    assert proxied(s, pp).post("/login", json={"username": "admin", "password": "old-pw-9ch"}).status_code == 401


def test_short_old_password_still_works_in_pc_mode(make_server):
    s, _ = _short_password_server(make_server, public=False)
    r = s.remote().post("/login", json={"username": "admin", "password": "old-pw-9ch"})
    assert r.status_code == 200 and r.json()["must_change"] is False


def test_proxy_needs_a_loopback_host(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    out = subprocess.run([sys.executable, str(SERVER), "serve", "--model", "echo", "--host", "0.0.0.0",
                          "--port", str(free_port()), "--proxy-port", str(free_port()), "--config", str(cfg)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "127.0.0.1" in out.stderr


@pytest.mark.slow
def test_lockout_uses_the_proxys_address_and_survives_a_restart(make_server):
    s, pp = public_server(make_server, name="pub")
    set_password(s, "a-long-admin-pass")
    # A client can't pick its own address: Caddy's entry (the last one) counts.
    bad = proxied(s, pp, ip="1.2.3.4, 198.51.100.9")
    for _ in range(10):
        bad.post("/login", json={"username": "admin", "password": "wrong"})
    assert proxied(s, pp, ip="198.51.100.9").post(
        "/login", json={"username": "admin", "password": "a-long-admin-pass"}).status_code == 429
    assert proxied(s, pp, ip="5.6.7.8, 198.51.100.10").post(
        "/login", json={"username": "admin", "password": "a-long-admin-pass"}).status_code == 200
    s.stop()
    s2, pp2 = public_server(make_server, name="pub")              # same data folder, new process
    assert proxied(s2, pp2, ip="198.51.100.9").post(
        "/login", json={"username": "admin", "password": "a-long-admin-pass"}).status_code == 429


@pytest.mark.parametrize("mb,label,ctx,parallel,file", [
    (8192, "8 GB", 16384, 2, "Qwen3.5-9B-Q4_K_M.gguf"),
    (12288, "12 GB", 65536, 2, "Qwen3.5-9B-Q4_K_M.gguf"),
    (15360, "16 GB", 65536, 4, "Qwen3.5-9B-Q8_0.gguf"),        # Tesla T4 reports 15360 MiB
    (23028, "24 GB", 65536, 4, "Qwen3.5-27B-Q4_K_M.gguf"),     # A10G / L4 report ~23 GB
    (81920, "40 GB or more", 131072, 4, "Qwen3.5-35B-A3B-Q4_K_M.gguf"),
])
def test_settings_from_gpu_memory(mb, label, ctx, parallel, file):
    out = subprocess.run([sys.executable, str(SERVER), "recommend", "--vram-mb", str(mb)],
                         capture_output=True, text=True, check=True)
    r = json.loads(out.stdout)
    assert (r["label"], r["ctx"], r["parallel"]) == (label, ctx, parallel)
    assert r["model_url"].endswith("/" + file) and r["model_url"].startswith("https://huggingface.co/unsloth/")
    assert all("/resolve/main/mmproj-" in u for u in r["vision_urls"])
    assert r["fallback_url"].endswith("/Qwen3.5-9B-Q4_K_M.gguf")


# ---------------------------------------------------------------- backups

def _wait_indexed(s, n):
    end = time.time() + 30
    while time.time() < end:
        docs = s.get("/api/kb").json().get("docs", [])
        if len(docs) >= n and all(d["status"] == "ready" for d in docs):
            return docs
        time.sleep(0.2)
    raise TimeoutError("documents not indexed")


def test_backup_restore_and_retention(make_server, docs, tmp_path):
    backups = tmp_path / "backups"
    s = make_server("--model", "echo", "--backup-dir", backups, "--backup-keep", 2, name="orig")
    set_password(s, "a-long-admin-pass")
    s.post("/api/users", json={"username": "kim", "password": "twelve-chars"})
    s.post("/api/kb/collections", json={"name": "Work"})
    with open(docs["handbook.txt"], "rb") as f:
        s.post("/api/kb/upload", data={"collection": "Work"}, files={"files": ("handbook.txt", f)})
    _wait_indexed(s, 1)
    s.chat("hello")                                               # something in stats.db

    kim = s.login("kim", "twelve-chars")
    memory = {"version": 2, "text": "Port: 8020", "upto": 1,
              "records": [{"kind": "technical", "key": "port", "text": "Port: 8020", "source": 0}]}
    assert kim.put("/api/chats/one", json={"title": "Private", "messages": [{"text": "restored"}],
                                          "memory": memory}).is_success
    assert kim.patch("/api/chats", json={"ids": ["one"], "folder": "Work", "favorite": True}).is_success
    first = s.post("/api/backups?complete=true").json()   # with the documents in the zip
    assert first["ok"] and first["file"].startswith("llm-backup-")
    with zipfile.ZipFile(backups / first["file"]) as z:
        names = set(z.namelist())
        assert {"config.json", "accounts.db", "stats.db", "knowledge/knowledge.db",
                "knowledge/files/Work/handbook.txt", "BACKUP.txt"} <= names
        z.extractall(tmp_path / "restored")
    db = sqlite3.connect(tmp_path / "restored" / "accounts.db")   # a consistent SQLite copy
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert {r[0] for r in db.execute("SELECT username FROM users")} == {"admin", "kim"}
    db.close()

    # The command-line backup works while the server runs; only the newest 2 are kept.
    # Without --log-dir/--kb-dir it finds them next to config.json (the data folder), as installed.
    for extra in (["--log-dir", str(s.dir / "logs"), "--kb-dir", str(s.dir / "knowledge")], []):
        out = subprocess.run([sys.executable, str(SERVER), "backup", "--config", str(s.config), "--backup-dir",
                              str(backups), "--backup-keep", "2", *extra], check=True, capture_output=True, text=True)
        made = out.stdout.split("Backup written: ", 1)[1].split(" (")[0]
        with zipfile.ZipFile(made) as z:
            assert {"stats.db", "knowledge/knowledge.db"} <= set(z.namelist())
            assert list(json.loads(z.read("documents.json"))) == ["knowledge/files/Work/handbook.txt"]
        time.sleep(1.1)
    listed = s.get("/api/backups").json()
    assert listed["enabled"] and len(listed["backups"]) == 2
    assert first["file"] not in [b["file"] for b in listed["backups"]]
    assert [p.read_bytes() for p in backups.rglob("*") if p.is_file() and p.suffix != ".zip"] == [
        pathlib.Path(docs["handbook.txt"]).read_bytes()]   # one copy for both of them
    assert "Backups" not in s.remote().get("/api/backups").text   # admin only (401 here)
    assert s.remote().get("/api/backups").status_code == 401

    # Restoring into another folder works, documents included (their stored paths moved).
    restored = tmp_path / "restored"
    (restored / "logs").mkdir(exist_ok=True)
    os.replace(restored / "stats.db", restored / "logs" / "stats.db")
    s.stop()
    r = make_server("--model", "echo", "--kb-dir", restored / "knowledge", name="restored")
    restored_user = r.login("kim", "twelve-chars")
    assert restored_user.get("/api/chats?favorites=true&folder=Work").json()["chats"][0]["id"] == "one"
    assert restored_user.get("/api/chats/one").json()["messages"][0]["text"] == "restored"
    assert restored_user.get("/api/chats/one").json()["memory"] == memory
    assert r.get("/api/chats/one").status_code == 404
    assert not r.get("/api/chats").json()["folders"]
    d = r.get("/api/kb").json()["docs"][0]
    assert d["name"] == "handbook.txt"
    assert "25 days" in r.get(f"/api/kb/file/{d['id']}").text


def test_backup_schedule_time():
    import importlib.util
    spec = importlib.util.spec_from_file_location("llm_server_mod3", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    b = mod.Backups("/tmp/x", None, None, None, keep=3, hour=3)
    now = time.mktime((2026, 12, 20, 2, 30, 0, 0, 0, -1))
    assert b.seconds_until_next(now) == pytest.approx(1800, abs=1)        # 03:00 today
    now = time.mktime((2026, 12, 20, 9, 0, 0, 0, 0, -1))
    assert b.seconds_until_next(now) == pytest.approx(18 * 3600, abs=3601)  # 03:00 tomorrow (DST-safe)


# ---------------------------------------------------------------- supervisor: data folder + service

@pytest.fixture
def split_install(install_dir):  # noqa: F811
    """The install from test_ops, with its data moved to a separate folder (installer -DataDir)."""
    d, port = install_dir
    data = d.parent / "data"
    data.mkdir()
    os.replace(d / "config.json", data / "config.json")
    (d / "data-dir.txt").write_text(str(data))
    return d, data, port


def test_supervisor_uses_the_data_folder(split_install):
    d, data, port = split_install
    sup = run_supervisor(d)
    try:
        wait_http(f"http://127.0.0.1:{port}/health")
        assert (data / "logs" / "watchdog-state.json").exists()
        assert (data / "accounts.db").exists() and not (d / "accounts.db").exists()
        assert not (d / "logs").exists()
    finally:
        sup.kill()
        if (data / "logs" / "watchdog-state.json").exists():
            pid = json.loads((data / "logs" / "watchdog-state.json").read_text()).get("server_pid")
            try:
                os.kill(pid, signal.SIGKILL if not IS_WIN else signal.SIGTERM)
            except (OSError, TypeError):
                pass


@pytest.mark.skipif(IS_WIN, reason="sends SIGTERM (POSIX); on Windows the service wrapper sends Ctrl+C")
def test_supervisor_stops_the_server_cleanly_when_asked(install_dir):  # noqa: F811
    d, port = install_dir
    sup = run_supervisor(d, LLM_SERVICE="1")
    wait_http(f"http://127.0.0.1:{port}/health")
    server_pid = state(d)["server_pid"]
    sup.send_signal(signal.SIGTERM)                 # what stopping the service does
    assert sup.wait(30) == 0
    assert "asked to stop" in (d / "logs" / "watchdog.log").read_text()
    with pytest.raises(OSError):
        for _ in range(50):
            os.kill(server_pid, 0)                  # the server is gone too, not orphaned
            time.sleep(0.2)


def test_supervisor_as_a_service_exits_with_an_error_when_it_gives_up(install_dir):  # noqa: F811
    d, _ = install_dir
    cfg = json.loads((d / "config.json").read_text())
    cfg["ctx"] = "oops"                             # the server dies at once on every start
    (d / "config.json").write_text(json.dumps(cfg))
    sup = run_supervisor(d, LLM_SERVICE="1")
    try:
        assert sup.wait(90) == 1                    # six starts, slow on a busy PC; non-zero: the service wrapper retries later
        assert state(d)["gave_up"] and state(d)["service"] is True
    finally:
        sup.kill()


def test_supervisor_passes_server_mode_options():
    sys.path.insert(0, str(SERVER.parent / "windows"))
    import supervise
    cmd = supervise.server_command({"model": "echo", "proxy_port": 8001, "public_url": "https://chat.example.com",
                                    "backup_dir": "D:/backups", "backup_keep": 7})
    s = " ".join(cmd)
    assert "--proxy-port 8001" in s and "--public-url https://chat.example.com" in s
    assert "--backup-dir D:/backups --backup-keep 7 --backup-hour 3" in s


def test_installer_has_server_mode():
    subprocess.run([sys.executable, str(SERVER.parent / "windows" / "build.py")], check=True, capture_output=True)
    text = (SERVER.parent / "dist" / "install.ps1").read_text(encoding="ascii")
    for needle in ("[switch]$ServerMode", "Install-ServerParts", "admin off", "header_up X-Forwarded-For {remote_host}",
                   'NT SERVICE\\$Id', "InstallAllUsers=1", "Get-AuthenticodeSignature", "recommend --vram-mb"):
        assert needle in text, needle
    assert "winget" not in text.split("function Install-ServerParts")[1].split("function Install-LLMServer")[0]
    # Folder permissions: icacls "/grant:r ...(OI)(CI)... /T" leaves files with an empty access list
    # (found by the Windows Server install test), so private folders go through Set-PrivateFolder.
    for line in text.splitlines():
        if line.lstrip().startswith("Set-Acl2 ") and "/grant" in line:
            assert '"/T"' not in line, line
    assert text.count("Set-PrivateFolder $") >= 2 and '"/reset", "/T", "/C"' in text
    assert "[switch]$NoPause" in text and "if ($failed) { exit 1 }" in text
