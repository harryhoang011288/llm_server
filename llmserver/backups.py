"""Daily zip backups of settings, accounts, stats and the knowledge base."""

import os
import zipfile
import zlib
import sqlite3
import threading
import time
from typing import List, Optional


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
    def _copy_sqlite(src: str, dst: str):
        a = sqlite3.connect(src, timeout=30)
        b = sqlite3.connect(dst)
        try:
            with b:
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

    def run(self) -> dict:
        """Makes one backup now; returns {"ok", "file", "size"} or raises."""
        import tempfile
        with self.lock:
            os.makedirs(self.dest, exist_ok=True)
            name = self.PREFIX + time.strftime("%Y%m%d-%H%M%S") + ".zip"
            final = os.path.join(self.dest, name)
            n = 1
            while os.path.exists(final):  # two in the same second
                final = os.path.join(self.dest, f"{name[:-4]}-{n}.zip"); n += 1
            part = final + ".part"
            for n in os.listdir(self.dest):  # left by a backup that was cut off (only one runs at a time)
                if n.startswith(self.PREFIX) and n.endswith(".zip.part"):
                    try:
                        os.remove(os.path.join(self.dest, n))
                    except OSError:
                        pass
            try:
                with tempfile.TemporaryDirectory() as tmp, \
                        zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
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
                               ".\nTo restore, stop the server and close reporting connections. Move the old "
                               "stats.db, stats.db-wal and stats.db-shm aside together if present.\n"
                               "Copy config.json and accounts.db into the "
                               "data folder,\nstats.db into its logs folder and the knowledge folder over the "
                               "data folder's knowledge folder.\n")
                os.replace(part, final)
            except Exception as e:
                try:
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
                self.run()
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
