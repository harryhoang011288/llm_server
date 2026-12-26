"""Release metadata, offline upgrade/restore and explicit update checks."""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile

import httpx
import pytest

from conftest import ROOT, SERVER
from llmserver import releases
from tools import rollback


def test_release_identity(make_server):
    s = make_server("--model", "echo")
    version = (ROOT / "VERSION").read_text().strip()
    assert s.get("/health").json()["app_version"] == version
    assert s.get("/api/version").json() == {"version": "0.9.0"}
    assert subprocess.check_output([sys.executable, SERVER, "--version"], text=True).strip() == f"LLM Server {version}"


def test_manual_update(monkeypatch):
    monkeypatch.setattr(releases, "VERSION", "1.9.0")
    monkeypatch.setenv("LLM_RELEASE_TOKEN", "example")
    release = {"tag_name": "v1.10.0"}

    def get(url, **opts):
        assert url == "https://api.github.com/repos/harryhoang011288/llm_server/releases/latest"
        assert opts["headers"]["Authorization"] == "Bearer example"
        assert opts["timeout"] and not opts["follow_redirects"]
        return httpx.Response(200, json=release, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    assert releases.check_update() == {"available": True, "current": "1.9.0", "latest": "1.10.0"}
    for tag in ("v1.9.0", "v1.8.9"):
        release["tag_name"] = tag
        assert not releases.check_update()["available"]
    for tag in ("v1.09.0", "v2.0.0-alpha", "bad", None):
        release["tag_name"] = tag
        with pytest.raises(ValueError):
            releases.check_update()


def stage(root, version, schema="1"):
    folder = root / (".install-" + version)
    app = folder / "app"
    (app / "static").mkdir(parents=True)
    (app / "static/index.html").write_text("chat")
    (app / "llm_server.py").write_text("pass")
    (app / "VERSION").write_text(version)
    (app / "DATA_FORMAT").write_text(schema)
    (folder / "rollback.py").write_bytes((ROOT / "tools/rollback.py").read_bytes())
    return folder


def test_upgrade_repair_and_restore(tmp_path):
    data = tmp_path / "accounts.db"
    data.write_bytes(b"untouched")
    rollback.install(stage(tmp_path, "1.0.0"))
    rollback.install(stage(tmp_path, "1.1.0"))
    repair = stage(tmp_path, "1.1.1")
    (repair / "app/VERSION").write_text("1.1.0")
    rollback.install(repair)
    subprocess.run([sys.executable, "-I", tmp_path / "rollback.py", "--restore"], check=True)
    assert (tmp_path / "app/VERSION").read_text() == "1.0.0"
    assert (tmp_path / "app.previous/VERSION").read_text() == "1.1.0"
    assert data.read_bytes() == b"untouched"
    with pytest.raises(ValueError):
        rollback.rollback(tmp_path)


def test_undo_a_failed_update(tmp_path):
    """App, engine, scripts and settings go back, with the same or a newer version number."""
    data = tmp_path / "data"
    data.mkdir()
    first = stage(tmp_path, "1.0.0")
    (first / "run.sh").write_text("run 1")
    rollback.install(first)
    rollback.finish(first, data)
    for number, version in enumerate(("1.0.0", "1.1.0")):
        (tmp_path / "app/marker").write_text("works")
        (data / "config.json").write_text("before")
        (tmp_path / "engine").mkdir(exist_ok=True)
        (tmp_path / "engine/VERSION.txt").write_text("old engine")
        update = stage(tmp_path, version)
        (update / "run.sh").write_text("run 2")
        rollback.install(update)
        assert not (tmp_path / "app/marker").exists() and (tmp_path / "run.sh").read_text() == "run 2"
        (tmp_path / "engine").rename(tmp_path / "engine.replaced")
        (tmp_path / "engine").mkdir()
        (data / "config.json").rename(data / rollback.SAVED_CONFIG)
        (data / "config.json").write_text("after")
        rollback.undo(update, data)
        assert (tmp_path / "app/marker").read_text() == "works" and (tmp_path / "run.sh").read_text() == "run 1"
        assert (tmp_path / "app/VERSION").read_text() == "1.0.0"
        assert (tmp_path / "engine/VERSION.txt").read_text() == "old engine"
        assert [(p.name, p.read_text()) for p in data.iterdir()] == [("config.json", "before")]
        rollback.finish(update, data)
        assert not update.exists() and not (tmp_path / "engine.replaced").exists()
    damaged = stage(tmp_path, "1.1.0")
    (damaged / "app/llm_server.py").write_text("def broken(")
    (tmp_path / "app/marker").write_text("works")
    with pytest.raises(SyntaxError):    # put back by install() itself; undo() leaves that alone
        rollback.install(damaged)
    rollback.undo(damaged, data)
    assert (tmp_path / "app/marker").read_text() == "works"
    changed = stage(tmp_path, "1.2.0", "2")
    rollback.install(changed)
    with pytest.raises(ValueError):  # the new version may have converted the data
        rollback.undo(changed, data)


def test_stopped_checks_the_port_and_supervisor_without_a_connect_timeout(tmp_path, monkeypatch):
    def no_connect(*args, **kwargs):
        pytest.fail("A fresh install must not depend on a timely connection refusal")
    monkeypatch.setattr(socket, "create_connection", no_connect)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen()
        assert not rollback.stopped(port, tmp_path)
    assert rollback.stopped(port, tmp_path)
    with (tmp_path / "supervisor.lock").open("w+b") as lock:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        assert not rollback.stopped(port, tmp_path)
    assert rollback.stopped(port, tmp_path)


def test_wait_for_idle_and_health(monkeypatch):
    reports = []
    monkeypatch.setattr(rollback, "health", lambda port: reports.pop(0) if len(reports) > 1 else reports[0])
    monkeypatch.setattr(rollback.time, "sleep", lambda s: None)
    busy, idle = {"status": "ok", "active": 1, "waiting": 0}, {"status": "ok", "active": 0, "waiting": 0}
    reports[:] = [busy, busy, idle]
    assert rollback.wait_idle(1) and len(reports) == 1
    for report in (busy, {**idle, "waiting": 1}, {"status": "ok"}):
        reports[:] = [report]
        assert not rollback.wait_idle(1, seconds=0)
    for report in (None, {"status": "error"}, {"status": "loading"}):    # nothing that worked to go back to
        reports[:] = [report]
        assert not rollback.wait_idle(1)
    reports[:] = [None, {"status": "loading"}, {"status": "error"}, {"status": "loading"}, idle]
    assert rollback.wait_healthy(1)                                      # one bad moment isn't a failure
    reports[:] = [{"status": "loading"}, {"status": "error"}]
    assert not rollback.wait_healthy(1)
    reports[:] = [{"status": "loading"}]
    assert not rollback.wait_healthy(1, seconds=0)


def test_install_checks_the_configured_model_and_a_complete_reply(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"model": str(tmp_path / "desired.gguf")}))
    report = {"status": "ok", "model": "other.gguf"}
    monkeypatch.setattr(rollback, "health", lambda port: report)
    monkeypatch.setattr(rollback, "trial_completion", lambda port: True)
    assert not rollback.wait_healthy(1, data=tmp_path)
    report["model"] = "desired.gguf"
    assert rollback.wait_healthy(1, data=tmp_path)
    monkeypatch.setattr(rollback, "trial_completion", lambda port: False)
    assert not rollback.wait_healthy(1, data=tmp_path)
    (tmp_path / "logs").mkdir()
    note = tmp_path / "logs/handover.json"
    note.write_text(json.dumps({"held": True, "probe": "failed"}))
    assert not rollback.wait_healthy(1, data=tmp_path)
    note.write_text(json.dumps({"held": True, "probe": "ready"}))
    assert rollback.wait_healthy(1, data=tmp_path)


def test_private_probe_requires_text_and_finish_reason():
    from types import SimpleNamespace
    from llmserver.server import probe
    stop = {"finish_reason": "stop"}
    for chunks in (["only partial"], [stop], ["answer", {"error": "failed"}, stop], ["answer", stop]):
        model = SimpleNamespace(stream=lambda *a, **kw: iter(chunks))
        assert probe(model, threading.Event()) == (chunks == ["answer", stop])


def test_refuse_incompatible_or_incomplete_release(tmp_path):
    rollback.install(stage(tmp_path, "1.0.0"))
    rollback.install(stage(tmp_path, "2.0.0", "2"))
    with pytest.raises(ValueError):
        rollback.rollback(tmp_path)
    with pytest.raises(ValueError):
        rollback.install(stage(tmp_path, "1.9.9"))
    broken = stage(tmp_path, "2.1.0", "2")
    (broken / "app/static/index.html").unlink()
    with pytest.raises(ValueError):
        rollback.install(broken)
    assert (tmp_path / "app/VERSION").read_text() == "2.0.0"


def real_stage(root, data_format=None):
    """The app itself, staged as an installer does."""
    folder = root / ".install-real"
    app = folder / "app"
    skip = shutil.ignore_patterns("__pycache__")
    for name in ("llmserver", "static", "office_tools"):
        shutil.copytree(ROOT / name, app / name, ignore=skip)
    for name in ("llm_server.py", "VERSION", "DATA_FORMAT"):
        shutil.copy(ROOT / name, app)
    if data_format:
        (app / "DATA_FORMAT").write_text(data_format)
    shutil.copy(ROOT / "tools/rollback.py", folder)
    return folder


def helper(folder, *args):
    return subprocess.run([sys.executable, "-I", str(folder / "rollback.py"), *map(str, args)],
                          capture_output=True, text=True, timeout=180)


def test_trial_uses_the_servers_python(tmp_path):
    name = os.path.basename(rollback.trial_python(tmp_path)).lower()
    if os.name != "nt":
        assert rollback.trial_python(tmp_path) == sys.executable
        return
    assert name == "pythonw.exe"
    (tmp_path / "llmserver-service.exe").touch()
    assert rollback.trial_python(tmp_path) == sys.executable


def remove_trial(folder):
    for attempt in range(50):   # Windows: a killed server's files stay in use for a moment
        try:
            return shutil.rmtree(folder / "trial")
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.1)


def test_trial_start(tmp_path):
    folder = real_stage(tmp_path)
    r = helper(folder, "--try-staged")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in folder.iterdir()) == ["app", "rollback.py", "trial"]     # nothing to install by mistake
    remove_trial(folder)
    page = folder / "app/static/index.html"
    good = page.read_text(encoding="utf-8")
    page.write_text("")
    r = helper(folder, "--try-staged")
    assert r.returncode and "chat page is empty" in r.stderr
    page.write_text(good, encoding="utf-8")
    remove_trial(folder)
    with open(folder / "app/llmserver/api.py", "a") as f:
        f.write("\nraise SystemExit('BROKEN')\n")
    r = helper(folder, "--try-staged")
    assert r.returncode and "it ended with code 1" in r.stderr and "BROKEN" in r.stderr


def rows(path):
    con = sqlite3.connect(path)
    try:
        return [r[0] for r in con.execute("select x from t")]
    finally:
        con.close()


def add_row(path, value):
    con = sqlite3.connect(path)
    with con:
        con.execute("create table if not exists t (x)")
        con.execute("insert into t values (?)", (value,))
    con.close()


def some_data(folder):
    (folder / "knowledge/files").mkdir(parents=True)
    (folder / "logs").mkdir()
    (folder / "config.json").write_text('{"port": 1, "name": "before"}')
    for db in ("accounts.db", "logs/stats.db", "knowledge/knowledge.db"):
        add_row(folder / db, "before")
    (folder / "knowledge/files/a.txt").write_text("before")
    return folder


def test_update_that_changes_the_data_format_goes_back_with_the_data(tmp_path):
    data = some_data(tmp_path / "data")
    root = tmp_path / "inst"
    installed = stage(root, "1.0.0", "1")
    rollback.install(installed)
    rollback.finish(installed, data)
    folder = real_stage(root)
    assert helper(folder, "--backup-running", data).stdout == "" and not (data / "backups").exists()    # too early
    r = helper(folder, "--backup-stopped", data)
    assert r.returncode == 0 and len(list((data / "backups").glob("*.zip"))) == 1, r.stdout + r.stderr
    assert helper(folder, "--install-staged").returncode == 0
    add_row(data / "accounts.db", "converted")
    (data / "knowledge/files/b.txt").write_text("new")
    r = helper(folder, "--undo-staged", data)
    assert r.returncode == 0, r.stdout + r.stderr
    assert rows(data / "accounts.db") == ["before"] and [p.name for p in (data / "knowledge/files").iterdir()] == ["a.txt"]
    kept = next(data.glob("before-restore-*"))
    assert rows(kept / "accounts.db") == ["before", "converted"] and (kept / "knowledge/files/b.txt").exists()
    assert (root / "app/DATA_FORMAT").read_text() == "1"


def test_backup_before_an_update_with_the_same_format(tmp_path):
    data = some_data(tmp_path / "data")
    root = tmp_path / "inst"
    folder = real_stage(root)
    shutil.copytree(folder / "app", root / "app")
    for _ in range(5):
        assert helper(folder, "--backup-running", data).returncode == 0
    assert helper(folder, "--backup-stopped", data).stdout == ""
    assert len(list((data / "backups").glob("*.zip"))) == 3     # its own default, no daily backups set up
    (data / "config.json").write_text(json.dumps({"backup_dir": str(tmp_path / "file")}))
    (tmp_path / "file").write_text("not a folder")
    assert helper(folder, "--backup-running", data).returncode == 1


def restore_command(*args):
    return subprocess.run([sys.executable, "-S", str(ROOT / "llm_server.py"), "restore", *map(str, args)],     # -S: no packages
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


def test_restore_command(tmp_path):
    from llmserver import backups
    data = some_data(tmp_path / "data")
    config = data / "config.json"
    made = backups.Backups(str(data / "backups"), str(config), str(data / "logs/stats.db"), str(data / "knowledge"))
    archive = data / "backups" / made.run()["file"]
    add_row(data / "accounts.db", "later")
    (data / "models").mkdir()
    (data / "accounts.db-journal").write_text("")
    assert "No terminal to ask" in restore_command("--config", config).stdout
    with socket.socket() as s:      # something answers on the server's port, even with an error
        s.bind(("127.0.0.1", 0))
        s.listen()
        config.write_text(json.dumps({"port": s.getsockname()[1]}))
        s.settimeout(30)
        answer = threading.Thread(target=lambda: (lambda c: (c.recv(999), c.sendall(b"HTTP/1.0 503 x\r\n\r\n"), c.close()))(s.accept()[0]))
        answer.start()
        r = restore_command("--config", config, "--yes")
        answer.join()
    assert r.returncode == 1 and "Stop it first" in r.stdout and rows(data / "accounts.db") == ["before", "later"]
    config.write_text("damaged")
    r = restore_command("--config", config, "--yes", "--file", archive)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(config.read_text())["name"] == "before" and rows(data / "accounts.db") == ["before"]
    assert not (data / "accounts.db-journal").exists() and (data / "models").exists()
    assert rows(next(data.glob("before-restore-*")) / "accounts.db") == ["before", "later"]
    assert not list(data.glob(".restore-*"))


@pytest.mark.parametrize("name", ["../evil.txt", "knowledge/../../evil.txt", "/evil.txt", "other.txt", "tools/..\\evil.py"])
def test_restore_refuses_other_files_and_damage(tmp_path, name):
    from llmserver import backups
    data = some_data(tmp_path / "data")
    before = sorted(p.name for p in data.iterdir())
    bad = tmp_path / "bad.zip"

    def attempt(**files):
        with zipfile.ZipFile(bad, "w") as z:
            for n, content in {"BACKUP.txt": "", "config.json": "{}", **files}.items():
                info = zipfile.ZipInfo("x")
                info.filename = n
                z.writestr(info, content)
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            backups.restore(bad, data)
        assert rows(data / "accounts.db") == ["before"] and sorted(p.name for p in data.iterdir()) == before
        assert not (tmp_path / "evil.txt").exists()

    attempt(**{name: "x"})
    attempt(**{"accounts.db": "not a database"})
    attempt(**{"BACKUP.txt": "Data format: 999\n"})
    # A file in use: what was already moved goes back.
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("BACKUP.txt", "")
        z.writestr("config.json", "{}")
        z.writestr("knowledge/files/n.txt", "new")
    real = os.rename

    def busy(src, dst):
        if str(dst).endswith("files") and ".restore-" in str(src):
            raise PermissionError("in use")
        real(src, dst)

    with pytest.MonkeyPatch.context() as m, pytest.raises(PermissionError):
        m.setattr(backups.os, "rename", busy)
        backups.restore(bad, data)
    assert "before" in (data / "config.json").read_text() and (data / "knowledge/files/a.txt").exists()
    assert sorted(p.name for p in data.iterdir()) == before
