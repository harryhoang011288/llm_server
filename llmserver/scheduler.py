"""Scheduler: parallel reply slots and the waiting queue."""

import asyncio
import threading
from contextlib import aclosing, asynccontextmanager
from typing import List

from .backends import Backend
from .tool_loop import stream_with_tools


_END = object()
_BUFFER_SIZE = 64


class QueueFull(Exception):
    pass


class Scheduler:
    """Lets requests take turns on the model, with a cap on how many may wait."""

    def __init__(self, backend: Backend, max_queue: int, parallel: int = 1):
        self.backend = backend
        self.max_queue = max_queue
        self.waiting = 0
        self.active = 0
        self.served = 0
        self.parallel = max(1, parallel)
        self._turn = asyncio.Semaphore(self.parallel)  # how many replies run on the GPU at once

    def resize(self, parallel: int):
        """Changes how many replies run at once (only while idle)."""
        self.parallel = max(1, parallel)
        self._turn = asyncio.Semaphore(self.parallel)

    def check_capacity(self):
        if self._turn.locked() and self.waiting >= self.max_queue:
            raise QueueFull()

    async def stream(self, messages: List[dict], **opts):
        """Async generator of text pieces; waits for its turn first."""
        async with self.slot(), aclosing(self.generate(messages, opts)) as pieces:
            async for piece in pieces:
                yield piece

    @asynccontextmanager
    async def slot(self):
        """Admission and waiter registration run on one event loop without a yield."""
        self.check_capacity()
        self.waiting += 1
        try:
            await self._turn.acquire()
        finally:
            self.waiting -= 1
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
            self.served += 1
            self._turn.release()

    async def generate(self, messages, opts):
        """Runs the blocking backend in a thread and relays its output."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        cancel = threading.Event()

        tool_opts = {k: opts.pop(k, None) for k in ("web", "kb_collections", "server_tools", "client_tools",
                                                    "tool_choice", "parallel_tool_calls", "tool_ctx")}
        uses_tools = any(tool_opts[k] for k in ("web", "kb_collections", "server_tools", "client_tools"))

        # Reserve space before scheduling a callback, so pending callbacks are bounded too.
        space = threading.Semaphore(_BUFFER_SIZE)

        def send(item):
            space.acquire()
            if cancel.is_set():
                return False
            loop.call_soon_threadsafe(q.put_nowait, item)
            return True

        def worker():
            try:
                gen = (stream_with_tools(self.backend, messages, cancel, **tool_opts, **opts) if uses_tools
                       else self.backend.stream(messages, cancel, **opts))
                for piece in gen:
                    if not send(piece):
                        return
            except Exception as e:  # pass errors to the request
                send(e)
            finally:
                if not cancel.is_set():
                    send(_END)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        try:
            while True:
                item = await q.get()
                space.release()
                if item is _END:
                    break
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            cancel.set()  # client left or finished: stop generating
            space.release()  # wake a producer blocked by a full buffer
            await asyncio.to_thread(t.join)
