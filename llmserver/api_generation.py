"""Admission and disconnect handling shared by both generation APIs."""

import asyncio
import json
import os
import time
from functools import partial
from contextlib import aclosing

from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from .api_errors import AdmissionError, openai_error
from .backends import EngineError, IncompleteGeneration
from .chat_service import GenerationContext
from .generation import Generation, GenerationError
from .app_events import event_frame, sse
from .scheduler import QueueFull
from .quota import QuotaExceeded
from .stats import AccountingUnavailable
from .tool_contract import ToolProtocolError
from .workers import cancellable


def way_in(request, adapter):
    """How an account asks. Its page and each of its apps take turns with the others apart from each other."""
    key = getattr(request.state, "key_id", None)
    return f"key {key}" if key else "page" if adapter == "web" else "app"


async def prepare(deps, req, request, adapter, background=False, *, summary=False, continuation=False):
    # Only adapter code that built the summary or verified a previous generation
    # can grant an exception. Never infer one from headers or chat fields.
    expires = None
    milliseconds = request.headers.get("x-request-timeout-ms")
    if milliseconds is not None and not background:
        if (not 1 <= len(milliseconds) <= 8 or not milliseconds.isascii() or not milliseconds.isdecimal()
                or not 1 <= int(milliseconds) <= 86400000):
            raise HTTPException(400, "X-Request-Timeout-Ms must be between 1 and 86400000")
        expires = request.state.arrived + int(milliseconds) / 1000
    context = GenerationContext(
        adapter, request.state.scopes, summary, background,
        partial(deps.check_member, request), partial(deps.allowed_collections, request),
        partial(deps.server_tools_for, request), partial(deps.reserve, request),
        partial(deps.usage_recorder, request), way_in(request, adapter), expires,
        verified_continuation=continuation)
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
    if isinstance(exc, (IncompleteGeneration, ToolProtocolError)):
        return 502
    if isinstance(exc, EngineError) and (400 <= exc.status < 500 or any(x in str(exc) for x in REQUEST_FAULTS)):
        return 400  # the engine refused this request (bad image, too long for the context, a schema it can't use, ...)
    return 504 if isinstance(exc, TimeoutError) else 500


def generation_error_response(exc, error):
    # A later tool round can exhaust the budget after work has already run.
    headers = {"X-Should-Retry": "false"} if isinstance(exc, QuotaExceeded) else None
    return JSONResponse({"error": error}, status_code=generation_error_status(exc), headers=headers)


async def until_disconnect(receive, generate):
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
    value = await until_disconnect(request.receive, lambda: cancellable(fn, *args))
    if value is None:
        raise HTTPException(499, "Client disconnected")
    return value


def queue_busy(full: QueueFull):
    return AdmissionError(503, full.detail, full.code, retry_after=full.retry_after)


ALIVE_SECONDS = float(os.environ.get("LLM_ALIVE_SECONDS", 10))  # apps and proxies give up on a connection that stays silent, often after 60 seconds
READER_SECONDS = 300  # an app that takes no data for so long doesn't read any more


class GenerationResponse(StreamingResponse):
    """Reject overload before sending headers. Web clients can opt into queued SSE updates.
    `alive`: what an app gets every ten seconds while there is nothing else to send, a comment in SSE."""

    def __init__(self, generation: Generation, render, queue_updates=False, app_run_id=None,
                 alive=lambda: ": waiting\n\n", **kwargs):
        self.alive = alive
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
        started = ended = False
        last = time.monotonic()  # when something was sent

        async def forward(message):
            nonlocal started, ended, last
            if message["type"] == "http.response.start":
                if started:
                    return
                started = True
            ended = message["type"] == "http.response.body" and not message.get("more_body")
            await asyncio.wait_for(send(message), READER_SECONDS)
            last = time.monotonic()

        async def extra(text):
            if not started:
                await forward({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            if not ended:
                await forward({"type": "http.response.body", "body": text.encode(), "more_body": True})

        async def position(number):
            event = {"queue_position": number, **self.generation.scheduler.wait_for(number)}
            await extra(self.encode(dict(type="run.queued", **event)) if self.app_run_id
                        else "data: " + json.dumps(event, separators=(",", ":")) + "\n\n")

        async def signs_of_life():
            while not ended:
                silent = time.monotonic() - last
                if silent >= ALIVE_SECONDS:
                    await extra(self.alive())
                else:
                    await asyncio.sleep(ALIVE_SECONDS - silent)

        async def run():
            notify = position if self.queue_updates else None
            signs = asyncio.create_task(signs_of_life())
            try:
                async with self.generation.slot(notify), aclosing(self.pieces), aclosing(self.body_iterator):
                    await self.stream_response(forward)
            except asyncio.TimeoutError:
                pass  # its place at the model and in the line is free again
            finally:
                signs.cancel()
                await asyncio.gather(signs, return_exceptions=True)

        try:
            await until_disconnect(receive, run)
        except QueueFull as full:
            if started:  # Queue updates and keep-alives may already have sent HTTP 200.
                error = {"error": {"message": full.detail, "code": full.code}}
                if self.media_type != "text/event-stream":
                    text = json.dumps({"error": full.detail}) + "\n"
                elif self.app_run_id:
                    text = self.encode({**error, "type": "run.failed"}) + "data: [DONE]\n\n"
                else:
                    text = sse({"error": openai_error(503, full.detail, code=full.code)}) + "data: [DONE]\n\n"
                await send({"type": "http.response.body", "body": text.encode()})
            else:
                raise queue_busy(full)
        if self.background is not None:
            await self.background()


async def collect(request, generation: Generation, checker=None):
    """Collect a non-streaming response under the same admission rules."""
    async def run():
        return await generation.collect(checker)

    try:
        result = await until_disconnect(request.receive, run)
    except QueueFull as full:
        raise queue_busy(full)
    if result is None:
        raise HTTPException(status_code=499, detail="Client disconnected")
    return result
