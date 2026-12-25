"""The copy of the old settings holds no secrets, and an update that fails goes back."""
from pathlib import Path

import pytest

from llmserver import accounts, releases
from tools import rollback


def test_secret_free_snapshot(tmp_path):
    path = str(tmp_path / "config.json")
    accounts.write_json(path, {"ctx": 8192, "session_secret": "private", "brave_api_key": "hidden"})
    accounts.update_json(path, lambda c: c.update(ctx=16384), snapshot=True)
    accounts.update_json(path, lambda c: c.update(brave_api_key="changed"), snapshot=True)
    assert accounts.read_json(path + ".engine-previous") == {"ctx": 8192}
    assert accounts.read_json(path)["session_secret"] == "private"


def test_same_version_different_code_and_failed_upgrade(tmp_path):
    def payload(app, code):
        (app / "static").mkdir(parents=True)
        for name, text in {"static/index.html": "ok", "VERSION": "1.0.0", "DATA_FORMAT": "1",
                           "llm_server.py": code}.items():
            (app / name).write_text(text)
    current = tmp_path / "app"
    incoming = tmp_path / "stage" / "app"
    payload(current, "pass")
    payload(incoming, "invalid syntax!")
    original = releases.build_id(current)
    assert original != releases.build_id(incoming)
    with pytest.raises(SyntaxError):
        rollback.install(incoming.parent)
    assert releases.build_id(current) == original
    assert Path(incoming.parent / "failed").is_dir()
