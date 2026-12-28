"""The door of the server: how large a request may be, who may call what, and which other websites may ask."""
import asyncio
import re
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from . import audit, scopes
from .accounts import MIN_PASSWORD, Auth
from .api_errors import error_response, public_api

MAX_BODY = 64 * 1024 * 1024  # one request: fits a 40 MB chat or a 30 MB file
ADMIN_PATHS = ("/api/monitor", "/metrics", "/api/models", "/api/downloads", "/api/hf/", "/api/settings", "/api/remote",
               "/api/connect", "/api/search", "/api/keys", "/api/users", "/api/roles", "/api/backups", "/api/tools/", "/api/database",
               "/api/selfcheck")
# What of it a member can reach whose role manages documents or members. Which ones, the endpoint checks.
MANAGER_PATHS = {"documents": re.compile(r"POST /api/kb/upload|DELETE /api/kb/docs/[^/]+|POST /api/kb/docs/[^/]+/reindex"),
                 "members": re.compile(r"(GET|POST) /api/users|PATCH /api/users/[^/]+")}
# What a user who must choose a new password can still reach.
CHANGE_PATHS = ("/api/me", "/api/me/password", "/health")
# The chat page writes /app/v1/kb for /api/kb. These are its own, with no twin under /api/.
SECOND_SPELLING = re.compile(r"^/app/v1/(?!(?:models|chat/completions|conversations|runs|files/extract)(?:/|$))")


def one_address(path):
    """The address that everything after the door sees: the checks below, scopes.py, the endpoint and the admin log. An
    endpoint has only its /api/ address, so there is no second one that somebody could forget to protect."""
    return SECOND_SPELLING.sub("/api/", path)


def manages(user, method, path):
    return any(user["manages"][what] and paths.fullmatch(f"{method} {path}") for what, paths in MANAGER_PATHS.items())


def limit_body(app):
    """Refuses larger requests while they arrive, before they fill the memory."""
    async def wrapped(scope, receive, send):
        # Whoever manages documents adds many in one request; the form parser keeps files on disk.
        if scope["type"] != "http" or scope["path"] == "/api/kb/upload":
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


def add_guard(app, auth, cors):
    app.add_middleware(limit_body)  # before guard, so inside it: an error from outside it would become a 500

    @app.middleware("http")
    async def guard(request: Request, call_next):
        request.state.arrived = time.monotonic()
        request.scope["path"] = one_address(request.scope["path"])
        if not public_api(request.scope["path"]):
            return await authorize(request, call_next)
        # The identifier doubles as the unique accounting operation. Never take
        # it from a caller, who could otherwise make unrelated requests collide.
        request.state.api_request_id = uuid.uuid4().hex
        response = await authorize(request, call_next)
        response.headers["X-Request-ID"] = request.state.api_request_id
        if request.scope["path"].startswith("/v1/responses"):
            response.headers["Cache-Control"] = "no-store"
        rate = getattr(request.state, "request_rate", None)
        if rate:
            response.headers["X-RateLimit-Limit-Requests"] = str(rate[0])
            response.headers["X-RateLimit-Remaining-Requests"] = str(rate[1])
        return response

    async def authorize(request, call_next):
        path = request.scope["path"]  # as routing sees it: request.url also holds what the visitor sent as Host
        if app.state.draining and request.method == "POST":
            return error_response(path, 503, "Server shutting down", code="server_draining", headers={"Retry-After": "1"})
        if path in ("/login", "/logout", "/sw.js", "/manifest.webmanifest") or path.startswith("/static/"):
            response = await call_next(request)
            if path == "/login" and request.method == "POST":
                await asyncio.to_thread(audit.record, auth.accounts, request, response.status_code, Auth.client_ip(request))
            if path.startswith("/static/") and not path.startswith("/static/vendor/"):
                # The page's own CSS/JS: check for a newer copy every time (cheap, by ETag), so after
                # an update the browser never mixes the new index.html with yesterday's scripts.
                response.headers["Cache-Control"] = "no-cache"
            return response
        if await asyncio.to_thread(auth.allowed, request):
            if not scopes.allowed(request):
                return error_response(path, 403, "API key does not grant this operation")
            u = request.state.user
            if request.state.scopes is not None and "tools:web" not in request.state.scopes:
                # Restrict tool catalog discovery and invocation, including MCP, without
                # changing account limits or mutating the stored user.
                u = request.state.user = dict(u, restrict_web=True)
            if request.state.via == "session" and u.get("must_change") and path not in CHANGE_PATHS:
                if request.method in ("GET", "HEAD") and path == "/":
                    return RedirectResponse("/login?change=1")
                return error_response(path, 403, f"Choose a new password of at least {MIN_PASSWORD} characters first",
                                      password_change_required=True, headers={"X-Password-Change": "1"})
            if path == "/app/v1/chat/completions" and request.method == "POST" and "x-submission-id" in request.headers:
                nonce = request.headers["x-submission-id"]
                if not re.fullmatch("[A-Za-z0-9_-]{1,128}", nonce):
                    return JSONResponse({"detail": "Invalid submission ID"}, status_code=400)
                journal = app.state.runs.journal
                if not await asyncio.to_thread(journal.claim_foreground, u["id"], nonce):
                    return JSONResponse({"detail": "Already submitted. Check the previous result before repeating."},
                                        status_code=409)
                response = await call_next(request)
                # Only a definite pre-generation refusal can free the same ID for retry.
                if response.status_code == 503 and response.headers.get("retry-after"):
                    await asyncio.to_thread(journal.release_foreground, u["id"], nonce)
                return response
            if path in ("/metrics", "/api/monitor") and Auth.request_key(request):
                return JSONResponse(status_code=403, content={"detail": "Metrics require admin access"})
            admin_area = path.startswith(ADMIN_PATHS) or (path.startswith("/api/kb") and request.method not in ("GET", "HEAD"))
            if admin_area and (request.state.via == "key" or u["role"] != "admin" and not manages(u, request.method, path)):
                return JSONResponse(status_code=403, content={"detail": "Only the admin can do this"})
            response = await call_next(request)
            if request.method not in ("GET", "HEAD") and (admin_area or path.startswith("/api/me/")):
                await asyncio.to_thread(audit.record, auth.accounts, request, response.status_code, Auth.client_ip(request))
            return response
        if request.method in ("GET", "HEAD") and path == "/":
            return RedirectResponse("/login")
        if Auth.from_this_pc(request) and Auth.cross_site_reason(request):
            return error_response(path, 403, "Requests from other websites don't get this PC's admin access. "
                                  "Open the server at http://127.0.0.1 or http://localhost, or send an API key.")
        has_any = await asyncio.to_thread(lambda: auth.has_password or auth.api_key or auth.keys)
        return error_response(path, 401, "Sign in or send an API key" if has_any else
                              "Only this PC can use the server until you set a password or create an API key")

    # Lets web apps on other sites call the API with a key (cookies are never sent). Such
    # requests never get this PC's admin trust: Auth.cross_site_reason() refuses them.
    if cors:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                           allow_headers=["*"], allow_credentials=False,
                           expose_headers=["X-Request-ID", "Retry-After", "X-Should-Retry",
                                           "X-RateLimit-Limit-Requests", "X-RateLimit-Remaining-Requests"])
