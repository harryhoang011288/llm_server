"""EmbedHolder: the second llama-server instance for embeddings."""

import hashlib
import os
import threading
import time
from typing import List

from .backends import LlamaServerBackend, WATCHDOG_INTERVAL, WATCHDOG_MAX, WATCHDOG_WINDOW


class EmbedHolder:
    """A second, small llama-server that turns text into vectors (for RAG apps)."""

    def __init__(self, args):
        self.model = args.embed_model
        self.backend = None
        self.error = None
        self.restarts = 0
        if self.model == "echo":           # fake vectors, for testing without a GPU
            self.backend = "echo"
        elif self.model and args.llama_server:
            threading.Thread(target=self._load, args=(args,), daemon=True).start()
            threading.Thread(target=self._watchdog, args=(args,), daemon=True).start()

    def _watchdog(self, args):
        recent = []
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            b = self.backend
            if isinstance(b, LlamaServerBackend) and b.proc.poll() is not None:
                now = time.time()
                recent = [t for t in recent if now - t < WATCHDOG_WINDOW]
                if len(recent) >= WATCHDOG_MAX:
                    self.backend, self.error = None, "The embedding engine keeps crashing; see logs"
                    return
                recent.append(now)
                self.restarts += 1
                print("Watchdog: the embedding engine exited; restarting it")
                self.backend = None
                self._load(args)

    def _load(self, args):
        try:
            self.backend = LlamaServerBackend(
                args.llama_server, self.model, 2048, args.gpu_layers,
                "--embeddings -b 2048 -ub 2048", args.log_dir, chat=False,
                log_name="llama-server-embeddings.log", threads=getattr(args, "threads", 0),
                cache_ram_mb=0)  # no prompt reuse for embeddings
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
        if self.backend not in (None, "echo"):
            self.backend.close()
