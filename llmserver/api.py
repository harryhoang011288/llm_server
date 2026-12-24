"""build_app(): the FastAPI app, its access check (guard), the helpers the endpoints share, /health.

The endpoints live in api_<area>.py modules (accounts, kb, admin, ollama, files, chat); each has
register(app, deps), where deps holds the shared objects and helpers made here."""

import asyncio
import os
import time
from collections import Counter
from typing import TYPE_CHECKING, List, Optional
from weakref import WeakValueDictionary

from . import scopes, state as shared, workers
from .paths import HERE
from .releases import VERSION
from .accounts import Auth, EXTRAS_FREE, EXTRAS_PER_MESSAGE, MIN_PASSWORD
from .backends import LOADING_WAIT, Backend, EmbeddingInputError, stop_all_engines, text_only
from .chat_service import BAD_UNICODE, json_problem
from .embeddings import EmbedHolder, EmbeddingBatcher
from .models import ModelManager
from .monitoring import ResourceMonitor, prometheus
from .scheduler import Scheduler
from .runs import Runs
from .quota import Reservations
from .routing import Router
from .stats import AccountingUnavailable, Stats
from .tools import Tool

MAX_BODY = 64 * 1024 * 1024  # one request: fits a 40 MB chat or a 30 MB file
TIDY_SECONDS = 3600  # how often expired files are deleted


if TYPE_CHECKING:  # only named in a quoted type hint
    from .backups import Backups


def build_app(backend: Backend, api_key: Optional[str], max_queue: int,
              default_max_tokens: int, manager: Optional[ModelManager] = None,
              parallel: int = 1,
              auth: Optional[Auth] = None, port: int = 8000,
              stats: Optional[Stats] = None, embedder: Optional[EmbedHolder] = None,
              host: str = "127.0.0.1", cors: bool = True, public_url: Optional[str] = None,
              backups: Optional["Backups"] = None, embed_batch_ms: float = 4, adaptive_gpu: bool = False, peer=None):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse, RedirectResponse, Response
    from fastapi.staticfiles import StaticFiles

    from contextlib import asynccontextmanager, suppress
    from .api_generation import until_disconnect

    batches = EmbeddingBatcher(embedder, embed_batch_ms) if embedder else None

    async def recover_usage():
        while True:
            await asyncio.sleep(1)
            if usage_db.degraded:
                try:
                    await asyncio.to_thread(usage_db.flush)
                except AccountingUnavailable:
                    pass  # The retained batch still blocks new admissions.

    async def tidy():
        """Expired files leave the disk while the server runs, not only when it starts again."""
        while True:
            await asyncio.sleep(TIDY_SECONDS)
            if shared.FILES:
                with suppress(OSError):
                    await asyncio.to_thread(shared.FILES.purge)

    @asynccontextmanager
    async def lifespan(_app):
        poller = asyncio.create_task(monitor.poll()) if use_gpu else None
        writer, tidier = asyncio.create_task(recover_usage()), asyncio.create_task(tidy())
        worker = shared.OFFICE_WORKER
        try:
            if worker:
                await asyncio.to_thread(worker.start)
            yield
        finally:
            _app.state.draining = True
            workers.shutdown()
            await _app.state.runs.close()
            writer.cancel()
            tidier.cancel()
            await asyncio.gather(writer, tidier, return_exceptions=True)
            if usage_db.degraded:
                await asyncio.gather(asyncio.to_thread(usage_db.flush), return_exceptions=True)
            if poller:
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)
            # Uvicorn has drained accepted work or cancelled it at the deadline.
            # Stop engines first so a stuck embedding read cannot delay cleanup.
            closers = [obj.close for obj in (backend, embedder, worker) if hasattr(obj, "close")]
            await asyncio.gather(*(asyncio.to_thread(close) for close in closers))
            if batches:
                await batches.close()
            await asyncio.to_thread(stop_all_engines)
            await asyncio.to_thread(_app.state.plans.close)

    app = FastAPI(title="llm_server", version=VERSION, lifespan=lifespan)

    @app.exception_handler(AccountingUnavailable)
    @app.exception_handler(workers.WorkerBusy)
    async def worker_busy(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import request_validation_exception_handler

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        """FastAPI's own 422, but without echoing an input JSON can't hold (NaN, Infinity): that crashed into a 500."""
        try:
            return await request_validation_exception_handler(request, exc)
        except ValueError:
            errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
            return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(UnicodeEncodeError)
    async def invalid_text(request, exc):
        """Half an emoji in a name or an id: the database can't look it up or store it."""
        return JSONResponse({"detail": BAD_UNICODE}, status_code=400)

    app.state.draining = False
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    state = {"sched": Scheduler(backend, max_queue, parallel)}  # needs Python 3.10+

    args = getattr(backend, "args", None)
    use_gpu = bool(getattr(args, "llama_server", None) and args.model != "echo" and args.gpu_layers != 0)
    app.state.scheduler = state["sched"]
    app.state.router = Router(state["sched"], peer)
    monitor = ResourceMonitor(state["sched"], adaptive_gpu and use_gpu)

    auth = auth or Auth(None, api_key, None)


    ADMIN_PATHS = ("/api/monitor", "/metrics", "/api/models", "/api/downloads", "/api/hf/", "/api/settings", "/api/remote",
                   "/api/connect", "/api/keys", "/api/users", "/api/backups", "/api/tools/",
                   "/api/selfcheck")
    # What a user who must choose a new password can still reach.
    CHANGE_PATHS = ("/api/me", "/api/me/password", "/health")

    def limit_body(app):
        """Refuses larger requests while they arrive, before they fill the memory."""
        async def wrapped(scope, receive, send):
            # An admin adds many documents in one request; the form parser keeps files on disk.
            if scope["type"] != "http" or scope["path"] in ("/api/kb/upload", "/app/v1/kb/upload"):
                return await app(scope, receive, send)
            size = 0

            async def limited():
                nonlocal size
                message = await receive()
                size += len(message.get("body", b""))
                if size > MAX_BODY:
                    raise HTTPException(status_code=413, detail=f"Request too large (over {MAX_BODY >> 20} MB)")
                return message
            await app(scope, limited, send)
        return wrapped

    app.add_middleware(limit_body)  # before guard, so inside it: an error from outside it would become a 500

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.scope["path"]  # as routing sees it: request.url also holds what the visitor sent as Host
        # Both spellings go through the same admin, API-key and password checks.
        if path.startswith(("/app/v1/monitor", "/app/v1/settings", "/app/v1/users", "/app/v1/kb")):
            path = "/api/" + path.removeprefix("/app/v1/")
        if app.state.draining and request.method == "POST":
            return JSONResponse({"detail": "Server shutting down"}, status_code=503)
        if path in ("/login", "/logout", "/sw.js", "/manifest.webmanifest") or path.startswith("/static/"):
            response = await call_next(request)
            if path.startswith("/static/") and not path.startswith("/static/vendor/"):
                # The page's own CSS/JS: check for a newer copy every time (cheap, by ETag), so after
                # an update the browser never mixes the new index.html with yesterday's scripts.
                response.headers["Cache-Control"] = "no-cache"
            return response
        if await asyncio.to_thread(auth.allowed, request):
            if not scopes.allowed(request):
                return JSONResponse(status_code=403, content={"detail": "API key does not grant this operation"})
            u = request.state.user
            if request.state.scopes is not None and "tools:web" not in request.state.scopes:
                # Restrict tool catalog discovery and invocation, including MCP, without
                # changing account limits or mutating the stored user.
                u = request.state.user = dict(u, restrict_web=True)
            if request.state.via == "session" and u.get("must_change") and path not in CHANGE_PATHS:
                if request.method in ("GET", "HEAD") and path == "/":
                    return RedirectResponse("/login?change=1")
                return JSONResponse(status_code=403, content={
                    "detail": f"Choose a new password of at least {MIN_PASSWORD} characters first",
                    "password_change_required": True}, headers={"X-Password-Change": "1"})
            if path in ("/metrics", "/api/monitor") and Auth.request_key(request):
                return JSONResponse(status_code=403, content={"detail": "Metrics require admin access"})
            admin_area = path.startswith(ADMIN_PATHS) or (path.startswith("/api/kb") and request.method not in ("GET", "HEAD"))
            if admin_area and (u["role"] != "admin" or request.state.via == "key"):
                return JSONResponse(status_code=403, content={"detail": "Only the admin can do this"})
            return await call_next(request)
        if request.method in ("GET", "HEAD") and path == "/":
            return RedirectResponse("/login")
        if Auth.from_this_pc(request) and Auth.cross_site_reason(request):
            return JSONResponse(status_code=403, content={"detail":
                                "Requests from other websites don't get this PC's admin access. "
                                "Open the server at http://127.0.0.1 or http://localhost, or send an API key."})
        has_any = await asyncio.to_thread(lambda: auth.has_password or auth.api_key or auth.keys)
        return JSONResponse(status_code=401, content={"detail": "Sign in or send an API key" if has_any else
                            "Only this PC can use the server until you set a password or create an API key"})

    # Lets web apps on other sites call the API with a key (cookies are never sent). Such
    # requests never get this PC's admin trust: Auth.cross_site_reason() refuses them.
    if cors:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                           allow_headers=["*"], allow_credentials=False)

    usage_db = stats or Stats(os.path.join(HERE, "..", "logs", "stats.db"))

    usage_db.recover()

    def client_of(request) -> str:
        return getattr(request.state, "client", "unknown")

    def user_of(request) -> dict:
        return getattr(request.state, "user", None) or auth.accounts.admin()

    async def rec(request, model, endpoint, *a, **k):
        # Serialize settlement with admissions and round extensions. Shield the
        # commit so a late disconnect cannot free credit before SQLite sees it.
        state = request.scope["state"]
        budget = state.get("token_budget")
        lock = state.get("quota_lock")

        async def write():
            await asyncio.to_thread(usage_db.record, client_of(request), model, endpoint, *a,
                                    user_id=user_of(request)["id"], key_id=state.get("key_id"),
                                    day=budget.day if budget else None,
                                    operation=budget.operation if budget else None, **k)

        if lock is None:
            return await write()

        async def settle():
            async with lock:
                try:
                    await write()
                finally:
                    release(state)

        state["settling"] = asyncio.create_task(settle())
        await asyncio.shield(state["settling"])

    # One event loop serves both APIs. Serialize only admission and settlement
    # for the same account, never a model run or the wait for a slot.
    locks = WeakValueDictionary()
    pending = Counter()
    credits = Reservations(usage_db)

    async def reserve(request, *args, **kwargs):
        if usage_db.degraded:
            raise AccountingUnavailable("Usage storage unavailable")
        user = user_of(request)
        lock = locks.setdefault(user["id"], asyncio.Lock())
        await credits.reserve(request, lock, user, *args, **kwargs)

    def release(state):
        if state.get("settling") and state["settling"] is not asyncio.current_task() and not state["settling"].done():
            return
        credits.release(state)
        key = state.pop("quota_reservation", None)
        if key is not None:
            pending[key] -= 1
            if not pending[key]:
                del pending[key]

    def quota_lifetime(app):
        # Pure ASGI: call_next returns before streaming and queue waits finish.
        async def wrapped(scope, receive, send):
            try:
                await app(scope, receive, send)
            finally:
                state = scope.get("state", {})
                if not state.get("background_run"):
                    release(state)  # validation, overload, disconnect
        return wrapped

    app.add_middleware(quota_lifetime)
    app.state.runs = Runs(usage_db.path, release, auth.accounts, state["sched"].metrics.samples["follower_read_seconds"])
    app.state.runs.register(app)

    async def enforce(request, kind: Optional[str] = None):
        """Daily limits for members (the admin has none). kind "message" counts against the message
        limit; "extra" (tool results, summaries) is capped per message sent today. Returns (user, limits)."""
        if usage_db.degraded and kind:
            raise AccountingUnavailable("Usage storage unavailable")
        u = user_of(request)
        if u["role"] == "admin":
            return u, {}
        lim = u["limits"]
        if kind and lim.get("messages_per_day"):
            lock = locks.setdefault(u["id"], asyncio.Lock())
            async with lock:
                key = (u["id"], time.strftime("%Y-%m-%d"), kind)
                used = await asyncio.to_thread(usage_db.today, u["id"])
                used[kind + "s"] += pending[key]
                check_limits(lim, used, kind)
                pending[key] += 1
                request.state.quota_reservation = key
                request.state.quota_lock = lock
        elif lim.get("tokens_per_day"):
            check_limits(lim, await asyncio.to_thread(usage_db.today, u["id"]), kind)
        return u, lim

    def check_limits(lim, used, kind):
        per_day = lim.get("messages_per_day")
        if kind == "message" and per_day and used["messages"] >= per_day:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{per_day} messages. It resets at midnight.")
        if kind == "extra" and per_day and used["extras"] >= used["messages"] * EXTRAS_PER_MESSAGE + EXTRAS_FREE:
            raise HTTPException(status_code=429, detail="Too many tool results or summaries for the messages "
                                "sent today. Send a new message first; the limit resets at midnight.")
        if lim.get("tokens_per_day") and used["tokens"] >= lim["tokens_per_day"]:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{lim['tokens_per_day']:,} tokens. It resets at midnight.")

    def allowed_collections(request) -> List[str]:
        names = [c["name"] for c in shared.KB.collections()] if shared.KB else []
        u = user_of(request)
        if u["role"] == "admin":
            return names
        lim = u["limits"]
        if not lim.get("docs"):
            return []
        return names if lim.get("collections") is None else [c for c in names if c in lim["collections"]]

    def server_tools_for(request, wanted) -> List[Tool]:
        """The server tools a request asked for (True = all) that its user may use."""
        if not wanted or not shared.TOOLS:
            return []
        mine = shared.TOOLS.for_user(user_of(request))
        return mine if wanted is True else [t for t in mine if t.name in wanted]

    def attached_files(user, ids) -> List[dict]:
        """The kept files a request names (only this user's, at most 20)."""
        if not ids or not shared.FILES:
            return []
        out = []
        for fid in list(dict.fromkeys(i for i in ids if isinstance(i, str)))[-20:]:
            m = shared.FILES.get(user["id"], fid)
            if m and m.get("kind") == "upload":
                out.append(m)
        return out

    def user_text(messages) -> str:
        return "\n".join(str(m.get("content") or "") for m in text_only(
            [m for m in messages if m.get("role") == "user"]))

    def clean_client_tools(tools) -> Optional[List[dict]]:
        if not tools:
            return None
        if not isinstance(tools, list) or len(tools) > 128:
            raise HTTPException(status_code=400, detail="tools must be a list of at most 128 tools")
        out = []
        for t in tools:
            fn = t.get("function") if isinstance(t, dict) else None
            if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
                raise HTTPException(status_code=400, detail="each tool needs {\"type\": \"function\", "
                                    "\"function\": {\"name\": ..., \"parameters\": {...}}}")
            out.append({"type": "function", "function": fn})
        return out

    def has_images(messages) -> bool:
        return any(isinstance(m, dict) and (m.get("images") or (isinstance(m.get("content"), list) and
                   any(p.get("type") == "image_url" for p in m["content"]))) for m in messages)

    # ---------------------------------------------------------- shared by the chat endpoints
    async def check_member(request, kind: str, messages) -> tuple:
        """Daily limits (kind as for enforce), and whether this member may send images. Returns (user, limits)."""
        user, lim = await enforce(request, kind)
        if lim and not lim["uploads"] and has_images(messages):
            raise HTTPException(status_code=403, detail="Your account can't send images")
        return user, lim

    loading = {"waiting": 0}

    async def while_loading(holder):
        """An app's request that arrives while a model loads (after a start, an update or a model switch) waits
        for it, as in the queue for a busy one. The caller then checks whether the model works."""
        if getattr(holder, "status", "ok") != "loading" or loading["waiting"] >= max_queue:
            return
        loading["waiting"] += 1
        try:
            end = time.monotonic() + LOADING_WAIT
            while holder.status == "loading" and time.monotonic() < end and not app.state.draining:
                await asyncio.sleep(0.1)
        finally:
            loading["waiting"] -= 1

    async def require_model(wait: bool):
        if wait:
            await while_loading(backend)
        status = getattr(backend, "status", "ok")
        if status != "ok":
            raise HTTPException(status_code=503, detail=(
                "Model is still loading, try again shortly" if status == "loading"
                else f"Model failed to load: {backend.error}"))

    def usage_recorder(request, endpoint: str, msgs: List[dict], model=None):
        """record(stats, reply_chars, ok) logs one reply; token counts are estimated
        (4 characters per token) when the engine didn't report them."""
        t0 = time.time()

        async def record(st: dict, text_len: int, ok: bool = True):
            u = st.get("usage") or {}
            prompt = u.get("prompt_tokens") or sum(len(str(m.get("content"))) for m in msgs) // 4
            completion = u.get("completion_tokens") or text_len // 4
            budget = getattr(request.state, "token_budget", None)
            if budget and (budget.prompt or budget.completion):
                prompt, completion = budget.prompt, budget.completion
            # A routed workflow can be cancelled before its first model
            # permit. Clear any durable hold without charging a message.
            if budget and not budget.started and not ok and not text_len:
                await rec(request, model or backend.name, "not started", ok=False)
                return
            args = (model or backend.name, endpoint, prompt, completion,
                    int((time.time() - t0) * 1000), st.get("tokens_per_second"), ok)
            await rec(request, *args)
        return record

    def owner_only(request):
        if getattr(request.state, "via", "") == "key":
            raise HTTPException(status_code=403, detail="API keys can't manage keys; use the web page")

    async def do_embed(texts, request, endpoint: str):
        if isinstance(texts, str):
            texts = [texts]
        if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
            raise HTTPException(400, "'input' must be a string or a nonempty list of strings")
        if len(texts) > EmbeddingBatcher.MAX_TEXTS:
            raise HTTPException(400, f"At most {EmbeddingBatcher.MAX_TEXTS:,} texts per request")
        if problem := json_problem(texts):
            raise HTTPException(400, problem)
        if not embedder:
            raise HTTPException(status_code=501, detail="Embeddings are not enabled")
        await while_loading(embedder)
        await enforce(request)
        toks = sum(len(t) // 4 + 1 for t in texts)
        await reserve(request, cost=toks, endpoint=endpoint)
        t0 = time.time()
        try:
            vecs = await until_disconnect(request.receive, lambda: batches.embed(texts))
            if vecs is None:
                raise HTTPException(499, "Client disconnected")  # the rest of its texts isn't sent to the engine
        except BaseException as e:
            await rec(request, embedder.name, endpoint, ok=False)
            if not isinstance(e, RuntimeError):
                raise
            status = 400 if isinstance(e, EmbeddingInputError) else 503
            raise HTTPException(status_code=status, detail=str(e)) from e
        await rec(request, embedder.name, endpoint, toks, 0, int((time.time() - t0) * 1000))
        return vecs, toks

    def snapshot():
        s = state["sched"]
        return {**s.metrics.snapshot(s, monitor, batches, embedder),
                "database": {**app.state.runs.journal.metrics.snapshot(), **usage_db.metrics.snapshot(),
                             **auth.accounts.metrics.snapshot()},
                "run_followers": app.state.runs.follower_count,
                "storage": {**app.state.runs.storage(), **usage_db.storage()}}

    @app.get("/app/v1/monitor")
    @app.get("/api/monitor")
    async def live_metrics():
        peer_scheduler = app.state.router.remote
        peer_state = ({"active": peer_scheduler.active, "waiting": peer_scheduler.waiting,
                       "limit": peer_scheduler.limit} if peer_scheduler else None)
        return JSONResponse({**snapshot(), "peer": peer_state, "planning": app.state.plan_metrics.snapshot()}, headers={"Cache-Control": "no-store"})

    @app.get("/metrics")
    async def export_metrics():
        return Response(prometheus(snapshot()), media_type="text/plain; version=0.0.4",
                        headers={"Cache-Control": "no-store"})

    @app.head("/health", include_in_schema=False)  # uptime checkers often send HEAD
    @app.get("/health")
    def health(request: Request):
        s = state["sched"]
        status = getattr(backend, "status", "ok")
        return {"app_version": VERSION, "status": "draining" if app.state.draining else status, "error": getattr(backend, "error", None),
                **({"mcp_worker": shared.OFFICE_WORKER.snapshot()} if shared.OFFICE_WORKER and Auth.is_local(request) else {}),
                "embeddings": embedder.status if embedder else "off",
                "embedding_model": getattr(embedder, "name", None),
                "engine_pid": getattr(getattr(getattr(backend, "backend", None), "proc", None), "pid", None),
                "watchdog": dict(getattr(backend, "watch", {}) or {},
                                 embed_restarts=getattr(embedder, "restarts", 0) if embedder else 0),
                "local": Auth.is_local(request), "password_set": auth.has_password,
                "parallel": s.parallel, "effective_parallel": s.limit,
                "model": backend.name, "vision": backend.vision, "ctx": backend.ctx,
                "requested_ctx": getattr(args, "ctx", backend.ctx),
                "batch_size": getattr(getattr(backend, "backend", None), "batch_size", None),
                "ubatch_size": getattr(getattr(backend, "backend", None), "ubatch_size", None),
                "requested_kv_cache": getattr(getattr(backend, "backend", None), "requested_kv_cache", None),
                "kv_cache": getattr(getattr(backend, "backend", None), "kv_cache", None),
                "device": "cpu" if getattr(getattr(backend, "args", None), "gpu_layers", -1) == 0 else "gpu",
                "active": s.active,
                "waiting": s.waiting, "max_queue": s.max_queue, "served": s.served}

    # ---------------------------------------------------------- the endpoints, one module per area
    from types import SimpleNamespace
    from . import api_accounts, api_admin, api_chat, api_files, api_kb, api_ollama
    deps = SimpleNamespace(
        backend=backend, auth=auth, usage_db=usage_db, embedder=embedder, manager=manager, backups=backups,
        port=port, host=host, public_url=public_url, default_max_tokens=default_max_tokens, state=state,
        client_of=client_of, user_of=user_of, rec=rec, enforce=enforce, reserve=reserve, allowed_collections=allowed_collections,
        server_tools_for=server_tools_for, attached_files=attached_files, user_text=user_text,
        clean_client_tools=clean_client_tools, has_images=has_images, check_member=check_member,
        require_model=require_model, usage_recorder=usage_recorder,
        owner_only=owner_only, do_embed=do_embed)
    from .chat_service import GenerationService
    deps.generation = GenerationService(app.state.router, deps)
    for area in (api_accounts, api_kb, api_admin, api_ollama, api_files, api_chat):
        area.register(app, deps)
    from .office_mcp import OfficeEndpoint
    app.add_route("/mcp", OfficeEndpoint(deps), methods=["POST"])
    return app
