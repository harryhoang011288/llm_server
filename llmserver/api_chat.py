"""The OpenAI-compatible API: chat completions, models, embeddings."""

import asyncio
import json
import time
import uuid
from typing import List, Literal, Optional, Union

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import state as shared
from .backends import IncompleteGeneration
from .api_generation import GenerationResponse, collect, generation_error_status
from .plan_metrics import PlanMetrics, Sample
from .plan_runtime import Strategies, task_type
from .plan_roles import label_target
from .office_metrics import measure
from .plan_store import Checkpoint, PlanStore
from .planning import PlanOptions, approved_steps, choose_mode, plan_frame, request_text
from .quality import PROFILES, Sampling, apply_profile
from .tool_contract import ToolProtocolError, check_choice
from .tools import ToolContext
from .verification import AnswerCheck

SUMMARY_MAX_TOKENS = 900  # what the chat page asks for when it condenses a long chat (X-Purpose: summary)


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    backend, embedder, default_max_tokens = deps.backend, deps.embedder, deps.default_max_tokens
    allowed_collections, server_tools_for = deps.allowed_collections, deps.server_tools_for
    attached_files, user_text, clean_client_tools = deps.attached_files, deps.user_text, deps.clean_client_tools
    check_member, require_model = deps.check_member, deps.require_model
    usage_recorder, do_embed = deps.usage_recorder, deps.do_embed

    app.state.plan_metrics = PlanMetrics()
    strategies = Strategies()
    app.state.plans = plans = PlanStore(deps.usage_db.path)

    class Message(BaseModel):
        model_config = {"extra": "allow"}  # e.g. tool_calls, tool_call_id
        role: str
        content: Optional[Union[str, List[dict]]] = None  # text, or parts with images

    class ChatRequest(Sampling):
        verify_answers: bool = False
        quality_profile: Optional[str] = None
        kb_min_similarity: Optional[float] = Field(None, ge=-1, le=1, strict=True)
        messages: List[Message]
        model: Optional[str] = None
        max_tokens: Optional[int] = None
        temperature: float = 0.7
        top_p: float = 0.9
        stream: bool = False
        task_plan: bool = False  # separate web chat plan events
        planning_mode: Optional[Literal["auto", "fast", "standard", "deep"]] = None
        plan_preview: bool = False
        plan_checkpoint: bool = False
        plan_specialists: bool = False
        resume_plan: Optional[dict[str, str]] = None
        plan_seconds: Optional[int] = Field(None, ge=1, le=1800, strict=True)
        plan_tokens: Optional[int] = Field(None, ge=32, le=65536, strict=True)
        approved_plan: Optional[List[dict[str, str]]] = Field(None, min_length=1, max_length=8)
        queue_updates: bool = False  # optional web chat SSE extension
        chat_template_kwargs: Optional[dict] = None  # e.g. {"enable_thinking": true}
        web_search: bool = False  # let the model search the web (our extension)
        knowledge_base: Union[bool, List[str]] = False  # True = all collections, or a list of names
        tools: Optional[List[dict]] = None  # the app's own tools (OpenAI format): calls go back to the app
        tool_choice: Optional[Union[str, dict]] = None  # auto | none | required | {"type": "function", ...}
        parallel_tool_calls: Optional[bool] = None
        max_completion_tokens: Optional[int] = None  # newer OpenAI name for max_tokens
        server_tools: Union[bool, List[str]] = False  # our extension: True = all the user may use, or names
        office_tools: bool = False  # web chat opts in, separate from external client tools
        office_file_ids: Optional[List[str]] = Field(None, max_length=20)
        timezone: Optional[str] = None  # our extension: the user's IANA time zone (for get_datetime)
        file_ids: Optional[List[str]] = None  # our extension: files kept by /v1/files/extract (keep=true)
                                              # that server tools may read (e.g. analyze_table)

    @app.post("/v1/embeddings")
    async def embeddings(body: dict, request: Request):
        vecs, toks = await do_embed(body.get("input"), request, "embeddings")
        return {"object": "list", "model": embedder.name,
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": toks, "total_tokens": toks}}

    @app.get("/v1/models")
    def models():
        return {"object": "list",
                "data": [{"id": backend.name, "object": "model", "owned_by": "local"}]}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest, request: Request):
        started = time.perf_counter()
        if req.quality_profile is not None and req.quality_profile not in PROFILES:
            raise HTTPException(status_code=400, detail="Unknown quality profile")
        purpose = request.headers.get("x-purpose", "")
        follow_up = bool(req.messages) and req.messages[-1].role == "tool"  # an app's tool results
        summary = purpose == "summary"
        resume = req.resume_plan
        if resume is not None:
            if (req.approved_plan or req.plan_preview or not req.stream or not req.plan_checkpoint
                    or req.planning_mode not in ("standard", "deep") or set(resume) - {"id", "action", "step", "label"}
                    or len(resume.get("id", "")) != 32 or resume.get("action", "resume") not in ("resume", "retry", "edit", "cancel")):
                raise HTTPException(400, "Invalid plan recovery request")
            if resume.get("action") == "edit":
                label = resume.get("label", "").strip()
                if not label or len(label) > 120 or not label.isprintable() or "<" in label:
                    raise HTTPException(400, "Use a short, plain action label")
                resume["label"] = label
        review = req.plan_preview or req.approved_plan is not None or resume is not None
        if review and (not req.task_plan or req.planning_mode in (None, "fast") or req.tools or summary
                       or not req.messages or req.messages[-1].role != "user" or req.plan_preview == req.stream
                       or (req.plan_preview and req.approved_plan) or req.tool_choice not in (None, "auto", "none")):
            raise HTTPException(status_code=400, detail="Preview a plan separately, then stream the approved request")
        try:
            approved = approved_steps(req.approved_plan) if req.approved_plan else ()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        user, lim = await check_member(request, "extra" if summary or follow_up or req.plan_preview else "message",
                                 [m.model_dump() for m in req.messages])
        if summary:  # the chat page condensing a long chat: plain text in, plain summary out
            req.web_search, req.knowledge_base, req.server_tools, req.tools = False, False, False, None
            req.chat_template_kwargs = {**(req.chat_template_kwargs or {}), "enable_thinking": False}
            req.max_tokens = min(req.max_tokens or req.max_completion_tokens or SUMMARY_MAX_TOKENS, SUMMARY_MAX_TOKENS)
            req.max_completion_tokens = None
        if lim:  # what this member may use
            if not lim["web"]:
                req.web_search = False
            if not lim["thinking"]:
                req.chat_template_kwargs = {**(req.chat_template_kwargs or {}), "enable_thinking": False}
        require_model()

        msgs = [m.model_dump(exclude_none=True) for m in req.messages]
        sampling = req.model_dump(include=set(Sampling.model_fields), exclude_none=True)
        if "temperature" in req.model_fields_set:
            sampling["temperature"] = req.temperature
        if req.quality_profile and not summary:
            apply_profile(msgs, req.quality_profile, backend.name,
                          (req.chat_template_kwargs or {}).get("enable_thinking"), sampling)
        sampling.setdefault("temperature", req.temperature)
        kb_colls = None
        if req.knowledge_base and shared.KB:
            names = await asyncio.to_thread(allowed_collections, request)
            kb_colls = names if req.knowledge_base is True else [c for c in req.knowledge_base if c in names]
        srv_tools = server_tools_for(request, req.server_tools)
        client_tools = clean_client_tools(req.tools)
        verify = (req.verify_answers or review or (req.task_plan and req.planning_mode == "deep")) and not (
            summary or follow_up or client_tools)
        checker = AnswerCheck(msgs[-1].get("content") if msgs else None,
                              req.tool_choice != "none" and any(t.name == "calculator" and t.source == "built-in"
                                                               for t in srv_tools or [])) if verify else None
        if summary:
            req.tool_choice = None
        try:
            check_choice(req.tool_choice, client_tools, bool(srv_tools or kb_colls or req.web_search))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        files = await asyncio.to_thread(attached_files, user, req.file_ids) if req.file_ids else []
        opts = dict(template_kwargs=req.chat_template_kwargs, web=req.web_search, kb_collections=kb_colls or None,
                    max_tokens=req.max_tokens or req.max_completion_tokens or default_max_tokens,
                    **sampling, top_p=req.top_p, kb_min_similarity=req.kb_min_similarity,
                    server_tools=srv_tools or None, client_tools=client_tools,
                    tool_choice=req.tool_choice, parallel_tool_calls=req.parallel_tool_calls,
                    tool_ctx=ToolContext(user, req.timezone, user_text(msgs), files))
        if (req.office_tools and req.server_tools is True and shared.TOOLS and shared.FILES
                and not client_tools and not summary and req.tool_choice in (None, "auto")
                and msgs and msgs[-1]["role"] == "user" and (not lim or lim.get("uploads"))):
            from .office_chat import OfficeChat, local_scope
            from .tool_routing import _latest
            ids = req.office_file_ids if req.office_file_ids is not None else (req.file_ids or [])[-20:]
            office = await asyncio.to_thread(OfficeChat.for_request, user, msgs, ids, req.web_search)
            if local_scope(_latest(msgs)):
                # Also suppress ordinary web fallback when an Office operation is unavailable.
                opts["web"] = False
                opts["server_tools"] = [t for t in srv_tools or [] if t.requires != "web"] or None
            if office:
                opts["office"] = office
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        endpoint = ("plan preview" if req.plan_preview else "summary" if summary else "tool result" if follow_up
                    else "documents chat" if req.knowledge_base
                    else "web search chat" if req.web_search else "tools chat" if srv_tools else "chat")

        def openai_calls(calls, stream=False):
            out = []
            for i, c in enumerate(calls):
                fn = c.get("function") or {}
                x = {"id": c.get("id") or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                     "function": {"name": fn.get("name", ""), "arguments": fn.get("arguments") or "{}"}}
                out.append({"index": i, **x} if stream else x)
            return out

        record = usage_recorder(request, endpoint, msgs)

        def frame(**fields) -> str:
            """One server-sent event in OpenAI's chunk format."""
            return "data: " + json.dumps({"id": cid, "object": "chat.completion.chunk", "created": created,
                                          "model": backend.name, **fields}) + "\n\n"

        def chunk(delta, finish=None) -> str:
            return frame(choices=[{"index": 0, "delta": delta, "finish_reason": finish}])

        # A native client may close the tool loop by omitting tools on its last request.
        # Never short-circuit an active agent that can still issue another call.
        if (follow_up and not summary and shared.FILES and not (client_tools or srv_tools or kb_colls
                or req.web_search or req.task_plan) and (not lim or lim.get("uploads"))):
            from .office_mcp import completed_write
            receipt = await asyncio.to_thread(completed_write, msgs, shared.FILES, user["id"])
            if receipt:
                await record({}, len(receipt))
                message = {"role": "assistant", "content": receipt}
                if req.stream:
                    return StreamingResponse(iter([chunk(message), chunk({}, "stop"), "data: [DONE]\n\n"]),
                                             media_type="text/event-stream",
                                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
                return {"id": cid, "object": "chat.completion", "created": created, "model": backend.name,
                        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                        "usage": None, "tokens_per_second": None}

        mode = estimate = key = None
        if ((req.stream or req.plan_preview) and req.task_plan and not summary and not client_tools
                and msgs and msgs[-1]["role"] == "user"):
            if req.planning_mode:
                mode = choose_mode(msgs, req.planning_mode, bool(files), review)
                if (req.plan_specialists and req.planning_mode == "auto" and mode == "fast"
                        and label_target(request_text(msgs)) is not None):
                    mode = "standard"
                key = (str(user["id"]), backend.name, task_type(request_text(msgs)))
                mode, estimate, scores = strategies.recommend(key, mode, req.planning_mode == "auto" and not review)
                if mode != "fast":
                    checkpoint = None
                    if req.plan_checkpoint and not req.plan_preview and req.tool_choice in (None, "auto", "none"):
                        # Include ordered, account-validated Office inputs. A changed merge order or
                        # an expired attachment must invalidate recovery, even with the same prompt.
                        scope = [msgs, [f["id"] for f in opts["office"].files]] if "office" in opts else msgs
                        checkpoint = Checkpoint(plans, user["id"], scope, [f["id"] for f in files], kb_colls or [], resume)
                    opts["task_plan"] = PlanOptions(mode, req.plan_preview, approved, verify or mode == "deep",
                                                    auto=req.planning_mode == "auto", checkpoint=checkpoint,
                                                    strategies=strategies, key=key, scores=scores,
                                                    seconds=req.plan_seconds, tokens=req.plan_tokens,
                                                    specialists=req.plan_specialists)
                    checker = None  # Worker checks the draft against the actual tool outcomes.
            else:
                opts["task_plan"] = True
        if req.plan_preview:
            # Return the slot to the queue while the user reviews. Never run an answer or a tool here.
            preview_stats, preview = {}, None
            try:
                for piece in await collect(request, deps.state["sched"], msgs, opts):
                    if isinstance(piece, dict) and "plan" in piece:
                        preview = {**plan_frame(piece["plan"]), "available": piece["available"],
                                   "steps": piece["steps"], "mode": mode}
                    elif isinstance(piece, dict) and "usage" in piece:
                        preview_stats = piece
            except HTTPException:
                raise  # queue rejection or disconnect before a result
            except Exception as exc:
                await record(preview_stats, 0, False)
                if isinstance(exc, IncompleteGeneration):
                    raise HTTPException(502, str(exc)) from exc
                raise
            await record(preview_stats, 0, bool(preview))
            if not preview:
                raise HTTPException(status_code=503, detail="Plan preview unavailable")
            return {**preview, "usage": preview_stats.get("usage")}

        if req.stream:
            async def events(pieces):
                sample = Sample(started) if mode else None
                actions = []
                stats, n_chars, ok = {}, 0, False
                try:
                    yield chunk({"role": "assistant"})
                    if mode:
                        yield frame(choices=[], planning_mode=mode, estimate_ms=estimate)
                    async for piece in pieces:
                        if sample:
                            sample.observe(piece)
                        if checker:
                            checker.add(piece)
                        if isinstance(piece, dict):
                            if "plan" in piece:
                                yield frame(choices=[], **{**piece, **plan_frame(piece["plan"])})
                            elif "assessment" in piece:
                                yield frame(choices=[], verification=piece["assessment"]["notes"], **piece)
                            elif "stage" in piece:
                                yield frame(choices=[], **piece)
                            elif "search" in piece:  # tell the client what's being searched
                                event = piece["search"]
                                if sample and event.get("status") != "searching" and not event.get("reused"):
                                    name = {"web": "web_search", "docs": "search_documents"}.get(event["kind"])
                                    if name:
                                        actions.append((name, event.get("outcome") == "done", event.get("elapsed_ms", 0)))
                                yield frame(choices=[], search=event)
                            elif "tool_calls" in piece:  # calls to the app's own tools
                                yield chunk({"tool_calls": openai_calls(piece["tool_calls"], True)})
                            else:
                                stats = piece
                            continue
                        n_chars += len(piece)
                        yield chunk({"content": piece})
                    if checker:
                        notes = checker.report()
                        if sample:
                            sample.observe({"verification": notes})
                        yield frame(choices=[], verification=notes)
                    ok = True
                    yield chunk({}, stats.get("finish_reason", "stop"))
                    if stats:  # OpenAI-style usage chunk (+ our speed figure)
                        yield frame(choices=[], usage=stats.get("usage"),
                                    tokens_per_second=stats.get("tokens_per_second"))
                except Exception as e:
                    ok = False
                    yield f"data: {json.dumps({'error': {'message': str(e)}})}\n\n"
                finally:
                    if sample:
                        if ok and sample.checked and not sample.waiting and stats.get("finish_reason", "stop") == "stop":
                            strategies.remember(key, mode, not sample.incomplete and not sample.escalated,
                                                round(1000 * (time.perf_counter() - started)), actions)
                        app.state.plan_metrics.record(req.planning_mode, sample,
                                                      ok and stats.get("finish_reason", "stop") == "stop")
                    with measure("usage_commit"):
                        await record(stats, n_chars, ok)
                yield "data: [DONE]\n\n"
            return GenerationResponse(deps.state["sched"], msgs, opts, events, media_type="text/event-stream",
                                      queue_updates=req.queue_updates,
                                     headers={"Cache-Control": "no-cache",
                                              "X-Accel-Buffering": "no"})

        try:
            parts = await collect(request, deps.state["sched"], msgs, opts)
            text = "".join(p for p in parts if isinstance(p, str))
            stats = next((p for p in reversed(parts) if isinstance(p, dict)
                          and "search" not in p and "tool_calls" not in p), {})
            calls = next((p["tool_calls"] for p in parts if isinstance(p, dict) and "tool_calls" in p), None)
        except HTTPException:
            raise
        except Exception as e:
            await record({}, 0, False)
            if isinstance(e, ToolProtocolError):
                return JSONResponse(status_code=502, content={"error": {"type": "invalid_tool_call", "message": str(e)}})
            status = generation_error_status(e)
            return JSONResponse(status_code=status, content={"error": {"message": str(e)}})
        await record(stats, len(text))
        if checker:
            for part in parts:
                checker.add(part)
        message = {"role": "assistant", "content": text}
        made = [f for p in parts if isinstance(p, dict) and "search" in p for f in p["search"].get("files") or []]
        if calls:
            message = {"role": "assistant", "content": text if text.strip() else None,
                       "tool_calls": openai_calls(calls)}
        return {"id": cid, "object": "chat.completion", "created": created,
                "model": backend.name,
                "choices": [{"index": 0, "message": message,
                             "finish_reason": stats.get("finish_reason", "stop")}],
                "usage": stats.get("usage"),
                "tokens_per_second": stats.get("tokens_per_second"),
                **({"verification": checker.report()} if checker else {}),
                **({"files": made} if made else {})}

    return app
