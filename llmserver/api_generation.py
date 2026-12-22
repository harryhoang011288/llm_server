"""Admission and disconnect handling shared by both generation APIs."""

import asyncio
import time
from contextlib import aclosing

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from .backends import IncompleteGeneration
from .scheduler import QueueFull


def generation_error_status(exc):
    if isinstance(exc, IncompleteGeneration):
        return 502
    return 504 if isinstance(exc, TimeoutError) else 500


async def _until_disconnect(receive, generate):
    """Watch for disconnects even while waiting for a slot or the first token."""
    async def disconnected():
        # Both routes have already consumed the entire request body.
        while (await receive())["type"] != "http.disconnect":
            pass

    work = asyncio.create_task(generate())
    listener = asyncio.create_task(disconnected())
    try:
        await asyncio.wait((work, listener), return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return work.result()
        listener.result()  # propagate receive errors
        return None
    finally:
        for task in (work, listener):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, listener, return_exceptions=True)


class GenerationResponse(StreamingResponse):
    """Reject overload before sending headers. Web clients can opt into queued SSE updates."""

    def __init__(self, scheduler, messages, opts, render, queue_updates=False, **kwargs):
        self.queue_updates = queue_updates
        self.scheduler = scheduler
        self.pieces = scheduler.generate(messages, opts, time.monotonic())
        super().__init__(render(self.pieces), **kwargs)

    async def __call__(self, scope, receive, send):
        started = False

        async def forward(message):
            nonlocal started
            if message["type"] == "http.response.start":
                if started:
                    return
                started = True
            await send(message)

        async def position(number):
            if not started:
                await forward({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            data = 'data: {"queue_position":%d}\n\n' % number
            await send({"type": "http.response.body", "body": data.encode(), "more_body": True})

        async def run():
            notify = position if self.queue_updates else None
            async with self.scheduler.slot(notify), aclosing(self.pieces), aclosing(self.body_iterator):
                await self.stream_response(forward)

        try:
            await _until_disconnect(receive, run)
        except QueueFull:
            if started:  # the shutdown deadline expired while queued
                await send({"type": "http.response.body",
                            "body": b'data: {"error":{"message":"Server shutting down"}}\n\ndata: [DONE]\n\n'})
            else:
                busy = JSONResponse({"detail": "Server busy, try again shortly"}, status_code=503)
                await busy(scope, receive, send)
        if self.background is not None:
            await self.background()


async def collect(request, scheduler, messages, opts, render=None):
    """Collect a non-streaming response under the same admission rules."""
    async def run():
        queued_at = time.monotonic()
        async with scheduler.slot(), aclosing(scheduler.generate(messages, opts, queued_at)) as pieces:
            return [item async for item in (render(pieces) if render else pieces)]

    try:
        result = await _until_disconnect(request.receive, run)
    except QueueFull:
        raise HTTPException(status_code=503, detail="Server busy, try again shortly")
    if result is None:
        raise HTTPException(status_code=499, detail="Client disconnected")
    return result
