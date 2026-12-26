"""Knowledge base: collections, indexing, embeddings + full-text search. passages.py splits the documents."""

import contextlib
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import TYPE_CHECKING, List, Optional

from .embeddings import prefixes
from .grounding import normalize, rerank, unaccented
from .extract import FileError
from .raw_files import MAX_FILE_BYTES, MAX_FILE_MB, TEXT_EXTS
from .passages import LAYOUT
from .workers import WorkerBusy, document

if TYPE_CHECKING:  # only named in a quoted type hint
    from .embeddings import EmbedHolder


_QUESTION_WORDS = frozenset(
    "the a an what when where who how which is are does do did of to in for and "
    "là gì nào ở của có và trong cho bao nhiêu".split()
)
# The Vietnamese ones typed without accents. They count only in a query without any: "la" can be "là" or "lá".
_PLAIN_QUESTION_WORDS = frozenset(unaccented(w) for w in _QUESTION_WORDS)
SCAN_TRIES = 3  # for a scanned page that can't be read
WORDS = 1  # raise it when the words index changes: it is built again at start


# Names Windows can't store: some characters (a ":" even hides the text in an invisible stream), device names.
_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]|^(con|prn|aux|nul|com\d|lpt\d)\.', re.I)


def _top_indices(scores, limit=20):
    """Select candidates in linear time, breaking boundary ties by row order."""
    import numpy as np
    if len(scores) <= limit:
        return np.argsort(-scores, kind="stable")
    cutoff = np.partition(scores, -limit)[-limit]
    better = np.flatnonzero(scores > cutoff)
    tied = np.flatnonzero(scores == cutoff)[:limit - len(better)]
    chosen = np.concatenate((better, tied))
    return chosen[np.argsort(-scores[chosen], kind="stable")]


def _word_weight(words, hits):
    """How much the hits by words count beside those by meaning (1). `hits`: the texts of the best ones."""
    flat = {unaccented(w) for w in words}
    found = [set(re.findall(r"\w+", normalize(hit))) for hit in hits]
    same = max((len(set(words) & f) for f in found), default=0) / max(len(set(words)), 1)
    loose = max((len(flat & {unaccented(w) for w in f}) for f in found), default=0) / max(len(flat), 1)
    if flat == set(words) and loose - same > .25:
        return 3.0   # typed without accents: the embedding model sees other words than the document's
    return min(max(1.5 * loose, .3), 1.5)   # few of the words found, as in a question in another language


class KnowledgeBase:
    """Documents uploaded by the owner, split into passages and searched by meaning
    (embeddings, if an embedding model runs) and by keywords (SQLite full-text search)."""

    def __init__(self, folder: str, embedder: Optional["EmbedHolder"]):
        import queue
        self.dir = os.path.abspath(folder)
        self.files = os.path.join(self.dir, "files")
        os.makedirs(self.files, exist_ok=True)
        self.embedder = embedder
        self.index_busy = lambda: False
        self.db = sqlite3.connect(os.path.join(self.dir, "knowledge.db"), check_same_thread=False,
                                  timeout=30)  # a backup can hold the file for a while
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS collections (name TEXT PRIMARY KEY, created REAL);
                CREATE TABLE IF NOT EXISTS docs (id TEXT PRIMARY KEY, collection TEXT, name TEXT,
                    path TEXT, size INTEGER, added REAL, status TEXT, error TEXT,
                    chunks INTEGER DEFAULT 0, embed_model TEXT);
                CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT,
                    collection TEXT, page INTEGER, text TEXT, emb BLOB);
                CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks',
                    content_rowid='id', tokenize='unicode61 remove_diacritics 2');
                CREATE TABLE IF NOT EXISTS scans (doc_id TEXT, page INTEGER, text TEXT, done INTEGER DEFAULT 0,
                    tries INTEGER DEFAULT 0, model TEXT, PRIMARY KEY (doc_id, page));
                -- Tables of their own: an older version adds a collection by its two columns, also after an undone update.
                CREATE TABLE IF NOT EXISTS collection_settings (name TEXT PRIMARY KEY, hidden INTEGER DEFAULT 0, folder TEXT);
                CREATE TABLE IF NOT EXISTS watched_files (collection TEXT, file TEXT, size INTEGER, changed REAL,
                    PRIMARY KEY (collection, file));
                CREATE TABLE IF NOT EXISTS former_docs (id TEXT PRIMARY KEY, collection TEXT, name TEXT);
                CREATE TRIGGER IF NOT EXISTS docs_scans AFTER DELETE ON docs BEGIN
                    DELETE FROM scans WHERE doc_id = old.id; END;
            """)
            # heading: the file's name, then the headings above the passage on a second line. NULL: indexed by an older version.
            for table, column in (("chunks", "heading TEXT"), ("docs", "layout INTEGER"), ("docs", "note TEXT")):
                if column.split()[0] not in {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            # The words index has d for đ; its tokenizer takes off the other accents. An older version can use it too.
            words = "replace(replace(ifnull({0}.heading || char(10), '') || {0}.text, 'đ', 'd'), 'Đ', 'D')"
            old = self.db.execute("PRAGMA user_version").fetchone()[0] < WORDS
            self.db.executescript(f"""
                BEGIN;
                DROP TRIGGER IF EXISTS chunks_ai;
                DROP TRIGGER IF EXISTS chunks_ad;
                CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
                    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, {words.format("new")}); END;
                CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
                    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, {words.format("old")}); END;
                """ + (f"""
                INSERT INTO chunks_fts(chunks_fts) VALUES ('delete-all');
                INSERT INTO chunks_fts(rowid, text) SELECT id, {words.format("chunks")} FROM chunks;
                PRAGMA user_version = {WORDS};""" if old else "") + """
                COMMIT;
            """)
            self.db.commit()
        self.queue = queue.Queue()
        self.progress = {}  # doc id -> [done, total]
        self.new_folder = False  # one was chosen: look at it now
        self.folder_state = {}  # collection -> what the last look at its watched folder found (folders.py)
        self.reader_model = None
        self.can_read = False  # whether something reads scanned pages; None: not known yet (see scans.py)
        self._revision = 0
        self._vectors = {}  # collection -> (chunk ids, matrix) cache
        with self.lock:
            pending = [r[0] for r in self.db.execute(
                "SELECT id FROM docs WHERE status IN ('queued', 'indexing')")]
        for did in pending:
            self.queue.put(did)
        self._incomplete = threading.Event()  # a document had to be indexed without the embedding model
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._upgrade, daemon=True).start()

    # ---- embeddings
    def _embed_ready(self, wait: float = 0) -> bool:
        """True when the embedding model can be used (optionally waits while it loads)."""
        end = time.time() + wait
        while self.embedder and self.embedder.status == "loading" and time.time() < end:
            time.sleep(1)
        return bool(self.embedder and self.embedder.status == "ok")

    def _upgrade(self):
        """Indexes documents again that were split by an older version, or indexed without this embedding model.
        At the start, and whenever a document came while the model was away."""
        while True:
            while self.embedder and not self._embed_ready(wait=900):
                if self.embedder.status == "off" or getattr(self.embedder, "gave_up", False):
                    break
                time.sleep(5)  # its watchdog is retrying a failed load
            self._incomplete.clear()
            # Without the model, only those that have no vectors to lose.
            model = self.embedder.name if self._embed_ready() else None
            with self.lock:
                stale = [r[0] for r in self.db.execute(
                    "SELECT id FROM docs WHERE status = 'ready' AND " + (
                        "(ifnull(layout, 0) != ? OR ifnull(embed_model, '') != ?)" if model else
                        "ifnull(layout, 0) != ? AND embed_model IS NULL"), (LAYOUT, model) if model else (LAYOUT,))]
                # Scans from before the chat model could read them (December 2026): failed, or with a note in place of the text.
                stale += [r[0] for r in self.db.execute(
                    "SELECT id FROM docs d WHERE id NOT IN (SELECT doc_id FROM scans) AND (status = 'error' AND ("
                    "error LIKE '%no text layer%' OR error LIKE '%OCR%') OR status = 'ready' AND EXISTS (SELECT 1 FROM chunks "
                    "WHERE doc_id = d.id AND (text LIKE '%[No text layer.%' OR text LIKE '%[OCR ·%')))") if r[0] not in stale]
                for did in stale:
                    self.db.execute("UPDATE docs SET status = 'queued' WHERE id = ?", (did,))
                self.db.commit()
            for did in stale:
                self.queue.put(did)
            if not model:
                return
            self._incomplete.wait()

    # ---- collections and documents
    @staticmethod
    def clean_name(name: str) -> str:
        name = re.sub(r"[^\w .\-]+", "", str(name or "")).strip(" .")[:40]
        if not name:
            raise ValueError("Use letters, digits, spaces, dots or dashes in the name")
        return name

    def collections(self) -> List[dict]:
        with self.lock:
            rows = self.db.execute("""
                SELECT c.name, COUNT(d.id), IFNULL(SUM(d.chunks), 0), IFNULL(SUM(d.size), 0), IFNULL(s.hidden, 0), s.folder
                FROM collections c LEFT JOIN docs d ON d.collection = c.name LEFT JOIN collection_settings s ON s.name = c.name
                GROUP BY c.name ORDER BY c.name COLLATE NOCASE""").fetchall()
        return [{"name": r[0], "docs": r[1], "chunks": r[2], "size": r[3], "shared": not r[4], "folder": r[5]} for r in rows]

    def create_collection(self, name: str, shared: bool = False) -> str:
        """shared: members whose collections aren't picked one by one may search it."""
        name = self.clean_name(name)
        with self.lock:
            if self.db.execute("SELECT 1 FROM collections WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                raise ValueError("A collection with that name already exists")
            self.db.execute("INSERT INTO collections (name, created) VALUES (?, ?)", (name, time.time()))
            self.db.execute("INSERT OR REPLACE INTO collection_settings (name, hidden) VALUES (?, ?)", (name, not shared))
            self.db.commit()
        os.makedirs(os.path.join(self.files, name), exist_ok=True)
        return name

    def delete_collection(self, name: str):
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE collection = ?", (name,))
            self.db.execute("DELETE FROM docs WHERE collection = ?", (name,))
            known = self.db.execute("DELETE FROM collections WHERE name = ?", (name,)).rowcount
            self.db.execute("DELETE FROM collection_settings WHERE name = ?", (name,))
            for table in ("watched_files", "former_docs"):
                self.db.execute(f"DELETE FROM {table} WHERE collection = ?", (name,))
            self.folder_state.pop(name, None)
            self.db.commit()
            self._invalidate(name)
            if known:  # any other name could be a path to somewhere else
                import shutil
                shutil.rmtree(os.path.join(self.files, name), ignore_errors=True)

    def change_collection(self, name: str, **settings):
        """shared=True or False; folder=a path on this machine to keep it in step with, or None."""
        with self.lock:
            if not self.db.execute("SELECT 1 FROM collections WHERE name = ?", (name,)).fetchone():
                raise ValueError("Unknown collection")
            self.db.execute("INSERT OR IGNORE INTO collection_settings (name) VALUES (?)", (name,))
            if "shared" in settings:
                self.db.execute("UPDATE collection_settings SET hidden = ? WHERE name = ?", (not settings["shared"], name))
            if "folder" in settings:
                folder = settings["folder"]
                if folder:
                    folder = os.path.realpath(os.path.expanduser(folder)) if os.path.isabs(os.path.expanduser(folder)) else ""
                    if not os.path.isdir(folder):
                        raise ValueError("There is no such folder on the server's machine. Give its full path.")
                    if os.path.commonprefix([os.path.join(folder, ""), os.path.join(os.path.realpath(self.dir), "")]) in (
                            os.path.join(folder, ""), os.path.join(os.path.realpath(self.dir), "")):
                        raise ValueError("The server keeps its own files there. Choose another folder.")
                self.db.execute("UPDATE collection_settings SET folder = ? WHERE name = ?", (folder or None, name))
                self.db.execute("DELETE FROM watched_files WHERE collection = ?", (name,))   # its documents stay
                self.folder_state.pop(name, None)
                self.new_folder = True
            self.db.commit()

    # ---- watched folders: folders.py looks through them
    def folders(self) -> dict:
        with self.lock:
            return dict(self.db.execute("SELECT name, folder FROM collection_settings WHERE folder IS NOT NULL"))

    def watched(self, collection: str) -> dict:
        """{file: (size, time of change)} as they were when they were added."""
        with self.lock:
            return {r[0]: (r[1], r[2]) for r in self.db.execute(
                "SELECT file, size, changed FROM watched_files WHERE collection = ?", (collection,))}

    def watched_file(self, collection: str, folder: str, file: str, stat: Optional[tuple]):
        with self.lock:
            if stat:   # unless another folder was chosen meanwhile
                self.db.execute("INSERT OR REPLACE INTO watched_files SELECT ?, ?, ?, ? WHERE EXISTS "
                                "(SELECT 1 FROM collection_settings WHERE name = ? AND folder = ?)",
                                (collection, file, *stat, collection, folder))
            else:
                self.db.execute("DELETE FROM watched_files WHERE collection = ? AND file = ?", (collection, file))
            self.db.commit()

    def has_file(self, collection: str, name: str, data: bytes) -> bool:
        """Whether that very file is there and readable already, so that it needn't be read again."""
        with self.lock:
            rows = self.db.execute("SELECT path FROM docs WHERE collection = ? AND name = ? AND size = ? AND status = 'ready' "
                                   "AND NOT EXISTS (SELECT 1 FROM docs n WHERE n.collection = docs.collection AND n.name = docs.name "
                                   "AND n.id != docs.id)", (collection, name, len(data))).fetchall()
        try:
            with open(self._locate(rows[0][0], collection, name), "rb") as f:
                return f.read() == data
        except (OSError, IndexError):
            return False

    @staticmethod
    def supported(filename: str) -> bool:
        return "." in filename and filename.rsplit(".", 1)[-1].lower() in TEXT_EXTS | {"pdf", "docx", "pptx", "xlsx", "xlsm", "png", "jpg", "jpeg"}

    def docs(self, collection: Optional[str] = None) -> List[dict]:
        sql = "SELECT id, collection, name, size, added, status, error, chunks, embed_model, note FROM docs"
        args = ()
        if collection:
            sql, args = sql + " WHERE collection = ?", (collection,)
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY name COLLATE NOCASE", args).fetchall()
            scans = {r[0]: {"pages": r[1], "read": r[2], "failed": r[3]} for r in self.db.execute(
                "SELECT doc_id, COUNT(*), COUNT(text), SUM(text IS NULL AND tries >= ?) FROM scans GROUP BY doc_id", (SCAN_TRIES,))}
        keys = ["id", "collection", "name", "size", "added", "status", "error", "chunks", "embed_model", "note"]
        out = [dict(zip(keys, r), scans=scans.get(r[0])) for r in rows]
        for d in out:
            if d["id"] in self.progress:
                d["progress"] = self.progress[d["id"]]
            d["search"] = "meaning + keywords" if d["embed_model"] else "keywords only"
        return out

    def add_file(self, collection: str, filename: str, data: bytes) -> str:
        filename = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip() or "file"
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if not self.supported(filename):
            raise ValueError(f"{filename}: .{ext or '?'} files aren't supported "
                             "(use PDF, Word .docx, PowerPoint .pptx, Excel .xlsx, or text/Markdown/CSV/code files)")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"{filename} is larger than {MAX_FILE_MB} MB")
        # At most one searchable version and one candidate per logical file.
        # A queued or failed reindex may still own the last good chunks.
        with self.lock:
            if not self.db.execute("SELECT 1 FROM collections WHERE name = ?", (collection,)).fetchone():
                raise ValueError("Unknown collection")
            versions = self.db.execute("SELECT id,path,size,chunks FROM docs WHERE collection=? AND name=?",
                                       (collection, filename)).fetchall()
            active = next((r for r in versions if r[3]), None)
            pending = [r for r in versions if not r[3]]
            same = False
            if active and active[2] == len(data):
                try:
                    with open(self._locate(active[1], collection, filename), "rb") as existing:
                        same = existing.read(len(data) + 1) == data
                except FileNotFoundError:
                    pass
            if same and not pending:
                return active[0]
            did = active[0] if same else uuid.uuid4().hex[:12]
            folder = os.path.join(self.files, collection)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, filename)
            unsafe = _BAD_NAME.search(filename) or len(filename.encode("utf-8")) > 200
            if not same and (versions or unsafe or os.path.exists(path)):
                # Relative version paths survive restoring a backup elsewhere.
                path = ".versions/" + did
                os.makedirs(os.path.join(folder, ".versions"), exist_ok=True)
            created = None
            try:
                if not same:
                    with open(self._locate(path, collection, filename), "xb") as f:
                        created = f.name
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                with self.db as db:
                    db.executemany("DELETE FROM docs WHERE id=?", [(r[0],) for r in pending])
                    if not same:
                        db.execute("INSERT INTO docs (id, collection, name, path, size, added, status) "
                                   "VALUES (?, ?, ?, ?, ?, ?, 'queued')",
                                   (did, collection, filename, path, len(data), time.time()))
            except BaseException:
                if created:
                    self._unlink(created)
                raise
            for row in pending:
                self._unlink(self._locate(row[1], collection, filename))
            if not same:
                self.queue.put(did)
            return did

    def _locate(self, path: str, collection: str, name: str) -> str:
        if path and path.startswith(".versions/"):
            return os.path.join(self.files, collection, path)
        if path and os.path.isfile(path):
            return path
        return os.path.join(self.files, collection, name)

    @staticmethod
    def _unlink(path):
        try:
            os.remove(path)
        except OSError:
            pass  # A download may still have the retired version open.

    def _invalidate(self, collection):
        self._revision += 1
        self._vectors.pop(collection, None)

    def collection_of(self, did: str) -> Optional[str]:
        """Of exactly this document; find_doc() also follows a link to a version that was replaced."""
        with self.lock:
            row = self.db.execute("SELECT collection FROM docs WHERE id = ?", (did,)).fetchone()
        return row and row[0]

    def delete_doc(self, did: str) -> str:
        """Returns the document's name."""
        with self.lock:
            row = self.db.execute("SELECT path,collection,name,chunks FROM docs WHERE id=?", (did,)).fetchone()
            if not row:
                raise ValueError("Document not found")
            path, coll, name, chunks = row
            removed = [(did, path)]
            if chunks:
                # A pending replacement must not resurrect a deleted document.
                removed += self.db.execute("SELECT id,path FROM docs WHERE collection=? AND name=? AND chunks=0",
                                           (coll, name)).fetchall()
            with self.db as db:
                db.execute("DELETE FROM chunks WHERE doc_id=?", (did,))
                db.executemany("DELETE FROM docs WHERE id=?", [(i,) for i, _ in removed])
                db.execute("INSERT OR REPLACE INTO former_docs VALUES (?, ?, ?)", (did, coll, name))
            self._invalidate(coll)
            for i, path in removed:
                self.progress.pop(i, None)
                self._unlink(self._locate(path, coll, name))
        return name

    def delete_named(self, collection: str, name: str):
        with self.lock:
            ids = [r[0] for r in self.db.execute("SELECT id FROM docs WHERE collection = ? AND name = ? ORDER BY chunks DESC", (collection, name))]
        for did in ids:
            with contextlib.suppress(ValueError):   # the first one takes a pending version with it
                self.delete_doc(did)

    def reindex(self, did: str) -> str:
        """Returns the document's name."""
        with self.lock:
            row = self.db.execute("SELECT name FROM docs WHERE id = ?", (did,)).fetchone()
            if not row:
                raise ValueError("Document not found")
            self.db.execute("UPDATE docs SET status = 'queued', error = NULL WHERE id = ?", (did,))
            # Pages that failed, or that another model read, are read again. Their text stays until then.
            self.db.execute("UPDATE scans SET done = 0, tries = 0 WHERE doc_id = ? AND (text IS NULL OR model IS NOT ?)",
                            (did, self.reader_model))
            self.db.commit()
        self.queue.put(did)
        return row[0]

    # ---- scanned pages: scans.py has them read
    def set_reader(self, name: Optional[str]):
        """name: what reads scanned pages from now on, None if nothing can."""
        before, self.can_read, self.reader_model = self.can_read, bool(name), name
        if before is not False and not name:   # what waited for a model that can't gets its error now
            with self.lock:
                waiting = [r[0] for r in self.db.execute(
                    "SELECT id FROM docs WHERE status = 'indexing' AND id IN (SELECT doc_id FROM scans WHERE text IS NULL)")]
            for did in waiting:
                self.queue.put(did)

    def next_scan(self):
        """(document id, name, path, its pages to read) for the document with the fewest pages left, or None."""
        with self.lock:
            row = self.db.execute(
                "SELECT d.id, d.name, d.path, d.collection FROM scans s JOIN docs d ON d.id = s.doc_id "
                "WHERE s.done = 0 AND s.tries < ? GROUP BY d.id ORDER BY COUNT(*), d.added LIMIT 1", (SCAN_TRIES,)).fetchone()
            if not row:
                return None
            did, name, path, coll = row
            pages = [r[0] for r in self.db.execute("SELECT page FROM scans WHERE doc_id = ? AND done = 0 AND tries < ? "
                                                   "ORDER BY page", (did, SCAN_TRIES))]
            self.db.execute("UPDATE docs SET status = 'indexing', error = NULL WHERE id = ? AND status = 'error'", (did,))
            self.db.commit()
        return did, name, self._locate(path, coll, name), pages

    def scan_read(self, did: str, texts: dict, model: str):
        """texts: {page: what stands on it}"""
        with self.lock:
            self.db.executemany("UPDATE scans SET text = ?, model = ?, done = 1 WHERE doc_id = ? AND page = ?",
                                [(text, model, did, page) for page, text in texts.items()])
            self.db.commit()
        self._after_scan(did)

    def scan_failed(self, did: str, pages: list, why: str):
        print(f"Page {', '.join(map(str, pages))} of document {did} could not be read:", why)
        with self.lock:
            self.db.executemany("UPDATE scans SET tries = tries + 1 WHERE doc_id = ? AND page = ?", [(did, page) for page in pages])
            self.db.commit()
        self._after_scan(did)

    def _after_scan(self, did):
        """Puts the document into the index again after its last page, and after every tenth of a long one."""
        with self.lock:
            left, read = self.db.execute("SELECT SUM(done = 0 AND tries < ?), SUM(done) FROM scans WHERE doc_id = ?",
                                         (SCAN_TRIES, did)).fetchone()
            if left is None or left and (not read or read % 10):   # None: deleted meanwhile
                return
            self.db.execute("UPDATE docs SET status = 'queued' WHERE id = ?", (did,))
            self.db.commit()
        self.queue.put(did)

    # ---- whole documents: library.py offers them to a chat
    def readable(self, collections: List[str]) -> List[dict]:
        """The documents in these collections that can be searched, by name."""
        marks = ",".join("?" * len(collections))
        with self.lock:
            rows = self.db.execute(f"SELECT id, name, collection FROM docs WHERE chunks > 0 AND collection IN ({marks}) "
                                   "ORDER BY name COLLATE NOCASE, collection", collections).fetchall()
        return [{"id": r[0], "name": r[1], "collection": r[2]} for r in rows]

    def whole(self, did: str) -> List[tuple]:
        """[(page, headings, text)]: all passages of a document in their order."""
        with self.lock:
            rows = self.db.execute("SELECT page, heading, text FROM chunks WHERE doc_id = ? ORDER BY id", (did,)).fetchall()
        return [(page, (heading or "").partition("\n")[2], text) for page, heading, text in rows]

    def columns(self, did: str) -> str:
        """The column names of a spreadsheet's first table, as far as they are known."""
        with self.lock:
            row = self.db.execute("SELECT text FROM chunks WHERE doc_id = ? AND text LIKE '% | %' ORDER BY id LIMIT 1", (did,)).fetchone()
        return row[0].partition("\n")[0].replace(" | ", ", ")[:300] if row else "unknown"

    def find_doc(self, did: str):
        """(name, collection, where its file is). A link to a version that was replaced leads to the current one."""
        with self.lock:
            row = self.db.execute("SELECT path, name, collection FROM docs WHERE id = ?", (did,)).fetchone() or self.db.execute(
                "SELECT d.path, d.name, d.collection FROM former_docs f JOIN docs d ON d.collection = f.collection AND d.name = f.name "
                "WHERE f.id = ? ORDER BY d.chunks > 0 DESC", (did,)).fetchone()
        path = self._locate(row[0], row[2], row[1]) if row else ""
        if not os.path.isfile(path):
            raise ValueError("Document not found")
        return row[1], row[2], path

    def doc_file(self, did: str):
        name, _, path = self.find_doc(did)
        return path, name

    # ---- indexing (one document at a time, in the background)
    def _worker(self):
        while True:
            did = self.queue.get()
            try:
                # Give a burst a chance to drain without starving indexing on a
                # continuously busy host. No lock is held while waiting.
                for _ in range(20):
                    if not self.index_busy():
                        break
                    time.sleep(.1)
                self._index(did)
            except Exception as e:  # e.g. a locked or full disk: this thread must go on to the next document
                print(f"Indexing document {did} failed:", e)
            self.queue.task_done()

    def _index(self, did: str):
        import numpy as np
        with self.lock:
            row = self.db.execute("SELECT path, name, collection FROM docs WHERE id = ?", (did,)).fetchone()
        if not row:
            return
        path, name, coll = row
        path = self._locate(path, coll, name)
        try:
            with self.lock:
                self.db.execute("UPDATE docs SET status = 'indexing', error = NULL WHERE id = ?", (did,))
                self.db.commit()
            with open(path, "rb") as f:
                data = f.read(MAX_FILE_BYTES + 1)
            with self.lock:
                read = dict(self.db.execute("SELECT page, text FROM scans WHERE doc_id = ? AND text IS NOT NULL", (did,)))
            for attempt in range(5):
                try:
                    # With a cancel event it waits its turn; without one a busy moment is an error at once.
                    pieces, scans, note = document(name, data, cancel=threading.Event(), index=True, read=read)
                    break
                except WorkerBusy:
                    if attempt == 4:
                        raise
                    time.sleep(.1 * 2**attempt)
            del data
            with self.lock:
                if scans and self.db.execute("SELECT 1 FROM docs WHERE id = ?", (did,)).fetchone():
                    self.db.executemany("INSERT OR IGNORE INTO scans (doc_id, page) VALUES (?, ?)", [(did, n) for n in scans])
                    self.db.commit()
                waiting = self.can_read is not False and self.db.execute(
                    "SELECT 1 FROM scans WHERE doc_id = ? AND text IS NULL AND tries < ?", (did, SCAN_TRIES)).fetchone()
                older = self.db.execute("SELECT 1 FROM docs WHERE collection = ? AND name = ? AND id != ? AND chunks > 0",
                                        (coll, name, did)).fetchone()
            if waiting and (older or not pieces):
                return   # still "indexing" until its pages are read; the version before stays searchable
            if not pieces:
                raise FileError("No text found in this file" if not scans else
                                "The scanned pages could not be read" if self.can_read is not False else
                                "The pages are scans. They are read when a chat model that can read pictures is loaded, unless read_scans is off")
            stem = name.rsplit(".", 1)[0] if "." in name else name
            pieces = [(page, f"{stem}\n{above}" if above else stem, text) for page, above, text in pieces]
            self.progress[did] = [0, len(pieces)]
            use_emb = self._embed_ready(wait=600)
            embs = []
            prior = {}
            if use_emb:
                with self.lock:
                    prior = dict(self.db.execute(
                        "SELECT c.heading || char(10) || c.text, c.emb FROM chunks c JOIN docs d ON d.id=c.doc_id "
                        "WHERE c.doc_id=? AND d.embed_model=? AND c.heading IS NOT NULL AND c.emb IS NOT NULL LIMIT 2048",
                        (did, self.embedder.name)))
            before = prefixes(self.embedder.name)[1] if use_emb else ""
            for i in range(0, len(pieces), 16):
                batch = [f"{heading}\n{text}" for _, heading, text in pieces[i:i + 16]]
                if use_emb:
                    fresh = list(dict.fromkeys(t for t in batch if t not in prior))
                    if fresh:
                        vecs = self.embedder.embed([before + t[:2000] for t in fresh])
                        for t, v in zip(fresh, vecs, strict=True):
                            prior[t] = np.asarray(v, dtype=np.float32).tobytes()
                    embs.extend(prior[t] for t in batch)
                else:
                    embs += [None] * len(batch)
                self.progress[did] = [min(i + 16, len(pieces)), len(pieces)]
            with self.lock, self.db:
                current = self.db.execute("SELECT chunks FROM docs WHERE id=?", (did,)).fetchone()
                if not current:
                    return  # superseded or deleted while indexing
                retired = [] if current[0] else self.db.execute(
                    "SELECT id,path FROM docs WHERE collection=? AND name=? AND chunks>0",
                    (coll, name)).fetchall()
                for old, _ in retired:
                    self.db.execute("DELETE FROM chunks WHERE doc_id=?", (old,))
                    self.db.execute("DELETE FROM docs WHERE id=?", (old,))
                    self.db.execute("INSERT OR REPLACE INTO former_docs VALUES (?, ?, ?)", (old, coll, name))
                self.db.execute("DELETE FROM chunks WHERE doc_id = ?", (did,))
                self.db.executemany(
                    "INSERT INTO chunks (doc_id, collection, page, heading, text, emb) VALUES (?, ?, ?, ?, ?, ?)",
                    [(did, coll, *piece, e) for piece, e in zip(pieces, embs)])
                self.db.execute("UPDATE docs SET status = 'ready', chunks = ?, embed_model = ?, layout = ?, note = ? WHERE id = ?",
                                (len(pieces), self.embedder.name if use_emb else None, LAYOUT, note or None, did))
                self.db.commit()
                self._invalidate(coll)
                for _, old_path in retired:
                    self._unlink(self._locate(old_path, coll, name))
            if not use_emb:
                self._incomplete.set()   # the model may come back
        except Exception as e:
            with self.lock:
                self.db.execute("UPDATE docs SET status = 'error', error = ? WHERE id = ?", (str(e)[:300], did))
                self.db.commit()
        finally:
            self.progress.pop(did, None)

    # ---- search
    def _matrix(self, coll: str):
        import numpy as np
        while True:
            with self.lock:
                if coll in self._vectors:
                    return self._vectors[coll]
                revision = self._revision
                # Documents still waiting to be indexed with a new model are found by their words meanwhile.
                rows = self.db.execute("SELECT c.id, c.emb FROM chunks c JOIN docs d ON d.id = c.doc_id "
                                       "WHERE c.collection = ? AND d.embed_model = ? AND c.emb IS NOT NULL",
                                       (coll, self.embedder.name)).fetchall()
            mat = None
            if rows:
                mat = np.vstack([np.frombuffer(e, dtype=np.float32) for _, e in rows])
                mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9
            with self.lock:
                if revision == self._revision:
                    self._vectors[coll] = ([r[0] for r in rows], mat)
                    return self._vectors[coll]

    def search(self, query: str, collections: Optional[List[str]] = None, k: int = 5,
               min_similarity: Optional[float] = None) -> List[dict]:
        import numpy as np
        names = [c["name"] for c in self.collections()]
        colls = [c for c in (collections or names) if c in names]
        if not query.strip() or not colls:
            return []
        # Apply a cosine floor before rank fusion. Keyword-only hits remain
        # eligible even when an identifier embeds poorly. No universal cutoff.
        floor = 0.0 if min_similarity is None else min_similarity
        near, named = [], []  # the best chunk ids by meaning and by words
        if self._embed_ready():
            try:
                q = np.asarray(self.embedder.embed([prefixes(self.embedder.name)[0] + query])[0], dtype=np.float32)
                q /= np.linalg.norm(q) + 1e-9
                scored = []
                for c in colls:
                    ids, mat = self._matrix(c)
                    if mat is not None and mat.shape[1] == q.shape[0]:
                        sims = mat @ q
                        top = _top_indices(sims)
                        scored += [(float(sims[i]), ids[i]) for i in top if sims[i] >= floor and sims[i] != 0]
                near = [cid for _, cid in sorted(scored, reverse=True)[:20]]
            except Exception as e:
                print("vector search failed:", e)
        words = [w for w in re.findall(r"\w+", normalize(query[:512])) if len(w) > 1]
        # Common question words alone should not admit unrelated passages.
        common = _QUESTION_WORDS if any(w != unaccented(w) for w in words) else _QUESTION_WORDS | _PLAIN_QUESTION_WORDS
        if len(words) > 1:
            words = [w for w in words if w not in common] or words
        words = list(dict.fromkeys(words))[:32]
        if words:
            fts = " OR ".join(f'"{unaccented(w)}"' for w in words)
            marks = ",".join("?" * len(colls))
            with self.lock:
                named = [r[0] for r in self.db.execute(
                    f"SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                    f"WHERE chunks_fts MATCH ? AND c.collection IN ({marks}) ORDER BY bm25(chunks_fts) LIMIT 20",
                    (fts, *colls))]
        best = list(dict.fromkeys(near + named))
        if not best:
            return []
        with self.lock:
            rows = self.db.execute(
                f"SELECT c.id, c.doc_id, d.name, c.collection, c.page, c.text, c.heading, s.page FROM chunks c "
                f"JOIN docs d ON d.id = c.doc_id LEFT JOIN scans s ON s.doc_id = c.doc_id AND s.page = ifnull(c.page, 1) "
                f"AND s.text IS NOT NULL WHERE c.id IN ({','.join('?' * len(best))})", best).fetchall()
        above = {r[0]: (r[6] or "").partition("\n")[2] for r in rows}  # the headings, without the file's name
        by_id = {r[0]: r for r in rows}
        # Reciprocal rank fusion. A document may have been deleted since the lookup.
        weight = _word_weight(words, [f"{by_id[c][2]} {above[c]} {by_id[c][5]}" for c in named[:3] if c in by_id])
        ranks = dict.fromkeys(best, 0.0)  # chunk id -> score
        for hits, share in ((near, 1.0), (named, weight)):
            for rank, cid in enumerate(hits):
                ranks[cid] += share / (20 + rank)
        rerank(query, words, [(*r[:2], f"{r[2]} {above[r[0]]}", *r[3:6]) for r in rows], ranks)
        best.sort(key=ranks.get, reverse=True)
        if re.search(r"\b(compare|versus|vs|differences?|so sánh|đối chiếu|khác nhau)\b", query, re.I):
            # Prefer a second relevant document over more hits from the first.
            docs = set()
            leaders = []
            for cid in best:
                if cid in by_id and by_id[cid][1] not in docs and ranks[cid] >= ranks[best[0]] * 0.35:
                    docs.add(by_id[cid][1])
                    leaders.append(cid)
            best = leaders + [cid for cid in best if cid not in leaders]
        # Consider at most 40 candidates so duplicates can be replaced by later hits.
        unique, seen = [], []
        for cid in best:
            if cid not in by_id:
                continue
            text = " ".join(f"{above[cid]} {by_id[cid][5]}".split())  # the same words can stand under two headings
            if any(text == prev or (len(text) >= 100 and text in prev) for prev in seen):
                continue
            seen.append(text)
            unique.append(cid)
            if len(unique) >= k:
                break
        return [{"doc_id": by_id[c][1], "name": by_id[c][2], "collection": by_id[c][3],
                 "page": by_id[c][4], "heading": above[c], "text": by_id[c][5], "scan": by_id[c][7] is not None,
                 "score": round(ranks[c], 4)}
                for c in unique]
