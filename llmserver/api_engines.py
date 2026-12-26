"""What the endpoints need from the engines: a model that has loaded, and embeddings."""
import asyncio
import time

from fastapi import HTTPException

from .api_errors import AdmissionError
from .api_generation import until_disconnect
from .backends import LOADING_WAIT, EmbeddingInputError
from .chat_service import json_problem
from .embeddings import EmbeddingBatcher


class Engines:
    def __init__(self, app, backend, embedder, batches, usage, max_queue):
        self.app, self.backend, self.embedder, self.batches = app, backend, embedder, batches
        self.usage, self.max_queue, self.waiting = usage, max_queue, 0

    async def while_loading(self, holder, expires=None):
        """An app's request that arrives while a model loads (after a start, an update or a model switch) waits
        for it, as in the queue for a busy one. The caller then checks whether the model works."""
        if getattr(holder, "status", "ok") != "loading" or self.waiting >= self.max_queue:
            return
        self.waiting += 1
        try:
            end = time.monotonic() + LOADING_WAIT
            if expires is not None:
                end = min(end, expires - 0.25)
            while holder.status == "loading" and time.monotonic() < end and not self.app.state.draining:
                await asyncio.sleep(min(0.1, end - time.monotonic()))
        finally:
            self.waiting -= 1

    async def require_model(self, wait: bool, expires=None):
        if wait:
            await self.while_loading(self.backend, expires)
        status = getattr(self.backend, "status", "ok")
        if status == "loading":
            raise AdmissionError(503, "Model is still loading, try again shortly", "model_loading", retry_after=1)
        if status != "ok":
            raise AdmissionError(503, f"Model failed to load: {self.backend.error}", "model_load_failed")

    async def do_embed(self, texts, request, endpoint: str):
        if isinstance(texts, str):
            texts = [texts]
        if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
            raise HTTPException(400, "'input' must be a string or a nonempty list of strings")
        if len(texts) > EmbeddingBatcher.MAX_TEXTS:
            raise HTTPException(400, f"At most {EmbeddingBatcher.MAX_TEXTS:,} texts per request")
        if problem := json_problem(texts):
            raise HTTPException(400, problem)
        if not self.embedder:
            raise HTTPException(status_code=501, detail="Embeddings are not enabled")
        await self.while_loading(self.embedder)
        await self.usage.enforce(request)
        toks = sum(len(t) // 4 + 1 for t in texts)
        await self.usage.reserve(request, cost=toks, endpoint=endpoint)
        t0 = time.time()
        try:
            vecs = await until_disconnect(request.receive, lambda: self.batches.embed(texts))
            if vecs is None:
                raise HTTPException(499, "Client disconnected")  # the rest of its texts isn't sent to the engine
        except BaseException as e:
            await self.usage.rec(request, self.embedder.name, endpoint, ok=False)
            if not isinstance(e, RuntimeError):
                raise
            status = 400 if isinstance(e, EmbeddingInputError) else 503
            raise HTTPException(status_code=status, detail=str(e)) from e
        await self.usage.rec(request, self.embedder.name, endpoint, toks, 0, int((time.time() - t0) * 1000))
        return vecs, toks
