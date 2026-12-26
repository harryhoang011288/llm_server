"""The Ollama-compatible API."""

import hashlib
import json
import os
import re
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from pydantic import StrictFloat, StrictInt, ValidationError
from .quality import Sampling
from .generation import Kind
from .chat_service import ChatRequest
from .api_generation import GenerationResponse, collect, generation_error_response, prepare
from .ollama import ollama_format, ollama_messages, ollama_time, ollama_tool_calls, ThinkSplitter


class OllamaOptions(Sampling):
    num_predict: StrictInt | None = None
    temperature: StrictFloat | None = None
    top_p: StrictFloat | None = None


def generation_request(body, messages):
    stream = body.get("stream")
    if stream is not None and not isinstance(stream, bool):
        raise HTTPException(400, "stream must be a boolean")
    try:
        options = body.get("options")
        sampling = OllamaOptions.model_validate({} if options is None else options).model_dump(exclude_none=True)
        max_t = sampling.pop("num_predict", 0)
        return ChatRequest(
            messages=ollama_messages(messages), model=body.get("model"), stream=True if stream is None else stream,
            max_tokens=max_t if max_t > 0 else None, **sampling,
            response_format=ollama_format(body.get("format")),
            chat_template_kwargs={"enable_thinking": bool(body["think"])} if body.get("think") is not None else None,
            tools=body.get("tools"))
    except ValidationError as exc:
        raise HTTPException(400, "Invalid sampling options or messages") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    backend, embedder, do_embed = deps.backend, deps.embedder, deps.do_embed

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
        except (ValueError, RecursionError):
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

    async def ollama_run(req, request, endpoint, make_chunk, make_final):
        generation = (await prepare(deps, req, request, endpoint)).generation
        t0, split = time.time(), ThinkSplitter()

        def finish(stats, **fields):
            ns = int((time.time() - t0) * 1e9)
            u = stats.get("usage") or {}
            final = {"done": True, "done_reason": "length" if stats.get("finish_reason") == "length" else "stop",
                     "total_duration": ns, "load_duration": 0,
                     "prompt_eval_count": u.get("prompt_tokens", 0), "prompt_eval_duration": 0,
                     "eval_count": u.get("completion_tokens", 0), "eval_duration": ns}
            return make_final(final, fields)

        async def gen(pieces):
            stats = {}
            try:
                async for item in pieces:
                    if item.kind == Kind.TEXT:
                        thinking, answer = split.feed(item.data)
                        if thinking or answer:
                            yield json.dumps(make_chunk(thinking, answer)) + "\n"
                    elif item.kind == Kind.CALLS:
                        chunk = make_chunk("", "")
                        if "message" in chunk:
                            chunk["message"]["tool_calls"] = ollama_tool_calls(item.data["tool_calls"])
                        yield json.dumps(chunk) + "\n"
                    elif item.kind == Kind.STATS:
                        stats = item.data
                thinking, answer = split.flush()
                if thinking or answer:
                    yield json.dumps(make_chunk(thinking, answer)) + "\n"
                yield json.dumps(finish(stats)) + "\n"
            except Exception as e:
                yield json.dumps({"error": str(e)}) + "\n"

        if req.stream:
            return GenerationResponse(generation, gen, media_type="application/x-ndjson",
                                      alive=lambda: json.dumps(make_chunk("", "")) + "\n")
        try:
            result = await collect(request, generation)
        except HTTPException:
            raise
        except Exception as exc:
            return generation_error_response(exc, str(exc))
        thinking, answer = split.feed(result.text)
        reason_tail, tail = split.flush()
        return finish(result.stats, think=thinking + reason_tail, text=answer + tail,
                      tool_calls=ollama_tool_calls(result.calls))

    def loaded(body, **reply):
        """The answer to a request without a question: apps load a model in advance this way. Here it always is."""
        if str(body.get("model", "")).startswith("remote/"):
            raise HTTPException(404, "Remote model unavailable")
        return {"model": backend.name, "created_at": ollama_time(), **reply, "done": True, "done_reason": "load"}

    @app.post("/api/chat")
    async def ollama_chat(request: Request):
        body = await json_body(request)
        if body.get("messages") in (None, []):
            return loaded(body, message={"role": "assistant", "content": ""})
        req = generation_request(body, body.get("messages"))
        base = {"model": backend.name}

        def chunk(th, an):
            msg = {"role": "assistant", "content": an}
            if th:
                msg["thinking"] = th
            return dict(base, created_at=ollama_time(), message=msg, done=False)

        def final(f, h):
            msg = {"role": "assistant", "content": h.get("text", "")}
            if h.get("think"):
                msg["thinking"] = h["think"]
            if h.get("tool_calls"):
                msg["tool_calls"] = h["tool_calls"]
            return dict(base, created_at=ollama_time(), message=msg, **f)
        return await ollama_run(req, request, "ollama chat", chunk, final)

    @app.post("/api/generate")
    async def ollama_generate(request: Request):
        body = await json_body(request)
        for key in ("prompt", "system"):
            if body.get(key) is not None and not isinstance(body[key], str):
                raise HTTPException(400, f"{key} must be a string")
        msgs = [{"role": "system", "content": body["system"]}] if body.get("system") else []
        msgs.append({"role": "user", "content": body.get("prompt"), "images": body.get("images")})
        req = generation_request(body, msgs)
        if not body.get("prompt") and not body.get("images"):
            return loaded(body, response="")
        base = {"model": backend.name}

        def chunk(th, an):
            c = dict(base, created_at=ollama_time(), response=an, done=False)
            if th:
                c["thinking"] = th
            return c

        def final(f, h):
            r = dict(base, created_at=ollama_time(), response=h.get("text", ""), **f)
            if h.get("think"):
                r["thinking"] = h["think"]
            return r
        return await ollama_run(req, request, "ollama generate", chunk, final)

    @app.post("/api/embed")
    async def ollama_embed(request: Request):
        body = await json_body(request)
        vecs, toks = await do_embed(body.get("input"), request, "ollama embed")
        return JSONResponse({"model": embedder.name, "embeddings": vecs, "prompt_eval_count": toks})

    @app.post("/api/embeddings")
    async def ollama_embeddings_legacy(request: Request):
        body = await json_body(request)
        prompt = body.get("prompt")
        if not isinstance(prompt, str):
            raise HTTPException(400, "'prompt' must be a string")
        vecs, _ = await do_embed(prompt, request, "ollama embed")
        return {"embedding": vecs[0]}
