"""Named roles: what the members of one role may do, set once by an admin under Settings > Users > Roles.

A role holds the same limits as a member's own. Everyone who has it carries a copy of them in users.limits, written in the
same transaction as the role. So every check keeps asking one place, the limits of the account that asks, and an older
version of the server, which knows no roles, goes by the same limits after a rollback. For the same reason nobody's access
changes when a role is deleted or an account leaves it: the copy becomes that account's own limits.

A role can also manage something for the admin: the documents of the collections in `documents`, and the members who have
one of the roles in `members`. That isn't copied. It is read with the account, so it ends as soon as the account leaves the
role, and an older version gives it to nobody. A role that manages members can't be in such a list. So these members can
never reach an admin, each other, themselves or an account with limits of its own, and can't give anyone what they have.

An admin has no limits and no role. The callers hold the lock of accounts.py and commit."""
import json
import time
import unicodedata
import uuid
from typing import List, Optional

from . import chat_store

NUMBERS = {"messages_per_day": 100, "tokens_per_day": 200000, "chats_mb": chat_store.MEMBER_MB}     # None = no limit
SWITCHES = {"web": True, "docs": True, "uploads": True, "thinking": True, "database": False}   # with what a new member starts with
LISTS = ("collections", "tools")    # None = the collections shared with members, and every tool the admin has switched on
DEFAULT_LIMITS = {**NUMBERS, **SWITCHES, **dict.fromkeys(LISTS)}
MANAGES = {"documents": [], "members": []}      # names of collections, ids of roles
# Offered in the Roles sheet to start from. The admin sees and saves them like any other role.
STARTERS = [
    {"name": "Staff", "limits": {**DEFAULT_LIMITS, "messages_per_day": 300, "tokens_per_day": 1_000_000}},
    {"name": "Guest", "limits": {**DEFAULT_LIMITS, "messages_per_day": 20, "tokens_per_day": 50_000, "chats_mb": 20,
                                 "web": False, "docs": False, "uploads": False, "collections": [], "tools": []}}]
MAX_NAME = 40
SCHEMA = "CREATE TABLE IF NOT EXISTS roles (id TEXT PRIMARY KEY, name TEXT NOT NULL, limits TEXT NOT NULL, created REAL);"


def prepare(db):
    """At start: adds what an older database lacks. An account whose limits an older version of the server changed since
    (after a rollback) keeps those and leaves its role, so the update doesn't hand back what an admin took away."""
    if "role_id" not in [r[1] for r in db.execute("PRAGMA table_info(users)")]:
        db.execute("ALTER TABLE users ADD COLUMN role_id TEXT")
    if "manages" not in [r[1] for r in db.execute("PRAGMA table_info(roles)")]:
        db.execute("ALTER TABLE roles ADD COLUMN manages TEXT NOT NULL DEFAULT '{}'")
    db.execute("""UPDATE users SET role_id = NULL WHERE role_id IS NOT NULL AND (role = 'admin' OR
                  limits IS NOT (SELECT r.limits FROM roles r WHERE r.id = users.role_id))""")


def clean_limits(lim: Optional[dict]) -> dict:
    lim = lim or {}
    if not isinstance(lim, dict):
        raise ValueError("Limits must be an object")
    out = {}
    for k, default in NUMBERS.items():
        v = lim.get(k, default)
        try:
            out[k] = None if v in (None, "", 0) else max(1, int(v))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{k} must be a number") from None
    for k, default in SWITCHES.items():
        out[k] = bool(lim.get(k, default))
    for k in LISTS:
        out[k] = [str(x) for x in lim[k]] if isinstance(lim.get(k), list) else None
    json.dumps(out, ensure_ascii=False).encode()  # half an emoji in a name: the user list could never be shown
    return out


def change_limits(old: dict, given) -> dict:
    """A role's limits after a change: what `given` leaves out stays as it is. Many people get them, so a name that doesn't
    exist or a value of the wrong kind is refused, and never read as "no limit"."""
    if not isinstance(given, dict):
        raise ValueError("Limits must be an object")
    for k, v in given.items():
        if k in NUMBERS:
            ok, need = v is None or (type(v) in (int, float) and v > 0), "a number above 0, or null for no limit"
        elif k in SWITCHES:
            ok, need = type(v) is bool, "true or false"
        elif k in LISTS:
            ok, need = v is None or (isinstance(v, list) and all(isinstance(x, str) for x in v)), "a list of names, or null"
        else:
            raise ValueError(f"There is no limit called {k}")
        if not ok:
            raise ValueError(f"{k} must be {need}")
    return clean_limits({**old, **given})


def managed(saved: Optional[str]) -> dict:
    """What roles.manages holds; None for an account without a role, which manages nothing."""
    return {**MANAGES, **json.loads(saved or "{}")}


def change_manages(db, rid: Optional[str], old: dict, given) -> dict:
    if not isinstance(given, dict) or given.keys() - MANAGES.keys():
        raise ValueError("A role can manage documents and members")
    for k, v in given.items():
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"{k} must be a list of {'names of collections' if k == 'documents' else 'ids of roles'}")
    json.dumps(given, ensure_ascii=False).encode()      # half an emoji, as in clean_limits
    known = {r["id"]: r for r in listing(db)}
    for x in given.get("members", ()):
        if x not in known:
            raise ValueError("Role not found")
        if x == rid or known[x]["manages"]["members"]:
            raise ValueError(f"The role {known[x]['name']} manages members itself, so only an admin can give it to someone")
    return {**old, **{k: list(dict.fromkeys(v)) for k, v in given.items()}}


def clean_name(name) -> str:
    name = unicodedata.normalize("NFC", " ".join(name.split())) if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME or not name.isprintable():
        raise ValueError(f"Give the role a name of up to {MAX_NAME} characters")
    if name.casefold() in ("admin", "member"):
        raise ValueError("Admin and Member are the two kinds of account. Choose another name for the role.")
    return name


def listing(db) -> List[dict]:
    rows = db.execute("""SELECT id, name, limits, created, manages, (SELECT COUNT(*) FROM users u WHERE u.role_id = roles.id)
                         FROM roles""").fetchall()
    return sorted(({"id": rid, "name": name, "limits": {**DEFAULT_LIMITS, **json.loads(limits)}, "manages": managed(manages),
                    "created": created, "members": members} for rid, name, limits, created, manages, members in rows),
                  key=lambda r: r["name"].casefold())


def get(db, rid) -> Optional[dict]:
    return next((r for r in listing(db) if r["id"] == rid), None)


def _drop_from_lists(db, key: str, gone: str):
    """Takes one collection or role out of what the roles manage."""
    for r in listing(db):
        if gone in r["manages"][key]:
            left = {**r["manages"], key: [x for x in r["manages"][key] if x != gone]}
            db.execute("UPDATE roles SET manages = ? WHERE id = ?", (json.dumps(left), r["id"]))


def forget_collection(db, name: str):
    """For a collection that is deleted or new. One with the name of an earlier one must not come with the people who could
    search or manage that one. Everyone in a role still matches it afterwards: the same text becomes the same text."""
    _drop_from_lists(db, "documents", name)
    for table in ("roles", "users"):
        for i, saved in db.execute(f"SELECT id, limits FROM {table}").fetchall():
            limits = json.loads(saved or "{}")
            if name in (limits.get("collections") or ()):
                limits["collections"] = [c for c in limits["collections"] if c != name]     # an empty list is none, not all
                db.execute(f"UPDATE {table} SET limits = ? WHERE id = ?", (json.dumps(limits), i))


def save(db, rid: Optional[str], name=None, limits=None, manages=None) -> dict:
    """Adds a role (rid None) or changes one, with everyone who has it. What is None stays as it is."""
    old = get(db, rid) if rid else {"name": None, "limits": DEFAULT_LIMITS, "manages": MANAGES}
    if not old:
        raise LookupError("Role not found")
    name = clean_name(old["name"] if rid and name is None else name)
    if any(r["id"] != rid and r["name"].casefold() == name.casefold() for r in listing(db)):
        raise ValueError("There is already a role with that name")
    limits = change_limits(old["limits"], {} if limits is None else limits)
    manages = change_manages(db, rid, old["manages"], {} if manages is None else manages)
    if manages["documents"] and not limits["docs"]:
        raise ValueError("People who manage documents also search them. Let the role use Docs, or take its documents away.")
    saved = json.dumps(limits)
    rid = rid or uuid.uuid4().hex[:10]
    db.execute("""INSERT INTO roles (id, name, limits, created, manages) VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE
                  SET name = excluded.name, limits = excluded.limits, manages = excluded.manages""",
               (rid, name, saved, time.time(), json.dumps(manages)))
    db.execute("UPDATE users SET limits = ? WHERE role_id = ?", (saved, rid))
    if manages["members"]:
        _drop_from_lists(db, "members", rid)    # from now on only an admin gives it to someone
    return get(db, rid)


def delete(db, rid: str) -> dict:
    """Everyone who has it keeps its limits, as their own, and manages nothing from now on."""
    role = get(db, rid)
    if not role:
        raise LookupError("Role not found")
    db.execute("UPDATE users SET role_id = NULL WHERE role_id = ?", (rid,))
    db.execute("DELETE FROM roles WHERE id = ?", (rid,))
    _drop_from_lists(db, "members", rid)
    return role


def limits_for(db, rid, own: Optional[dict]) -> Optional[str]:
    """What an account that gets this role (None: no role) has in users.limits. `own` are limits sent for the account itself:
    None when there were none, and then an account without a role keeps what it has (the answer is None too)."""
    own = None if own is None else clean_limits(own)
    if rid is None:
        return own and json.dumps(own)
    role = get(db, rid)
    if not role:
        raise ValueError("Role not found")
    if own not in (None, role["limits"]):
        raise ValueError(f"This account's limits come from the role {role['name']}. Change the role, or send role_id null "
                         "with the limits to give the account its own.")
    return db.execute("SELECT limits FROM roles WHERE id = ?", (rid,)).fetchone()[0]
