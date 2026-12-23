"""EmbedHolder: the second llama-server instance for embeddings."""

import asyncio
from collections import deque
import hashlib
import os
import threading
import time
from typing import List

from .backends import EmbeddingInputError, LlamaServerBackend, WATCHDOG_BACKOFF, WATCHDOG_INTERVAL, WATCHDOG_MAX, WATCHDOG_WINDOW


class EmbedHolder:
    """A second, small llama-server that turns text into vectors (for RAG apps)."""

    def __init__(self, args):
        self.model = args.embed_model
        self.backend = None
        self.error = None
        self._closing = threading.Event()
        self.restarts = 0
        self.gave_up = False
        if self.model == "echo":           # fake vectors, for testing without a GPU
            self.backend = "echo"
        elif self.model and args.llama_server:
            threading.Thread(target=self._load, args=(args,), daemon=True).start()
            threading.Thread(target=self._watchdog, args=(args,), daemon=True).start()

    def _watchdog(self, args):
        recent = []
        while not self._closing.wait(WATCHDOG_INTERVAL):
            b = self.backend
            exited = isinstance(b, LlamaServerBackend) and b.proc.poll() is not None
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
            self.backend = LlamaServerBackend(
                args.llama_server, self.model, 2048, args.gpu_layers,
                "--embeddings -b 2048 -ub 2048", args.log_dir, chat=False,
                log_name="llama-server-embeddings.log", threads=getattr(args, "threads", 0),
                cache_ram_mb=0)  # no prompt reuse for embeddings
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
        return "ok" if self.backend else ("error" if self.error else "loading")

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
        if not self.backend:
            raise RuntimeError(self.error or ("Embedding model is still loading" if self.model
                                              else "No embedding model is set up"))
        return self.backend.embed(texts)

    def close(self):
        self._closing.set()
        if self.backend not in (None, "echo"):
            self.backend.close()


class EmbeddingBatcher:
    """Coalesce small API requests on the event loop, preserving request boundaries."""

    MAX_INPUTS = 16
    MAX_BYTES = 1536  # conservative headroom for the 2048-token embedding engine
    MAX_PENDING = 128
    MAX_REQUEST_BYTES = 8192
    MAX_INFLIGHT = 2
    TIMEOUT = 30  # seconds, including queue time

    def __init__(self, embedder, window_ms):
        self.embedder = embedder
        self.window = window_ms / 1000
        self.pending = deque()
        self.worker = None
        self.inflight = set()
        self.closed = False

    @classmethod
    def request_size(cls, texts):
        if len(texts) > cls.MAX_INPUTS:
            raise EmbeddingInputError(f"At most {cls.MAX_INPUTS} embedding inputs per request")
        size = 0
        for text in texts:
            if len(text) <= cls.MAX_REQUEST_BYTES - size:
                size += len(text.encode("utf-8"))
                if size <= cls.MAX_REQUEST_BYTES:
                    continue
            raise EmbeddingInputError(f"Embedding input exceeds {cls.MAX_REQUEST_BYTES} UTF-8 bytes")
        return size

    async def embed(self, texts):
        if self.closed:
            raise RuntimeError("Embedding service is stopping")
        size = self.request_size(texts)
        if not texts:
            return []
        loop = asyncio.get_running_loop()
        reply = loop.create_future()
        if len(self.pending) >= self.MAX_PENDING:
            raise RuntimeError("Embedding queue full, try again shortly")
        entry = (texts, size, reply, loop.time() + self.window)
        self.pending.append(entry)
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())
        try:
            return await asyncio.wait_for(reply, self.TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise RuntimeError("Embedding request timed out") from exc
        finally:
            if reply.cancelled() and entry in self.pending:
                self.pending.remove(entry)

    async def _drain(self):
        while self.pending:
            if len(self.inflight) >= self.MAX_INFLIGHT:
                await asyncio.wait(self.inflight, return_when=asyncio.FIRST_COMPLETED)
                continue
            texts, size, _, deadline = self.pending[0]
            if len(texts) < self.MAX_INPUTS and size < self.MAX_BYTES:
                delay = deadline - asyncio.get_running_loop().time()
                if delay > 0:
                    await asyncio.sleep(delay)
            group, count, total = [], 0, 0
            while self.pending:
                texts, size, reply, _ = self.pending[0]
                if reply.cancelled():
                    self.pending.popleft()
                    continue
                if group and (not self.window or count + len(texts) > self.MAX_INPUTS or total + size > self.MAX_BYTES):
                    break
                self.pending.popleft()
                group.append((texts, reply))
                count += len(texts)
                total += size
            if group:
                # A timed-out caller must not free a slot while its thread still runs.
                task = asyncio.create_task(self._dispatch(group))
                self.inflight.add(task)
                task.add_done_callback(self.inflight.discard)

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
        if self.inflight:
            await asyncio.gather(*self.inflight)
