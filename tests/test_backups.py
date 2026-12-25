"""Backups that share one copy of each document, and restoring them."""
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import pytest

from llmserver import backups, selfcheck
from test_releases import real_stage, helper, restore_command, rows, some_data

FILES = "knowledge/files"


@pytest.fixture
def data(tmp_path):
    data = some_data(tmp_path / "data")
    (data / FILES / "Hồ sơ").mkdir()
    (data / FILES / "Hồ sơ/Hợp đồng.txt").write_text("hai năm", encoding="utf-8")
    return data


def maker(data, keep=14, dest=None):
    return backups.Backups(str(dest or data.parent / "bk"), str(data / "config.json"), str(data / "logs/stats.db"),
                           str(data / "knowledge"), keep)


def copies(b):
    return sorted(p.read_text(encoding="utf-8") for p in Path(b.dest, backups.DOCUMENTS).rglob("*") if p.is_file())


def later(b, days=2):
    """As if the documents had been stored some days ago."""
    for p in Path(b.dest, backups.DOCUMENTS).rglob("*"):
        if p.is_file():
            os.utime(p, (time.time() - days * 86400,) * 2)


def contents(data):
    return {p.relative_to(data / FILES).as_posix(): p.read_text(encoding="utf-8") for p in (data / FILES).rglob("*") if p.is_file()}


def test_documents_are_copied_once_and_come_back(data):
    b = maker(data)
    first = b.run()["file"]
    before = contents(data)
    assert copies(b) == ["before", "hai năm"] and b.copied == 2
    with zipfile.ZipFile(Path(b.dest, first)) as z:
        assert not [n for n in z.namelist() if n.startswith(FILES)] and "Keep both together" in z.read("BACKUP.txt").decode()
    b.run()
    assert b.copied == 0
    # Another file with the same words needs no copy. A changed one does, and the older backup keeps its own version.
    shutil.copy(data / FILES / "a.txt", data / FILES / "b.txt")
    (data / FILES / "Hồ sơ/Hợp đồng.txt").write_text("ba năm", encoding="utf-8")
    second = b.run()["file"]
    assert b.copied == 1 and copies(b) == ["ba năm", "before", "hai năm"]
    now = contents(data)
    assert b.verify(first) and b.verify(second)
    kept = backups.restore(Path(b.dest, first), data)
    assert contents(data) == before and (kept / FILES / "b.txt").exists()
    kept.rename(data.parent / "kept")   # the next one may be made in the same second
    backups.restore(Path(b.dest, second), data)
    assert contents(data) == now


def test_documents_go_with_the_last_backup_that_needs_them(data):
    b = maker(data, keep=1)
    b.run()
    (data / FILES / "a.txt").unlink()
    b.run()
    assert copies(b) == ["before", "hai năm"]   # another process may be using it for a backup right now
    later(b)
    b.run()
    assert len(b.list()) == 1 and copies(b) == ["hai năm"]
    # A backup that was renamed to keep it still has its documents.
    kept = Path(b.dest, "before the move.zip")
    Path(b.dest, b.list()[0]["file"]).rename(kept)
    Path(b.dest, "holiday.zip").write_bytes(b"not ours")
    shutil.rmtree(data / FILES / "Hồ sơ")
    later(b)
    b.run()
    assert copies(b) == ["hai năm"]
    # Nothing is deleted while a backup can't be read, because it may need any of them.
    kept.rename(Path(b.dest, "llm-backup-20260101-030000.zip"))
    os.utime(Path(b.dest, "llm-backup-20260101-030000.zip"), (time.time() + 60,) * 2)
    Path(b.dest, "llm-backup-20260101-030000.zip").write_bytes(b"damaged")
    os.utime(Path(b.dest, "llm-backup-20260101-030000.zip"), (time.time() + 60,) * 2)
    later(b)
    b.prune()
    assert copies(b) == ["hai năm"]


def test_a_damaged_copy_is_noticed_and_made_again(data):
    b = maker(data)
    first = b.run()["file"]
    copy = next(p for p in Path(b.dest, backups.DOCUMENTS).rglob("*") if p.is_file() and p.read_bytes() == b"before")
    copy.write_bytes(b"BEFORE")
    assert not b.verify(first) and selfcheck.check_backups(b, True)["status"] == "fail"
    with pytest.raises(ValueError, match="1 of 2 documents .* missing or damaged"):
        backups.restore(Path(b.dest, first), data)
    b.run()
    assert b.copied == 1 and b.verify(first) and selfcheck.check_backups(b, True)["status"] == "ok"
    copy.unlink()
    b.run()
    assert b.copied == 1 and b.verify(first)


def test_a_zip_without_its_documents(data):
    b = maker(data)
    archive = Path(b.dest, b.run()["file"])
    alone = shutil.copy(archive, data.parent)
    r = restore_command("--config", data / "config.json", "--yes", "--file", alone)
    assert r.returncode == 1 and "2 of 2 documents" in r.stdout and "--skip-missing" in r.stdout and contents(data)["a.txt"] == "before"
    r = restore_command("--config", data / "config.json", "--yes", "--file", alone, "--skip-missing")
    assert r.returncode == 0 and rows(data / "accounts.db") == ["before"], r.stdout + r.stderr
    # A complete backup can be moved alone, and versions before this one can restore it.
    b = maker(data, dest=data.parent / "usb")
    (data / FILES).mkdir(exist_ok=True)
    (data / FILES / "a.txt").write_text("back")
    archive = Path(b.dest, b.run(complete=True)["file"])
    assert [p.name for p in Path(b.dest).iterdir()] == [archive.name] and b.verify(archive.name)
    with zipfile.ZipFile(archive) as z:
        assert f"{FILES}/a.txt" in z.namelist() and backups.LIST not in z.namelist()
    with pytest.raises(ValueError, match="Unexpected"):
        backups._target(backups.LIST)   # so an older version refuses the others and changes nothing


@pytest.mark.parametrize("name, sha", [("knowledge/files/../../evil.txt", "0" * 64), ("accounts.db", "0" * 64),
                                       ("knowledge/files/x.txt", "../../data/config.json")])
def test_a_list_can_only_name_documents(data, name, sha):
    bad = data.parent / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("BACKUP.txt", "")
        z.writestr("config.json", "{}")
        z.writestr(backups.LIST, json.dumps({name: {"sha256": sha, "size": 1, "time": 1}}))
    with pytest.raises(ValueError):
        backups.restore(bad, data, skip_missing=True)
    assert json.loads((data / "config.json").read_text())["name"] == "before" and not list(data.parent.rglob("evil.txt"))


def test_space_for_new_documents_only(data, monkeypatch):
    (data / FILES / "large.txt").write_bytes(b"x" * 3_000_000)
    b = maker(data)
    free = 0
    monkeypatch.setattr(backups.shutil, "disk_usage", lambda path: type("", (), {"free": free})())
    free = 3_000_000
    with pytest.raises(OSError, match="not enough free disk space"):
        b.run(spare=1)
    free = 3_200_000
    b.run(spare=1)
    free = 200_000   # the document is there already
    b.run(spare=1)
    with pytest.raises(OSError, match="not enough"):
        b.run(spare=1, complete=True)
    b.run(complete=True)   # as before an update: the next daily one still knows what is there
    b.run(spare=1)
    assert b.copied == 0
    (data / FILES / "large.txt").write_bytes(b"y" * 3_000_001)
    with pytest.raises(OSError, match="not enough"):
        b.run(spare=1)


@pytest.mark.parametrize("knows", [False, True])
def test_the_version_before_an_update_can_restore_its_backup(tmp_path, knows):
    data, root = some_data(tmp_path / "data"), tmp_path / "inst"
    folder = real_stage(root)
    old = root / "app/llmserver"
    old.mkdir(parents=True)
    (old / "backups.py").write_text(f'DOCUMENTS = "{backups.DOCUMENTS}"' if knows else "")
    shutil.copy(folder / "app/DATA_FORMAT", root / "app")
    r = helper(folder, "--backup-running", data)
    assert r.returncode == 0, r.stdout + r.stderr
    with zipfile.ZipFile(next((data / "backups").glob("*.zip"))) as z:
        assert (backups.LIST in z.namelist(), f"{FILES}/a.txt" in z.namelist()) == (knows, not knows)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() != 0, reason="needs root")
def test_root_leaves_the_folder_to_the_service(data):
    b = maker(data)
    os.makedirs(b.dest)
    os.chown(b.dest, 1234, 1234)
    b.run()
    assert {p.stat().st_uid for p in Path(b.dest).rglob("*")} == {1234}
