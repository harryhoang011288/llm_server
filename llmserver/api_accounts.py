"""Sign-in, your account and chats, users and API keys, usage stats."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
import uuid
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import roles, state as shared
from .accounts import Accounts, Auth, DEFAULT_LIMITS, LOCKOUT_SECONDS, MIN_PASSWORD, NO_PASSWORD, SESSION_DAYS, update_json, verify_password
from .office_pool import FAMILIES
from .paths import HERE
from .scopes import SCOPES, parse_scopes


def confirm_password(request, auth, u, body):
    """The account's password again, before a change that would let a stolen session keep the account."""
    if Auth.is_local(request) or not u.get("pw_hash"):
        return
    # A stolen session must not allow endless guesses at the password.
    attempts = "password:" + u["id"]
    if not auth.accounts.start_attempt(attempts):
        raise HTTPException(status_code=429, detail="Too many attempts. Wait 15 minutes.")
    if not verify_password(str(body.get("current", "")), u["pw_hash"]):
        raise HTTPException(status_code=400, detail="Your current password is wrong")
    auth.accounts.clear_failures(attempts)


def session_cookie(resp, request, auth, u):
    resp.set_cookie("llm_session", auth.make_token(u), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                    secure=Auth.is_https(request))
    return resp


def stay_signed_in(resp, request, auth, uid):
    """For a change that signs out the account's other devices."""
    return session_cookie(resp, request, auth, auth.accounts.get(uid)) if request.state.via == "session" else resp


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    auth, usage_db, user_of, owner_only = deps.auth, deps.usage_db, deps.user_of, deps.owner_only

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
        confirm_password(request, auth, u, body)
        try:
            auth.accounts.set_password(u["id"], str(body.get("new", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return stay_signed_in(JSONResponse({"ok": True}), request, auth, u["id"])

    @app.get("/app/v1/conversations")
    @app.get("/api/chats")
    def list_chats(request: Request, q: Optional[str] = None, folder: Optional[str] = None, favorites: bool = False):
        uid = user_of(request)["id"]
        return {"chats": auth.accounts.list_chats(uid, q, folder, favorites),
                "folders": auth.accounts.chat_folders(uid)}

    @app.patch("/app/v1/conversations")
    @app.patch("/api/chats")
    def organize_chats(request: Request, body: dict):
        try:
            auth.accounts.organize_chats(user_of(request)["id"], body.pop("ids", None), body)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.get("/app/v1/conversations/{cid}")
    @app.get("/api/chats/{cid}")
    def get_chat(cid: str, request: Request, known: Optional[str] = None):
        c = auth.accounts.get_chat(user_of(request)["id"], cid)
        if c is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        if request.url.path.startswith("/app/"):
            if c.setdefault("revision", "legacy") == known:
                return {"id": cid, "revision": known}  # the page has it already
        else:
            c.pop("revision", None)
        return c

    @app.put("/app/v1/conversations/{cid}")
    @app.put("/api/chats/{cid}")
    async def put_chat(cid: str, request: Request):
        try:
            chat = json.loads(await request.body())
            if not isinstance(chat, dict):
                raise ValueError("expected an object")
            chat["id"] = cid
            conditional = request.url.path.startswith("/app/")
            revision = await asyncio.to_thread(auth.accounts.put_chat, user_of(request)["id"], cid, chat,
                                               conditional=conditional)
            if conditional:
                return {"ok": True, "revision": revision}
        except LookupError as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.delete("/app/v1/conversations/{cid}")
    @app.delete("/api/chats/{cid}")
    def delete_chat(cid: str, request: Request):
        auth.accounts.delete_chat(user_of(request)["id"], cid)
        return {"ok": True}

    def manager(request):
        """The id of a member who manages others by their role, for `by` in accounts.py. None for an admin."""
        owner_only(request)
        u = user_of(request)
        return None if u["role"] == "admin" else u["id"]

    def only(by, body, *fields):
        if by is not None and body.keys() - set(fields):
            raise HTTPException(status_code=403, detail=f"Only an admin can set {', '.join(sorted(body.keys() - set(fields)))[:80]}")

    @app.get("/api/users")
    def list_users(request: Request):
        """A member who manages others sees these accounts and the roles to choose from, and nothing else of the server."""
        mine = None if manager(request) is None else user_of(request)["manages"]["members"]
        out = []
        for u in auth.accounts.all():
            if mine is not None and u["role_id"] not in mine:
                continue
            x = Accounts.public(u)
            x["usage_today"] = usage_db.today(u["id"])
            x["chats"] = auth.accounts.chat_count(u["id"])
            out.append(x)
        if mine is not None:
            return {"users": out, "roles": [{"id": r["id"], "name": r["name"]} for r in auth.accounts.all_roles() if r["id"] in mine]}
        collections = shared.KB.collections() if shared.KB else []
        return {"users": out, "roles": auth.accounts.all_roles(), "role_starters": roles.STARTERS, "default_limits": DEFAULT_LIMITS,
                "collections": [c["name"] for c in collections], "shared_collections": [c["name"] for c in collections if c["shared"]],
                "tools": [t["name"] for t in shared.TOOLS.listing() if t["requires"] != "database"] if shared.TOOLS else [],
                "database": bool(shared.DATABASE and shared.DATABASE.ready),
                "office_modes": FAMILIES if shared.TOOLS and shared.TOOLS.mcp_tools else {}}

    @app.post("/api/users")
    def create_user(body: dict, request: Request):
        by = manager(request)
        only(by, body, "username", "password", "role_id")
        try:
            u = auth.accounts.create(body.get("username", ""), body.get("password", ""),
                                     body.get("role", "member"), body.get("limits"), body.get("role_id"), by)
        except PermissionError as e:
            raise HTTPException(status_code=403, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        request.state.about = f"{u['username']} ({u['role_name'] or u['role']})"
        return Accounts.public(u)

    @app.patch("/api/users/{uid}")
    def update_user(uid: str, body: dict, request: Request):
        old, by = auth.accounts.get(uid), manager(request)
        only(by, body, "username", "password", "role_id", "disabled", "second_step")
        if body.get("second_step") is False and uid == user_of(request)["id"]:
            raise HTTPException(status_code=400, detail="Turn off your own second step in Settings, with your password")
        try:
            fields = {k: body[k] for k in ("username", "limits", "role", "role_id", "disabled") if k in body}
            if body.get("password"):
                Accounts.check_new_password(body["password"])   # all of it is saved, or nothing
            auth.accounts.update(uid, by, **fields)
            if body.get("password"):
                auth.accounts.set_password(uid, body["password"], by)
            if body.get("second_step") is False:    # a member lost the phone and the recovery codes
                auth.accounts.set_second_step(uid, None, by=by)
        except PermissionError as e:
            raise HTTPException(status_code=403, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        new = auth.accounts.get(uid)
        changed = [label for k, label in (("username", f"now called {new['username']}"), ("role", f"now {new['role']}"),
                                          ("role_id", f"role {new['role_name']}" if new["role_id"] else "no role"),
                                          ("disabled", "disabled" if new["disabled"] else "enabled"), ("limits", "limits"),
                                          ("second_step", "second sign-in step off")) if new[k] != old[k]]
        changed += ["new password"] if body.get("password") else []
        request.state.about = f"{old['username']}: {', '.join(changed)}" if changed else None
        return Accounts.public(new)

    @app.get("/api/users/log")
    def admin_log(before: Optional[int] = None):
        """What admins changed, newest first. For older lines, send the n of the last one as `before`."""
        return {"entries": auth.accounts.admin_log(before)}

    @app.delete("/api/users/{uid}")
    async def delete_user(uid: str, request: Request):
        if uid == user_of(request)["id"]:
            raise HTTPException(status_code=400, detail="You can't delete your own account")
        request.state.about = (await asyncio.to_thread(auth.accounts.get, uid) or {}).get("username", "")
        try:
            await asyncio.to_thread(auth.accounts.delete, uid)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # Also remove replies in progress, their journal, stored responses, saved plans and files.
        await app.state.runs.forget(uid)
        app.state.responses.forget(uid)
        await asyncio.to_thread(app.state.plans.forget, uid)
        if shared.FILES:
            await asyncio.to_thread(shared.FILES.forget, uid)
        return {"ok": True}

    # ---------------------------------------------------------- API keys
    @app.get("/api/keys")
    def list_keys(request: Request):
        owner_only(request)
        keys = auth.keys
        usage = usage_db.key_usage([k["id"] for k in keys])
        users = auth.accounts.all()
        names = {x["id"]: x["username"] for x in users}
        admin = auth.accounts.admin()
        return {"scopes": SCOPES, "keys": [{"scopes": k.get("scopes"), "limits": k.get("limits", {}),
                          "expires_at": k.get("expires_at"), "id": k["id"], "name": k["name"], "prefix": k.get("prefix", ""),
                          "created": k.get("created"), **usage[k["id"]],
                          "user": names.get(k["user"], "(deleted account)") if k.get("user") else admin["username"]}
                         for k in keys],
                "users": [{"id": x["id"], "username": x["username"]} for x in users if not x["disabled"]]}

    @app.post("/api/keys")
    def create_key(body: dict, request: Request):
        owner_only(request)
        if not auth.config_path:
            raise HTTPException(status_code=400, detail="Start the server with --config to store keys")
        name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:40]
        if not name:
            raise HTTPException(status_code=400, detail="Give the key a name, e.g. the app's name")
        if "user" in body:
            uid = body["user"]
            owner = auth.accounts.get(uid) if isinstance(uid, str) else None
        else:
            owner = auth.accounts.admin()
        if not owner or owner["disabled"]:
            raise HTTPException(status_code=400, detail="Choose an existing, enabled key owner")
        scopes = parse_scopes(body)
        limits = body.get("limits", {})
        if (not isinstance(limits, dict) or limits.keys() - {"tokens_per_day", "requests_per_minute", "concurrent"}
                or any(type(v) is not int or not 1 <= v <= 10**12 for v in limits.values())):
            raise HTTPException(400, "Use positive integer API key limits")
        expires = body.get("expires_at")
        if expires is not None and (type(expires) is not int or not time.time() < expires < 2**53):
            raise HTTPException(400, "Choose a future expiration in Unix seconds")
        key = "sk-local-" + secrets.token_urlsafe(24)

        def add(cfg):
            keys = cfg.setdefault("api_keys", [])
            if any(k["name"].lower() == name.lower() for k in keys):
                raise HTTPException(status_code=400, detail="A key with that name already exists")
            keys.append({"limits": limits, "expires_at": expires, "scopes": scopes, "id": uuid.uuid4().hex[:8], "name": name, "prefix": key[:13] + "…", "user": owner["id"],
                         "hash": hashlib.sha256(key.encode()).hexdigest(), "created": time.time()})
        update_json(auth.config_path, add)
        request.state.about = f"{name}, for {owner['username']}"
        return {"key": key, "name": name, "user": owner["id"], "username": owner["username"]}

    @app.delete("/api/keys/{kid}")
    def delete_key(kid: str, request: Request):
        owner_only(request)
        request.state.about = next((k["name"] for k in auth.keys if k["id"] == kid), None)
        update_json(auth.config_path,
                    lambda cfg: cfg.update(api_keys=[k for k in cfg.get("api_keys", []) if k["id"] != kid]))
        return {"ok": True}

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

    NO_STORE = {"Cache-Control": "no-store",  # so sign-in state is always checked
                # A reply may repeat text from a web page or document that tells the model to add an image
                # whose address carries the chat's content. The browser must not load it from another site.
                "Content-Security-Policy": "img-src 'self' data: blob:; media-src 'self' data: blob:; "
                "font-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-src 'none'; "
                "base-uri 'self'; form-action 'self'; frame-ancestors 'self'"}

    @app.head("/login", include_in_schema=False)
    @app.get("/login")
    def login_page():
        return FileResponse(os.path.join(HERE, "static", "login.html"), headers=NO_STORE)

    # Hashing is slow on purpose and shares its threads with every request's access check.
    hashing = asyncio.Semaphore(2)

    @app.post("/login")
    async def login(request: Request):
        ip = Auth.client_ip(request)
        # The sign-in page sends JSON. A form on another website can't.
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="Send the sign-in as JSON (Content-Type: application/json)")
        if not await asyncio.to_thread(lambda: auth.has_password):
            raise HTTPException(status_code=400, detail="No password is set on the server. "
                                "On the PC, use 'Set password' in the Start menu.")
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

        name = str(body.get("username") or "").strip()
        u = await asyncio.to_thread(lambda: auth.accounts.by_name(name) if name else auth.accounts.admin())
        account = u["id"] if u else ""

        def authenticate():
            password = str(body.get("password", ""))
            may = u and u.get("pw_hash") and not u["disabled"]
            # Always checks a password: a quicker answer would tell which names exist.
            if not verify_password(password, u["pw_hash"] if may else NO_PASSWORD) or not may:
                raise HTTPException(status_code=401, detail="Wrong username or password")
            if u["second_step"]:
                code = str(body.get("code") or "").strip()
                if not code:
                    return None
                # Six digits can be guessed from many addresses at once, so count them for the account too.
                if not auth.accounts.start_attempt("code:" + u["id"]):
                    raise HTTPException(status_code=429, detail="Too many attempts. Wait 15 minutes.")
                if not auth.accounts.second_step_passes(u["id"], code):
                    raise HTTPException(status_code=401, detail="That code isn't right, or was used already")
                auth.accounts.clear_failures("code:" + u["id"])
            auth.accounts.clear_failures(ip, account)
            if auth.public and len(password) < MIN_PASSWORD and not u.get("must_change"):
                auth.accounts.require_change(u["id"])
                u["must_change"] = True
            return u

        if not await asyncio.to_thread(auth.accounts.start_attempt, ip, account):
            await asyncio.to_thread(auth.accounts.log_admin, "", ip, "Sign-ins blocked after too many wrong passwords",
                                    once_in=LOCKOUT_SECONDS)
            raise HTTPException(status_code=429, detail="Too many attempts. Wait 15 minutes.")
        try:
            async with hashing:
                u = await asyncio.to_thread(authenticate)
        except HTTPException as exc:
            if exc.status_code == 401:
                await asyncio.sleep(1)
            raise
        if not u:
            return JSONResponse({"second_step": True, "detail": "Enter the code from your authenticator app"}, status_code=401)
        request.state.user = u
        resp = JSONResponse({"ok": True, "must_change": u.get("must_change", False), "min_password": MIN_PASSWORD})
        return session_cookie(resp, request, auth, u)

    @app.post("/logout")
    def logout(request: Request):
        auth.sign_out(request.cookies.get("llm_session"))
        resp = JSONResponse({"ok": True})
        # Must match the cookie's flags, or browsers ignore the deletion.
        secure = Auth.is_https(request)
        resp.delete_cookie("llm_session", httponly=True, samesite="lax", secure=secure)
        return resp

    # The home-screen app (see static/sw.js). Public like the sign-in page: they hold nothing private, and
    # browsers fetch the manifest without cookies. The service worker sits at / so it covers the whole site.
    NO_CACHE = {"Cache-Control": "no-cache"}

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(os.path.join(HERE, "static", "app.webmanifest"),
                            media_type="application/manifest+json", headers=NO_CACHE)

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(os.path.join(HERE, "static", "sw.js"), media_type="text/javascript", headers=NO_CACHE)

    @app.head("/", include_in_schema=False)
    @app.get("/")
    def index():
        # Replies are shown here, so scripts come only from the server's own files.
        policy = NO_STORE["Content-Security-Policy"] + "; script-src 'self'"
        return FileResponse(os.path.join(HERE, "static", "index.html"), headers={**NO_STORE, "Content-Security-Policy": policy})
