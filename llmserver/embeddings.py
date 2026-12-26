"""EmbedHolder: the second llama-server instance for embeddings."""

import asyncio
from collections import deque
import hashlib
import os
import threading
import time
from typing import List

from .backends import (EmbeddingInputError, LOADING_WAIT, LlamaServerBackend, WATCHDOG_BACKOFF, WATCHDOG_INTERVAL,
                       WATCHDOG_MAX, WATCHDOG_WINDOW, crashed, ends, next_check)


# What a model was trained to see in front of a question and of a document. Part of the file name -> (query, document).
_PREFIXES = {
    "nomic": ("search_query: ", "search_document: "),
    "e5": ("query: ", "passage: "),
    "embeddinggemma": ("task: search result | query: ", "title: none | text: "),
    "qwen3-embedding": ("Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:", ""),
}


def prefixes(model: str):
    """(before a query, before a document) for this embedding model; empty for one that needs none."""
    name = os.path.basename(model or "").lower()
    return next((p for part, p in _PREFIXES.items() if part in name), ("", ""))


class EmbedHolder:
    """A second, small llama-server that turns text into vectors (for RAG apps)."""

    def __init__(self, args, ready=None):
        self.model = args.embed_model
        self.backend = ready  # still loaded from before an update (takeover.py)
        self.error = None
        self._closing = threading.Event()
        self.restarts = 0
        self.gave_up = False
        # Seconds in which it finishes nothing before it counts as hanging. A CPU that also writes chat replies is slow.
        self.idle_timeout = 120 if getattr(args, "gpu_layers", -1) == 0 else 30
        if self.model == "echo":           # fake vectors, for testing without a GPU
            self.backend = "echo"
        elif self.model and args.llama_server:
            if not ready:
                threading.Thread(target=self._load, args=(args,), daemon=True).start()
            threading.Thread(target=self._watchdog, args=(args,), daemon=True).start()

    def _watchdog(self, args):
        recent = []
        while next_check(self._closing, self, WATCHDOG_INTERVAL):
            exited = crashed(self.backend)
            # A failed load is retried as well: often the GPU memory was only full for a moment.
            if exited or self.status == "error":
                now = time.time()
                recent = [t for t in recent if now - t < WATCHDOG_WINDOW]
                if len(recent) >= WATCHDOG_MAX:
                    self.backend, self.gave_up = None, True
                    self.error = "The embedding engine keeps failing; see logs. Last problem: " + (self.error or "it exited")
                    return
                delay = WATCHDOG_BACKOFF[min(len(recent), len(WATCHDOG_BACKOFF) - 1)]
                recent.append(now)
                self.restarts += 1
                print(f"Watchdog: the embedding engine {'exited' if exited else 'failed to load'}; "
                      f"restarting it in {delay:.0f} s")
                self.backend = None
                if self._closing.wait(delay):
                    return
                self.error = None
                self._load(args)

    def _load(self, args):
        try:
            if self._closing.is_set():
                return
            from . import takeover
            wish = takeover.wish("embed", args)
            backend = LlamaServerBackend(
                args.llama_server, self.model, 2048, args.gpu_layers,
                "--embeddings -b 2048 -ub 2048", args.log_dir, chat=False,
                log_name="llama-server-embeddings.log", threads=getattr(args, "threads", 0),
                cache_ram_mb=0)  # no prompt reuse for embeddings
            backend.wish = wish
            self.backend = backend
            if self._closing.is_set():
                self.close()
                return
            print("Embedding model ready:", os.path.basename(self.model))
        except Exception as e:
            self.error = str(e)
            print("Embedding model failed to load:", e)

    @property
    def status(self) -> str:
        if not self.model:
            return "off"
        b = self.backend
        if b and not crashed(b):
            return "ok"
        return "error" if self.error else "loading"  # a crashed engine is started again

    @property
    def name(self) -> str:
        return "echo-embed" if self.model == "echo" else os.path.basename(self.model or "")

    def embed(self, texts: List[str]) -> List[List[float]]:
        if self.backend == "echo":
            out = []
            for t in texts:
                h = hashlib.sha256(t.encode()).digest()
                v = [(b - 127.5) / 127.5 for b in h[:16]]
                n = sum(x * x for x in v) ** 0.5 or 1
                out.append([x / n for x in v])
            return out
        import httpx
        while True:
            b = self.backend
            if not b:
                raise RuntimeError(self.error or ("Embedding model is still loading" if self.model
                                                  else "No embedding model is set up"))
            try:
                return b.embed(texts)
            except httpx.ConnectError:  # it no longer listens, so it never got these texts
                if not ends(b, self) or self._closing.is_set():
                    raise
            except (httpx.NetworkError, httpx.RemoteProtocolError):     # cut off: see ModelHolder.stream
                ends(b, self, seconds=2)
                raise
            end = time.monotonic() + LOADING_WAIT
            while self.status == "loading" and time.monotonic() < end and not self._closing.is_set():
                time.sleep(0.1)

    def close(self):
        self._closing.set()
        if self.backend not in (None, "echo"):
            getattr(self.backend, "leave", self.backend.close)()


class EmbeddingBatcher:
    """The queue in front of the embedding engine. Small API requests are combined. A big one is worked through
    in pieces, one after another, so the others get their turn in between."""

    MAX_TEXTS = 2048    # per request, as at OpenAI
    MAX_INPUTS = 16     # texts per engine call
    MAX_BYTES = 1536    # of combined requests: conservative headroom for the 2048-token embedding engine
    PIECE_BYTES = 8192  # of a big request: about what the engine reads at once
    MAX_PENDING = 128
    AT_ONCE = 2         # engine calls, so one that hangs doesn't hold up the others

    def __init__(self, embedder, window_ms):
        self.embedder = embedder
        self.window = window_ms / 1000
        self.timeout = getattr(embedder, "idle_timeout", 30)
        self.pending = deque()
        self.running = set()
        self.moved = 0  # when the last engine call ended
        self.worker = None
        self.closed = False

    @classmethod
    def pieces(cls, texts):
        """The texts in groups for one engine call each, with their size. A longer text goes alone."""
        piece, size = [], 0
        for text in texts:
            n = len(text.encode("utf-8"))
            if piece and (len(piece) == cls.MAX_INPUTS or size + n > cls.PIECE_BYTES):
                yield piece, size
                piece, size = [], 0
            piece.append(text)
            size += n
        if piece:
            yield piece, size

    async def embed(self, texts):
        if len(self.pending) >= self.MAX_PENDING:
            raise RuntimeError("Embedding queue full, try again shortly")
        vectors = []
        for piece, size in self.pieces(texts):
            vectors += await self._queue(piece, size)  # each piece waits at the end of the queue again
        return vectors

    async def _queue(self, texts, size):
        if self.closed:
            raise RuntimeError("Embedding service is stopping")
        loop = asyncio.get_running_loop()
        start, reply = loop.time(), loop.create_future()
        entry = (texts, size, reply, start + self.window)
        self.pending.append(entry)
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())
        try:
            while not reply.done():
                # A long queue on a slow machine is fine while it moves. Only an engine that hangs ends the wait.
                left = max(start, self.moved) + self.timeout - loop.time()
                if left <= 0:
                    raise RuntimeError(f"The embedding engine has not finished anything for {self.timeout} seconds")
                await asyncio.wait([reply], timeout=left)
            return reply.result()
        finally:
            reply.cancel()
            if entry in self.pending:
                self.pending.remove(entry)

    async def _drain(self):
        while self.pending:
            if len(self.running) >= self.AT_ONCE:
                await asyncio.wait(self.running, return_when=asyncio.FIRST_COMPLETED)
                continue
            texts, size, _, deadline = self.pending[0]
            if len(texts) < self.MAX_INPUTS and size < self.MAX_BYTES:
                delay = deadline - asyncio.get_running_loop().time()
                if delay > 0:
                    await asyncio.sleep(delay)
            group, count, total = [], 0, 0
            while self.pending:
                texts, size, reply, _ = self.pending[0]
                if group and (not self.window or count + len(texts) > self.MAX_INPUTS or total + size > self.MAX_BYTES):
                    break
                self.pending.popleft()
                group.append((texts, reply))
                count += len(texts)
                total += size
            if group:
                # A caller that gives up doesn't free the place: the engine still works on its texts.
                task = asyncio.create_task(self._dispatch(group))
                self.running.add(task)
                task.add_done_callback(self._ended)

    def _ended(self, task):
        self.running.discard(task)
        self.moved = asyncio.get_running_loop().time()

    async def _dispatch(self, group):
        inputs = [text for texts, _ in group for text in texts]
        try:
            vectors = await asyncio.to_thread(self.embedder.embed, inputs)
            if len(vectors) != len(inputs):
                raise RuntimeError("Embedding result count mismatch")
        except Exception as exc:
            if isinstance(exc, EmbeddingInputError) and len(group) > 1:
                # Isolate rejected input without exposing another caller's error details.
                # Bisect at request boundaries so unaffected inputs stay batched.
                mid = len(group) // 2
                for half in (group[:mid], group[mid:]):
                    live = [entry for entry in half if not entry[1].done()]
                    if live:
                        await self._dispatch(live)
                return
            for _, reply in group:
                if not reply.done():
                    message = str(exc) if len(group) == 1 else "Embedding batch failed"
                    error = EmbeddingInputError if isinstance(exc, EmbeddingInputError) else RuntimeError
                    reply.set_exception(error(message))
            return
        offset = 0
        for texts, reply in group:
            end = offset + len(texts)
            if not reply.done():
                reply.set_result(vectors[offset:end])
            offset = end

    async def close(self):
        self.closed = True
        while self.pending:
            _, _, reply, _ = self.pending.popleft()
            if not reply.done():
                reply.set_exception(RuntimeError("Embedding service is stopping"))
        if self.worker:
            await self.worker
        if self.running:
            await asyncio.wait(self.running)
