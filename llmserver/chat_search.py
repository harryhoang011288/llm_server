"""Finding words in saved chats.

chat_words holds the words of each message, ready to compare, without pictures and formatting. A search reads only that.
chat_store.write() keeps it up to date in the same transaction. chat_indexed says which version of a chat the words
belong to, so chats saved by an older version of the server are found the slow way until Accounts.index_chats() has read them."""
import json
import unicodedata

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_words(
    user_id TEXT, id TEXT, pos INTEGER, text TEXT NOT NULL, PRIMARY KEY(user_id,id,pos)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS chat_indexed(
    user_id TEXT, id TEXT, updated REAL, bytes INTEGER, PRIMARY KEY(user_id,id)) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS remove_chat_words AFTER DELETE ON chats BEGIN
    DELETE FROM chat_words WHERE user_id=OLD.user_id AND id=OLD.id;
    DELETE FROM chat_indexed WHERE user_id=OLD.user_id AND id=OLD.id;
END;
"""
TITLE = -1  # its place in chat_words
CURRENT = """EXISTS (SELECT 1 FROM {0}chat_indexed i WHERE i.user_id=c.user_id AND i.id=c.id
             AND i.updated IS c.updated AND i.bytes IS m.bytes)"""
MATCH = f""" AND CASE WHEN {CURRENT.format("")}
    THEN EXISTS (SELECT 1 FROM chat_words w WHERE w.user_id=c.user_id AND w.id=c.id AND instr(w.text, :needle))
    ELSE instr(lower(c.title), lower(:q)) OR chat_matches(c.data, :q) OR EXISTS (
        SELECT 1 FROM chat_messages x WHERE x.user_id=c.user_id AND x.id=c.id
        AND chat_matches('{{"messages":[' || x.data || ']}}', :q)) END"""


def fold(text):
    """For comparing: capitals and the two ways to store an accent make no difference."""
    return unicodedata.normalize("NFC", text).casefold()


def words(message):
    """What a person can read in one message. Never the bytes of a picture."""
    if not isinstance(message, dict):
        return ""
    canvas, files = message.get("canvas"), message.get("files")
    parts = [message.get(k) for k in ("text", "answer", "content", "reasoning")]
    parts.append(canvas.get("text") if isinstance(canvas, dict) else None)
    for file in files if isinstance(files, list) else []:
        if isinstance(file, dict):
            parts += [file.get(k) for k in ("name", "text", "preview")]
    return "\n".join(fold(p) for p in parts if isinstance(p, str))


def chat_matches(raw, term):
    """The slow way, for a chat whose words aren't stored yet. Reads older JSON with escaped Unicode too."""
    try:
        chat = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return False
    if not isinstance(chat, dict):
        return False
    needle, messages = fold(term), chat.get("messages")
    return (isinstance(chat.get("title"), str) and needle in fold(chat["title"])
            or any(needle in words(m) for m in (messages if isinstance(messages, list) else [])))


def is_current(db, schema, uid, cid):
    return db.execute(f"""SELECT 1 FROM {schema}.chats c JOIN {schema}.chat_meta m USING(user_id,id)
        WHERE c.user_id=? AND c.id=? AND {CURRENT.format(schema + ".")}""", (uid, cid)).fetchone() is not None


def store(db, schema, uid, cid, title, messages, start, updated, size):
    """The words of a chat from message `start` on. The caller owns the transaction and has kept the earlier ones."""
    def text(value):    # half an emoji can't be stored, see chat_store.read()
        return value.encode("utf-8", "ignore").decode()
    rows = [(uid, cid, TITLE, text(fold(title)) if isinstance(title, str) else ""),
            *((uid, cid, pos, text(words(m))) for pos, m in enumerate(messages, start))]
    db.execute(f"DELETE FROM {schema}.chat_words WHERE user_id=? AND id=? AND pos>=?", (uid, cid, start + len(messages)))
    db.executemany(f"""INSERT INTO {schema}.chat_words VALUES(?,?,?,?)
        ON CONFLICT(user_id,id,pos) DO UPDATE SET text=excluded.text WHERE text<>excluded.text""", rows)
    db.execute(f"""INSERT INTO {schema}.chat_indexed VALUES(?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET updated=excluded.updated,bytes=excluded.bytes""", (uid, cid, updated, size))
