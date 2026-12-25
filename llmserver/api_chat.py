"""OpenAI compatibility and the shared completion response renderer."""
from contextlib import aclosing
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import api_app
from .api_generation import GenerationResponse, collect, generation_error_status, prepare
from .backends import ContextOverflow, IncompleteGeneration
from .chat_service import ChatRequest
from .generation import Kind
from .plan_metrics import PlanMetrics, Sample
from .planning import plan_frame
from .app_events import sse
from .tool_contract import ToolProtocolError


def error_of(exc):
    error = {"message": str(exc)}
    if isinstance(exc, ContextOverflow):  # OpenAI clients shorten the chat when they see this code
        error.update(type="invalid_request_error", code="context_length_exceeded")
    return error


def register(app, deps):
    service = deps.generation
    app.state.plan_metrics = PlanMetrics()
    app.state.plans = service.plans
    embedder, do_embed = deps.embedder, deps.do_embed

    @app.post("/v1/embeddings")
    async def embeddings(body: dict, request: Request):
        vecs, toks = await do_embed(body.get("input"), request, "embeddings")
        return JSONResponse({"object": "list", "model": embedder.name,
                             "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                             "usage": {"prompt_tokens": toks, "total_tokens": toks}})

    @app.get("/v1/models")
    def models():
        return {"object": "list",
                "data": [{"id": m["id"], "object": "model", "owned_by": m["location"]}
                         for m in app.state.router.models()]}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest, request: Request):
        return await complete(req, request)

    async def complete(req, request, application=False, durable=False):
        started = time.perf_counter()
        background = durable and not getattr(request.state, "foreground_turn", False)
        prepared = await prepare(deps, req, request, "web" if application else "openai", background)
        generation = prepared.generation
        backend = generation.scheduler.backend
        checker, receipt = prepared.checker, prepared.receipt
        mode, estimate, key = prepared.mode, prepared.estimate, prepared.key
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        def openai_calls(calls, stream=False):
            out = []
            for i, c in enumerate(calls):
                fn = c.get("function") or {}
                x = {"id": c.get("id") or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                     "function": {"name": fn.get("name", ""), "arguments": fn.get("arguments") or "{}"}}
                out.append({"index": i, **x} if stream else x)
            return out

        def frame(kind, **fields):
            if application:
                return {"type": kind, **fields}
            choices = []
            if kind in ("run.started", "text.delta", "tool.calls", "answer.finished"):
                finish = fields.pop("finish_reason", None)
                delta = {"content": fields["text"]} if "text" in fields else fields
                choices.append({"index": 0, "delta": delta, "finish_reason": finish})
                fields = {}
            return {"id": cid, "object": "chat.completion.chunk", "created": created,
                    "model": backend.name, "choices": choices, **fields}

        if receipt:
            message = {"role": "assistant", "content": receipt}
            if req.stream:
                return StreamingResponse(iter([sse(frame("text.delta", text=receipt)), sse(frame("answer.finished", finish_reason="stop")), "data: [DONE]\n\n"]),
                                         media_type="text/event-stream",
                                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return {"id": cid, "object": "chat.completion", "created": created, "model": backend.name,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": None, "tokens_per_second": None}

        if req.plan_preview:
            # Return the slot to the queue while the user reviews. Never run an answer or a tool here.
            try:
                result = await collect(request, generation)
            except IncompleteGeneration as exc:
                raise HTTPException(502, str(exc)) from exc
            if not result.plan:
                raise HTTPException(status_code=503, detail="Plan preview unavailable")
            plan = result.plan
            return {**plan_frame(plan["plan"]), "available": plan["available"], "steps": plan["steps"],
                    "mode": mode, "usage": result.stats.get("usage")}

        if req.stream:
            async def events(pieces):
                sample = Sample(started) if mode else None
                actions = []
                stats, ok = {}, False
                try:
                    yield frame("run.started", role="assistant")
                    if mode:
                        yield frame("plan.mode", planning_mode=mode, estimate_ms=estimate)
                    async for item in pieces:
                        piece = item.data
                        if item.kind == Kind.DRAFT:  # only the page shows drafts: apps get the checked answer
                            if application:
                                if sample:
                                    sample.observe(piece)
                                yield frame("text.draft", **piece)
                            continue
                        if sample:
                            sample.observe(piece)
                        if checker:
                            checker.add(piece)
                        if item.kind != Kind.TEXT:
                            if item.kind == Kind.PLAN:
                                yield frame("plan.updated", **{**piece, **plan_frame(piece["plan"])})
                            elif item.kind == Kind.CHECK:
                                yield frame("answer.checked", verification=piece["assessment"]["notes"], **piece)
                            elif item.kind == Kind.STAGE:
                                yield frame("run.stage", **piece)
                            elif item.kind == Kind.TOOL:  # tell the client what's being searched
                                event = piece["search"]
                                if sample and event.get("status") != "searching" and not event.get("reused"):
                                    name = {"web": "web_search", "docs": "search_documents"}.get(event["kind"])
                                    if name:
                                        actions.append((name, event.get("outcome") == "done", event.get("elapsed_ms", 0)))
                                kind = {"searching": "tool.started", "done": "tool.completed"}.get(event["status"], "tool.failed")
                                yield frame(kind, search=event)
                            elif item.kind == Kind.CALLS:  # calls to the app's own tools
                                yield frame("tool.calls", tool_calls=openai_calls(piece["tool_calls"], True))
                            else:
                                stats = piece
                            continue
                        yield frame("text.delta", text=piece)
                    if checker:
                        notes = checker.report()
                        if sample:
                            sample.observe({"verification": notes})
                        yield frame("answer.checked", verification=notes)
                    ok = True
                    yield frame("answer.finished", finish_reason=stats.get("finish_reason", "stop"))
                    if stats:  # OpenAI-style usage chunk (+ our speed figure)
                        yield frame("usage.updated", usage=stats.get("usage"),
                                    tokens_per_second=stats.get("tokens_per_second"))
                except Exception as e:
                    ok = False
                    yield {"error": error_of(e), **({"type": "run.failed"} if application else {})}
                finally:
                    if sample:
                        if ok and sample.checked and not sample.waiting and stats.get("finish_reason", "stop") == "stop":
                            service.strategies.remember(key, mode, not sample.incomplete and not sample.escalated,
                                                round(1000 * (time.perf_counter() - started)), actions)
                        app.state.plan_metrics.record(req.planning_mode, sample,
                                                      ok and stats.get("finish_reason", "stop") == "stop")

            if durable:
                return await app.state.runs.start(request, generation, events, request.state.run_signature)

            async def stream(pieces):
                async with aclosing(events(pieces)) as frames:
                    async for payload in frames:
                        yield response.encode(payload)
                yield "data: [DONE]\n\n"

            response = GenerationResponse(
                generation, stream, media_type="text/event-stream", app_run_id=cid if application else None,
                queue_updates=req.queue_updates, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return response

        try:
            result = await collect(request, generation, checker)
            text, stats, calls, made = result.text, result.stats, result.calls, result.files
        except HTTPException:
            raise
        except Exception as e:
            if isinstance(e, ToolProtocolError):
                return JSONResponse(status_code=502, content={"error": {"type": "invalid_tool_call", "message": str(e)}})
            status = generation_error_status(e)
            return JSONResponse(status_code=status, content={"error": error_of(e)})
        message = {"role": "assistant", "content": text}
        if calls:
            message = {"role": "assistant", "content": text if text.strip() else None,
                       "tool_calls": openai_calls(calls)}
        if application:
            return {"version": 1, "type": "answer.finished", "run_id": cid, "model": backend.name,
                    "text": text, "finish_reason": stats.get("finish_reason", "stop"),
                    "usage": stats.get("usage"), "tokens_per_second": stats.get("tokens_per_second"),
                    **({"tool_calls": message["tool_calls"]} if calls else {}),
                    **({"verification": checker.report()} if checker else {}), **({"files": made} if made else {})}
        return {"id": cid, "object": "chat.completion", "created": created,
                "model": backend.name,
                "choices": [{"index": 0, "message": message,
                             "finish_reason": stats.get("finish_reason", "stop")}],
                "usage": stats.get("usage"),
                "tokens_per_second": stats.get("tokens_per_second"),
                **({"verification": checker.report()} if checker else {}),
                **({"files": made} if made else {})}

    api_app.register(app, deps, complete)
    return app
