"""Knowledge base: collections, chunking, embeddings + full-text search."""

import os
import re
import sqlite3
import threading
import time
import uuid
from typing import TYPE_CHECKING, List, Optional

from .grounding import normalize, rerank
from .extract import FileError, MAX_FILE_BYTES, TEXT_EXTS
from .workers import WorkerBusy, document

if TYPE_CHECKING:  # only named in a quoted type hint
    from .embeddings import EmbedHolder


_QUESTION_WORDS = frozenset(
    "the a an what when where who how which is are does do did of to in for and "
    "là gì nào ở của có và trong cho bao nhiêu".split()
)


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


def chunk_text(text: str, size: int = 900, overlap: int = 150):
    """Splits text into overlapping passages, keeping PDF page numbers: [(page, text)]."""
    parts = re.split(r"\[Page (\d+)\]\n", text)
    segments = [(None, parts[0])] + [(int(parts[i]), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    out = []
    for page, seg in segments:
        cur = ""
        for para in re.split(r"\n\s*\n", seg):
            para = para.strip()
            if not para:
                continue
            while len(para) > size:  # very long paragraph: cut at a sentence or space
                limit = min(size, len(para) - overlap)  # never leave a few words behind on their own
                cut = max(para.rfind(". ", 0, limit), para.rfind(" ", 0, limit))
                cut = cut + 1 if cut > size // 2 else limit
                piece, para = para[:cut].strip(), para[cut:].strip()
                if cur:
                    out.append((page, cur))
                    cur = ""
                out.append((page, piece))
            if cur and len(cur) + len(para) + 2 > size:
                out.append((page, cur))
                tail = cur[-overlap:]
                cur = tail[tail.find(" ") + 1:] + "\n\n" + para if " " in tail else para
            else:
                cur = (cur + "\n\n" + para) if cur else para
        if cur.strip():
            out.append((page, cur.strip()))
    # Skip bare page numbers and lines of dashes, unless the document has nothing else ("PIN: 4821" is kept).
    return [(p, t) for p, t in out if len(t) >= 20 or re.search(r"[^\W\d_]", t)] or out


class KnowledgeBase:
    """Documents uploaded by the owner, split into passages and searched by meaning
    (embeddings, if an embedding model runs) and by keywords (SQLite full-text search)."""

    def __init__(self, folder: str, embedder: Optional["EmbedHolder"]):
        import queue
        self.dir = os.path.abspath(folder)
        self.files = os.path.join(self.dir, "files")
        os.makedirs(self.files, exist_ok=True)
        self.embedder = embedder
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
                CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END;
                CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
            """)
            self.db.commit()
        self.queue = queue.Queue()
        self.progress = {}  # doc id -> [done, total]
        self._revision = 0
        self._vectors = {}  # collection -> (chunk ids, matrix) cache
        with self.lock:
            pending = [r[0] for r in self.db.execute(
                "SELECT id FROM docs WHERE status IN ('queued', 'indexing')")]
        for did in pending:
            self.queue.put(did)
        self._incomplete = threading.Event()  # there may be documents without embeddings
        self._incomplete.set()
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._upgrade_embeddings, daemon=True).start()

    # ---- embeddings
    def _embed_ready(self, wait: float = 0) -> bool:
        """True when the embedding model can be used (optionally waits while it loads)."""
        end = time.time() + wait
        while self.embedder and self.embedder.status == "loading" and time.time() < end:
            time.sleep(1)
        return bool(self.embedder and self.embedder.status == "ok")

    def _prefix(self, kind: str) -> str:  # nomic models are trained with these
        name = (self.embedder.name if self.embedder else "").lower()
        return {"doc": "search_document: ", "query": "search_query: "}[kind] if "nomic" in name else ""

    def _upgrade_embeddings(self):
        """Re-indexes documents made without (or with a different) embedding model."""
        while self._incomplete.wait():
            while not self._embed_ready(wait=900):
                if not self.embedder or self.embedder.status == "off" or getattr(self.embedder, "gave_up", False):
                    return
                time.sleep(5)  # its watchdog is retrying a failed load
            self._incomplete.clear()
            with self.lock:
                stale = [r[0] for r in self.db.execute(
                    "SELECT id FROM docs WHERE status = 'ready' AND IFNULL(embed_model, '') != ?",
                    (self.embedder.name,))]
                for did in stale:
                    self.db.execute("UPDATE docs SET status = 'queued' WHERE id = ?", (did,))
                self.db.commit()
            for did in stale:
                self.queue.put(did)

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
                SELECT c.name, COUNT(d.id), IFNULL(SUM(d.chunks), 0), IFNULL(SUM(d.size), 0)
                FROM collections c LEFT JOIN docs d ON d.collection = c.name
                GROUP BY c.name ORDER BY c.name COLLATE NOCASE""").fetchall()
        return [{"name": r[0], "docs": r[1], "chunks": r[2], "size": r[3]} for r in rows]

    def create_collection(self, name: str) -> str:
        name = self.clean_name(name)
        with self.lock:
            if self.db.execute("SELECT 1 FROM collections WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                raise ValueError("A collection with that name already exists")
            self.db.execute("INSERT INTO collections VALUES (?, ?)", (name, time.time()))
            self.db.commit()
        os.makedirs(os.path.join(self.files, name), exist_ok=True)
        return name

    def delete_collection(self, name: str):
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE collection = ?", (name,))
            self.db.execute("DELETE FROM docs WHERE collection = ?", (name,))
            known = self.db.execute("DELETE FROM collections WHERE name = ?", (name,)).rowcount
            self.db.commit()
            self._invalidate(name)
            if known:  # any other name could be a path to somewhere else
                import shutil
                shutil.rmtree(os.path.join(self.files, name), ignore_errors=True)

    def docs(self, collection: Optional[str] = None) -> List[dict]:
        sql = "SELECT id, collection, name, size, added, status, error, chunks, embed_model FROM docs"
        args = ()
        if collection:
            sql, args = sql + " WHERE collection = ?", (collection,)
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY name COLLATE NOCASE", args).fetchall()
        keys = ["id", "collection", "name", "size", "added", "status", "error", "chunks", "embed_model"]
        out = [dict(zip(keys, r)) for r in rows]
        for d in out:
            if d["id"] in self.progress:
                d["progress"] = self.progress[d["id"]]
            d["search"] = "meaning + keywords" if d["embed_model"] else "keywords only"
        return out

    def add_file(self, collection: str, filename: str, data: bytes) -> str:
        filename = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip() or "file"
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in TEXT_EXTS | {"pdf", "docx", "xlsx", "xlsm", "png", "jpg", "jpeg"}:
            raise ValueError(f"{filename}: .{ext or '?'} files aren't supported "
                             "(use PDF, Word .docx, Excel .xlsx, or text/Markdown/CSV/code files)")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"{filename} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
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
            self._invalidate(coll)
            for i, path in removed:
                self.progress.pop(i, None)
                self._unlink(self._locate(path, coll, name))
        return name

    def reindex(self, did: str) -> str:
        """Returns the document's name."""
        with self.lock:
            row = self.db.execute("SELECT name FROM docs WHERE id = ?", (did,)).fetchone()
            if not row:
                raise ValueError("Document not found")
            self.db.execute("UPDATE docs SET status = 'queued', error = NULL WHERE id = ?", (did,))
            self.db.commit()
        self.queue.put(did)
        return row[0]

    def doc_file(self, did: str):
        with self.lock:
            row = self.db.execute("SELECT path, name, collection FROM docs WHERE id = ?", (did,)).fetchone()
        if not row:
            raise ValueError("Document not found")
        path = self._locate(*row[:1], row[2], row[1])
        if not os.path.isfile(path):
            raise ValueError("Document not found")
        return path, row[1]

    # ---- indexing (one document at a time, in the background)
    def _worker(self):
        while True:
            did = self.queue.get()
            try:
                self._index(did)
            except Exception as e:  # e.g. a locked or full disk: this thread must go on to the next document
                print(f"Indexing document {did} failed:", e)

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
            for attempt in range(5):
                try:
                    # With a cancel event it waits its turn; without one a busy moment is an error at once.
                    pieces = document(name, data, cancel=threading.Event(), index=True)
                    break
                except WorkerBusy:
                    if attempt == 4:
                        raise
                    time.sleep(.1 * 2**attempt)
            del data
            if not pieces:
                raise FileError("No text found in this file")
            self.progress[did] = [0, len(pieces)]
            use_emb = self._embed_ready(wait=600)
            embs = []
            prior = {}
            if use_emb:
                with self.lock:
                    prior = dict(self.db.execute(
                        "SELECT c.text,c.emb FROM chunks c JOIN docs d ON d.id=c.doc_id "
                        "WHERE c.doc_id=? AND d.embed_model=? AND c.emb IS NOT NULL LIMIT 2048",
                        (did, self.embedder.name)))
            for i in range(0, len(pieces), 16):
                batch = pieces[i:i + 16]
                if use_emb:
                    fresh = list(dict.fromkeys(t for _, t in batch if t not in prior))
                    if fresh:
                        vecs = self.embedder.embed([self._prefix("doc") + t[:2000] for t in fresh])
                        for t, v in zip(fresh, vecs, strict=True):
                            prior[t] = np.asarray(v, dtype=np.float32).tobytes()
                    embs.extend(prior[t] for _, t in batch)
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
                self.db.execute("DELETE FROM chunks WHERE doc_id = ?", (did,))
                self.db.executemany(
                    "INSERT INTO chunks (doc_id, collection, page, text, emb) VALUES (?, ?, ?, ?, ?)",
                    [(did, coll, p, t, e) for (p, t), e in zip(pieces, embs)])
                self.db.execute("UPDATE docs SET status = 'ready', chunks = ?, embed_model = ? WHERE id = ?",
                                (len(pieces), self.embedder.name if use_emb else None, did))
                self.db.commit()
                self._invalidate(coll)
                for _, old_path in retired:
                    self._unlink(self._locate(old_path, coll, name))
            if not use_emb:
                self._incomplete.set()  # the engine may come back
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
                rows = self.db.execute("SELECT id, emb FROM chunks WHERE collection = ? AND emb IS NOT NULL",
                                       (coll,)).fetchall()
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
        ranks = {}  # chunk id -> fused score (reciprocal rank fusion)
        if self._embed_ready():
            try:
                q = np.asarray(self.embedder.embed([self._prefix("query") + query])[0], dtype=np.float32)
                q /= np.linalg.norm(q) + 1e-9
                scored = []
                for c in colls:
                    ids, mat = self._matrix(c)
                    if mat is not None and mat.shape[1] == q.shape[0]:
                        sims = mat @ q
                        top = _top_indices(sims)
                        scored += [(float(sims[i]), ids[i]) for i in top if sims[i] >= floor and sims[i] != 0]
                for rank, (_, cid) in enumerate(sorted(scored, reverse=True)[:20]):
                    ranks[cid] = ranks.get(cid, 0) + 1 / (60 + rank)
            except Exception as e:
                print("vector search failed:", e)
        words = [w for w in re.findall(r"\w+", normalize(query[:512])) if len(w) > 1][:24]
        # Common question words alone should not admit unrelated passages.
        if len(words) > 1:
            words = [w for w in words if w not in _QUESTION_WORDS] or words
        words = list(dict.fromkeys(words))[:12]
        if words:
            fts = " OR ".join(f'"{w}"' for w in words)
            marks = ",".join("?" * len(colls))
            with self.lock:
                rows = self.db.execute(
                    f"SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                    f"WHERE chunks_fts MATCH ? AND c.collection IN ({marks}) ORDER BY bm25(chunks_fts) LIMIT 20",
                    (fts, *colls)).fetchall()
            for rank, (cid,) in enumerate(rows):
                ranks[cid] = ranks.get(cid, 0) + 1 / (60 + rank)
        best = sorted(ranks, key=ranks.get, reverse=True)
        if not best:
            return []
        with self.lock:
            rows = self.db.execute(
                f"SELECT c.id, c.doc_id, d.name, c.collection, c.page, c.text FROM chunks c "
                f"JOIN docs d ON d.id = c.doc_id WHERE c.id IN ({','.join('?' * len(best))})", best).fetchall()
        rerank(query, words, rows, ranks)
        best.sort(key=ranks.get, reverse=True)
        by_id = {r[0]: r for r in rows}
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
            text = " ".join(by_id[cid][5].split())
            if any(text == prev or (len(text) >= 100 and text in prev) for prev in seen):
                continue
            seen.append(text)
            unique.append(cid)
            if len(unique) >= k:
                break
        return [{"doc_id": by_id[c][1], "name": by_id[c][2], "collection": by_id[c][3],
                 "page": by_id[c][4], "text": by_id[c][5], "score": round(ranks[c], 4)}
                for c in unique]


def docs_tool(collections: List[str]) -> dict:
    return {"type": "function", "function": {
        "name": "search_documents",
        "description": ("Search the user's own documents (knowledge base). Use it whenever the question "
                        "might be answered by their files: policies, manuals, notes, contracts, reports, "
                        "anything about their work or organization. Available collections: "
                        + ", ".join(collections) + "."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for, in a few words"},
            "collection": {"type": "string", "enum": collections,
                           "description": "Optional: search only this collection"}},
            "required": ["query"]}}}
