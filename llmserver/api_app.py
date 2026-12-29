"""First-party conversation, model capability and background generation endpoints."""
import asyncio
from typing import List, Optional
from weakref import WeakValueDictionary

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from starlette.background import BackgroundTask

from .chat_service import ChatRequest, Message
from .conversations import memory_messages, transcript
from .plan_store import fingerprint
from .turns import user_message
from .api_generation import prepare_input


class AppRequest(ChatRequest):
    messages: Optional[List[Message]] = None
    conversation_id: Optional[str] = Field(None, min_length=1)
    revision: Optional[str] = None
    system: str = ""
    continuation: bool = False
    use_previews: bool = False


class TurnRequest(AppRequest):
    message: str
    expected_revision: Optional[str] = None
    attachment_ids: List[str] = Field(default_factory=list, max_length=20)
    background: bool = True


class SummaryRequest(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    revision: str
    use_previews: bool = False


def register(app, deps, complete):
    journal = app.state.runs.journal
    admissions = WeakValueDictionary()

    @app.get("/app/v1/models")
    def capabilities():
        return {"models": app.state.router.models()}

    @app.post("/app/v1/conversations/{cid}/summary")
    async def summarize(cid: str, body: SummaryRequest, request: Request):
        ctx = deps.backend.ctx or 4096
        messages, cut = await asyncio.to_thread(memory_messages, deps.auth.accounts, deps.user_of(request)["id"],
                                                cid, body.revision, ctx, body.use_previews)
        req = AppRequest(messages=messages, temperature=0.1, max_tokens=max(1, min(512, ctx // 6)))
        result = await complete(req, request, application=True, summary=True)
        if isinstance(result, dict):
            result["upto"] = cut
        return result

    async def admit(request, body, build):
        # Deduplicate before validating the old revision or reserving daily
        # credit, including when the first HTTP response is still in flight.
        key = request.headers.get("idempotency-key")
        if key is None:
            request.state.run_signature = None
            return await build()
        if not 1 <= len(key) <= 128:
            raise HTTPException(400, "Invalid idempotency key")
        owner = deps.user_of(request)["id"]
        signature = await asyncio.to_thread(fingerprint, body)
        async with admissions.setdefault((owner, key), asyncio.Lock()):
            prior = await asyncio.to_thread(journal.previous, owner, key, signature)
            if prior:
                return await asyncio.to_thread(journal.read, owner, prior)
            request.state.run_signature = signature
            return await build()

    @app.post("/app/v1/runs", status_code=202)
    async def start_run(req: AppRequest, request: Request):
        req.stream = True
        return await admit(request, req.model_dump(exclude_unset=True), lambda: submit(req, request, True))

    @app.post("/app/v1/conversations/{cid}/runs", status_code=202)
    async def new_turn(cid: str, req: TurnRequest, request: Request):
        if (req.messages is not None or req.continuation or req.resume_plan
                or req.conversation_id is not None or req.revision is not None or req.file_ids or req.office_file_ids):
            raise HTTPException(400, "Supply one new message, expected_revision and optional attachment_ids")

        async def build():
            request.state.foreground_turn = not req.background
            request.state.new_message = await prepare_input(
                request, user_message, deps, deps.user_of(request), req.message, req.attachment_ids)
            args = req.model_dump(exclude_unset=True, exclude={"message", "expected_revision", "attachment_ids", "background"})
            args.update(conversation_id=cid, revision=req.expected_revision, file_ids=req.attachment_ids, stream=True)
            return await submit(AppRequest.model_validate(args), request, True)

        info = await admit(request, [cid, req.model_dump(exclude_unset=True)], build)
        if req.background:
            return info
        runs = app.state.runs
        rid = info["run_id"]
        # Only the original synchronous response owns cancellation. Replaying
        # the same request after a lost acknowledgement is a read-only follower.
        stop = BackgroundTask(runs.stop, rid) if getattr(request.state, "background_run", False) else None
        return runs.stream(deps.user_of(request)["id"], rid, background=stop)

    @app.post("/app/v1/runs/{rid}/resume", status_code=202)
    @app.post("/app/v1/runs/{rid}/retry", status_code=202)
    async def recover(rid: str, request: Request, body: Optional[dict] = None):
        if body:
            raise HTTPException(400, "Run recovery uses the saved request and accepts no overrides")
        action = request.url.path.rsplit("/", 1)[-1]

        async def build():
            args = await asyncio.to_thread(journal.recovery, deps.user_of(request)["id"], rid, action)
            request.state.parent_run = rid
            try:
                req = AppRequest.model_validate(args)
            except ValidationError as exc:
                raise HTTPException(409, "This saved request is no longer supported. Start a new request.") from exc
            return await submit(req, request, True)

        # Keep the existing signature for idempotent retries across upgrades.
        return await admit(request, [rid, action, None], build)

    @app.post("/app/v1/chat/completions")
    async def web_chat(req: AppRequest, request: Request):
        return await submit(req, request, False)

    async def submit(req, request, durable):
        if durable:
            if req.tools or request.headers.get("x-purpose"):
                raise HTTPException(400, "Use only server tools for background runs")
            request.state.run_source = req.model_dump(exclude_unset=True)
        if req.conversation_id is not None:
            if req.messages is not None:
                raise HTTPException(400, "Supply either messages or a saved chat")
            history = await asyncio.to_thread(transcript, deps.auth.accounts, deps.user_of(request)["id"], req,
                                              deps.backend, deps.default_max_tokens, getattr(request.state, "new_message", None))
            try:
                req.messages = [Message.model_validate(m) for m in history]
            except ValidationError as exc:
                raise HTTPException(400, "Invalid saved chat") from exc
        if not req.messages:
            raise HTTPException(400, "A message or conversation is required")
        return await complete(req, request, application=True, durable=durable)
