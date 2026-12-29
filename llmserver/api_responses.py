"""OpenAI Responses with optional short-lived, credential-private history."""
import asyncio
import hashlib
import json
import re
import time
import uuid
from functools import partial
from typing import Annotated

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from .accounts import Auth
from .api_chat import completion_error
from .api_generation import GenerationResponse, collect, generation_error_response, generation_error_status, prepare
from .app_events import sse
from .chat_service import ChatRequest, json_problem
from .generation import Kind
from .ollama import ThinkSplitter
from .response_items import list_items, normalize_items, page_size
from .response_store import MAX_RECORD, ResponseStore, encode
from .response_tools import function_item, input_messages, tool_options


class ResponseRequest(BaseModel):
    # Silently dropping options like previous_response_id could change the answer.
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    input: str | list[dict]
    model: str | None = None
    instructions: str | None = None
    max_output_tokens: int | None = Field(None, ge=1)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    text: dict | None = None
    metadata: dict[str, str] | None = Field(None, max_length=16)
    store: bool | None = False
    previous_response_id: str | None = None
    background: bool | None = False
    stream: bool = False
    tools: list[dict] | None = Field(None, max_length=128)
    tool_choice: str | dict | None = None
    parallel_tool_calls: bool | None = None

    def turn(self, previous):
        if self.background:
            raise HTTPException(400, "Background mode is not supported for Responses")
        if problem := json_problem(vars(self)):
            raise HTTPException(400, problem)
        items = [{"role": "user", "content": self.input}] if isinstance(self.input, str) else self.input
        if not items:
            raise HTTPException(400, "Supply at least one new input item")
        history = previous.history() if previous else []
        # Validate pending function calls and their results as a single conversation.
        messages = input_messages(history + items, message)
        # Stored inputs were already balanced by input_messages. Only calls in
        # the server's own output can be pending here. A stateless call/output
        # pair, a new instruction or any other new item still needs a plan.
        continuation = (previous is not None and not self.instructions and not self.tools and not self.text
                        and all(item.get("type") == "function_call_output" for item in items))
        inputs = None
        if self.store:
            inputs = encode(history + normalize_items(items))
            if len(inputs) > MAX_RECORD:
                raise HTTPException(413, "Stored input exceeds 2 MiB. Shorten the history or use store=false.")
        # Instructions, tools and model selection apply only to this request.
        if self.instructions:
            messages.insert(0, {"role": "system", "content": self.instructions})
        chat = ChatRequest(model=self.model, messages=messages, max_tokens=self.max_output_tokens, stream=self.stream,
                           response_format=response_format(self.text),
                           **tool_options(self.tools, self.tool_choice, self.parallel_tool_calls),
                           **self.model_dump(include={"temperature", "top_p"}, exclude_none=True))
        return chat, inputs, continuation


def message(item):
    """Extract only text and role, including assistant items from a previous response."""
    role, content = item.get("role"), item.get("content")
    if (item.get("type", "message") != "message" or role not in ("user", "assistant", "system", "developer")
            or "tool_calls" in item or "tool_call_id" in item):
        raise HTTPException(400, "Expected a user, assistant, system or developer message in input")
    if isinstance(content, list) and content:
        types = ("input_text", "output_text") if role == "assistant" else ("input_text",)
        texts = []
        for part in content:
            if (not isinstance(part, dict) or not isinstance(part.get("text"), str)
                    or part.get("type") not in types):
                raise HTTPException(400, "Expected input_text, or output_text in an assistant message")
            texts.append(part["text"])
        content = "\n".join(texts)
    if not isinstance(content, str):
        raise HTTPException(400, "Message content must be text or a non-empty list of text parts")
    return {"role": role, "content": content}


def response_format(text):
    if not text:
        return None
    fmt = text.get("format")
    if set(text) != {"format"} or not isinstance(fmt, dict):
        raise HTTPException(400, "Only text.format is supported")
    kind = fmt.get("type")
    if kind in ("text", "json_object") and len(fmt) == 1:
        return fmt
    if (kind != "json_schema" or set(fmt) - {"type", "name", "schema", "strict", "description"}
            or not isinstance(fmt.get("name"), str) or not re.fullmatch(r"[\w-]{1,64}", fmt["name"], re.ASCII)
            or not isinstance(fmt.get("schema"), dict)
            or not isinstance(fmt.get("strict", False), bool)
            or not isinstance(fmt.get("description", ""), str)):
        raise HTTPException(400, "Use text, json_object or json_schema with a name and schema in text.format")
    return {"type": kind, "json_schema": {k: v for k, v in fmt.items() if k != "type"}}


def usage(stats):
    counts = stats.get("usage")
    if not counts:
        return None
    prompt, completion = counts.get("prompt_tokens", 0), counts.get("completion_tokens", 0)
    details = counts.get("prompt_tokens_details") or {}
    generated = counts.get("completion_tokens_details") or {}
    return {"input_tokens": prompt, "output_tokens": completion, "total_tokens": prompt + completion,
            "input_tokens_details": {"cached_tokens": details.get("cached_tokens", 0),
                                     "cache_write_tokens": details.get("cache_write_tokens", 0)},
            "output_tokens_details": {"reasoning_tokens": generated.get("reasoning_tokens", 0)}}


def text_part(text):
    return {"type": "output_text", "text": text, "annotations": [], "logprobs": []}


def output_message(mid, status, content):
    return {"id": mid, "type": "message", "role": "assistant", "status": status, "content": content}


def response_body(req, generation):
    return {"id": "resp_" + uuid.uuid4().hex, "object": "response", "created_at": int(time.time()),
            "model": generation.scheduler.backend.name, "store": bool(req.store), "background": False,
            "previous_response_id": req.previous_response_id,
            "instructions": req.instructions, "metadata": req.metadata or {},
            "max_output_tokens": req.max_output_tokens, "temperature": generation.options["temperature"],
            "top_p": generation.options["top_p"], "text": req.text or {"format": {"type": "text"}},
            "tools": req.tools or [], "tool_choice": req.tool_choice or "auto",
            "parallel_tool_calls": req.parallel_tool_calls is not False,
            "status": "in_progress", "error": None, "incomplete_details": None, "output": [], "usage": None}


def finish(body, mid, text, stats, calls, error=None):
    limited = stats.get("finish_reason") == "length"
    status = "failed" if error else "incomplete" if limited else "completed"
    output = []
    if text or (not calls and not error):
        output.append(output_message(mid, "incomplete" if error else status, [text_part(text)]))
    if not error:
        output.extend(function_item(call) for call in calls)
    return {**body, "status": status, "output": output, "usage": usage(stats), "error": error,
            "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None}


async def stream_response(body, mid, pieces, *, save=None):
    """The SDK builds its snapshot from empty items, deltas and a final response."""
    sequence = 0

    def frame(kind, **payload):
        nonlocal sequence
        name = "response." + kind
        data = {"type": name, "sequence_number": sequence, **payload}
        sequence += 1
        return f"event: {name}\n" + sse(data)

    parts = []
    position = {"item_id": mid, "output_index": 0, "content_index": 0}

    def delta(text):
        if not parts:
            yield frame("output_item.added", output_index=0, item=output_message(mid, "in_progress", []))
            yield frame("content_part.added", **position, part=text_part(""))
        parts.append(text)
        if text:
            yield frame("output_text.delta", **position, delta=text, logprobs=[])

    yield frame("created", response=body)
    yield frame("in_progress", response=body)
    stats, calls, error = {}, [], None
    splitter = ThinkSplitter()
    try:
        async for item in pieces:
            if item.kind == Kind.TEXT:
                text = splitter.feed(item.data)[1]
                if text:
                    for event in delta(text):
                        yield event
            elif item.kind == Kind.STATS:
                stats = item.data
            elif item.kind == Kind.CALLS:
                calls.extend(item.data["tool_calls"])
    except Exception as exc:
        status = generation_error_status(exc)
        code = {400: "invalid_prompt", 429: "rate_limit_exceeded"}.get(status, "server_error")
        error = {"code": code, "message": str(exc)}
    tail = splitter.flush()[1]
    if tail or (not parts and not calls and not error):
        for event in delta(tail):
            yield event
    result = finish(body, mid, "".join(parts), stats, calls, error)
    if parts and not error:
        message = result["output"][0]
        part = message["content"][0]
        # The typed SDK parses JSON at output_text.done. Let it see the
        # incomplete response before it tries to parse a truncated document.
        if result["status"] == "completed" or body["text"]["format"]["type"] != "json_schema":
            yield frame("output_text.done", **position, text=part["text"], logprobs=[])
        yield frame("content_part.done", **position, part=part)
        yield frame("output_item.done", output_index=0, item=message)
    # Only expose complete calls after the shared tool loop validates the whole batch.
    for index, item in enumerate(result["output"]):
        if item["type"] == "function_call":
            yield frame("output_item.added", output_index=index, item={**item, "status": "in_progress", "arguments": ""})
            yield frame("function_call_arguments.delta", output_index=index, item_id=item["id"], delta=item["arguments"])
            yield frame("function_call_arguments.done", output_index=index, item_id=item["id"], arguments=item["arguments"])
            yield frame("output_item.done", output_index=index, item=item)
    if save:
        save(result)
    yield frame(result["status"], response=result)


def owner(request):
    # Manual key IDs may be missing or reused on rotation. Bind the record to
    # the authenticated credential as well, without keeping a plaintext key.
    state = request.state
    key = Auth.request_key(request) if state.via == "key" else None
    fingerprint = hashlib.sha256(key.encode()).digest() if key else None
    return state.user["id"], state.via, getattr(state, "key_id", None), fingerprint


def register(app, deps):
    store = app.state.responses = ResponseStore()

    def lookup(request, response_id, *, delete=False):
        entry = store.get(owner(request), response_id, delete=delete)
        if entry is None:
            raise HTTPException(404, "Response not found")
        return entry

    @app.get("/v1/responses/{response_id}")
    async def retrieve_response(response_id: str, request: Request, stream: bool = False):
        if stream or "starting_after" in request.query_params:
            raise HTTPException(400, "Stored responses are available as JSON only")
        return Response(lookup(request, response_id).response, media_type="application/json")

    @app.delete("/v1/responses/{response_id}", status_code=204)
    async def delete_response(response_id: str, request: Request):
        lookup(request, response_id, delete=True)
        return Response(status_code=204)

    @app.get("/v1/responses/{response_id}/input_items")
    async def input_items(response_id: str, request: Request, after: str | None = None, before: str | None = None,
                          order: str = "desc", limit: Annotated[int, BeforeValidator(page_size)] = 20):
        entry = lookup(request, response_id)
        items = await asyncio.to_thread(json.loads, entry.inputs)
        return list_items(items, after, before, order, limit)

    @app.post("/v1/responses")
    async def create_response(req: ResponseRequest, request: Request):
        write = store.writer(owner(request)) if req.store else None
        previous = lookup(request, req.previous_response_id) if req.previous_response_id is not None else None
        chat, inputs, continuation = await asyncio.to_thread(req.turn, previous)
        generation = (await prepare(deps, chat, request, "responses", continuation=continuation)).generation
        body = response_body(req, generation)
        mid = "msg_" + uuid.uuid4().hex
        save = partial(write, inputs=inputs) if write else None
        if req.stream:
            return GenerationResponse(generation, partial(stream_response, body, mid, save=save), media_type="text/event-stream",
                                      headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        try:
            result = await collect(request, generation)
        except HTTPException:
            raise
        except Exception as exc:
            return generation_error_response(exc, completion_error(exc, False))
        splitter = ThinkSplitter()
        text = splitter.feed(result.text)[1] + splitter.flush()[1]
        response = finish(body, mid, text, result.stats, result.calls)
        if save:
            save(response)
        return response
