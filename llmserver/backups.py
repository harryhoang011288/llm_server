"""Daily zip backups of settings, accounts, stats and the knowledge base, and restoring them.
Standard library only: the installers and "llm_server.py restore" use it without the app's packages."""

import argparse
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
import zlib
import sqlite3
import threading
import time
from pathlib import Path
from typing import List, Optional

from .paths import HERE

SPARE = 1_000_000_000   # bytes the daily backup leaves free: with a full disk, chats couldn't be saved either


def data_format() -> int:
    try:
        return int((Path(HERE) / "DATA_FORMAT").read_text(encoding="ascii"))
    except (OSError, ValueError):
        return 0


class Backups:
    """Copies of the data that can't be downloaded again: settings, accounts and chats, usage
    stats and the knowledge base (models are left out). Each backup is one zip file. SQLite files
    are copied with SQLite's own backup API, so a backup taken while the server runs is consistent.
    Runs once a day at `hour` (local time) and keeps the newest `keep` backups."""

    PREFIX = "llm-backup-"

    def __init__(self, dest: str, config_path: Optional[str], stats_path: Optional[str],
                 kb_dir: Optional[str], keep: int = 14, hour: int = 3, log_dir: Optional[str] = None):
        self.dest = os.path.abspath(dest)
        self.config_path = config_path
        self.stats_path = stats_path
        self.kb_dir = kb_dir
        self.keep = max(1, int(keep))
        self.hour = int(hour) % 24
        self.log_dir = log_dir
        self.lock = threading.Lock()
        self._verify_lock = threading.Lock()
        self._verified = None
        self.last = None  # {"time", "ok", "file" or "error"}

    def _log(self, msg: str):
        if not self.log_dir:
            return
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            with open(os.path.join(self.log_dir, "backup.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except OSError:
            pass

    @staticmethod
    def _copy_sqlite(src: str, dst: str, pages: int = 2000):
        """In small steps, so the server can save chats in between. SQLite starts the copy again after each
        such change: the fourth time it is made in one go, and changes wait for it."""
        a = sqlite3.connect(src, timeout=30)
        b = sqlite3.connect(dst)
        left, restarts = float("inf"), 0

        def progress(status, remaining, total):
            nonlocal left, restarts
            restarts += status == 0 and remaining >= left  # 0: a step was copied and there is more
            left = remaining
            if restarts > 2:
                raise InterruptedError
        try:
            with b:
                try:
                    a.backup(b, pages=pages, progress=progress)
                except InterruptedError:
                    a.backup(b)
        finally:
            b.close()
            a.close()

    def sources(self) -> List[tuple]:
        """(path, name inside the zip, is_sqlite) for everything that exists."""
        out = []
        if self.config_path:
            base = os.path.dirname(os.path.abspath(self.config_path))
            out.append((self.config_path, "config.json", False))
            out.append((os.path.join(base, "accounts.db"), "accounts.db", True))
            for root, _, names in os.walk(os.path.join(base, "tools")):  # tool plugins
                for n in names:
                    if n.endswith((".py", ".txt", ".json")):
                        full = os.path.join(root, n)
                        out.append((full, "tools/" + os.path.relpath(full, os.path.join(base, "tools")).replace(os.sep, "/"), False))
        if self.stats_path:
            out.append((self.stats_path, "stats.db", True))
        if self.kb_dir:
            out.append((os.path.join(self.kb_dir, "knowledge.db"), "knowledge/knowledge.db", True))
            files = os.path.join(self.kb_dir, "files")
            for root, _, names in os.walk(files):
                for n in names:
                    full = os.path.join(root, n)
                    rel = os.path.relpath(full, self.kb_dir).replace(os.sep, "/")
                    out.append((full, "knowledge/" + rel, False))
        return [x for x in out if os.path.isfile(x[0])]

    def check_space(self, spare: int):
        """Raises if a backup would leave less than `spare` bytes free on its disk."""
        made = self.list()[:1]  # the next one is about as big; before the first one, the files themselves tell
        need = made[0]["size"] if made else sum(os.path.getsize(path) for path, _, _ in self.sources())
        free = shutil.disk_usage(self.dest).free
        if free - need < spare:
            raise OSError(f"not enough free disk space: a backup needs about {need / 1e9:.1f} GB "
                          f"and {spare / 1e9:.0f} GB must stay free, but {free / 1e9:.1f} GB are free")

    def run(self, spare: int = 0) -> dict:
        """Makes one backup now; returns {"ok", "file", "size"} or raises. `spare`: bytes that must stay free."""
        with self.lock:
            part = None
            try:
                os.makedirs(self.dest, exist_ok=True)
                name = self.PREFIX + time.strftime("%Y%m%d-%H%M%S") + ".zip"
                final = os.path.join(self.dest, name)
                n = 1
                while os.path.exists(final):  # two in the same second
                    final = os.path.join(self.dest, f"{name[:-4]}-{n}.zip"); n += 1
                for n in os.listdir(self.dest):  # left by a backup that was cut off (only one runs at a time)
                    if n.startswith(self.PREFIX) and n.endswith(".zip.part"):
                        try:
                            os.remove(os.path.join(self.dest, n))
                        except OSError:
                            pass
                if spare:
                    self.check_space(spare)
                part = final + ".part"
                with tempfile.TemporaryDirectory() as tmp, \
                        zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
                    for i, (src, arc, is_db) in enumerate(self.sources()):
                        if is_db:
                            copy = os.path.join(tmp, f"{i}.db")
                            self._copy_sqlite(src, copy)
                            z.write(copy, arc)
                        else:
                            try:
                                z.write(src, arc)
                            except FileNotFoundError:
                                pass  # deleted since the list was made, e.g. a knowledge-base document
                    z.writestr("BACKUP.txt", "LLM Server backup made " + time.strftime("%Y-%m-%d %H:%M:%S") +
                               f".\nData format: {data_format()}\n"
                               "To restore, stop the server and run: llm_server.py restore --file <this zip>\n")
                os.replace(part, final)
            except Exception as e:
                try:
                    if part:
                        os.remove(part)
                except OSError:
                    pass
                self.last = {"time": time.time(), "ok": False, "error": str(e)}
                self._log(f"backup failed: {e!r}")
                raise
            removed = self.prune()
            size = os.path.getsize(final)
            self.last = {"time": time.time(), "ok": True, "file": os.path.basename(final), "size": size}
            self._log(f"backup written: {final} ({size // 1024} KB)" + (f"; removed {removed} old" if removed else ""))
            return dict(self.last)

    def list(self) -> List[dict]:
        try:
            names = [n for n in os.listdir(self.dest) if n.startswith(self.PREFIX) and n.endswith(".zip")]
        except OSError:
            return []
        out = []
        for n in names:
            full = os.path.join(self.dest, n)
            try:
                out.append({"file": n, "size": os.path.getsize(full), "time": os.path.getmtime(full)})
            except OSError:
                pass
        return sorted(out, key=lambda b: (b["time"], b["file"]), reverse=True)  # newest first

    def verify(self, name: str) -> bool:
        """Stream every member through zipfile's CRC check, without extracting any data."""
        path = os.path.join(self.dest, name)
        with self._verify_lock:
            try:
                st = os.stat(path)
                key = (name, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                if key == self._verified:
                    return True
                with zipfile.ZipFile(path) as archive:
                    names = set(archive.namelist())
                    if "BACKUP.txt" not in names or not names - {"BACKUP.txt"}:
                        return False
                    if archive.testzip() is not None:
                        return False
            except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error):
                return False
            self._verified = key
            return True

    def prune(self) -> int:
        old = self.list()[self.keep:]
        removed = 0
        for b in old:
            try:
                os.remove(os.path.join(self.dest, b["file"]))
            except OSError as exc:
                self._log(f"failed to remove old backup {b['file']}: {exc}")
            else:
                removed += 1
        return removed

    def seconds_until_next(self, now: Optional[float] = None) -> float:
        now = time.time() if now is None else now
        t = time.localtime(now)
        target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, self.hour, 0, 0, 0, 0, -1))
        if target <= now:
            target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, self.hour, 0, 0, 0, 0, -1))
        return target - now

    def _run_scheduled(self):
        """A failed backup is tried again after an hour, up to 3 times, not only the next night."""
        for wait in (3600, 3600, None):
            try:
                self.run(spare=SPARE)
                return
            except Exception:  # run() has logged it
                if wait:
                    time.sleep(wait)

    def start_schedule(self):
        def loop():
            # Catch up at start if the newest backup is more than a day old (the server was off).
            newest = self.list()[:1]
            if not newest or time.time() - newest[0]["time"] > 26 * 3600:
                time.sleep(120)  # let the server settle first
                self._run_scheduled()
            while True:
                time.sleep(max(60, self.seconds_until_next()))
                self._run_scheduled()
        threading.Thread(target=loop, daemon=True, name="backups").start()


SIDECARS = ("", "-wal", "-shm", "-journal")


def _target(name: str) -> str:
    """Where a backup's member belongs in the data folder. Refuses names a backup of ours never has."""
    if name in ("config.json", "accounts.db"):
        return name
    if name == "stats.db":
        return "logs/stats.db"
    parts = name.split("/")
    if len(parts) > 1 and parts[0] in ("knowledge", "tools") and "\\" not in name and "\0" not in name \
            and not any(p in ("", ".", "..") or (os.name == "nt" and ":" in p) for p in parts):
        return name
    raise ValueError(f"Unexpected file in the backup: {name!r}")


def restore(archive, data) -> Path:
    """Puts a backup's files into the data folder; stop the server first. What they replace is kept in
    the folder this returns. If anything goes wrong, the data stays as it was."""
    data = Path(data).resolve()
    work = Path(tempfile.mkdtemp(prefix=".restore-", dir=data))     # same disk: renames below can't half-finish
    try:
        with zipfile.ZipFile(archive) as z:
            members = {i: _target(i.filename) for i in z.infolist() if i.filename != "BACKUP.txt" and not i.is_dir()}
            if "accounts.db" not in members.values() and "config.json" not in members.values():
                raise ValueError("This isn't a backup of LLM Server.")
            made = re.search(r"Data format: (\d+)", z.read("BACKUP.txt").decode("utf-8", "replace"))
            if made and int(made[1]) > data_format():
                raise ValueError(f"This backup is from a newer version (data format {made[1]}). Update the server first.")
            for info, name in members.items():
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(work / name, "wb") as dst:   # reading checks the CRC
                    shutil.copyfileobj(src, dst, 1 << 20)
        for db in ("accounts.db", "logs/stats.db", "knowledge/knowledge.db"):
            if (work / db).exists():
                con = sqlite3.connect(work / db)
                try:
                    if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise ValueError(f"{db} in the backup is damaged.")
                finally:
                    con.close()
        if os.name != "nt":
            owner = data.stat()
            for path in (work, *work.rglob("*")):
                os.chmod(path, 0o700 if path.is_dir() else 0o600)
                if os.geteuid() == 0:   # the service's files stay the service's
                    os.chown(path, owner.st_uid, owner.st_gid)
        incoming = [n for n in ("config.json", "accounts.db", "logs/stats.db", "knowledge/knowledge.db",
                                "knowledge/files") if (work / n).exists()]
        outgoing = [n + s for n in incoming for s in (SIDECARS if n.endswith(".db") else ("",))]
        if "knowledge/knowledge.db" in incoming:
            outgoing.append("knowledge/files")      # belongs to the database that goes
        tools = [p.relative_to(work).as_posix() for p in (work / "tools").rglob("*") if p.is_file()]
        saved = data / time.strftime("before-restore-%Y%m%d-%H%M%S")
        saved.mkdir(mode=0o700)
        moves = [(data / n, saved / n) for n in dict.fromkeys(outgoing + tools)] + \
                [(work / n, data / n) for n in incoming + tools]
        done = []
        try:
            for src, dst in moves:
                if src.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(src, dst)
                    done.append((src, dst))
        except OSError:
            for src, dst in reversed(done):
                os.rename(dst, src)
            shutil.rmtree(saved, ignore_errors=True)
            raise
        return saved
    finally:
        shutil.rmtree(work, ignore_errors=True)


def answers(port: int) -> bool:
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/health", timeout=3).close()
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False
    return True


def main(argv) -> int:
    """llm_server.py restore"""
    root = Path(HERE).parent
    pointer = root / "data-dir.txt"
    p = argparse.ArgumentParser(prog="llm_server.py restore",
                                description="Put a backup back: settings, accounts, chats, usage and knowledge base. Stop the server first.")
    p.add_argument("--config", type=Path, help="config.json in the data folder (default: this installation's)")
    p.add_argument("--file", type=Path, help="the backup's zip file (default: the newest)")
    p.add_argument("--yes", action="store_true", help="don't ask")
    args = p.parse_args(argv)
    try:
        if args.config:
            data = args.config.resolve().parent
        else:
            data = Path(pointer.read_text(encoding="utf-8-sig").strip()) if pointer.exists() else root
            if not (data / "config.json").exists() and not (data / "accounts.db").exists():
                raise ValueError("This installation's data folder wasn't found. Name it: --config <data folder>/config.json")
        cfg = {}
        try:
            cfg = json.loads((data / "config.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            print("config.json is missing or damaged; it will come from the backup.")
        archive = args.file
        if not archive:
            folder = Backups(cfg.get("backup_dir") or data / "backups", None, None, None)
            found = folder.list()
            if not found:
                raise ValueError(f"No backups in {folder.dest}. Name one: --file <zip>")
            archive = Path(folder.dest) / found[0]["file"]
        if not cfg:     # its port: another server may use the default one
            with zipfile.ZipFile(archive) as z:
                cfg = json.loads(z.read("config.json").decode("utf-8-sig")) if "config.json" in z.namelist() else {}
        if answers(int(cfg.get("port") or 8000)):
            raise ValueError("The server is running. Stop it first.")
        if not args.yes:
            print(f"Backup: {archive}\nData folder: {data}")
            try:
                if input("Replace the data with this backup? (y/N) ").strip().lower() not in ("y", "yes"):
                    print("Nothing was changed.")
                    return 1
            except EOFError:
                raise ValueError("No terminal to ask; add --yes.")
        saved = restore(archive, data)
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, zipfile.BadZipFile, zlib.error) as exc:
        print(f"Restore failed, nothing was changed: {exc}")
        return 1
    print(f"Restored {archive}.\nThe data from before is in {saved}; delete it when all is well. Now start the server.")
    return 0
