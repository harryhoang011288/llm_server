"""Bound the calls a burst producer sends to one server, including open streams.

Share one PacedClient across the producer's asyncio workers. The caller owns
the httpx.AsyncClient, its base URL, authentication, and response handling.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import math
import time

import anyio


class LocalQueueFull(BufferError):
    """No HTTP request was sent."""


class PacedClient:
    def __init__(self, client, limit=8, max_pending=64, pending_bytes=64 << 20):
        if limit < 1 or max_pending < 0 or pending_bytes < 0:
            raise ValueError("Invalid concurrency or queue limits")
        self.client = client
        self._slots = asyncio.Semaphore(limit)
        self.max_pending, self.pending_bytes = max_pending, pending_bytes
        self.waiting = self.waiting_bytes = self.active = 0

    @asynccontextmanager
    async def stream(self, body, *, timeout=60, path="/v1/chat/completions", headers=None):
        """POST a JSON or streaming request. Consume the response inside the block.

        One deadline includes local waiting and delivery. Cancelling the task or
        leaving the block closes the HTTP response before releasing its place.
        """
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("A positive finite timeout is required")
        started = time.monotonic()
        content = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        size = len(content)
        queued = self._slots.locked()
        if queued:
            if self.waiting >= self.max_pending or self.waiting_bytes + size > self.pending_bytes:
                raise LocalQueueFull("Local submission queue full")
            self.waiting += 1
            self.waiting_bytes += size
        with anyio.fail_after(max(0, timeout - (time.monotonic() - started))):
            try:
                await self._slots.acquire()
            finally:
                if queued:
                    self.waiting -= 1
                    self.waiting_bytes -= size
            self.active += 1
            try:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError("Expired before submission")
                fields = {"Content-Type": "application/json", **(headers or {})}
                fields.setdefault("X-Request-Timeout-Ms", str(max(1, min(86400000, int(remaining * 1000)))))
                async with self.client.stream("POST", path, content=content, headers=fields, timeout=remaining) as response:
                    response.extensions["local_wait_seconds"] = timeout - remaining
                    yield response
            finally:
                self.active -= 1
                self._slots.release()
