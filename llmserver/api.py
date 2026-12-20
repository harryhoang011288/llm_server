"""build_app(): the FastAPI app with middleware and every endpoint."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
import uuid
from typing import TYPE_CHECKING, List, Optional, Union

from . import state as shared
from .paths import HERE
from .accounts import Accounts, Auth, DEFAULT_LIMITS, MIN_PASSWORD, SESSION_DAYS, remote_info, update_json, verify_password
from .backends import Backend, stop_all_engines, text_only
from .embeddings import EmbedHolder
from .extract import FileError, MAX_FILE_CHARS, TEXT_EXTS, extract_text
from .models import ModelManager
from .ollama import ThinkSplitter, lan_ip, ollama_messages, ollama_time, ollama_tool_calls
from .scheduler import QueueFull, Scheduler
from .stats import Stats
from .tool_files import FileStore
from .tools import Tool, ToolContext

if TYPE_CHECKING:  # only named in a quoted type hint
    from .backups import Backups


def build_app(backend: Backend, api_key: Optional[str], max_queue: int,
              default_max_tokens: int, manager: Optional[ModelManager] = None,
              parallel: int = 1,
              auth: Optional[Auth] = None, port: int = 8000,
              stats: Optional[Stats] = None, embedder: Optional[EmbedHolder] = None,
              host: str = "127.0.0.1", cors: bool = True, public_url: Optional[str] = None,
              backups: Optional["Backups"] = None):
    from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
    from fastapi.responses import (FileResponse, JSONResponse, RedirectResponse,
                                   StreamingResponse)
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel

    class Message(BaseModel):
        model_config = {"extra": "allow"}  # e.g. tool_calls, tool_call_id
        role: str
        content: Optional[Union[str, List[dict]]] = None  # text, or parts with images

    class ChatRequest(BaseModel):
        messages: List[Message]
        model: Optional[str] = None
        max_tokens: Optional[int] = None
        temperature: float = 0.7
        top_p: float = 0.9
        stream: bool = False
        chat_template_kwargs: Optional[dict] = None  # e.g. {"enable_thinking": true}
        web_search: bool = False  # let the model search the web (our extension)
        knowledge_base: Union[bool, List[str]] = False  # True = all collections, or a list of names
        tools: Optional[List[dict]] = None  # the app's own tools (OpenAI format): calls go back to the app
        tool_choice: Optional[Union[str, dict]] = None  # auto | none | required | {"type": "function", ...}
        parallel_tool_calls: Optional[bool] = None
        max_completion_tokens: Optional[int] = None  # newer OpenAI name for max_tokens
        server_tools: Union[bool, List[str]] = False  # our extension: True = all the user may use, or names
        timezone: Optional[str] = None  # our extension: the user's IANA time zone (for get_datetime)
        file_ids: Optional[List[str]] = None  # our extension: files kept by /v1/files/extract (keep=true)
                                              # that server tools may read (e.g. analyze_table)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        yield
        if hasattr(backend, "close"):  # stop the llama-server engines with us
            backend.close()
        if embedder:
            embedder.close()
        stop_all_engines()  # including one that was still starting up

    app = FastAPI(title="llm_server", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    state = {"sched": Scheduler(backend, max_queue, parallel)}  # needs Python 3.10+

    auth = auth or Auth(None, api_key, None)


    ADMIN_PATHS = ("/api/models", "/api/downloads", "/api/hf/", "/api/settings", "/api/remote",
                   "/api/connect", "/api/keys", "/api/users", "/api/backups", "/api/tools/")
    # What a user who must choose a new password can still reach.
    CHANGE_PATHS = ("/api/me", "/api/me/password", "/health")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path in ("/login", "/logout") or path.startswith("/static/"):
            response = await call_next(request)
            if path.startswith("/static/") and not path.startswith("/static/vendor/"):
                # The page's own CSS/JS: check for a newer copy every time (cheap, by ETag), so after
                # an update the browser never mixes the new index.html with yesterday's app.js.
                response.headers["Cache-Control"] = "no-cache"
            return response
        if auth.allowed(request):
            u = request.state.user
            if request.state.via == "session" and u.get("must_change") and path not in CHANGE_PATHS:
                if request.method == "GET" and path == "/":
                    return RedirectResponse("/login?change=1")
                return JSONResponse(status_code=403, content={
                    "detail": f"Choose a new password of at least {MIN_PASSWORD} characters first",
                    "password_change_required": True}, headers={"X-Password-Change": "1"})
            admin_area = path.startswith(ADMIN_PATHS) or (path.startswith("/api/kb") and request.method not in ("GET", "HEAD"))
            if admin_area and (u["role"] != "admin" or request.state.via == "key"):
                return JSONResponse(status_code=403, content={"detail": "Only the admin can do this"})
            return await call_next(request)
        if request.method == "GET" and path == "/":
            return RedirectResponse("/login")
        if Auth.from_this_pc(request) and Auth.cross_site_reason(request):
            return JSONResponse(status_code=403, content={"detail":
                                "Requests from other websites don't get this PC's admin access. "
                                "Open the server at http://127.0.0.1 or http://localhost, or send an API key."})
        has_any = auth.has_password or auth.api_key or auth.keys
        return JSONResponse(status_code=401, content={"detail": "Sign in or send an API key" if has_any else
                            "Only this PC can use the server until you set a password or create an API key"})

    # Lets web apps on other sites call the API with a key (cookies are never sent). Such
    # requests never get this PC's admin trust: Auth.cross_site_reason() refuses them.
    if cors:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                           allow_headers=["*"], allow_credentials=False)

    usage_db = stats or Stats(os.path.join(HERE, "..", "logs", "stats.db"))

    def client_of(request) -> str:
        return getattr(request.state, "client", "unknown")

    def user_of(request) -> dict:
        return getattr(request.state, "user", None) or auth.accounts.admin()

    def rec(request, model, endpoint, *a, **k):
        usage_db.record(client_of(request), model, endpoint, *a, user_id=user_of(request)["id"], **k)

    def enforce(request, counts_message: bool = True):
        """Daily limits for members (the admin has none). Returns (user, limits)."""
        u = user_of(request)
        if u["role"] == "admin":
            return u, {}
        lim, used = u["limits"], usage_db.today(u["id"])
        if counts_message and lim.get("messages_per_day") and used["messages"] >= lim["messages_per_day"]:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{lim['messages_per_day']} messages. It resets at midnight.")
        if lim.get("tokens_per_day") and used["tokens"] >= lim["tokens_per_day"]:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{lim['tokens_per_day']:,} tokens. It resets at midnight.")
        return u, lim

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
    def check_member(request, counts_message: bool, messages) -> tuple:
        """Daily limits, and whether this member may send images. Returns (user, limits)."""
        user, lim = enforce(request, counts_message=counts_message)
        if lim and not lim["uploads"] and has_images(messages):
            raise HTTPException(status_code=403, detail="Your account can't send images")
        return user, lim

    def require_model():
        status = getattr(backend, "status", "ok")
        if status != "ok":
            raise HTTPException(status_code=503, detail=(
                "Model is still loading, try again shortly" if status == "loading"
                else f"Model failed to load: {backend.error}"))

    def reserve_queue() -> Scheduler:
        """The scheduler, if it can take one more request (else 503)."""
        sched: Scheduler = state["sched"]
        try:
            sched.check_capacity()
        except QueueFull:
            raise HTTPException(status_code=503, detail="Server busy, try again shortly")
        return sched

    def usage_recorder(request, endpoint: str, msgs: List[dict]):
        """record(stats, reply_chars, ok) logs one reply; token counts are estimated
        (4 characters per token) when the engine didn't report them."""
        t0 = time.time()

        def record(st: dict, text_len: int, ok: bool = True):
            u = st.get("usage") or {}
            rec(request, backend.name, endpoint,
                u.get("prompt_tokens") or sum(len(str(m.get("content"))) for m in msgs) // 4,
                u.get("completion_tokens") or text_len // 4,
                int((time.time() - t0) * 1000), st.get("tokens_per_second"), ok)
        return record

    # ---------------------------------------------------------- me, chats, users
    @app.get("/api/me")
    def me(request: Request):
        u = user_of(request)
        return {"user": Accounts.public(u), "local": Auth.is_local(request),
                "via": getattr(request.state, "via", ""), "usage_today": usage_db.today(u["id"]),
                "min_password": MIN_PASSWORD}

    @app.post("/api/me/password")
    def change_my_password(body: dict, request: Request):
        u = user_of(request)
        if request.state.via == "key":
            raise HTTPException(status_code=403, detail="Not with an API key")
        if not Auth.is_local(request) and u.get("pw_hash") and \
                not verify_password(str(body.get("current", "")), u["pw_hash"]):
            raise HTTPException(status_code=400, detail="Your current password is wrong")
        try:
            auth.accounts.set_password(u["id"], str(body.get("new", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        resp = JSONResponse({"ok": True})
        if request.state.via == "session":  # stay signed in on this device
            secure = Auth.is_https(request)
            resp.set_cookie("llm_session", auth.make_token(auth.accounts.get(u["id"])),
                            max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure)
        return resp

    @app.get("/api/chats")
    def list_chats(request: Request, q: Optional[str] = None):
        return {"chats": auth.accounts.list_chats(user_of(request)["id"], q)}

    @app.get("/api/chats/{cid}")
    def get_chat(cid: str, request: Request):
        c = auth.accounts.get_chat(user_of(request)["id"], cid)
        if c is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        return c

    @app.put("/api/chats/{cid}")
    async def put_chat(cid: str, request: Request):
        try:
            chat = json.loads(await request.body())
            if not isinstance(chat, dict):
                raise ValueError("expected an object")
            chat["id"] = cid
            await asyncio.to_thread(auth.accounts.put_chat, user_of(request)["id"], cid, chat)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.delete("/api/chats/{cid}")
    def delete_chat(cid: str, request: Request):
        auth.accounts.delete_chat(user_of(request)["id"], cid)
        return {"ok": True}

    @app.get("/api/users")
    def list_users():
        out = []
        for u in auth.accounts.all():
            x = Accounts.public(u)
            x["usage_today"] = usage_db.today(u["id"])
            x["chats"] = auth.accounts.chat_count(u["id"])
            out.append(x)
        return {"users": out, "default_limits": DEFAULT_LIMITS,
                "collections": [c["name"] for c in shared.KB.collections()] if shared.KB else [],
                "tools": [t["name"] for t in shared.TOOLS.listing()] if shared.TOOLS else []}

    @app.post("/api/users")
    def create_user(body: dict):
        try:
            u = auth.accounts.create(body.get("username", ""), body.get("password", ""),
                                     body.get("role", "member"), body.get("limits"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return Accounts.public(u)

    @app.patch("/api/users/{uid}")
    def update_user(uid: str, body: dict):
        try:
            fields = {k: body[k] for k in ("username", "limits", "role", "disabled") if k in body}
            auth.accounts.update(uid, **fields)
            if body.get("password"):
                auth.accounts.set_password(uid, body["password"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return Accounts.public(auth.accounts.get(uid))

    @app.delete("/api/users/{uid}")
    def delete_user(uid: str, request: Request):
        if uid == user_of(request)["id"]:
            raise HTTPException(status_code=400, detail="You can't delete your own account")
        try:
            auth.accounts.delete(uid)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    # ---------------------------------------------------------- API keys
    def owner_only(request):
        if getattr(request.state, "via", "") == "key":
            raise HTTPException(status_code=403, detail="API keys can't manage keys; use the web page")

    @app.get("/api/keys")
    def list_keys(request: Request):
        owner_only(request)
        used = usage_db.last_used()
        names = {x["id"]: x["username"] for x in auth.accounts.all()}
        admin = auth.accounts.admin()
        return {"keys": [{"id": k["id"], "name": k["name"], "prefix": k.get("prefix", ""),
                          "created": k.get("created"), "last_used": used.get(k["name"]),
                          "user": names.get(k["user"], "(deleted account)") if k.get("user") else admin["username"]}
                         for k in auth.keys],
                "users": [{"id": x["id"], "username": x["username"]} for x in auth.accounts.all()]}

    @app.post("/api/keys")
    def create_key(body: dict, request: Request):
        owner_only(request)
        if not auth.config_path:
            raise HTTPException(status_code=400, detail="Start the server with --config to store keys")
        name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:40]
        if not name:
            raise HTTPException(status_code=400, detail="Give the key a name, e.g. the app's name")
        owner = auth.accounts.get(body.get("user")) or auth.accounts.admin()
        key = "sk-local-" + secrets.token_urlsafe(24)

        def add(cfg):
            keys = cfg.setdefault("api_keys", [])
            if any(k["name"].lower() == name.lower() for k in keys):
                raise HTTPException(status_code=400, detail="A key with that name already exists")
            keys.append({"id": uuid.uuid4().hex[:8], "name": name, "prefix": key[:13] + "…", "user": owner["id"],
                         "hash": hashlib.sha256(key.encode()).hexdigest(), "created": time.time()})
        update_json(auth.config_path, add)
        return {"key": key, "name": name}

    @app.delete("/api/keys/{kid}")
    def delete_key(kid: str, request: Request):
        owner_only(request)
        update_json(auth.config_path,
                    lambda cfg: cfg.update(api_keys=[k for k in cfg.get("api_keys", []) if k["id"] != kid]))
        return {"ok": True}

    # ---------------------------------------------------------- knowledge base
    def kb():
        if not shared.KB:
            raise HTTPException(status_code=404, detail="The knowledge base is not enabled")
        return shared.KB

    @app.get("/api/kb")
    def kb_overview(request: Request, collection: Optional[str] = None):
        k = kb()
        allowed = allowed_collections(request)
        if collection and collection not in allowed:
            raise HTTPException(status_code=403, detail="You don't have access to that collection")
        docs = [d for d in k.docs(collection) if d["collection"] in allowed]
        return {"collections": [c for c in k.collections() if c["name"] in allowed], "docs": docs,
                "can_edit": user_of(request)["role"] == "admin" and request.state.via != "key",
                "embeddings": embedder.status if embedder else "off"}

    @app.post("/api/kb/collections")
    def kb_create(body: dict, request: Request):
        owner_only(request)
        try:
            return {"name": kb().create_collection(body.get("name", ""))}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.delete("/api/kb/collections/{name}")
    def kb_delete_collection(name: str, request: Request):
        owner_only(request)
        kb().delete_collection(name)
        return {"ok": True}

    @app.post("/api/kb/upload")
    async def kb_upload(request: Request, collection: str = Form(...), files: List[UploadFile] = File(...)):
        owner_only(request)
        added, errors = [], []
        for f in files:
            try:
                data = await f.read()
                added.append(await asyncio.to_thread(kb().add_file, collection, f.filename, data))
            except ValueError as e:
                errors.append(f"{f.filename}: {e}")
        return {"added": added, "errors": errors}

    @app.delete("/api/kb/docs/{did}")
    def kb_delete_doc(did: str, request: Request):
        owner_only(request)
        try:
            kb().delete_doc(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.post("/api/kb/docs/{did}/reindex")
    def kb_reindex(did: str, request: Request):
        owner_only(request)
        try:
            kb().reindex(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.get("/api/kb/file/{did}")
    def kb_file(did: str, request: Request):
        try:
            path, name = kb().doc_file(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        coll = next((d["collection"] for d in kb().docs() if d["id"] == did), None)
        if coll not in allowed_collections(request):
            raise HTTPException(status_code=403, detail="You don't have access to this document")
        # Opened from a chat's sources, on this site: a PDF opens in the browser, text files show as
        # plain text (an .html or .xml document must never run as a page here), the rest downloads.
        ext = name.rsplit(".", 1)[-1].lower()
        media = "application/pdf" if ext == "pdf" else "text/plain; charset=utf-8" if ext in TEXT_EXTS else None
        return FileResponse(path, filename=name, media_type=media or "application/octet-stream",
                            content_disposition_type="inline" if media else "attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/v1/kb/search")
    async def kb_search(body: dict, request: Request):
        """For apps: the passages that best match a query, with their sources."""
        q = str(body.get("query", "")).strip()
        if not q:
            raise HTTPException(status_code=400, detail="'query' is required")
        allowed = allowed_collections(request)
        colls = body.get("collections")
        colls = [c for c in colls if c in allowed] if isinstance(colls, list) else allowed
        if not colls:
            return {"query": q, "results": []}
        enforce(request, counts_message=False)
        k = max(1, min(int(body.get("k", 5) or 5), 20))
        t0 = time.time()
        res = await asyncio.to_thread(kb().search, q, colls, k)
        rec(request, "knowledge base", "kb search", len(q) // 4 + 1, 0,
                        int((time.time() - t0) * 1000))
        return {"query": q, "results": res}

    # ---------------------------------------------------------- tools (server side)
    @app.get("/api/tools")
    def tools_list(request: Request):
        """Everyone: the tools they may use (for the Tools menu). The admin (not with a key):
        every tool with its on/off state, plus problems loading the tools folder."""
        if not shared.TOOLS:
            return {"tools": [], "can_edit": False}
        u = user_of(request)
        mine = {t.name for t in shared.TOOLS.for_user(u)}
        if u["role"] == "admin" and request.state.via != "key":
            return {"tools": [dict(t, available=t["name"] in mine) for t in shared.TOOLS.listing()],
                    "problems": shared.TOOLS.problems, "folder": shared.TOOLS.folder, "can_edit": True}
        return {"tools": [{"name": t["name"], "description": t["description"], "source": t["source"]}
                          for t in shared.TOOLS.listing() if t["name"] in mine], "can_edit": False}

    @app.post("/api/tools/reload")
    def tools_reload():
        if not shared.TOOLS:
            raise HTTPException(status_code=404, detail="Tools are off")
        shared.TOOLS.load()
        return {"ok": True, "tools": shared.TOOLS.listing(), "problems": shared.TOOLS.problems}

    @app.patch("/api/tools/{name}")
    def tools_set(name: str, body: dict):
        try:
            shared.TOOLS.set_enabled(name, bool(body.get("enabled")))
        except (KeyError, AttributeError):
            raise HTTPException(status_code=404, detail="No such tool")
        return {"ok": True, "tools": shared.TOOLS.listing()}

    @app.get("/api/connect")
    async def connect_info(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        lan = lan_ip() if host in ("0.0.0.0", "::") else None
        return {"local_url": f"http://127.0.0.1:{port}",
                "lan_url": f"http://{lan}:{port}" if lan else None,
                "tailscale_url": info.get("url"),
                "public_url": public_url,
                "model": backend.name, "embeddings": embedder.status if embedder else "off",
                "embed_model": embedder.name if embedder else None,
                "this_device_local": Auth.is_local(request)}

    # ---------------------------------------------------------- backups (admin)
    @app.get("/api/backups")
    def list_backups():
        if not backups:
            return {"enabled": False, "backups": []}
        return {"enabled": True, "folder": backups.dest, "keep": backups.keep, "hour": backups.hour,
                "last": backups.last, "backups": backups.list()}

    @app.post("/api/backups")
    async def backup_now():
        if not backups:
            raise HTTPException(status_code=400, detail="Backups are off (no backup folder is set)")
        try:
            return await asyncio.to_thread(backups.run)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Backup failed: {e}")

    @app.get("/api/stats")
    def get_stats(request: Request, days: int = 30):
        u = user_of(request)
        mine = u["role"] != "admin"
        out = usage_db.summary(max(1, min(days, 365)), u["id"] if mine else None)
        names = {x["id"]: x["username"] for x in auth.accounts.all()}
        for r in out["by_user"]:
            r["user"] = names.get(r.pop("user_id"), "(before accounts)")
        out["mine"] = mine
        if mine:
            out["limits"] = u["limits"]
            out["usage_today"] = usage_db.today(u["id"])
        return out

    # ---------------------------------------------------------- embeddings
    async def do_embed(texts: List[str], request, endpoint: str):
        if not embedder:
            raise HTTPException(status_code=501, detail="Embeddings are not enabled")
        enforce(request, counts_message=False)
        t0 = time.time()
        try:
            vecs = await asyncio.to_thread(embedder.embed, texts)
        except RuntimeError as e:
            rec(request, embedder.name, endpoint, ok=False)
            raise HTTPException(status_code=503, detail=str(e))
        toks = sum(len(t) // 4 + 1 for t in texts)
        rec(request, embedder.name, endpoint, toks, 0, int((time.time() - t0) * 1000))
        return vecs, toks

    @app.post("/v1/embeddings")
    async def embeddings(body: dict, request: Request):
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else [str(x) for x in (inp or [])]
        if not texts:
            raise HTTPException(status_code=400, detail="'input' is required")
        vecs, toks = await do_embed(texts, request, "embeddings")
        return {"object": "list", "model": embedder.name,
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": toks, "total_tokens": toks}}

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
        _, lim = check_member(request, not follow_up, body.get("messages") or [body])
        if lim and not lim["thinking"]:
            body["think"] = False
        o = body.get("options") or {}
        max_t = o.get("num_predict")
        opts = dict(max_tokens=max_t if isinstance(max_t, int) and max_t > 0 else default_max_tokens,
                    temperature=o.get("temperature", 0.7), top_p=o.get("top_p", 0.9),
                    template_kwargs={"enable_thinking": bool(body.get("think"))} if "think" in body else None)
        if body.get("tools"):  # the app's own tools (/api/chat)
            opts["client_tools"] = clean_client_tools(body["tools"])
        sched = reserve_queue()
        record = usage_recorder(request, endpoint, msgs)
        t0, split = time.time(), ThinkSplitter()
        stream = body.get("stream", True)
        holder = {"stats": {}, "think": "", "text": "", "ok": True}

        async def gen():
            try:
                async for piece in sched.stream(msgs, **opts):
                    if isinstance(piece, dict):
                        if "tool_calls" in piece:
                            holder["tool_calls"] = ollama_tool_calls(piece["tool_calls"])
                            if stream:
                                c = make_chunk("", "")
                                if isinstance(c.get("message"), dict):
                                    c["message"]["tool_calls"] = holder["tool_calls"]
                                yield json.dumps(c) + "\n"
                        elif "search" not in piece:
                            holder["stats"] = piece
                        continue
                    th, an = split.feed(piece)
                    holder["think"] += th
                    holder["text"] += an
                    if stream and (th or an):
                        yield json.dumps(make_chunk(th, an)) + "\n"
                th, an = split.flush()
                holder["think"] += th
                holder["text"] += an
                if stream and (th or an):
                    yield json.dumps(make_chunk(th, an)) + "\n"
            except Exception as e:
                holder["ok"] = False
                yield json.dumps({"error": str(e)}) + "\n"
                return
            finally:
                record(holder["stats"], len(holder["text"]), holder["ok"])
            st, ns = holder["stats"], int((time.time() - t0) * 1e9)
            u = st.get("usage") or {}
            final = {"done": True, "done_reason": "length" if st.get("finish_reason") == "length" else "stop",
                     "total_duration": ns, "load_duration": 0,
                     "prompt_eval_count": u.get("prompt_tokens", 0), "prompt_eval_duration": 0,
                     "eval_count": u.get("completion_tokens", 0), "eval_duration": ns}
            yield json.dumps(make_final(final, holder)) + "\n"

        if stream:
            return StreamingResponse(gen(), media_type="application/x-ndjson")
        last = None
        async for line in gen():
            last = line
        return JSONResponse(json.loads(last))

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
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else [str(x) for x in (inp or [])]
        vecs, toks = await do_embed(texts, request, "ollama embed")
        return {"model": embedder.name, "embeddings": vecs, "prompt_eval_count": toks}

    @app.post("/api/embeddings")
    async def ollama_embeddings_legacy(request: Request):
        body = await json_body(request)
        vecs, _ = await do_embed([str(body.get("prompt", ""))], request, "ollama embed")
        return {"embedding": vecs[0]}

    NO_STORE = {"Cache-Control": "no-store"}  # so sign-in state is always checked

    @app.get("/login")
    def login_page():
        return FileResponse(os.path.join(HERE, "static", "login.html"), headers=NO_STORE)

    @app.post("/login")
    async def login(request: Request):
        ip = Auth.client_ip(request)
        if not auth.has_password:
            raise HTTPException(status_code=400, detail="No password is set on the server. "
                                "On the PC, use 'Set password' in the Start menu.")
        if auth.locked(ip):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait 15 minutes.")
        # Anyone can reach this, so read only a small body (a huge one would fill the memory).
        raw = b""
        async for part in request.stream():
            raw += part
            if len(raw) > 16384:
                raise HTTPException(status_code=413, detail="Request too large")
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        name = str(body.get("username") or "").strip() or auth.accounts.admin()["username"]
        u = auth.accounts.by_name(name)
        password = str(body.get("password", ""))
        if not u or not u.get("pw_hash") or u["disabled"] or not verify_password(password, u["pw_hash"]):
            auth.failed(ip)
            await asyncio.sleep(1)  # slows down guessing
            raise HTTPException(status_code=401, detail="Wrong username or password")
        auth.cleared(ip)
        must_change = u.get("must_change", False)
        if auth.public and len(password) < MIN_PASSWORD and not must_change:
            # An older, shorter password still signs in on a public server, but its owner has
            # to choose a new one before using anything else.
            auth.accounts.require_change(u["id"])
            must_change = True
        resp = JSONResponse({"ok": True, "must_change": must_change, "min_password": MIN_PASSWORD})
        secure = Auth.is_https(request)
        resp.set_cookie("llm_session", auth.make_token(u), max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=secure)
        return resp

    @app.post("/logout")
    def logout(request: Request):
        resp = JSONResponse({"ok": True})
        # Must match the cookie's flags, or browsers ignore the deletion.
        secure = Auth.is_https(request)
        resp.delete_cookie("llm_session", httponly=True, samesite="lax", secure=secure)
        return resp

    @app.get("/api/settings")
    def get_settings():
        args = getattr(backend, "args", None)
        return {"brave_key_set": bool(shared.SETTINGS.get("brave_api_key")),
                "search_provider": "brave" if shared.SETTINGS.get("brave_api_key") else "duckduckgo",
                "parallel": state["sched"].parallel, "ctx": getattr(args, "ctx", None),
                "can_parallel": bool(args) and (getattr(args, "llama_server", None) or args.model == "echo"),
                "status": getattr(backend, "status", "ok")}

    @app.post("/api/settings")
    def set_settings(body: dict):
        if "parallel" in body or "ctx" in body:
            apply_performance(body)
        if "brave_api_key" in body:
            shared.SETTINGS["brave_api_key"] = str(body["brave_api_key"] or "").strip()
            if auth.config_path:
                update_json(auth.config_path, lambda cfg: cfg.update(brave_api_key=shared.SETTINGS["brave_api_key"]))
        return get_settings()

    def apply_performance(body: dict):
        args = getattr(backend, "args", None)
        if not args or not (getattr(args, "llama_server", None) or args.model == "echo"):
            raise HTTPException(status_code=400, detail="Only available with the llama.cpp engine")
        n = int(body.get("parallel", state["sched"].parallel))
        ctx = int(body.get("ctx", args.ctx))
        if n not in (1, 2, 4):
            raise HTTPException(status_code=400, detail="Replies at once must be 1, 2 or 4")
        if not 2048 <= ctx <= 131072:
            raise HTTPException(status_code=400, detail="Context must be between 2K and 128K tokens")
        sched = state["sched"]
        if sched.active or sched.waiting:
            raise HTTPException(status_code=409, detail="Replies are being generated; try again when they're done")
        if backend.status == "loading":
            raise HTTPException(status_code=409, detail="The model is still loading; try again when it's ready")
        if n == sched.parallel and ctx == args.ctx and backend.status == "ok":
            return
        args.parallel, args.ctx = n, ctx
        sched.resize(n)
        backend.switch(args.model, args.mmproj)  # restarts the engine with the new settings
        if auth.config_path:
            update_json(auth.config_path, lambda cfg: cfg.update(parallel=n, ctx=ctx))

    @app.get("/api/remote")
    async def remote(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        info["password_set"] = auth.has_password
        info["this_device_local"] = Auth.is_local(request)
        info["public_url"] = public_url
        return info

    @app.get("/")
    def index():
        return FileResponse(os.path.join(HERE, "static", "index.html"), headers=NO_STORE)

    @app.get("/health")
    def health(request: Request):
        s = state["sched"]
        status = getattr(backend, "status", "ok")
        return {"status": status, "error": getattr(backend, "error", None),
                "embeddings": embedder.status if embedder else "off",
                "engine_pid": getattr(getattr(getattr(backend, "backend", None), "proc", None), "pid", None),
                "watchdog": dict(getattr(backend, "watch", {}) or {},
                                 embed_restarts=getattr(embedder, "restarts", 0) if embedder else 0),
                "local": Auth.is_local(request), "password_set": auth.has_password,
                "parallel": state["sched"].parallel,
                "model": backend.name, "vision": backend.vision, "ctx": backend.ctx,
                "device": "cpu" if getattr(getattr(backend, "args", None), "gpu_layers", -1) == 0 else "gpu",
                "active": s.active,
                "waiting": s.waiting, "max_queue": s.max_queue, "served": s.served}

    # ---------------------------------------------------------- files
    @app.post("/v1/files/extract")
    async def extract(request: Request, file: UploadFile = File(...), keep: bool = Form(False)):
        """Returns the text of an uploaded document, for putting into a chat. With keep=true the
        original is also kept for a few days so server tools can read it (send its id in file_ids)."""
        user, lim = enforce(request, counts_message=False)
        if lim and not lim["uploads"]:
            raise HTTPException(status_code=403, detail="Your account can't upload files")
        data = await file.read()
        try:
            text = await asyncio.to_thread(extract_text, file.filename or "file", data)
        except FileError as e:
            raise HTTPException(status_code=400, detail=str(e))
        truncated = len(text) > MAX_FILE_CHARS
        text = text[:MAX_FILE_CHARS].strip()
        out = {"name": file.filename, "text": text, "chars": len(text),
               "tokens_estimate": len(text) // 4 + 1, "truncated": truncated}
        if keep and shared.FILES:
            try:
                meta = await asyncio.to_thread(shared.FILES.save, user["id"], file.filename or "file", data,
                                               file.content_type or "application/octet-stream", "upload")
                out["id"] = meta["id"]
            except (ValueError, OSError) as e:
                out["keep_error"] = str(e)
        return out

    def files_on():
        if not shared.FILES:
            raise HTTPException(status_code=404, detail="File storage is off on this server")
        return shared.FILES

    @app.get("/api/files")
    def my_files(request: Request):
        """Files this account has: attachments kept for tools and files tools made."""
        store = files_on()
        return {"files": [FileStore.public(m) for m in store.list(user_of(request)["id"])],
                "keep_days": round(store.keep / 86400, 2), "quota_mb": round(store.quota / 1048576)}

    @app.get("/api/files/{fid}")
    def get_file(fid: str, request: Request):
        """Downloads one of this account's files (never someone else's). Always as an attachment,
        so a file is never opened as a web page on this site."""
        m = files_on().get(user_of(request)["id"], fid)
        if not m:
            raise HTTPException(status_code=404, detail="No such file (files are kept for a few days)")
        safe_types = {"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                      "application/pdf", "text/csv", "text/calendar", "message/rfc822"}
        mime = m.get("mime") if m.get("mime") in safe_types else "application/octet-stream"
        return FileResponse(m["path"], media_type=mime, filename=m["name"],
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                                     "Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.delete("/api/files/{fid}")
    def delete_file(fid: str, request: Request):
        if not files_on().delete(user_of(request)["id"], fid):
            raise HTTPException(status_code=404, detail="No such file")
        return {"ok": True}

    # ---------------------------------------------------------- model manager
    def mgr():
        if not manager:
            raise HTTPException(status_code=404, detail="Model manager is not enabled")
        return manager

    def body_path(body: dict) -> str:
        p = body.get("path") if isinstance(body, dict) else None
        if not p:
            raise HTTPException(status_code=400, detail="Missing 'path'")
        return p

    @app.get("/api/models")
    def list_models():
        m = mgr()
        return {"models": m.local_models(), "downloads": m.download_list(),
                "vram_gb": None if m.device == "cpu" else m.vram_total, "device": m.device,
                "ram_gb": m.vram_total if m.device == "cpu" else None, "can_switch": m.can_switch,
                "status": getattr(backend, "status", "ok"), "folder": m.dir}

    @app.post("/api/models/activate")
    def activate(body: dict):
        if state["sched"].active or state["sched"].waiting:
            raise HTTPException(status_code=409, detail="A reply is being generated; try again when it's done")
        try:
            mgr().activate(body_path(body))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/models/delete")
    def delete_model(body: dict):
        try:
            mgr().delete(body_path(body))
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/downloads")
    def start_download(body: dict):
        m = mgr()
        try:
            ids = [m.start_download(body.get("repo", ""), body.get("file", ""))]
            if body.get("mmproj"):  # vision file goes into the same folder
                ids.append(m.start_download(body["repo"], body["mmproj"]))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ids": ids}

    @app.post("/api/downloads/{did}/cancel")
    def cancel_download(did: str):
        mgr().cancel(did)
        return {"ok": True}

    @app.get("/api/hf/search")
    async def hf_search(q: str):
        try:
            return {"results": await mgr().hf_search(q)}
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Hugging Face search failed: {e}")

    @app.get("/api/hf/files")
    async def hf_files(repo: str):
        try:
            return await mgr().hf_files(repo)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Could not list files: {e}")

    @app.get("/v1/models")
    def models():
        return {"object": "list",
                "data": [{"id": backend.name, "object": "model", "owned_by": "local"}]}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest, request: Request):
        purpose = request.headers.get("x-purpose", "")
        follow_up = bool(req.messages) and req.messages[-1].role == "tool"  # an app's tool results
        user, lim = check_member(request, purpose != "summary" and not follow_up,
                                 [m.model_dump() for m in req.messages])
        if lim:  # what this member may use
            if not lim["web"]:
                req.web_search = False
            if not lim["thinking"]:
                req.chat_template_kwargs = {**(req.chat_template_kwargs or {}), "enable_thinking": False}
        require_model()
        sched = reserve_queue()

        msgs = [m.model_dump(exclude_none=True) for m in req.messages]
        kb_colls = None
        if req.knowledge_base and shared.KB:
            names = allowed_collections(request)
            kb_colls = names if req.knowledge_base is True else [c for c in req.knowledge_base if c in names]
        srv_tools = server_tools_for(request, req.server_tools)
        client_tools = clean_client_tools(req.tools)
        opts = dict(template_kwargs=req.chat_template_kwargs, web=req.web_search, kb_collections=kb_colls or None,
                    max_tokens=req.max_tokens or req.max_completion_tokens or default_max_tokens,
                    temperature=req.temperature, top_p=req.top_p,
                    server_tools=srv_tools or None, client_tools=client_tools,
                    tool_choice=req.tool_choice, parallel_tool_calls=req.parallel_tool_calls,
                    tool_ctx=ToolContext(user, req.timezone, user_text(msgs), attached_files(user, req.file_ids)))
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        endpoint = ("summary" if purpose == "summary" else "tool result" if follow_up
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

        if req.stream:
            async def events():
                stats, n_chars, ok = {}, 0, True
                try:
                    yield chunk({"role": "assistant"})
                    async for piece in sched.stream(msgs, **opts):
                        if isinstance(piece, dict):
                            if "search" in piece:  # tell the client what's being searched
                                yield frame(choices=[], search=piece["search"])
                            elif "tool_calls" in piece:  # calls to the app's own tools
                                yield chunk({"tool_calls": openai_calls(piece["tool_calls"], True)})
                            else:
                                stats = piece
                            continue
                        n_chars += len(piece)
                        yield chunk({"content": piece})
                    yield chunk({}, stats.get("finish_reason", "stop"))
                    if stats:  # OpenAI-style usage chunk (+ our speed figure)
                        yield frame(choices=[], usage=stats.get("usage"),
                                    tokens_per_second=stats.get("tokens_per_second"))
                except QueueFull:
                    ok = False
                    yield f"data: {json.dumps({'error': {'message': 'Server busy'}})}\n\n"
                except Exception as e:
                    ok = False
                    yield f"data: {json.dumps({'error': {'message': str(e)}})}\n\n"
                finally:
                    record(stats, n_chars, ok)
                yield "data: [DONE]\n\n"
            return StreamingResponse(events(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache",
                                              "X-Accel-Buffering": "no"})

        try:
            parts = [p async for p in sched.stream(msgs, **opts)]
            text = "".join(p for p in parts if isinstance(p, str))
            stats = next((p for p in reversed(parts) if isinstance(p, dict)
                          and "search" not in p and "tool_calls" not in p), {})
            calls = next((p["tool_calls"] for p in parts if isinstance(p, dict) and "tool_calls" in p), None)
        except QueueFull:
            raise HTTPException(status_code=503, detail="Server busy, try again shortly")
        except Exception as e:
            record({}, 0, False)
            return JSONResponse(status_code=500, content={"error": {"message": str(e)}})
        record(stats, len(text))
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
                **({"files": made} if made else {})}

    return app
