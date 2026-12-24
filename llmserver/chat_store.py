"""Ordered chat messages. Callers own the SQLite transaction (main or attached account)."""
import json
import time

from . import chat_search

MAX_SIZE = 40 * 1024 * 1024
MEMBER_MB = 500  # all saved chats of one member, unless the admin sets another limit (chats_mb)

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_layout(
    user_id TEXT, id TEXT, n INTEGER NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(user_id,id));
CREATE TABLE IF NOT EXISTS chat_messages(
    user_id TEXT, id TEXT, pos INTEGER, data TEXT NOT NULL, PRIMARY KEY(user_id,id,pos));
CREATE TRIGGER IF NOT EXISTS remove_chat_messages AFTER DELETE ON chats BEGIN
    DELETE FROM chat_messages WHERE user_id=OLD.user_id AND id=OLD.id;
    DELETE FROM chat_layout WHERE user_id=OLD.user_id AND id=OLD.id;
END;
"""


def read(data):
    """Without half an emoji, which an older page could leave where it cut a text: JSON can hold one,
    a reply in UTF-8 can't, so the chat would never open again."""
    if "\\ud" in data:
        data = json.dumps(json.loads(data), ensure_ascii=False).encode("utf-8", "ignore")
    return json.loads(data)


def load(db, uid, cid, *, attached=False, tail=None):
    """Return the snapshot and (count, JSON bytes) of the untouched prefix.
    A legacy chat has no layout row. Its first edit converts it atomically.
    """
    schema = "account" if attached else "main"
    row = db.execute(f"""SELECT c.data,l.n,l.size FROM {schema}.chats c
        LEFT JOIN {schema}.chat_layout l USING(user_id,id) WHERE c.user_id=? AND c.id=?""",
                     (uid, cid)).fetchone()
    if not row:
        return None, (0, 0)
    chat = read(row[0])
    n, size = row[1:]
    if n is None:
        return chat, (0, 0)
    start = max(0, n - tail) if tail is not None else 0
    messages = []
    for pos, data in db.execute(f"""SELECT pos,data FROM {schema}.chat_messages
            WHERE user_id=? AND id=? AND pos>=? ORDER BY pos""", (uid, cid, start)):
        if pos != start + len(messages):
            raise ValueError("Missing chat message")
        size -= len(data)
        messages.append(read(data))
    if start + len(messages) != n or size < 0 or (not start and size):
        raise ValueError("Inconsistent chat layout")
    chat["messages"] = messages
    return chat, (start, size)


def check_room(db, schema, uid, cid, total):
    """Refuse to grow a chat past the member's storage limit. Shrinking and same-size saves always pass."""
    role, limits = db.execute(f"SELECT role,limits FROM {schema}.users WHERE id=?", (uid,)).fetchone() or ("admin", "")
    limit = json.loads(limits or "{}").get("chats_mb", MEMBER_MB)
    if role == "admin" or not limit:
        return
    old, others = db.execute(f"""SELECT COALESCE(SUM(CASE WHEN id=? THEN bytes END),0),
        COALESCE(SUM(CASE WHEN id<>? THEN bytes END),0) FROM {schema}.chat_meta WHERE user_id=?""",
                             (cid, cid, uid)).fetchone()
    if total > old and others + total > limit * 1024 * 1024:
        raise ValueError(f"Your saved chats have reached the limit of {limit} MB. Delete some old chats first.")


def write(db, uid, cid, chat, *, attached=False, prefix=(0, 0), limited=True):
    """Only replace changed rows. Preserve arbitrary legacy JSON without a message list.
    limited=False skips the member's storage limit (a finished reply must always be saved)."""
    schema = "account" if attached else "main"
    start, size = prefix
    header = dict(chat)
    split = isinstance(header.get("messages"), list)
    messages = header.pop("messages") if split else []
    # A number like 1e400 becomes infinite, and no reply can hold it: the chat would never open again.
    encoded = [json.dumps(m, allow_nan=False) for m in messages]
    size += sum(map(len, encoded))
    n = start + len(encoded)
    # json.dumps defaults to ASCII and two bytes between list elements.
    total = len(json.dumps({**header, "messages": []} if split else header, allow_nan=False)) + size + 2 * max(0, n - 1)
    if total > MAX_SIZE:
        raise ValueError("This chat is too large to save (over 40 MB)")
    if limited:
        check_room(db, schema, uid, cid, total)
    title = str(chat.get("title", ""))[:200].encode("utf-8", "ignore").decode()   # see read()
    try:
        updated = float(chat.get("updated") or time.time())
    except (TypeError, ValueError, OverflowError):
        raise ValueError("updated must be a number") from None
    # Messages before `start` keep their words, if these belong to the chat as it is now.
    searchable = not start or chat_search.is_current(db, schema, uid, cid)
    db.execute(f"""INSERT INTO {schema}.chats(user_id,id,title,updated,data) VALUES(?,?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET title=excluded.title,updated=excluded.updated,data=excluded.data""",
               (uid, cid, title, updated, json.dumps(header)))
    db.execute(f"""INSERT INTO {schema}.chat_meta(user_id,id,bytes) VALUES(?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET bytes=excluded.bytes""", (uid, cid, total))
    if searchable:
        chat_search.store(db, schema, uid, cid, chat.get("title"), messages, start, updated, total)
    db.execute(f"DELETE FROM {schema}.chat_messages WHERE user_id=? AND id=? AND pos>=?", (uid, cid, n))
    if not split:
        db.execute(f"DELETE FROM {schema}.chat_layout WHERE user_id=? AND id=?", (uid, cid))
        return
    db.executemany(f"""INSERT INTO {schema}.chat_messages VALUES(?,?,?,?)
        ON CONFLICT(user_id,id,pos) DO UPDATE SET data=excluded.data WHERE data<>excluded.data""",
                   ((uid, cid, pos, data) for pos, data in enumerate(encoded, start)))
    db.execute(f"""INSERT INTO {schema}.chat_layout VALUES(?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET n=excluded.n,size=excluded.size""", (uid, cid, n, size))
