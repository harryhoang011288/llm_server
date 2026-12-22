"""Ordered chat messages. Callers own the SQLite transaction (main or attached account)."""
import json
import time

MAX_SIZE = 40 * 1024 * 1024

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
    chat = json.loads(row[0])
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
        messages.append(json.loads(data))
    if start + len(messages) != n or size < 0 or (not start and size):
        raise ValueError("Inconsistent chat layout")
    chat["messages"] = messages
    return chat, (start, size)


def write(db, uid, cid, chat, *, attached=False, prefix=(0, 0)):
    """Only replace changed rows. Preserve arbitrary legacy JSON without a message list."""
    schema = "account" if attached else "main"
    start, size = prefix
    header = dict(chat)
    split = isinstance(header.get("messages"), list)
    messages = header.pop("messages") if split else []
    encoded = [json.dumps(m) for m in messages]
    size += sum(map(len, encoded))
    n = start + len(encoded)
    # json.dumps defaults to ASCII and two bytes between list elements.
    if len(json.dumps({**header, "messages": []} if split else header)) + size + 2 * max(0, n - 1) > MAX_SIZE:
        raise ValueError("This chat is too large to save (over 40 MB)")
    db.execute(f"""INSERT INTO {schema}.chats(user_id,id,title,updated,data) VALUES(?,?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET title=excluded.title,updated=excluded.updated,data=excluded.data""",
               (uid, cid, str(chat.get("title", ""))[:200], float(chat.get("updated") or time.time()), json.dumps(header)))
    db.execute(f"DELETE FROM {schema}.chat_messages WHERE user_id=? AND id=? AND pos>=?", (uid, cid, n))
    if not split:
        db.execute(f"DELETE FROM {schema}.chat_layout WHERE user_id=? AND id=?", (uid, cid))
        return
    db.executemany(f"""INSERT INTO {schema}.chat_messages VALUES(?,?,?,?)
        ON CONFLICT(user_id,id,pos) DO UPDATE SET data=excluded.data WHERE data<>excluded.data""",
                   ((uid, cid, pos, data) for pos, data in enumerate(encoded, start)))
    db.execute(f"""INSERT INTO {schema}.chat_layout VALUES(?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET n=excluded.n,size=excluded.size""", (uid, cid, n, size))
