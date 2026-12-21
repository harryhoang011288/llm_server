"""Draft model (speculative decoding: draft.py + engine flags + Settings) and the self-check
(selfcheck.py + GET /api/selfcheck). Fast unit tests first, then servers with the fake engine."""
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import FAKE_ENGINE, ROOT, set_password, write_gguf

sys.path.insert(0, str(ROOT))
from llmserver import draft as dm  # noqa: E402
from llmserver import selfcheck as sc  # noqa: E402

MB = 1024 * 1024


@pytest.fixture
def pair(tmp_path):
    """A main model and a draft of its family (sizes 400 MB / 50 MB, sparse files)."""
    return (write_gguf(tmp_path / "Main-9B.gguf", size=400 * MB),
            write_gguf(tmp_path / "Main-0.8B.gguf", size=50 * MB))


# ---------------------------------------------------------------- draft.py

def test_gguf_info_reads_the_header(tmp_path):
    info = dm.gguf_info(str(write_gguf(tmp_path / "x.gguf", arch="qwen35moe", vocab=500, experts=64, size=MB)))
    assert info["arch"] == "qwen35moe" and info["vocab"] == 500 and info["experts"] == 64
    assert info["tokenizer"] == ("gpt2", "qwen35", None, 499) and info["size"] == MB
    (tmp_path / "bad.gguf").write_bytes(b"GGUF\x03\x00")          # cut short
    (tmp_path / "txt.gguf").write_text("not a model")
    assert dm.gguf_info(str(tmp_path / "bad.gguf")) is None and dm.gguf_info(str(tmp_path / "txt.gguf")) is None
    assert dm.gguf_info(str(tmp_path / "missing.gguf")) is None


def test_plan_says_when_and_why_not(tmp_path, pair):
    main, draft = map(str, pair)
    assert dm.plan(main, draft, "gpu") == {"use": True, "model": "Main-0.8B.gguf", "reason": ""}
    why = lambda **kw: dm.plan(**{"model": main, "draft": draft, "device": "gpu", **kw})["reason"]
    assert dm.plan(main, None, "gpu")["reason"].startswith("No draft model")
    assert why(enabled=False) == "Turned off in Settings."
    cpu = dm.plan(main, draft, "cpu")
    assert cpu["use"] and "prose" in cpu["note"]                     # allowed, with what to expect
    assert "missing" in why(draft=str(tmp_path / "gone.gguf"))
    assert "main model itself" in why(draft=main)
    other = write_gguf(tmp_path / "Llama-1B.gguf", vocab=900, tokenizer="llama", size=10 * MB)
    assert "same model family" in why(draft=str(other))
    big = write_gguf(tmp_path / "Main-4B.gguf", size=200 * MB)
    assert "too big" in why(draft=str(big))
    moe = write_gguf(tmp_path / "Main-35B-A3B.gguf", arch="qwen35moe", experts=256, size=900 * MB)
    assert "mixture-of-experts" in why(model=str(moe))
    assert "couldn't be read" in why(model=str(tmp_path / "nope.gguf"))


def test_draft_args_use_current_engine_flags():
    a = dm.draft_args("/m/d.gguf")
    assert a[:4] == ["-md", "/m/d.gguf", "--spec-type", "draft-simple"]  # without --spec-type, -md does nothing
    assert "--spec-draft-n-max" in a and "-ngld" in a and "--draft-max" not in a   # old name: removed upstream
    assert "-ctkd" not in a and dm.draft_args("d", "q8_0")[-4:] == ["-ctkd", "q8_0", "-ctvd", "q8_0"]


def test_supervisor_passes_the_draft_settings():
    sys.path.insert(0, str(ROOT / "windows"))
    import supervise
    base = {"model": "m.gguf"}
    assert "--draft-model" not in supervise.server_command(base)
    cmd = supervise.server_command({**base, "draft_model": "/x/d.gguf"})
    assert cmd[cmd.index("--draft-model") + 1] == "/x/d.gguf" and "--no-draft" not in cmd
    assert "--no-draft" in supervise.server_command({**base, "draft_model": "/x/d.gguf", "draft": False})


# ---------------------------------------------------------------- selfcheck.py (unit)

class FakeEngine:
    def __init__(self, alive=True, health=200):
        self.proc = type("P", (), {"pid": 42, "returncode": None if alive else 3,
                                   "poll": lambda s: None if alive else 3})()
        self.base, self.name = "http://x", "m.gguf"
        self.client = type("C", (), {"get": lambda s, url, timeout: type("R", (), {"status_code": health})()})()


class Holder:
    def __init__(self, status="ok", engine=None, error=None, watch=None, draft=None, args=None):
        self.status, self.backend, self.error, self.watch = status, engine, error, watch or {}
        self.draft, self.args, self.vision = draft, args, True


def test_engine_check_says_what_is_wrong():
    assert sc.check_engine(Holder("loading"), "restart")["status"] == "warn"
    r = sc.check_engine(Holder("error", error="out of memory"), "restart it")
    assert r["status"] == "fail" and "out of memory" in r["detail"] and "restart it" in r["fix"]
    assert sc.check_engine(Holder(engine=FakeEngine()), "")["status"] == "ok"
    assert sc.check_engine(Holder(engine=FakeEngine(alive=False)), "")["status"] == "fail"
    assert sc.check_engine(Holder(engine=FakeEngine(health=503)), "")["status"] == "warn"
    recent = {"restarts": 2, "last": {"time": time.time() - 600, "reason": "the engine exited unexpectedly"}}
    r = sc.check_engine(Holder(engine=FakeEngine(), watch=recent), "")
    assert r["status"] == "warn" and "10 minutes ago" in r["detail"] and "exited unexpectedly" in r["detail"]


def test_draft_check_rows():
    args = type("A", (), {"llama_server": "x"})()
    row = lambda **d: sc.check_draft(Holder(draft={"enabled": True, "drafted": 0, "accepted": 0, **d}, args=args))
    assert row(model=None)["status"] == "off"
    assert row(model="d.gguf", use=True, drafted=100, accepted=70)["detail"].endswith("70% of its guesses so far.")
    assert row(model="d.gguf", use=True, drafted=1000, accepted=200)["status"] == "warn"   # it may not save time
    assert row(model="d.gguf", use=False, enabled=False)["status"] == "off"
    assert row(model="d.gguf", use=False, reason="Starts with the model.")["status"] == "off"
    assert row(model="d.gguf", use=False, reason="It isn't from the same family")["status"] == "warn"
    assert sc.check_draft(Holder(draft={"model": None}, args=type("A", (), {"llama_server": None})())) is None


def test_disk_check_thresholds(tmp_path, monkeypatch):
    usage = type("U", (), {})
    for free, want in ((50, "ok"), (5, "warn"), (1, "fail")):
        u = usage(); u.free, u.total, u.used = free * sc.GB, 100 * sc.GB, 0
        monkeypatch.setattr(sc.shutil, "disk_usage", lambda p, u=u: u)
        r = sc.check_disk([("data folder", str(tmp_path)), ("models", str(tmp_path / "not-made-yet"))])
        assert r["status"] == want and r["detail"].count("free of") == 1 and "data folder, models" in r["detail"]


def test_backup_check(tmp_path):
    from llmserver.backups import Backups
    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    assert sc.check_backups(None, server_mode=True)["status"] == "fail"
    assert sc.check_backups(None, server_mode=False)["status"] == "off"
    b = Backups(str(tmp_path / "bk"), str(cfg), None, str(tmp_path / "kb"), 3, 3, None)
    r = sc.check_backups(b, True)
    assert r["status"] == "warn" and r["action"] == "backup"
    b.run()
    assert sc.check_backups(b, True)["status"] == "ok"
    old = time.time() - 30 * 3600
    for f in (tmp_path / "bk").iterdir():
        os.utime(f, (old, old))
    assert "missed" in sc.check_backups(b, True)["detail"]
    b.last = {"time": time.time(), "ok": False, "error": "disk full"}
    r = sc.check_backups(b, True)
    assert r["status"] == "fail" and "disk full" in r["detail"]


@pytest.fixture
def tls_server(tmp_path, monkeypatch):
    """A TLS server on localhost with a fresh self-signed certificate (as Caddy's tls internal would be)."""
    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-days", "60", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-addext", "basicConstraints=critical,CA:TRUE"], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(crt), str(key))
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    stop = threading.Event()

    def serve():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                c, _ = srv.accept()
            except OSError:
                continue
            try:
                with ctx.wrap_socket(c, server_side=True) as t:
                    t.recv(1)
            except (OSError, ssl.SSLError):
                pass
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(sc, "TLS_PORT", srv.getsockname()[1])
    yield crt
    stop.set()
    srv.close()


def test_https_check(tls_server, monkeypatch):
    assert sc.check_https(None, False, "") is None                 # not a public server: no row
    r = sc.check_https("https://localhost", True, "Restart Caddy.")
    assert r["status"] == "warn" and "tls internal" in r["detail"]  # works, but browsers warn
    r = sc.check_https("https://localhost", False, "Restart Caddy.")
    assert r["status"] == "fail" and "isn't trusted" in r["detail"] and "Restart Caddy." in r["fix"]
    r = sc.check_https("https://localhost", True, "", now=time.time() + 90 * 86400)
    assert r["status"] == "fail" and "expired" in r["detail"]
    monkeypatch.setenv("SSL_CERT_FILE", str(tls_server))           # now the certificate is trusted
    r = sc.check_https("https://localhost", False, "")
    assert r["status"] == "ok" and "days left" in r["detail"] and "reaches this server" in r["detail"], r
    r = sc.check_https("https://localhost", False, "Restart Caddy.", now=time.time() + 50 * 86400)
    assert r["status"] == "warn" and "renews" in r["detail"]        # 10 days left: Caddy should have renewed
    monkeypatch.setattr(sc, "TLS_PORT", 9)                          # nothing listens: Caddy is down
    r = sc.check_https("https://localhost", False, "Restart Caddy.")
    assert r["status"] == "fail" and "doesn't answer" in r["detail"]


# ---------------------------------------------------------------- with the server

def engine_args(s) -> list:
    return json.loads(s.engine_log().splitlines()[0].split("args: ", 1)[1])


def wait_ready(s, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        h = s.get("/health").json()
        if h["status"] == "ok":
            return h
        time.sleep(0.2)
    raise AssertionError("model didn't come back")


def test_engine_runs_with_the_draft_and_settings_switch_it(make_server, pair, tmp_path):
    main, draft = pair
    s = make_server("--llama-server", FAKE_ENGINE, "--model", main, "--draft-model", draft,
                    "--models-dir", tmp_path, config={"draft_model": str(draft)})
    a = engine_args(s)
    assert a[a.index("-md") + 1] == str(draft) and a[a.index("--spec-type") + 1] == "draft-simple"
    assert a[a.index("-ctkd") + 1] == a[a.index("-ctk") + 1] == "q8_0"   # the draft's cache like the model's
    text, events = s.stream("hi")
    assert not any("draft" in e for e in events)                    # engine-only numbers stay inside
    d = s.get("/api/settings").json()["draft"]
    assert d["use"] and d["model"] == "Main-0.8B.gguf" and (d["drafted"], d["accepted"]) == (10, 7)
    models = {m["name"]: m for m in s.get("/api/models").json()["models"]}
    assert models["Main-0.8B.gguf"]["draft"] and not models["Main-9B.gguf"]["draft"]
    # Off in Settings: the engine restarts without it, and the choice is saved
    assert s.post("/api/settings", json={"draft": False}).status_code == 200
    wait_ready(s)
    assert "-md" not in engine_args(s)
    d = s.get("/api/settings").json()["draft"]
    assert not d["use"] and d["reason"] == "Turned off in Settings." and not d["enabled"]
    assert json.loads(s.config.read_text())["draft"] is False
    # Another draft model from the models folder; outside it or the model in use: refused
    assert s.post("/api/settings", json={"draft_model": "../x.gguf"}).status_code == 400
    assert s.post("/api/settings", json={"draft_model": "Main-9B.gguf"}).status_code == 400
    assert s.post("/api/settings", json={"draft_model": "", "draft": True}).status_code == 200
    wait_ready(s)
    assert json.loads(s.config.read_text())["draft_model"] == ""
    assert s.get("/api/settings").json()["draft"]["reason"].startswith("No draft model")


def test_draft_is_skipped_when_it_cant_help(make_server, tmp_path):
    main = write_gguf(tmp_path / "Main-9B.gguf", size=400 * MB)
    other = write_gguf(tmp_path / "Other-1B.gguf", vocab=900, tokenizer="llama", size=10 * MB)
    s = make_server("--llama-server", FAKE_ENGINE, "--model", main, "--draft-model", other)
    assert "-md" not in engine_args(s)
    assert "same model family" in s.get("/api/settings").json()["draft"]["reason"]
    moe = write_gguf(tmp_path / "Main-35B-A3B.gguf", arch="qwen35moe", experts=256, size=900 * MB)
    m = make_server("--llama-server", FAKE_ENGINE, "--model", moe,
                    "--draft-model", write_gguf(tmp_path / "Main-0.8B.gguf", size=50 * MB), name="moe")
    assert "-md" not in engine_args(m) and "mixture-of-experts" in m.get("/api/settings").json()["draft"]["reason"]


def test_engine_that_refuses_the_draft_runs_without_it(make_server, pair):
    main, draft = pair
    s = make_server("--llama-server", FAKE_ENGINE, "--model", main, "--draft-model", draft,
                    env={"FAKE_REFUSE_DRAFT": "1"})
    assert "-md" not in engine_args(s) and s.stream("hi")[0]
    d = s.get("/api/settings").json()["draft"]
    assert not d["use"] and "didn't start with it" in d["reason"] and "--spec-type" in d["reason"]
    row = next(c for c in s.get("/api/selfcheck").json()["checks"] if c["id"] == "draft")
    assert row["status"] == "warn"


def test_selfcheck_endpoint(make_server, tmp_path):
    s = make_server("--model", "echo", "--embed-model", "echo", "--backup-dir", tmp_path / "bk",
                    config={"server_mode": False})
    j = s.get("/api/selfcheck").json()
    rows = {c["id"]: c for c in j["checks"]}
    assert rows["engine"]["status"] == "ok" and rows["model"]["status"] == "ok"
    assert rows["embeddings"]["status"] == "ok" and rows["disk"]["status"] in ("ok", "warn", "fail")
    assert rows["backups"]["status"] in ("ok", "warn") and "https" not in rows and "draft" not in rows
    assert j["summary"] in ("ok", "warn", "fail")
    # Admin only: members and API keys get 403
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-12"})
    assert s.login("maria", "maria-pass-12").get("/api/selfcheck").status_code == 403
    key = s.post("/api/keys", json={"name": "app"}).json()["key"]
    assert s.remote(headers={"Authorization": f"Bearer {key}"}).get("/api/selfcheck").status_code == 403


def test_page_files_present():
    page = (ROOT / "static" / "index.html").read_text()
    for name in ("app-voice.js", "app-export.js", "app-selfcheck.js"):
        assert f'src="/static/{name}"' in page and (ROOT / "static" / name).exists()
    assert Path(ROOT / "static" / "app-voice.js").read_text().count("isSecureContext") == 1


def test_combined_settings_are_validated_before_restart(make_server, pair, tmp_path):
    main, draft = pair
    s = make_server("--llama-server", FAKE_ENGINE, "--model", main, "--models-dir", tmp_path)
    before = s.get("/health").json()
    original = s.config.read_bytes()
    wrong = write_gguf(tmp_path / "wrong.gguf", tokenizer="wrong", size=MB)
    for bad in ({"draft_model": wrong.name}, {"draft": "false"}, {"draft_model": 42},
                {"ctx": 8192.5}, {"parallel": True}, {"ctx": None}):
        body = {"parallel": 4, "ctx": 24576, "brave_api_key": "test", **bad}
        assert s.post("/api/settings", json=body).status_code == 400
        assert s.get("/health").json()["engine_pid"] == before["engine_pid"]
        assert s.config.read_bytes() == original
    body = {"parallel": 4, "ctx": 24576, "draft": True, "draft_model": draft.name}
    assert s.post("/api/settings", json=body).status_code == 200
    assert s.post("/api/settings", json={"ctx": 4096}).status_code == 409
    h = wait_ready(s)
    assert h["parallel"] == 4 and h["ctx"] == 24576
    assert "-md" in engine_args(s)
    assert json.loads(s.config.read_text())["draft_model"] == str(draft)


def test_failed_engine_change_recovers_previous_config(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--ctx", 8192,
                    env={"FAKE_OOM_CTX": "65536"})
    original = s.config.read_bytes()
    assert s.post("/api/settings", json={"ctx": 65536, "parallel": 4, "brave_api_key": "new"}).status_code == 200
    h = wait_ready(s)
    assert h["ctx"] == 8192 and h["parallel"] != 4
    assert s.config.read_bytes() == original
    j = s.get("/api/settings").json()
    assert "Insufficient memory" in j["settings_error"] and not j["brave_key_set"]
    assert s.stream("still working")[0]


def test_backup_integrity_and_cache_invalidation(tmp_path, monkeypatch):
    import zipfile
    from llmserver.backups import Backups

    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    b = Backups(str(tmp_path / "bk"), str(cfg), None, None)
    archive = Path(b.dest) / b.run()["file"]
    assert sc.check_backups(b, True)["status"] == "ok"
    with monkeypatch.context() as patch:
        patch.setattr(zipfile.ZipFile, "testzip", lambda self: pytest.fail("unchanged archive rescanned"))
        assert sc.check_backups(b, True)["status"] == "ok"
    archive.write_bytes(b"truncated")
    assert sc.check_backups(b, True)["status"] == "fail"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("BACKUP.txt", "instructions")
        z.writestr("config.json", "original")
    archive.write_bytes(archive.read_bytes().replace(b"original", b"modified"))
    assert sc.check_backups(b, True)["status"] == "fail"
