"""Passwords, accounts, sessions, API keys and the Auth checks."""

import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from typing import List, Optional

from . import audit, chat_search, chat_store, roles, second_step
from .db_metrics import DbMetrics
from .paths import HERE
from .roles import DEFAULT_LIMITS, clean_limits
from .settings import PAGE


SESSION_DAYS = 30
MIN_PASSWORD = 12            # characters, for every new password
LOCKOUT_FAILURES, LOCKOUT_SECONDS = 10, 900   # wrong passwords per address -> locked this long


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 240_000)
    return f"pbkdf2${salt}${dk.hex()}"


NO_PASSWORD = f"pbkdf2${'0' * 32}${'0' * 64}"   # fits nothing: checking against it takes as long as a wrong password


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt).split("$")[2], digest)


_io_counts = dict(retries=0, recovered=0, denied=0)
_io_lock = threading.Lock()


def settings_io():
    with _io_lock:
        return _io_counts.copy()


def _load_json(path: str) -> dict:
    # On Windows a concurrent os.replace can briefly deny a new open.
    for attempt in range(8):
        try:
            with open(path, encoding="utf-8-sig") as f:
                result = json.load(f)
            if attempt:
                with _io_lock:
                    _io_counts["recovered"] += 1
            return result
        except PermissionError:
            if os.name != "nt" or attempt == 7:
                with _io_lock:
                    _io_counts["denied"] += 1
                raise
            with _io_lock:
                _io_counts["retries"] += 1
            time.sleep(0.002 * 2**attempt)


def read_json(path: Optional[str]) -> dict:
    if not path:
        return {}
    try:
        return _load_json(path)
    except PermissionError:
        # Do not treat inaccessible settings as a new installation.
        raise
    except (OSError, ValueError):
        return {}


def write_json(path: str, data: dict):
    """Writes the file in one step (a temporary file, then a rename), so a reader sees the old or
    the new content, never a half-written file. Keeps the file's permissions (config.json is private)."""
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
        except OSError:
            pass  # new file: the folder's default
        for _ in range(40):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: another program is reading the file this moment
                time.sleep(0.05)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


_JSON_LOCK = threading.Lock()


def update_json(path: str, change, *, snapshot=False) -> dict:
    """Changes a settings file: reads it, calls change(cfg) and writes it back, all under one lock,
    so two changes at the same time both land. Raises (and writes nothing) if the file exists but
    can't be read: it is never replaced by a nearly empty one."""
    with _JSON_LOCK:
        try:
            cfg = _load_json(path)
        except FileNotFoundError:
            cfg = {}
        if not isinstance(cfg, dict):
            raise ValueError(f"{path} is not a JSON object")
        if snapshot:
            # Never retain passwords, session material or API keys in settings history.
            previous = {key: cfg[key] for key in PAGE if key in cfg}
        change(cfg)
        if snapshot and previous != {key: cfg[key] for key in PAGE if key in cfg}:
            write_json(str(path) + ".engine-previous", previous)
        write_json(path, cfg)
        return cfg


# Requests that count as a message. "tool result" (an app sending back its tools' results) doesn't:
# it continues the same question. Its tokens still count.
MESSAGE_ENDPOINTS = ("chat", "web search chat", "documents chat", "tools chat", "ollama chat", "ollama generate")
# Requests that belong to a message already counted (an app sending tool results back, the chat page
# summarizing a long chat). They don't count as messages, but a member gets at most EXTRAS_PER_MESSAGE
# of them per message sent today (+ EXTRAS_FREE), so they can't be used to get past the message limit.
EXTRA_ENDPOINTS = ("tool result", "summary", "plan preview")
EXTRAS_PER_MESSAGE, EXTRAS_FREE = 8, 2


def _locked(method):
    """One change to the users at a time, so a check (name free, last admin) still holds at the write."""
    @functools.wraps(method)
    def wrapped(self, *a, **k):
        with self.lock:
            return method(self, *a, **k)
    return wrapped


class Accounts:
    """User accounts (one admin + members) and each user's saved chats, in SQLite."""

    def __init__(self, path: str, config_path: Optional[str] = None):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = os.path.abspath(path)
        self.config_path = config_path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.metrics = DbMetrics()
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE,
                    role TEXT, pw_hash TEXT, created REAL, disabled INTEGER DEFAULT 0,
                    limits TEXT, token_version INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS chats (id TEXT, user_id TEXT, title TEXT, updated REAL,
                    data TEXT, PRIMARY KEY (user_id, id));
                CREATE INDEX IF NOT EXISTS idx_chats_user ON chats(user_id, updated);
                CREATE TABLE IF NOT EXISTS chat_turns (
                    user_id TEXT, cid TEXT, run_id TEXT PRIMARY KEY, request_id TEXT,
                    question_id TEXT, created REAL, status TEXT, assistant TEXT, UNIQUE(user_id, request_id));
                CREATE INDEX IF NOT EXISTS idx_chat_turns ON chat_turns(user_id,cid,created);
                CREATE TRIGGER IF NOT EXISTS remove_chat_turns AFTER DELETE ON chats
                    BEGIN DELETE FROM chat_turns WHERE user_id=OLD.user_id AND cid=OLD.id; END;
                CREATE TABLE IF NOT EXISTS login_failures (ip TEXT, t REAL, account TEXT DEFAULT '');
                CREATE INDEX IF NOT EXISTS idx_login_failures ON login_failures(ip, t);
                CREATE TABLE IF NOT EXISTS signed_out (session TEXT PRIMARY KEY, expires REAL);
            """)
            self.db.executescript(chat_store.SCHEMA + chat_search.SCHEMA + audit.SCHEMA + roles.SCHEMA)
            self._init_chat_metadata()
            cols = [r[1] for r in self.db.execute("PRAGMA table_info(users)")]
            if "must_change" not in cols:  # added for public servers (short old passwords)
                self.db.execute("ALTER TABLE users ADD COLUMN must_change INTEGER DEFAULT 0")
            if "second_step" not in cols:  # what second_step.py keeps, as JSON
                self.db.execute("ALTER TABLE users ADD COLUMN second_step TEXT")
            roles.prepare(self.db)
            if "account" not in [r[1] for r in self.db.execute("PRAGMA table_info(login_failures)")]:
                self.db.execute("ALTER TABLE login_failures ADD COLUMN account TEXT DEFAULT ''")
            if not self.db.execute("SELECT 1 FROM users").fetchone():
                # First start: the admin account takes over the existing password, if any.
                old = read_json(config_path).get("password_hash") if config_path else None
                self.db.execute("INSERT INTO users (id, username, role, pw_hash, created, limits) "
                                "VALUES (?, 'admin', 'admin', ?, ?, '{}')", (uuid.uuid4().hex[:10], old, time.time()))
            self.db.commit()
        # Searches read a lot. On their own connection they don't hold up everyone else's requests.
        self.reader, self.reading = sqlite3.connect(path, check_same_thread=False), threading.Lock()
        self.reader.create_function("chat_matches", 2, chat_search.chat_matches, deterministic=True)
        self.reader.execute("PRAGMA query_only=ON")

    def close(self):
        self.reader.close()
        self.db.close()

    # ---- users
    COLS = ["id", "username", "role", "pw_hash", "created", "disabled", "limits", "token_version", "must_change",
            "second_step", "role_id"]
    SELECT = (f"SELECT {','.join(COLS)}, (SELECT r.name FROM roles r WHERE r.id = users.role_id), "
              "(SELECT r.manages FROM roles r WHERE r.id = users.role_id) FROM users")

    def _row(self, r) -> Optional[dict]:
        if not r:
            return None
        u = dict(zip((*self.COLS, "role_name", "manages"), r))
        u["limits"] = {**DEFAULT_LIMITS, **json.loads(u["limits"] or "{}")} if u["role"] != "admin" else {}
        u["manages"] = roles.managed(u["manages"])      # by its role; an admin manages everything without one
        u["disabled"] = bool(u["disabled"])
        u["must_change"] = bool(u["must_change"])
        u["second_step"] = bool(u["second_step"])   # only whether it's on: the secret stays here
        return u

    def get(self, uid: Optional[str]) -> Optional[dict]:
        with self.lock:
            return self._row(self.db.execute(self.SELECT + " WHERE id = ?", (uid,)).fetchone())

    def by_name(self, name: str) -> Optional[dict]:
        with self.lock:
            return self._row(self.db.execute(self.SELECT + " WHERE username = ?", (name.strip(),)).fetchone())

    def admin(self) -> dict:
        with self.lock:
            return self._row(self.db.execute(self.SELECT + " WHERE role = 'admin' ORDER BY created LIMIT 1").fetchone())

    def has_password(self) -> bool:
        with self.lock:
            row = self.db.execute("SELECT 1 FROM users WHERE pw_hash IS NOT NULL AND pw_hash != '' LIMIT 1").fetchone()
            return row is not None

    def all(self) -> List[dict]:
        with self.lock:
            return [self._row(r) for r in self.db.execute(
                self.SELECT + " ORDER BY role, username COLLATE NOCASE").fetchall()]

    @staticmethod
    def public(u: dict) -> dict:
        return {k: u[k] for k in ("id", "username", "role", "role_id", "role_name", "manages", "created", "disabled", "limits")} | \
               {"has_password": bool(u.get("pw_hash")), "must_change": bool(u.get("must_change")),
                "second_step": bool(u.get("second_step"))}

    @staticmethod
    def check_username(name: str) -> str:
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-@]{2,32}", name):
            raise ValueError("Usernames are 2-32 letters, digits, dots, dashes, @ or _")
        return name

    @staticmethod
    def check_new_password(password: str):
        if not isinstance(password, str) or len(password) < MIN_PASSWORD:
            raise ValueError(f"Passwords need at least {MIN_PASSWORD} characters")

    def _in_reach(self, by: Optional[str], *role_ids):
        """by: the member who manages these accounts, or None for an admin. Each account has to have, and to get, one of the
        roles that this member's own role manages. Asked while the change is written: an account that was made an admin a
        moment ago, or a member who has just lost the role, can't slip through."""
        if by is not None:
            mine = self.get(by)
            if not mine or mine["disabled"] or not all(r in mine["manages"]["members"] for r in role_ids):
                raise PermissionError("Your role doesn't manage this. Ask an admin.")

    def create(self, username: str, password: str, role: str = "member", limits: Optional[dict] = None,
               role_id: Optional[str] = None, by: Optional[str] = None) -> dict:
        """role: the kind of account, admin or member. role_id: the named role of a member (roles.py), in place of limits.
        by: see _in_reach. Whoever gets a password from another member chooses their own when they first sign in."""
        username = self.check_username(username)
        self.check_new_password(password)
        if role not in ("admin", "member"):
            raise ValueError("Role must be admin or member")
        if role == "admin" and role_id is not None:
            raise ValueError("An admin has no limits, and so no role")
        uid, pw_hash = uuid.uuid4().hex[:10], hash_password(password)
        with self.lock:
            self._in_reach(by, role_id)
            if self.by_name(username):
                raise ValueError("That username is taken")
            saved = roles.limits_for(self.db, role_id, limits) or json.dumps(clean_limits(None))
            self.db.execute("INSERT INTO users (id, username, role, pw_hash, created, limits, role_id, must_change) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (uid, username, role, pw_hash, time.time(), saved, role_id, int(by is not None)))
            self.db.commit()
        return self.get(uid)

    @_locked
    def update(self, uid: str, by: Optional[str] = None, **f) -> dict:
        u = self.get(uid)
        self._in_reach(by, u and u["role_id"], *([f["role_id"]] if "role_id" in f else []))
        if not u:
            raise ValueError("User not found")
        sets, args = [], []
        if "username" in f:
            name = self.check_username(f["username"])
            other = self.by_name(name)
            if other and other["id"] != uid:
                raise ValueError("That username is taken")
            sets.append("username = ?"); args.append(name)
        role = f.get("role", u["role"])
        if "role" in f or "disabled" in f:
            disabled = bool(f.get("disabled", u["disabled"]))
            if u["role"] == "admin" and (role != "admin" or disabled):
                admins = [x for x in self.all() if x["role"] == "admin" and not x["disabled"]]
                if len(admins) <= 1:
                    raise ValueError("You can't remove or disable the last admin")
            if role not in ("admin", "member"):
                raise ValueError("Role must be admin or member")
            sets += ["role = ?", "disabled = ?"]; args += [role, int(disabled)]
            if disabled:
                sets.append("token_version = token_version + 1")  # signs them out
        if f.keys() & {"role", "role_id", "limits"}:
            role_id = f.get("role_id", None if role == "admin" else u["role_id"])
            if role == "admin" and role_id is not None:
                raise ValueError("An admin has no limits, and so no role")
            sets.append("role_id = ?"); args.append(role_id)
            saved = roles.limits_for(self.db, role_id, (f["limits"] or {}) if "limits" in f else None)
            if saved:
                sets.append("limits = ?"); args.append(saved)
        if sets:
            with self.lock:
                self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*args, uid))
                self.db.commit()
        return self.get(uid)

    # ---- named roles: see roles.py
    @_locked
    def all_roles(self) -> List[dict]:
        return roles.listing(self.db)

    @_locked
    def save_role(self, rid: Optional[str], name=None, limits=None, manages=None) -> dict:
        with self.db:
            return roles.save(self.db, rid, name, limits, manages)

    @_locked
    def delete_role(self, rid: str) -> dict:
        with self.db:
            return roles.delete(self.db, rid)

    @_locked
    def forget_collection(self, name: str):
        with self.db:
            roles.forget_collection(self.db, name)

    def set_password(self, uid: str, password: Optional[str], by: Optional[str] = None):
        if password is not None:
            self.check_new_password(password)
        h = hash_password(password) if password else None
        with self.lock:
            self._in_reach(by, (self.get(uid) or {}).get("role_id"))
            self.db.execute("UPDATE users SET pw_hash = ?, must_change = ?, token_version = token_version + 1 "
                            "WHERE id = ?", (h, int(by is not None), uid))
            self.db.commit()
        u = self.get(uid)
        if u and u["id"] == self.admin()["id"] and self.config_path:
            def change(cfg):  # setup scripts look here to see if a password exists
                if h:
                    cfg["password_hash"] = h
                else:
                    cfg.pop("password_hash", None)
            update_json(self.config_path, change)

    @_locked
    def delete(self, uid: str):
        u = self.get(uid)
        if not u:
            raise ValueError("User not found")
        if u["role"] == "admin" and not [x for x in self.all() if x["role"] == "admin" and not x["disabled"]
                                         and x["id"] != uid]:
            raise ValueError("You can't delete the last admin")  # (a disabled admin can't sign in)
        with self.lock:
            self.db.execute("DELETE FROM chats WHERE user_id = ?", (uid,))
            self.db.execute("DELETE FROM users WHERE id = ?", (uid,))
            self.db.commit()

    def set_second_step(self, uid: str, saved: Optional[dict], sign_out=False, by: Optional[str] = None):
        """Turns the second sign-in step on (what second_step.start() returned) or off (None)."""
        with self.lock:
            self._in_reach(by, (self.get(uid) or {}).get("role_id"))
            self.db.execute("UPDATE users SET second_step = ?, token_version = token_version + ? WHERE id = ?",
                            (json.dumps(saved) if saved else None, int(sign_out), uid))
            self.db.commit()

    @_locked
    def second_step_passes(self, uid: str, given: str) -> bool:
        """Checks a code. Each works once, also when two devices send it at the same time."""
        row = self.db.execute("SELECT second_step FROM users WHERE id = ?", (uid,)).fetchone()
        if not row or not row[0]:
            return True
        saved = second_step.check(json.loads(row[0]), given)
        if saved:
            self.set_second_step(uid, saved)
        return bool(saved)

    def require_change(self, uid: str):
        """This user must choose a new password before doing anything else."""
        with self.lock:
            self.db.execute("UPDATE users SET must_change = 1 WHERE id = ?", (uid,))
            self.db.commit()

    # ---- wrong-password counts per address, or per account for changing a password ("password:<user id>")
    # (kept in the database, so a restart doesn't reset them)
    def start_attempt(self, ip: str, account: str = "") -> bool:
        """Counts a sign-in as failed before its password is checked (clear_failures undoes it), so
        attempts sent at the same time can't all get past the lockout. False: locked out.
        account: the id of the account that was tried. All of them count together for the address."""
        with self.lock:
            now = time.time()
            if self.db.execute("SELECT COUNT(*) FROM login_failures WHERE ip = ? AND t >= ?",
                               (ip, now - LOCKOUT_SECONDS)).fetchone()[0] >= LOCKOUT_FAILURES:
                return False
            self.db.execute("INSERT INTO login_failures (ip, t, account) VALUES (?, ?, ?)", (ip, now, account))
            self.db.execute("DELETE FROM login_failures WHERE t < ?", (now - 86400,))
            self.db.commit()
            return True

    def clear_failures(self, ip: str, account: str = ""):
        """After the right password: forgets this account's wrong ones. Those for other accounts still count."""
        with self.lock:
            self.db.execute("DELETE FROM login_failures WHERE ip = ? AND account = ?", (ip, account))
            self.db.commit()

    # ---- sessions that were signed out before they ran out
    def end_session(self, session: str, expires: float):
        with self.lock, self.db:
            self.db.execute("DELETE FROM signed_out WHERE expires < ?", (time.time(),))
            self.db.execute("INSERT OR IGNORE INTO signed_out VALUES (?, ?)", (session, expires))

    @_locked
    def session_ended(self, session: str) -> bool:
        return self.db.execute("SELECT 1 FROM signed_out WHERE session = ?", (session,)).fetchone() is not None

    # ---- the admin log
    def log_admin(self, username: str, ip: str, action: str, about: str = "", once_in: float = 0):
        with self.lock, self.db:
            audit.write(self.db, username, ip, action, about, once_in)

    @_locked
    def admin_log(self, before: Optional[int] = None) -> List[dict]:
        return audit.read(self.db, before)

    # ---- chats (each user only ever sees their own)
    def _init_chat_metadata(self):
        # Preserve legacy rows until the first change. Backfill one
        # record at a time, including chats added while running an older version.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("""CREATE TABLE IF NOT EXISTS chat_meta (
                user_id TEXT, id TEXT, assistant TEXT, folder TEXT NOT NULL DEFAULT '',
                favorite INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, id))""")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_chat_folder ON chat_meta(user_id, folder)")
            self.db.execute("""CREATE TRIGGER IF NOT EXISTS remove_chat_meta AFTER DELETE ON chats
                BEGIN DELETE FROM chat_meta WHERE user_id = OLD.user_id AND id = OLD.id; END""")
            rows = self.db.execute("""SELECT user_id, id, data FROM chats c WHERE NOT EXISTS
                (SELECT 1 FROM chat_meta m WHERE m.user_id = c.user_id AND m.id = c.id)""")
            for uid, cid, data in rows:
                try:
                    aid = json.loads(data).get("assistantId")
                except (ValueError, AttributeError, TypeError, RecursionError):
                    aid = None
                self.db.execute("INSERT INTO chat_meta(user_id, id, assistant) VALUES (?, ?, ?)",
                                (uid, cid, aid if isinstance(aid, str) else None))
            if "bytes" not in [r[1] for r in self.db.execute("PRAGMA table_info(chat_meta)")]:
                self.db.execute("ALTER TABLE chat_meta ADD COLUMN bytes INTEGER")
            # Size of each saved chat, for the members' storage limit. NULL: saved by an older version.
            self.db.execute("""UPDATE chat_meta SET bytes =
                COALESCE((SELECT length(data) FROM chats c WHERE c.user_id=chat_meta.user_id AND c.id=chat_meta.id), 0)
                + COALESCE((SELECT size FROM chat_layout l WHERE l.user_id=chat_meta.user_id AND l.id=chat_meta.id), 0)
                WHERE bytes IS NULL""")

    def list_chats(self, uid: str, q: Optional[str] = None, folder=None, favorites=False) -> List[dict]:
        sql = ("SELECT c.id, c.title, c.updated, m.assistant, m.folder, m.favorite "
               "FROM chats c JOIN chat_meta m USING(user_id, id) WHERE c.user_id = :uid")
        args = {"uid": uid, "folder": folder, "q": q, "needle": chat_search.fold(q or "")}
        if folder is not None:
            sql += " AND m.folder = :folder"
        if favorites:
            sql += " AND m.favorite = 1"
        sql += (chat_search.MATCH if q else "") + " ORDER BY c.updated DESC LIMIT 500"
        with self.metrics.measure("chat_search" if q else "chat_list", self.reading):
            rows = self.reader.execute(sql, args).fetchall()
        return [{"id": cid, "title": title, "updated": updated, "assistantId": aid,
                 "folder": name, "favorite": bool(star)} for cid, title, updated, aid, name, star in rows]

    def index_chats(self, seconds=0.2) -> int:
        """Stores the words of chats that an older version saved, for up to this long. Returns how many are left."""
        end = time.monotonic() + seconds
        with self.reading:
            todo = self.reader.execute(f"""SELECT c.user_id, c.id, c.updated, m.bytes FROM chats c
                JOIN chat_meta m USING(user_id, id) WHERE NOT {chat_search.CURRENT.format("")}""").fetchall()
        for done, (uid, cid, updated, size) in enumerate(todo):
            if done and time.monotonic() > end:
                return len(todo) - done
            try:
                with self.reading, self.reader:
                    self.reader.execute("BEGIN")
                    chat = chat_store.load(self.reader, uid, cid)[0]
            except (ValueError, RecursionError):
                chat = None     # unreadable: no search finds it, and no page opens it
            messages = chat.get("messages") if isinstance(chat, dict) else None
            with self.lock, self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if self.db.execute("""SELECT 1 FROM chats c JOIN chat_meta m USING(user_id, id) WHERE c.user_id=? AND c.id=?
                                   AND c.updated IS ? AND m.bytes IS ?""", (uid, cid, updated, size)).fetchone():
                    chat_search.store(self.db, "main", uid, cid, chat.get("title") if isinstance(chat, dict) else None,
                                      messages if isinstance(messages, list) else [], 0, updated, size)
        return 0

    def chat_folders(self, uid):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT DISTINCT folder FROM chat_meta WHERE user_id = ? AND folder != '' ORDER BY folder", (uid,))]

    def organize_chats(self, uid, ids, changes):
        # All or nothing, including when a selected chat disappeared on another device.
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 500
                or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids)):
            raise ValueError("Select 1 to 500 distinct chats")
        if not changes or changes.keys() - {"folder", "favorite"}:
            raise ValueError("Choose a folder or favorite status")
        if "favorite" in changes and type(changes["favorite"]) is not bool:
            raise ValueError("Favorite must be true or false")
        if "folder" in changes:
            name = changes["folder"]
            if not isinstance(name, str) or len(name) > 64 or (name and not name.strip()) or not name.isprintable():
                raise ValueError("Use a folder name of up to 64 printable characters")
            changes["folder"] = name.strip()
        fields = ", ".join(key + " = ?" for key in changes)
        marks = ",".join("?" for _ in ids)
        with self.lock, self.db:
            result = self.db.execute(f"UPDATE chat_meta SET {fields} WHERE user_id = ? AND id IN ({marks})",
                                     [*changes.values(), uid, *ids])
            if result.rowcount != len(ids):
                raise LookupError("Chat not found")

    def chat_count(self, uid: str) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM chats WHERE user_id = ?", (uid,)).fetchone()[0]

    def get_chat(self, uid: str, cid: str) -> Optional[dict]:
        # Header and messages must belong to one SQLite snapshot. An active
        # conditional write already owns the transaction.
        with self.metrics.measure("chat_read", self.lock):
            if self.db.in_transaction:
                return chat_store.load(self.db, uid, cid)[0]
            with self.db:
                self.db.execute("BEGIN")
                return chat_store.load(self.db, uid, cid)[0]

    def put_chat(self, uid: str, cid: str, chat: dict, *, conditional=False):
        revision = uuid.uuid4().hex
        aid = chat.get("assistantId")
        with self.metrics.measure("chat_put", self.lock), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM chat_turns WHERE user_id=? AND cid=? AND status='active'",
                               (uid, cid)).fetchone():
                if chat.get("messages") != self.get_chat(uid, cid).get("messages"):
                    raise LookupError("A reply is still being generated in this chat.")
            if conditional:
                current, _ = chat_store.load(self.db, uid, cid, tail=0)
                expected = current.get("revision", "legacy") if current is not None else None
                if chat.get("revision") != expected:
                    raise LookupError("This chat changed on another device. Reload before saving.")
            chat_store.write(self.db, uid, cid, {**chat, "revision": revision})
            self.db.execute("INSERT INTO chat_meta(user_id, id, assistant) VALUES (?, ?, ?) "
                            "ON CONFLICT(user_id, id) DO UPDATE SET assistant=excluded.assistant",
                            (uid, cid, aid if isinstance(aid, str) else None))

        return revision

    def delete_chat(self, uid: str, cid: str):
        with self.lock:
            self.db.execute("DELETE FROM chats WHERE user_id = ? AND id = ?", (uid, cid))
            self.db.commit()


def split_host_port(value: str):
    """'localhost:8000' -> ('localhost', 8000); '[::1]:8000' -> ('::1', 8000); port None if absent."""
    value = (value or "").strip().lower()
    host, port = value, None
    if value.startswith("["):
        end = value.find("]")
        host, rest = (value[1:end], value[end + 1:]) if end > 0 else (value, "")
        if rest.startswith(":"):
            port = rest[1:]
    elif value.count(":") == 1:
        host, port = value.split(":")
    try:
        port = int(port) if port else None
    except ValueError:
        port = -1  # malformed: never matches an origin
    return host.rstrip("."), port


def is_loopback_name(host: str) -> bool:
    """localhost, or a loopback IP literal (127.0.0.0/8, ::1)."""
    import ipaddress
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Auth:
    """Who is calling, and may they?

    * This PC itself is the admin, without signing in.
    * Other devices sign in with a username and password (a session cookie),
      or call the API with a key; each key belongs to a user.
    * Until some account has a password or a key exists, only this PC is allowed.
    """

    proxy_port: Optional[int] = None  # requests arriving on this port came through the HTTPS proxy (Caddy)

    def __init__(self, config_path: Optional[str], api_key: Optional[str], password: Optional[str],
                 accounts: Optional[Accounts] = None):
        self.config_path = config_path
        self.api_key = api_key
        self.accounts = accounts or Accounts(os.path.join(HERE, "..", "data", "accounts.db"), config_path)
        if password:  # --password / LLM_PASSWORD sets the admin's password
            self.accounts.set_password(self.accounts.admin()["id"], password)
        self._reload_lock = threading.Lock()
        self._seen = None
        self.keys: List[dict] = []
        self.secret = secrets.token_bytes(32)
        self._reload()

    def _reload(self):
        # Concurrent request workers must see the secret and mtime change together.
        with self._reload_lock:
            self._reload_config()

    def _reload_config(self):
        if not self.config_path:
            return
        try:
            st = os.stat(self.config_path)
            seen = (st.st_mtime_ns, st.st_ino, st.st_size)
            if seen == self._seen:
                return
            cfg = _load_json(self.config_path)
        except FileNotFoundError:
            self.keys, self._seen = [], None
            return
        except (OSError, ValueError):
            return  # locked or damaged: keep the current keys and secret, and look again next time
        if not isinstance(cfg, dict):
            return
        self._seen = seen
        self.keys = cfg.get("api_keys") or []
        secret = cfg.get("session_secret")
        if not secret:  # keeps sessions valid across restarts
            try:
                secret = update_json(self.config_path,
                                     lambda cfg: cfg.setdefault("session_secret", secrets.token_hex(32)))["session_secret"]
            except (OSError, ValueError) as e:
                print(f"Can't save the session secret in {self.config_path}: {e}")
                return  # keep the current secret; try again when the file changes
        self.secret = bytes.fromhex(secret)

    @property
    def has_password(self) -> bool:
        return self.accounts.has_password()


    @property
    def public(self) -> bool:
        """Served on the internet through the HTTPS proxy (server mode)."""
        return bool(Auth.proxy_port)

    @staticmethod
    def proxied(request) -> bool:
        """Arrived on the proxy's own port. Decided by the socket the request came in on, never by
        headers, so a proxy that forgot or rewrote a header still can't make a request look local."""
        server = request.scope.get("server") or (None, None)
        return bool(Auth.proxy_port) and server[1] == Auth.proxy_port

    @staticmethod
    def client_ip(request) -> str:
        """The caller's address. Forwarding headers are believed only from the HTTPS proxy (its own
        port) or, on the normal port, from a program on this PC such as Tailscale Serve."""
        peer = request.client.host if request.client else "?"
        fwd = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
        if Auth.proxied(request):
            return fwd[-1] if fwd else peer  # the proxy sets this itself; the last entry is its own
        if fwd and peer in ("127.0.0.1", "::1") and not Auth.proxy_port:
            return fwd[0]
        return peer

    @staticmethod
    def is_https(request) -> bool:
        """Whether the browser reached us over HTTPS (so cookies can be Secure)."""
        return Auth.proxied(request) or request.url.scheme == "https" or "x-forwarded-for" in request.headers

    @staticmethod
    def from_this_pc(request) -> bool:
        """Came in over loopback, and not forwarded by a proxy such as Tailscale Serve or Caddy."""
        if Auth.proxied(request):
            return False  # internet traffic through Caddy: never this PC, whatever the headers say
        host = request.client.host if request.client else ""
        forwarded = any(h in request.headers for h in
                        ("x-forwarded-for", "forwarded", "tailscale-user-login", "x-real-ip"))
        return host in ("127.0.0.1", "::1", "localhost") and not forwarded

    @staticmethod
    def cross_site_reason(request) -> Optional[str]:
        """Why a request from this PC must not get the PC's admin trust, or None.

        Any web page open in a browser on this PC can send requests to 127.0.0.1, so the
        loopback address alone doesn't prove the request is the owner's. Admin trust is only
        given when nothing shows the request was made by another website:
        * Host must be a loopback name (localhost, 127.x.x.x, ::1). A page on another
          domain that re-points its DNS at 127.0.0.1 (DNS rebinding) still sends its own name.
        * Origin, when sent (browsers send it on cross-origin fetches and on every POST),
          must be this server's own origin. "null" (sandboxed frames, files) never is.
        * Sec-Fetch-Site cross-site/same-site is refused, except for a plain GET/HEAD page
          navigation (a link or bookmark), which can't read or change anything on its own.
        Apps that aren't browsers (curl, Python, Ollama/OpenAI clients) send none of these
        headers except Host, so they keep working. Browser apps on other sites use a key.
        """
        h = request.headers
        host, port = split_host_port(h.get("host", ""))
        if not is_loopback_name(host):
            return "host"
        origin = h.get("origin")
        if origin is not None:
            from urllib.parse import urlsplit
            try:
                o = urlsplit(origin.strip())
                o_port = o.port or {"http": 80, "https": 443}.get(o.scheme)
            except ValueError:
                return "origin"
            own_scheme = request.url.scheme
            own_port = port or {"http": 80, "https": 443}.get(own_scheme)
            if (o.scheme != own_scheme or (o.hostname or "").lower().rstrip(".") != host
                    or o_port != own_port):
                return "origin"
        site = h.get("sec-fetch-site", "").lower()
        if site in ("cross-site", "same-site"):
            navigation = request.method in ("GET", "HEAD") and h.get("sec-fetch-mode", "").lower() == "navigate"
            if not navigation:
                return "site"
        return None

    @staticmethod
    def is_local(request) -> bool:
        """This PC itself (the admin): loopback, not forwarded, and not sent by another website."""
        return Auth.from_this_pc(request) and Auth.cross_site_reason(request) is None

    def _sig(self, msg: str) -> str:
        return hmac.new(self.secret, msg.encode(), hashlib.sha256).hexdigest()

    def make_token(self, user: Optional[dict] = None) -> str:
        user = user or self.accounts.admin()
        msg = f"{user['id']}.{user['token_version']}.{int(time.time()) + SESSION_DAYS * 86400}"
        return f"{msg}.{self._sig(msg)}"

    def token_user(self, token: Optional[str]) -> Optional[dict]:
        try:
            uid, ver, exp, sig = (token or "").split(".")
        except ValueError:
            return None
        if not hmac.compare_digest(sig.encode(), self._sig(f"{uid}.{ver}.{exp}").encode()) or int(exp) < time.time():
            return None
        u = self.accounts.get(uid)
        if not u or u["disabled"] or str(u["token_version"]) != ver or self.accounts.session_ended(sig):
            return None
        return u

    def sign_out(self, token: Optional[str]):
        """Ends this session. A copy of its cookie stops working too; the account's other devices stay signed in."""
        if self.token_user(token):
            _, _, expires, sig = token.split(".")
            self.accounts.end_session(sig, int(expires))

    def find_key(self, key: str) -> Optional[dict]:
        digest = hashlib.sha256(key.encode()).hexdigest()
        return next((k for k in self.keys if hmac.compare_digest(k.get("hash", ""), digest)), None)

    @staticmethod
    def request_key(request) -> Optional[str]:
        a = request.headers.get("authorization", "")
        if a.lower().startswith("bearer "):
            return a[7:].strip()
        return request.headers.get("x-api-key")

    def _key_user(self, key: str, state):
        """(user, client name) for an API key, or (None, None)."""
        if self.api_key and hmac.compare_digest(key.encode(), self.api_key.encode()):
            return self.accounts.admin(), "API key"
        k = self.find_key(key)
        if k:
            if k.get("expires_at") and k["expires_at"] <= time.time():
                return None, None
            state.key_id = k.get("id")
            state.key_limits = k.get("limits", {})
            if k.get("scopes") is not None:
                state.scopes = frozenset(k["scopes"])
            # Keys made before accounts existed have no owner and act as the admin. A key whose
            # owner was deleted stops working (it must never fall back to the admin).
            u = self.accounts.get(k["user"]) if k.get("user") else self.accounts.admin()
            return (None, None) if not u or u["disabled"] else (u, k["name"])
        return None, None

    def allowed(self, request) -> bool:
        """Checks access; notes the user and app in request.state (for limits and stats)."""
        self._reload()
        st = request.state
        st.user, st.client, st.via = None, "web chat", "open"
        key = self.request_key(request)
        st.scopes = None
        if key:
            u, name = self._key_user(key, st)
            if u:
                st.user, st.client, st.via = u, name, "key"
                return True
            if key.startswith("sk-local-"):
                return False
        # SDKs on a trusted PC sometimes send a placeholder API key.
        explicit_mcp_key = request.scope["path"] == "/mcp" and ("authorization" in request.headers or "x-api-key" in request.headers)
        if self.is_local(request) and not explicit_mcp_key:
            st.user, st.client, st.via = self.accounts.admin(), "this PC", "local"
            return True
        u = self.token_user(request.cookies.get("llm_session"))
        if u:
            st.user, st.client, st.via = u, "web chat", "session"
            return True
        return False


def tailscale_exe() -> Optional[str]:
    import shutil
    if os.environ.get("LLM_TAILSCALE"):  # override (tests use a fake)
        return os.environ["LLM_TAILSCALE"]
    exe = shutil.which("tailscale")
    if not exe and os.name == "nt":
        p = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        exe = p if os.path.exists(p) else None
    return exe


def remote_info(port: int) -> dict:
    """Is this server shared over Tailscale Serve, and at which address?"""
    exe = tailscale_exe()
    if not exe:
        return {"installed": False, "enabled": False, "url": None}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    launcher = [sys.executable, exe] if exe.lower().endswith(".py") else [exe]

    def run(*a):
        r = subprocess.run([*launcher, *a], capture_output=True, text=True, timeout=8, creationflags=flags)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    try:
        serve = run("serve", "status", "--json")
        status = run("status", "--json")
    except Exception:
        return {"installed": True, "enabled": False, "url": None}
    url = None
    for hostport, web in (serve.get("Web") or {}).items():
        for handler in (web.get("Handlers") or {}).values():
            proxy = str(handler.get("Proxy", ""))
            if re.search(rf"(127\.0\.0\.1|localhost):{port}/?$", proxy):
                host, _, p = hostport.rpartition(":")
                url = f"https://{host}" + ("" if p == "443" else f":{p}")
    return {"installed": True, "enabled": bool(url), "url": url,
            "logged_in": status.get("BackendState") == "Running"}
