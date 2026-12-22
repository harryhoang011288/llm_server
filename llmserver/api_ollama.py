"""The Ollama-compatible API."""

import hashlib
import json
import os
import re
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from pydantic import ValidationError
from .quality import Sampling
from .generation import Generation, Kind
from .api_generation import GenerationResponse, collect, generation_error_status
from .ollama import ollama_messages, ollama_time, ollama_tool_calls, ThinkSplitter


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    backend, embedder, default_max_tokens = deps.backend, deps.embedder, deps.default_max_tokens
    clean_client_tools, check_member, require_model = deps.clean_client_tools, deps.check_member, deps.require_model
    usage_recorder, do_embed = deps.usage_recorder, deps.do_embed

    # ---------------------------------------------------------- Ollama-compatible API
    def ollama_model_entry():
        size = 0
        try:
            size = os.path.getsize(getattr(getattr(backend, "args", None), "model", "") or "")
        except OSError:
            pass
        quant = re.search(r"(I?Q\d[\w]*|F16|BF16|F32)", backend.name, re.I)
        return {"name": backend.name, "model": backend.name, "modified_at": ollama_time(),
                "size": size, "digest": hashlib.sha256(backend.name.encode()).hexdigest(),
                "details": {"format": "gguf", "family": "", "families": None,
                            "parameter_size": "", "quantization_level": quant.group(1).upper() if quant else ""}}

    @app.get("/api/version")
    def ollama_version():
        return {"version": "0.9.0"}

    @app.get("/api/tags")
    def ollama_tags():
        return {"models": [ollama_model_entry()]}

    @app.get("/api/ps")
    def ollama_ps():
        return {"models": [dict(ollama_model_entry(), expires_at="2099-01-01T00:00:00Z", size_vram=0)]}

    async def json_body(request) -> dict:
        """Ollama clients often send JSON without a Content-Type header."""
        raw = await request.body()
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="Body must be JSON")
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        return data

    @app.post("/api/show")
    def ollama_show():
        e = ollama_model_entry()
        caps = ["completion", "tools"] + (["vision"] if getattr(backend, "vision", False) else [])
        return {"modelfile": "", "parameters": "", "template": "", "details": e["details"],
                "model_info": {"general.architecture": "llama", "llama.context_length": backend.ctx or 0},
                "capabilities": caps, "modified_at": e["modified_at"]}

    async def ollama_run(msgs, body, request, endpoint, make_chunk, make_final):
        require_model()
        follow_up = bool(msgs) and msgs[-1].get("role") == "tool"
        if follow_up:
            endpoint = "tool result"
        _, lim = await check_member(request, "extra" if follow_up else "message", body.get("messages") or [body])
        if lim and not lim["thinking"]:
            body["think"] = False
        o = body.get("options") or {}
        try:
            sampling = Sampling.model_validate(o).model_dump(exclude_none=True)
        except ValidationError:
            raise HTTPException(status_code=400, detail="Invalid sampling options")
        max_t = o.get("num_predict")
        opts = dict(max_tokens=max_t if isinstance(max_t, int) and max_t > 0 else default_max_tokens,
                    **sampling, temperature=o.get("temperature", 0.7), top_p=o.get("top_p", 0.9),
                    template_kwargs={"enable_thinking": bool(body.get("think"))} if "think" in body else None)
        if body.get("tools"):  # the app's own tools (/api/chat)
            opts["client_tools"] = clean_client_tools(body["tools"])
        if lim or getattr(getattr(request, "state", None), "key_limits", None):
            await deps.reserve(request, backend, msgs, opts)
        generation = Generation(deps.state["sched"], msgs, opts)
        record = usage_recorder(request, endpoint, msgs)
        t0, split = time.time(), ThinkSplitter()
        stream = body.get("stream", True)
        holder = {"stats": {}, "ok": False}

        async def gen(pieces):
            thinking, answer = [], []
            answer_chars = 0

            def render(th, an):
                nonlocal answer_chars
                answer_chars += len(an)
                if stream:
                    return json.dumps(make_chunk(th, an)) + "\n" if th or an else None
                if th:
                    thinking.append(th)
                if an:
                    answer.append(an)

            try:
                async for item in pieces:
                    piece = item.data
                    if item.kind != Kind.TEXT:
                        if item.kind == Kind.CALLS:
                            holder["tool_calls"] = ollama_tool_calls(piece["tool_calls"])
                            if stream:
                                c = make_chunk("", "")
                                if isinstance(c.get("message"), dict):
                                    c["message"]["tool_calls"] = holder["tool_calls"]
                                yield json.dumps(c) + "\n"
                        elif item.kind == Kind.STATS:
                            holder["stats"] = piece
                        continue
                    if line := render(*split.feed(piece)):
                        yield line
                if line := render(*split.flush()):
                    yield line
                if not stream:
                    holder.update(think="".join(thinking), text="".join(answer))
                holder["ok"] = True
            except Exception as e:
                holder["status"] = generation_error_status(e)
                error = {"error": str(e)}
                yield json.dumps(error) + "\n" if stream else error
                return
            finally:
                await record(holder["stats"], answer_chars, holder["ok"])
            st, ns = holder["stats"], int((time.time() - t0) * 1e9)
            u = st.get("usage") or {}
            final = {"done": True, "done_reason": "length" if st.get("finish_reason") == "length" else "stop",
                     "total_duration": ns, "load_duration": 0,
                     "prompt_eval_count": u.get("prompt_tokens", 0), "prompt_eval_duration": 0,
                     "eval_count": u.get("completion_tokens", 0), "eval_duration": ns}
            result = make_final(final, holder)
            yield json.dumps(result) + "\n" if stream else result

        if stream:
            return GenerationResponse(generation, gen, media_type="application/x-ndjson")
        [reply] = await collect(request, generation, gen)
        return JSONResponse(reply, status_code=holder.get("status", 200))

    @app.post("/api/chat")
    async def ollama_chat(request: Request):
        body = await json_body(request)
        msgs = ollama_messages(body.get("messages") or [])
        base = {"model": backend.name}

        def chunk(th, an):
            msg = {"role": "assistant", "content": an}
            if th:
                msg["thinking"] = th
            return dict(base, created_at=ollama_time(), message=msg, done=False)

        def final(f, h):
            msg = {"role": "assistant", "content": "" if body.get("stream", True) else h["text"]}
            if not body.get("stream", True) and h["think"]:
                msg["thinking"] = h["think"]
            if not body.get("stream", True) and h.get("tool_calls"):
                msg["tool_calls"] = h["tool_calls"]
            return dict(base, created_at=ollama_time(), message=msg, **f)
        return await ollama_run(msgs, body, request, "ollama chat", chunk, final)

    @app.post("/api/generate")
    async def ollama_generate(request: Request):
        body = await json_body(request)
        if not body.get("prompt") and not body.get("images"):
            return {"model": backend.name, "created_at": ollama_time(), "response": "", "done": True,
                    "done_reason": "load"}
        msgs = ([{"role": "system", "content": body["system"]}] if body.get("system") else []) + \
            ollama_messages([{"role": "user", "content": body.get("prompt", ""), "images": body.get("images")}])
        base = {"model": backend.name}

        def chunk(th, an):
            c = dict(base, created_at=ollama_time(), response=an, done=False)
            if th:
                c["thinking"] = th
            return c

        def final(f, h):
            r = dict(base, created_at=ollama_time(),
                     response="" if body.get("stream", True) else h["text"], **f)
            if not body.get("stream", True) and h["think"]:
                r["thinking"] = h["think"]
            return r
        return await ollama_run(msgs, body, request, "ollama generate", chunk, final)

    @app.post("/api/embed")
    async def ollama_embed(request: Request):
        body = await json_body(request)
        vecs, toks = await do_embed(body.get("input"), request, "ollama embed")
        return {"model": embedder.name, "embeddings": vecs, "prompt_eval_count": toks}

    @app.post("/api/embeddings")
    async def ollama_embeddings_legacy(request: Request):
        body = await json_body(request)
        prompt = body.get("prompt")
        if not isinstance(prompt, str):
            raise HTTPException(400, "'prompt' must be a string")
        vecs, _ = await do_embed(prompt, request, "ollama embed")
        return {"embedding": vecs[0]}
