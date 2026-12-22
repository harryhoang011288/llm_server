"""First-party conversation, model capability and background generation endpoints."""
import asyncio
from typing import List, Optional

from fastapi import HTTPException, Request
from pydantic import Field, ValidationError

from .chat_service import ChatRequest, Message
from .conversations import transcript
from .plan_store import fingerprint


class AppRequest(ChatRequest):
    messages: Optional[List[Message]] = None
    conversation_id: Optional[str] = None
    revision: Optional[str] = None
    system: str = ""
    continuation: bool = False
    notes: Optional[str] = None
    use_previews: bool = False
    table_tools: List[str] = Field(default_factory=list, max_length=64)


def register(app, deps, complete):
    @app.get("/app/v1/models")
    def capabilities():
        return {"models": app.state.router.models()}

    @app.post("/app/v1/runs", status_code=202)
    async def start_run(req: AppRequest, request: Request):
        if req.plan_preview or req.tools or request.headers.get("x-purpose"):
            raise HTTPException(400, "Preview separately and use only server tools for background runs")
        req.stream = True
        request.state.run_signature = None
        if key := request.headers.get("idempotency-key"):
            signature = await asyncio.to_thread(fingerprint, req.model_dump(exclude_unset=True))
            request.state.run_signature = signature
            prior = await asyncio.to_thread(app.state.runs.journal.previous, request.state.user["id"], key, signature)
            if prior:
                return await asyncio.to_thread(app.state.runs.journal.read, request.state.user["id"], prior)
        return await submit(req, request, durable=True)

    @app.post("/app/v1/chat/completions")
    async def web_chat(req: AppRequest, request: Request):
        return await submit(req, request, durable=False)

    async def submit(req, request, durable):
        if req.conversation_id is not None:
            if req.messages is not None:
                raise HTTPException(400, "Supply either messages or a saved chat")
            history = await asyncio.to_thread(transcript, deps.auth.accounts, deps.user_of(request)["id"], req,
                                              deps.backend.vision)
            try:
                req.messages = [Message.model_validate(m) for m in history]
            except ValidationError as exc:
                raise HTTPException(400, "Invalid saved chat") from exc
        if not req.messages:
            raise HTTPException(400, "A message or conversation is required")
        return await complete(req, request, application=True, durable=durable)
