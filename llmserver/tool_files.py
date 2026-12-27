"""FileStore: files that tools read and write (uploads in, documents out)."""

import os
import re
import shutil
import threading
import time
from typing import List, Optional

from .accounts import read_json, write_json
from .accents import composed
from .raw_files import MAX_FILE_BYTES, MAX_FILE_MB


# ---------------------------------------------------------- files for tools (in and out)


class FileStore:
    """Per-user files for tools: originals of attachments (kind "upload", so tools such as
    analyze_table can read them) and files tools made (kind "made", downloaded by the user).
    Layout: <root>/<sha256(user id)[:16]>/<id>.bin + <id>.json. Files are deleted after
    keep_days; each user keeps at most quota_mb (oldest files go first)."""

    MAX_NAME = 120

    def __init__(self, root: str, keep_days: float = 7, quota_mb: float = 200, *, purge_on_start=True):
        self.root = root
        self.keep = max(0.01, float(keep_days)) * 86400
        self.quota = max(1, float(quota_mb)) * 1024 * 1024
        self.lock = threading.Lock()
        os.makedirs(root, exist_ok=True)
        if purge_on_start:
            self.purge()

    def _dir(self, user_id) -> str:
        import hashlib
        return os.path.join(self.root, hashlib.sha256(str(user_id).encode()).hexdigest()[:16])

    @staticmethod
    def clean_name(name: str) -> str:
        name = composed(os.path.basename(str(name or "").replace("\\", "/")).strip())     # a Mac writes ễ as e with two marks
        name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(" .")
        if len(name) > FileStore.MAX_NAME:
            stem, dot, ext = name.rpartition(".")
            name = (stem[:FileStore.MAX_NAME - len(ext) - 1] + "." + ext) if dot and len(ext) <= 8 \
                else name[:FileStore.MAX_NAME]
        return name or "file"

    @staticmethod
    def public(meta: dict) -> dict:
        return {"id": meta["id"], "name": meta["name"], "size": meta["size"], "kind": meta.get("kind"),
                "created": meta.get("created"), "url": f"/api/files/{meta['id']}"}

    def _metas(self, folder: str) -> List[dict]:
        out = []
        try:
            names = os.listdir(folder)
        except OSError:
            return out
        for n in names:
            if n.endswith(".json"):
                try:
                    m = read_json(os.path.join(folder, n))
                    if m.get("id"):
                        m["path"] = os.path.join(folder, m["id"] + ".bin")
                        out.append(m)
                except Exception:
                    pass
        return sorted(out, key=lambda m: m.get("created", 0))

    def _remove(self, meta: dict):
        for p in (meta["path"], meta["path"][:-4] + ".json"):
            try:
                os.remove(p)
            except OSError:
                pass

    def purge(self):
        """Deletes expired files (all users)."""
        cutoff = time.time() - self.keep
        with self.lock:
            try:
                folders = [os.path.join(self.root, d) for d in os.listdir(self.root)]
            except OSError:
                return
            for d in folders:
                if not os.path.isdir(d):
                    continue
                for m in self._metas(d):
                    if m.get("created", 0) < cutoff or not os.path.exists(m["path"]):
                        self._remove(m)
                # a .bin without its .json (a crash between the two writes)
                for n in os.listdir(d):
                    if n.endswith(".bin") and not os.path.exists(os.path.join(d, n[:-4] + ".json")):
                        try:
                            if os.path.getmtime(os.path.join(d, n)) < time.time() - 3600:
                                os.remove(os.path.join(d, n))
                        except OSError:
                            pass

    def forget(self, user_id):
        """Deletes every file of an account that was deleted."""
        with self.lock:
            shutil.rmtree(self._dir(user_id), ignore_errors=True)

    def save(self, user_id, name: str, data: bytes, mime: str = "application/octet-stream",
             kind: str = "made", *, preserve_existing: bool = False) -> dict:
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("a file must be bytes")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"files can be at most {MAX_FILE_MB} MB")
        if len(data) > self.quota:
            raise ValueError("the file is larger than this account's file space")
        folder = self._dir(user_id)
        fid = secrets_token()
        meta = {"id": fid, "name": self.clean_name(name), "size": len(data), "kind": kind,
                "mime": str(mime or "application/octet-stream")[:100], "created": time.time()}
        with self.lock:
            os.makedirs(folder, exist_ok=True)
            mine = [m for m in self._metas(folder) if m.get("created", 0) >= time.time() - self.keep]
            used = sum(m.get("size", 0) for m in mine)
            if preserve_existing and used + len(data) > self.quota:
                raise ValueError("Not enough space for this export. Free file space and try again.")
            while mine and used + len(data) > self.quota:  # oldest go first
                old = mine.pop(0)
                used -= old.get("size", 0)
                self._remove(old)
            with open(os.path.join(folder, fid + ".bin"), "wb") as f:
                f.write(data)
            write_json(os.path.join(folder, fid + ".json"), meta)
        meta["path"] = os.path.join(folder, fid + ".bin")
        return meta

    def get(self, user_id, fid: str) -> Optional[dict]:
        """A file's meta (with its path) if it belongs to this user and hasn't expired."""
        if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", fid):
            return None
        folder = self._dir(user_id)
        jp = os.path.join(folder, fid + ".json")
        try:
            m = read_json(jp)
        except Exception:
            return None
        if not m or m.get("id") != fid or m.get("created", 0) < time.time() - self.keep:
            return None
        m["path"] = os.path.join(folder, fid + ".bin")
        return m if os.path.exists(m["path"]) else None

    def list(self, user_id) -> List[dict]:
        cutoff = time.time() - self.keep
        return [m for m in self._metas(self._dir(user_id)) if m.get("created", 0) >= cutoff]

    def delete(self, user_id, fid: str) -> bool:
        m = self.get(user_id, fid)
        if not m:
            return False
        with self.lock:
            self._remove(m)
        return True


def secrets_token() -> str:
    import secrets
    return secrets.token_urlsafe(16)
