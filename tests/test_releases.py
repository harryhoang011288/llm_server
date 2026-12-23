"""Release metadata, offline upgrade/restore and explicit update checks."""
import subprocess
import sys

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


def test_wait_for_idle_and_health(monkeypatch):
    reports = []
    monkeypatch.setattr(rollback, "health", lambda port: reports.pop(0) if len(reports) > 1 else reports[0])
    monkeypatch.setattr(rollback.time, "sleep", lambda s: None)
    busy, idle = {"status": "ok", "active": 1, "waiting": 0}, {"status": "ok", "active": 0, "waiting": 0}
    reports[:] = [busy, busy, idle]
    assert rollback.wait_idle(1) and len(reports) == 1
    for report in (None, {"status": "error"}, {"status": "loading"}):    # nothing that worked to go back to
        reports[:] = [report]
        assert not rollback.wait_idle(1)
    reports[:] = [None, {"status": "loading"}, {"status": "error"}, {"status": "loading"}, idle]
    assert rollback.wait_healthy(1)                                      # one bad moment isn't a failure
    reports[:] = [{"status": "loading"}, {"status": "error"}]
    assert not rollback.wait_healthy(1)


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
