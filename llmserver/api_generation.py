"""Admission and disconnect handling shared by both generation APIs."""

import asyncio
from contextlib import aclosing

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from .scheduler import QueueFull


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
    """Acquire the slot before committing an HTTP 200, even under concurrent load."""

    def __init__(self, scheduler, messages, opts, render, **kwargs):
        self.scheduler = scheduler
        self.pieces = scheduler.generate(messages, opts)
        super().__init__(render(self.pieces), **kwargs)

    async def __call__(self, scope, receive, send):
        async def run():
            async with self.scheduler.slot(), aclosing(self.pieces), aclosing(self.body_iterator):
                await self.stream_response(send)

        try:
            await _until_disconnect(receive, run)
        except QueueFull:
            busy = JSONResponse({"detail": "Server busy, try again shortly"}, status_code=503)
            await busy(scope, receive, send)
        if self.background is not None:
            await self.background()


async def collect(request, scheduler, messages, opts, render=None):
    """Collect a non-streaming response under the same admission rules."""
    async def run():
        async with scheduler.slot(), aclosing(scheduler.generate(messages, opts)) as pieces:
            return [item async for item in (render(pieces) if render else pieces)]

    try:
        result = await _until_disconnect(request.receive, run)
    except QueueFull:
        raise HTTPException(status_code=503, detail="Server busy, try again shortly")
    if result is None:
        raise HTTPException(status_code=499, detail="Client disconnected")
    return result
