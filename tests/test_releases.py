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
