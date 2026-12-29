"""Common request policy and plan construction. No protocol framing or HTTP streaming."""
import asyncio
import json
import os
from dataclasses import dataclass
from typing import List, Literal, Optional, Union

from typing import Callable
from pydantic import BaseModel, Field, field_validator, model_validator

from . import state as shared
from .admission import estimate_tokens
from .generation import Generation, GenerationError
from .plan_runtime import Strategies, task_type
from .plan_requirements import web_intent
from .plan_store import Checkpoint, PlanStore
from .planning import PlanOptions, choose_mode, request_text
from .quality import PROFILES, Sampling, apply_profile
from .scopes import check_features
from .sql_tool import SQL_MODE_TOOLS
from .tool_contract import check_choice
from .tools import ToolContext, typed_text
from .verification import AnswerCheck

SUMMARY_MAX_TOKENS = 900


class Message(BaseModel):
    model_config = {"extra": "allow"}  # e.g. tool_calls, tool_call_id
    role: str
    content: Optional[Union[str, List[dict]]] = None  # text, or parts with images

    @field_validator("content")
    @classmethod
    def readable(cls, content):
        if isinstance(content, list) and not all(isinstance(part.get("text", ""), str) for part in content):
            raise ValueError("the text of a part must be a string")
        return content


class ChatRequest(Sampling):
    verify_answers: bool = False
    quality_profile: Optional[str] = None
    kb_min_similarity: Optional[float] = Field(None, ge=-1, le=1, strict=True)
    messages: List[Message]
    model: Optional[str] = None
    max_tokens: Optional[int] = Field(None, ge=1)
    temperature: float = Field(0.7, ge=0, le=2, allow_inf_nan=False)
    top_p: float = Field(0.9, ge=0, le=1, allow_inf_nan=False)
    response_format: Optional[dict] = None  # {"type": "json_object"} or {"type": "json_schema", ...}: passed to the engine
    n: Optional[int] = None  # only 1 is supported; more is refused rather than silently ignored
    logprobs: Optional[bool] = None  # not supported; true is refused
    stream: bool = False
    planning_mode: Optional[Literal["on", "auto", "standard", "deep"]] = None
    plan_checkpoint: bool = False
    resume_plan: Optional[dict[str, str]] = None
    plan_seconds: Optional[int] = Field(None, ge=1, le=1800, strict=True)
    plan_tokens: Optional[int] = Field(None, ge=32, le=65536, strict=True)
    plan_continuations: Optional[int] = Field(None, ge=0, strict=True)
    queue_updates: bool = False  # optional web chat SSE extension
    chat_template_kwargs: Optional[dict] = None  # e.g. {"enable_thinking": true}
    web_search: bool = False  # let the model search the web (our extension)
    knowledge_base: Union[bool, List[str]] = False  # True = all collections, or a list of names
    tools: Optional[List[dict]] = None  # the app's own tools (OpenAI format): calls go back to the app
    tool_choice: Optional[Union[str, dict]] = None  # auto | none | required | {"type": "function", ...}
    parallel_tool_calls: Optional[bool] = None
    max_completion_tokens: Optional[int] = Field(None, ge=1)  # newer OpenAI name for max_tokens
    server_tools: Union[bool, List[str]] = False  # our extension: True = all the user may use, or names
    database_only: bool = False  # our extension: SQL mode, answers from the company's SQL Server tables alone (sql_tool.py)
    office_tools: bool = False  # web chat opts in, separate from external client tools
    office_file_ids: Optional[List[str]] = Field(None, max_length=20)
    timezone: Optional[str] = None  # our extension: the user's IANA time zone (for get_datetime)
    file_ids: Optional[List[str]] = None  # our extension: files kept by /v1/files/extract (keep=true)
                                          # that server tools may read (e.g. analyze_table)

    @model_validator(mode="before")
    @classmethod
    def server_managed_plans(cls, data):
        # Unknown extensions are normally ignored. An old client asking only for
        # a preview or requiring approval must never start a tool run instead.
        if not isinstance(data, dict):
            return data
        if (data.get("plan_preview", False) is not False or data.get("require_approval", False) is not False
                or data.get("approved_plan") is not None):
            raise ValueError("The server manages answer plans. Remove plan_preview, require_approval and approved_plan.")
        # Old pages and saved runs may still send a switch. Either value selects
        # the plan protocol on /v1. A disabled mode now means automatic depth.
        if ("task_plan" in data or "planning_mode" in data) and data.get("planning_mode") in (None, "off", "fast"):
            return {**data, "planning_mode": "on"}
        return data


ROLES = {"system", "developer", "user", "assistant", "tool", "function"}
RESPONSE_FORMATS = ("text", "json_object", "json_schema")


BAD_UNICODE = "The request contains invalid Unicode text (an unpaired surrogate)"


def json_problem(value) -> str | None:
    """Check that nested extras and schema values can travel as UTF-8 JSON to the engine."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except UnicodeEncodeError:
        return BAD_UNICODE
    except ValueError:
        return "The request contains a non-finite number"
    except RecursionError:
        return "The request is nested too deeply"
    return None


def check_request_shape(req: ChatRequest, msgs: List[dict]):
    """Refuse what the engine would fail on (as a 500) or silently ignore."""
    if problem := json_problem([msgs, req.model_dump(exclude={"messages"})]):
        raise GenerationError(status_code=400, detail=problem)
    if not msgs:
        raise GenerationError(status_code=400, detail="messages must not be empty")
    bad = sorted({str(m.get("role")) for m in msgs} - ROLES)
    if bad:
        raise GenerationError(status_code=400, detail=f"Unknown message role: {', '.join(bad)}")
    if not any(m["role"] == "user" for m in msgs):
        raise GenerationError(status_code=400, detail="messages need at least one user message")
    for i, message in enumerate(msgs):
        content = message.get("content")
        if message["role"] == "user" and content is None:
            raise GenerationError(400, f"messages[{i}].content is required for a user message")
        if isinstance(content, list):
            for j, part in enumerate(content):
                field = f"messages[{i}].content[{j}]"
                if part.get("type") == "text":
                    if not isinstance(part.get("text"), str):
                        raise GenerationError(400, f"{field}.text must be a string")
                elif part.get("type") == "image_url":
                    image = part.get("image_url")
                    if not isinstance(image, dict) or not isinstance(image.get("url"), str) or not image["url"]:
                        raise GenerationError(400, f"{field}.image_url.url must be a nonempty string")
                    if not image["url"].startswith("data:image/"):  # not a link or a file path
                        raise GenerationError(400, f"{field}.image_url.url must hold the picture itself (data:image/...;base64,...)")
                else:
                    raise GenerationError(400, f"{field}.type must be text or image_url")
        calls = message.get("tool_calls")
        if calls is not None:
            if not isinstance(calls, list):
                raise GenerationError(400, f"messages[{i}].tool_calls must be an array")
            for j, call in enumerate(calls):
                fn = call.get("function") if isinstance(call, dict) else None
                if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"].strip():
                    raise GenerationError(400, f"messages[{i}].tool_calls[{j}] needs a function name")
    if req.n not in (None, 1):
        raise GenerationError(status_code=400, detail="n > 1 is not supported: send one request per answer")
    if req.logprobs:
        raise GenerationError(status_code=400, detail="logprobs are not supported")
    rf = req.response_format
    if rf is not None and rf.get("type") not in RESPONSE_FORMATS:
        raise GenerationError(status_code=400, detail="response_format type must be text, json_object or json_schema")
    if rf and rf["type"] == "json_schema":
        wrapper = rf.get("json_schema")
        if not isinstance(wrapper, dict) or not isinstance(wrapper.get("schema"), dict):
            raise GenerationError(400, "response_format.json_schema.schema must be a JSON Schema object")


@dataclass
class Prepared:
    generation: Generation
    endpoint: str
    checker: Optional[AnswerCheck]
    mode: Optional[str]
    estimate: Optional[int]
    key: Optional[tuple]
    receipt: Optional[str]


@dataclass(frozen=True)
class GenerationContext:
    """Request-bound policy operations. The service never reads the transport."""
    adapter: str
    scopes: set | None
    summary: bool
    background: bool
    check_member: Callable
    allowed_collections: Callable
    server_tools_for: Callable
    reserve: Callable
    usage_recorder: Callable
    way_in: str  # the page, an app key or an app without one
    expires: float | None = None
    verified_continuation: bool = False


def workload_limit(workload, suffix):
    name = f"LLM_{workload.upper()}_{suffix}"
    limit = int(os.environ.get(name, "0"))
    if limit < 0:
        raise ValueError(f"{name} must be nonnegative")
    return limit


class GenerationService:
    def __init__(self, router, deps):
        self.router = router
        self.deps = deps
        self.strategies = Strategies()
        self.local_json = os.environ.get("LLM_LOCAL_JSON_PLANS", "1") == "1"
        self.plans = PlanStore(deps.usage_db.path)
        self.limits = {kind: (workload_limit(kind, "PROMPT_TOKENS"), workload_limit(kind, "MAX_TOKENS"))
                       for kind in ("summary", "background", "interactive")}

    async def prepare(self, req: ChatRequest, context: GenerationContext) -> Prepared:
        deps = self.deps
        # Apply the policy before routing. Even an old saved request with no
        # planning fields must stay off peers that accept plain text only.
        if context.adapter == "web" or req.plan_checkpoint:
            req.planning_mode = req.planning_mode or "on"
        if req.database_only:
            if req.tools or req.tool_choice not in (None, "auto", "required") or req.messages and req.messages[-1].role == "tool":
                raise GenerationError(400, "SQL mode requires server tools and does not accept client tools or their results.")
            req.web_search, req.knowledge_base, req.office_tools, req.server_tools = False, False, False, list(SQL_MODE_TOOLS)
        check_features(context.scopes, req)
        if req.quality_profile is not None and req.quality_profile not in PROFILES:
            raise GenerationError(status_code=400, detail="Unknown quality profile")
        ollama = context.adapter.startswith("ollama")
        summary = context.summary and context.adapter == "web"
        resume = req.resume_plan
        if resume is not None:
            if (not req.stream or not req.plan_checkpoint or req.tools or summary
                    or not req.messages or req.messages[-1].role != "user" or req.tool_choice not in (None, "auto", "none")
                    or set(resume) - {"id", "action"}
                    or len(resume.get("id", "")) != 32 or resume.get("action", "resume") != "resume"):
                raise GenerationError(400, "Invalid plan recovery request")
        msgs = [m.model_dump(exclude_none=True) for m in req.messages]
        check_request_shape(req, msgs)
        # A tool result's accounting category is independent of plan eligibility.
        last_role = msgs[-1]["role"]
        follow_up = last_role == "tool"
        user_turn = last_role == "user"
        continuation = context.verified_continuation and (context.adapter, last_role) in (
            ("web", "assistant"), ("responses", "tool"))
        planned = not (summary or continuation)
        kind = "extra" if summary or follow_up else "message"
        user, lim = await context.check_member(kind, msgs)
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
        router = self.router
        route = router.select(req, context.scopes, deps.has_images(msgs), local_only=ollama)
        backend = route.backend
        if route is router.local:
            # The chat page sends again by itself, and shows meanwhile that the model is loading.
            if context.expires is None:
                await deps.require_model(wait=context.adapter != "web")
            else:
                await deps.require_model(wait=context.adapter != "web", expires=context.expires)

        sampling = req.model_dump(include=set(Sampling.model_fields), exclude_none=True)
        if "temperature" in req.model_fields_set:
            sampling["temperature"] = req.temperature
        if req.quality_profile and not summary:
            apply_profile(msgs, req.quality_profile, backend.name,
                          (req.chat_template_kwargs or {}).get("enable_thinking"), sampling)
        sampling.setdefault("temperature", req.temperature)
        kb_colls = None
        if req.knowledge_base and shared.KB:
            names = await asyncio.to_thread(context.allowed_collections)
            kb_colls = names if req.knowledge_base is True else [c for c in req.knowledge_base if c in names]
        srv_tools = context.server_tools_for(req.server_tools)
        client_tools = deps.clean_client_tools(req.tools)
        if planned and web_intent(request_text(msgs)) == "excluded":
            req.web_search = False
            srv_tools = [t for t in srv_tools or () if t.requires != "web"]
        if req.database_only and not summary and not any(t.name == "query_database" for t in srv_tools):
            raise GenerationError(403, "SQL mode needs the SQL Server tables, but they aren't connected or this account may not ask them. "
                                       "Switch SQL off to go on.")
        verify = req.verify_answers and not (planned or summary or follow_up or client_tools)
        checker = AnswerCheck(msgs[-1].get("content") if msgs else None,
                              req.tool_choice != "none" and any(t.name == "calculator" and t.source == "built-in"
                                                               for t in srv_tools or [])) if verify else None
        if summary:
            req.tool_choice = None
        try:
            check_choice(req.tool_choice, client_tools, bool(srv_tools or kb_colls or req.web_search))
        except ValueError as exc:
            raise GenerationError(status_code=400, detail=str(exc)) from exc
        files = await asyncio.to_thread(deps.attached_files, user, req.file_ids) if req.file_ids else []
        opts = dict(template_kwargs=req.chat_template_kwargs, web=req.web_search, kb_collections=kb_colls or None,
                    max_tokens=req.max_tokens or req.max_completion_tokens or deps.default_max_tokens,
                    **sampling, top_p=req.top_p, kb_min_similarity=req.kb_min_similarity,
                    server_tools=srv_tools or None, client_tools=client_tools,
                    tool_choice=req.tool_choice, parallel_tool_calls=req.parallel_tool_calls,
                    **({"response_format": req.response_format}
                       if req.response_format and req.response_format.get("type") != "text" else {}),
                    tool_ctx=ToolContext(user, req.timezone, deps.user_text(msgs), files, typed_text(msgs), req.database_only))
        if (req.office_tools and req.server_tools is True and shared.TOOLS and shared.FILES
                and not client_tools and not summary and req.tool_choice in (None, "auto")
                and msgs and msgs[-1]["role"] == "user" and (not lim or lim.get("uploads"))):
            from .office_chat import OfficeChat
            from .office_intent import action_text, allow_writers
            from .office_route import local_scope
            from .tool_routing import _latest
            prompt = _latest(msgs)
            ids = req.office_file_ids if req.office_file_ids is not None else (req.file_ids or [])[-20:]
            from .office_excel_followup import metric
            if (action_text(prompt) or len(msgs) > 1 and metric(prompt)) and (office := await asyncio.to_thread(
                    OfficeChat.for_request, user, msgs, ids, req.web_search, srv_tools or (), files)):
                opts["office"] = office
            if not allow_writers(prompt):
                # Do not tempt the model with make_file when nobody asked for a file.
                opts["server_tools"] = [t for t in srv_tools or () if not t.office_file] or None
                opts["withheld_tools"] = [t for t in srv_tools or () if t.office_file]
            if ids and local_scope(prompt):
                # Keep questions about this chat's files off the web. Without a file, "Node.js" is only a name.
                opts["web"] = False
                opts["server_tools"] = [t for t in opts["server_tools"] or () if t.requires != "web"] or None
        endpoint = ("summary" if summary else "tool result" if follow_up
                    else context.adapter if ollama else "documents chat" if req.knowledge_base
                    else "web search chat" if req.web_search else "tools chat" if srv_tools else "chat")

        receipt = None
        # A native client may close the tool loop by omitting tools on its last request.
        # Never short-circuit an active agent that can still issue another call.
        if (follow_up and context.adapter == "openai" and not summary and shared.FILES
                and (context.scopes is None or "files:read" in context.scopes)
                and not (client_tools or srv_tools or kb_colls
                or req.web_search or req.planning_mode) and (not lim or lim.get("uploads"))):
            from .office_mcp import completed_write
            receipt = await asyncio.to_thread(completed_write, msgs, shared.FILES, user["id"])
        mode = estimate = key = None
        if planned:
            # Native function calls and structured output have a caller-owned
            # contract. Keep labels and checks local for those requests, and
            # never send planning or review prompts to an explicit text peer.
            native = req.planning_mode is None
            # A stateless transcript cannot establish that we generated the
            # assistant text or tool call. Plan and check the original question
            # locally, preserving the writer's prefill or function protocol.
            local_review = bool(not user_turn or client_tools or route is not router.local
                                or native and "response_format" in opts)
            depth = "standard" if local_review else req.planning_mode
            adaptive = depth not in ("standard", "deep")
            mode = choose_mode(msgs, "auto" if adaptive else depth, bool(files), resuming=resume is not None)
            simple = mode == "fast"
            if simple:
                mode = "standard"
            key = (str(user["id"]), backend.name, task_type(request_text(msgs)))
            mode, estimate, scores = self.strategies.recommend(key, mode, adaptive and resume is None)
            checkpoint = None
            if user_turn and req.plan_checkpoint and not client_tools and req.tool_choice in (None, "auto", "none"):
                # Include ordered, account-validated Office inputs. A changed merge order or
                # an expired attachment must invalidate recovery, even with the same prompt.
                scope = [msgs, [f["id"] for f in opts["office"].files]] if "office" in opts else msgs
                checkpoint = Checkpoint(self.plans, user["id"], scope, [f["id"] for f in files], kb_colls or [], resume)
            # Native OpenAI and Ollama requests stop at the output limit.
            # The plan extension allows automatic continuation across calls.
            continuations = req.plan_continuations
            if native and "plan_continuations" not in req.model_fields_set:
                continuations = 0
            opts["task_plan"] = PlanOptions(mode, auto=adaptive, checkpoint=checkpoint,
                                            local_simple=local_review or (simple and mode == "standard"),
                                            local_review=local_review, bind_office=not native,
                                            strategies=self.strategies, key=key, scores=scores,
                                            seconds=req.plan_seconds, tokens=req.plan_tokens,
                                            continuations=continuations,
                                            local_json=self.local_json,
                                            infer_json_object=route is router.local and req.response_format is None)
        workload = "summary" if summary else "background" if context.background else "interactive"
        prompt_limit, reply_limit = self.limits[workload]
        if prompt_limit and estimate_tokens(msgs, {**opts, "max_tokens": 0}) > prompt_limit:
            raise GenerationError(413, f"Estimated {workload} prompt exceeds {prompt_limit} tokens")
        if reply_limit:
            opts["max_tokens"] = min(opts["max_tokens"] or reply_limit, reply_limit)
        await context.reserve(backend, msgs, opts)
        if opts.get("quota"):
            opts["quota"].endpoint = endpoint
        record = context.usage_recorder(endpoint, msgs, backend.name)
        generation = Generation(route, msgs, opts, f"{user['id']} {context.way_in}", workload, record,
                                remote=context.scopes is None or "inference:remote" in context.scopes)
        if context.expires is not None:
            generation.ticket.expires = context.expires
        if receipt:
            await record({}, len(receipt))
        return Prepared(generation, endpoint, checker, mode, estimate, key, receipt)
