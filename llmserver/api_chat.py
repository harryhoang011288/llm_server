"""OpenAI compatibility and the shared completion response renderer."""
from contextlib import aclosing
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import api_app
from .api_generation import GenerationResponse, collect, generation_error_status
from .backends import IncompleteGeneration
from .chat_service import ChatRequest, ChatService
from .generation import Kind
from .office_metrics import measure
from .plan_metrics import PlanMetrics, Sample
from .planning import plan_frame
from .runs import app_event
from .app_events import sse
from .tool_contract import ToolProtocolError


def register(app, deps):
    service = ChatService(app.state.router, deps)
    app.state.plan_metrics = PlanMetrics()
    app.state.plans = service.plans
    embedder, do_embed = deps.embedder, deps.do_embed

    @app.post("/v1/embeddings")
    async def embeddings(body: dict, request: Request):
        vecs, toks = await do_embed(body.get("input"), request, "embeddings")
        return {"object": "list", "model": embedder.name,
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": toks, "total_tokens": toks}}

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
        prepared = await service.prepare(req, request, application)
        generation = prepared.generation
        backend, msgs = generation.scheduler.backend, generation.messages
        checker, receipt = prepared.checker, prepared.receipt
        mode, estimate, key = prepared.mode, prepared.estimate, prepared.key
        record = deps.usage_recorder(request, prepared.endpoint, msgs, backend.name)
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

        def frame(**fields):
            if application:
                return app_event(fields)
            return {"id": cid, "object": "chat.completion.chunk", "created": created,
                    "model": backend.name, **fields}

        def chunk(delta, finish=None):
            return frame(choices=[{"index": 0, "delta": delta, "finish_reason": finish}])

        if receipt:
            await record({}, len(receipt))
            message = {"role": "assistant", "content": receipt}
            if req.stream:
                return StreamingResponse(iter([sse(chunk(message)), sse(chunk({}, "stop")), "data: [DONE]\n\n"]),
                                         media_type="text/event-stream",
                                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return {"id": cid, "object": "chat.completion", "created": created, "model": backend.name,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": None, "tokens_per_second": None}

        if req.plan_preview:
            # Return the slot to the queue while the user reviews. Never run an answer or a tool here.
            preview_stats, preview = {}, None
            try:
                for piece in await collect(request, generation):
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
                    async for item in pieces:
                        piece = item.data
                        if sample:
                            sample.observe(piece)
                        if checker:
                            checker.add(piece)
                        if item.kind != Kind.TEXT:
                            if item.kind == Kind.PLAN:
                                yield frame(choices=[], **{**piece, **plan_frame(piece["plan"])})
                            elif item.kind == Kind.CHECK:
                                yield frame(choices=[], verification=piece["assessment"]["notes"], **piece)
                            elif item.kind == Kind.STAGE:
                                yield frame(choices=[], **piece)
                            elif item.kind == Kind.TOOL:  # tell the client what's being searched
                                event = piece["search"]
                                if sample and event.get("status") != "searching" and not event.get("reused"):
                                    name = {"web": "web_search", "docs": "search_documents"}.get(event["kind"])
                                    if name:
                                        actions.append((name, event.get("outcome") == "done", event.get("elapsed_ms", 0)))
                                yield frame(choices=[], search=event)
                            elif item.kind == Kind.CALLS:  # calls to the app's own tools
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
                    yield {"error": {"message": str(e)}, **({"type": "run.failed"} if application else {})}
                finally:
                    if sample:
                        if ok and sample.checked and not sample.waiting and stats.get("finish_reason", "stop") == "stop":
                            service.strategies.remember(key, mode, not sample.incomplete and not sample.escalated,
                                                round(1000 * (time.perf_counter() - started)), actions)
                        app.state.plan_metrics.record(req.planning_mode, sample,
                                                      ok and stats.get("finish_reason", "stop") == "stop")
                    with measure("usage_commit"):
                        await record(stats, n_chars, ok)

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
            parts = await collect(request, generation)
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
