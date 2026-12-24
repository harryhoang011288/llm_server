"""Admission and disconnect handling shared by both generation APIs."""

import asyncio
import time
from functools import partial
from contextlib import aclosing

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from .backends import EngineError, IncompleteGeneration
from .chat_service import GenerationContext
from .generation import Generation, GenerationError
from .app_events import event_frame, sse
from .scheduler import QueueFull
from .quota import QuotaExceeded
from .stats import AccountingUnavailable
from .workers import cancellable


async def prepare(deps, req, request, adapter, background=False):
    context = GenerationContext(
        adapter, request.state.scopes, request.headers.get("x-purpose") == "summary", background,
        partial(deps.check_member, request), partial(deps.allowed_collections, request),
        partial(deps.server_tools_for, request), partial(deps.reserve, request),
        partial(deps.usage_recorder, request))
    try:
        return await deps.generation.prepare(req, context)
    except GenerationError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


# The engine answers these with a 500, although the request is wrong and would fail again.
REQUEST_FAULTS = ("JSON schema", "Failed to parse messages", "Failed to parse tool call arguments")


def generation_error_status(exc):
    if isinstance(exc, AccountingUnavailable):
        return 503
    if isinstance(exc, QuotaExceeded):
        return 429
    if isinstance(exc, IncompleteGeneration):
        return 502
    if isinstance(exc, EngineError) and (400 <= exc.status < 500 or any(x in str(exc) for x in REQUEST_FAULTS)):
        return 400  # the engine refused this request (bad image, too long for the context, a schema it can't use, ...)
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


async def prepare_input(request, fn, *args):
    """Drop an unfinished document job when the client leaves before admission."""
    value = await _until_disconnect(request.receive, lambda: cancellable(fn, *args))
    if value is None:
        raise HTTPException(499, "Client disconnected")
    return value


class GenerationResponse(StreamingResponse):
    """Reject overload before sending headers. Web clients can opt into queued SSE updates."""

    def __init__(self, generation: Generation, render, queue_updates=False, app_run_id=None, **kwargs):
        self.app_run_id = app_run_id
        self.sequence = 0
        self.queue_updates = queue_updates
        self.generation = generation
        self.pieces = generation.events(time.monotonic())
        super().__init__(render(self.pieces), **kwargs)

    def encode(self, event):
        if self.app_run_id:
            self.sequence += 1
            event = event_frame(self.app_run_id, self.sequence, event)
        return sse(event)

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
            data = (self.encode(dict(type="run.queued", queue_position=number)) if self.app_run_id
                    else 'data: {"queue_position":%d}\n\n' % number)
            await send({"type": "http.response.body", "body": data.encode(), "more_body": True})

        async def run():
            notify = position if self.queue_updates else None
            async with self.generation.slot(notify), aclosing(self.pieces), aclosing(self.body_iterator):
                await self.stream_response(forward)

        try:
            await _until_disconnect(receive, run)
        except QueueFull:
            if started:  # the shutdown deadline expired while queued
                error = {"error": {"message": "Server shutting down"}}
                if self.app_run_id:
                    error["type"] = "run.failed"
                await send({"type": "http.response.body",
                            "body": (self.encode(error) + "data: [DONE]\n\n").encode()})
            else:
                busy = JSONResponse({"detail": "Server busy, try again shortly"}, status_code=503)
                await busy(scope, receive, send)
        if self.background is not None:
            await self.background()


async def collect(request, generation: Generation, checker=None):
    """Collect a non-streaming response under the same admission rules."""
    async def run():
        return await generation.collect(checker)

    try:
        result = await _until_disconnect(request.receive, run)
    except QueueFull:
        raise HTTPException(status_code=503, detail="Server busy, try again shortly")
    if result is None:
        raise HTTPException(status_code=499, detail="Client disconnected")
    return result
