"""Admin areas: tools, settings, connect info, backups, the model manager."""

import argparse
import asyncio
import copy
import threading
import os
import time

from fastapi import HTTPException, Request

from . import state as shared
from .accounts import Auth, read_json, update_json, settings_io
from .tailscale import remote_info, set_sharing
from .releases import VERSION, build_id
from . import selfcheck as sc
from . import tuning
from .settings import KV_CACHE_TYPES, PAGE, REPLIES
from .ollama import lan_ip
from .sql_server import short_names


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    backend, auth, embedder, manager, backups = deps.backend, deps.auth, deps.embedder, deps.manager, deps.backups
    port, host, public_url, state, user_of = deps.port, deps.host, deps.public_url, deps.state, deps.user_of

    @app.post("/api/settings/check-update")
    def check_update():
        import httpx
        from . import releases
        try:
            return releases.check_update()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(status_code=502, detail="Cannot read the latest release. Check GitHub access or open Releases.")

    # ---------------------------------------------------------- tools (server side)
    def with_tables(tool):
        """The tables that the chat page names in SQL mode, with the columns that the model sees too."""
        if tool["name"] != "query_database" or not (shared.DATABASE and shared.DATABASE.ready):
            return tool
        names = short_names(shared.DATABASE.known)
        return {**tool, "tables": [{"name": names[t.id], "columns": [c.name for c in t.columns[:8]]} for t in shared.DATABASE.known]}

    @app.get("/api/tools")
    def tools_list(request: Request):
        """Everyone: the tools they may use (for the Tools menu). The admin (not with a key):
        every tool with its on/off state, plus problems loading the tools folder."""
        if not shared.TOOLS:
            return {"tools": [], "can_edit": False}
        u = user_of(request)
        mine = {t.name for t in shared.TOOLS.for_user(u)}
        if shared.FILES and (u["role"] == "admin" or (u.get("limits") or {}).get("uploads", True)):
            mine.update(t.name for t in shared.TOOLS.for_user(u, mcp=True))
        if u["role"] == "admin" and request.state.via != "key":
            return {"tools": [dict(with_tables(t), available=t["name"] in mine) for t in shared.TOOLS.listing()],
                    "problems": shared.TOOLS.problems, "folder": shared.TOOLS.folder, "can_edit": True}
        return {"tools": [with_tables({"name": t["name"], "description": t["description"], "source": t["source"]})
                          for t in shared.TOOLS.listing() if t["name"] in mine], "can_edit": False}

    @app.post("/api/tools/reload")
    def tools_reload():
        if not shared.TOOLS:
            raise HTTPException(status_code=404, detail="Tools are off")
        shared.TOOLS.load()
        return {"ok": True, "tools": shared.TOOLS.listing(), "problems": shared.TOOLS.problems}

    @app.patch("/api/tools/{name}")
    def tools_set(name: str, body: dict, request: Request):
        request.state.about = f"{name} {'on' if body.get('enabled') else 'off'}"
        try:
            shared.TOOLS.set_enabled(name, bool(body.get("enabled")))
        except (KeyError, AttributeError):
            raise HTTPException(status_code=404, detail="No such tool")
        return {"ok": True, "tools": shared.TOOLS.listing()}

    def desktop_admin(request):
        # The desktop server registers the listener control only on local, non-proxy installs.
        return hasattr(app.state, "set_lan") and Auth.is_local(request)

    def sharing_request(request, body, name):
        if not desktop_admin(request):
            raise HTTPException(403, "Change sharing on the desktop server itself.")
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(400, "Choose whether to enable access.")
        if enabled and not user_of(request).get("pw_hash"):
            raise HTTPException(400, "Set an admin password in Settings → Account → Change password first.")
        request.state.about = name + (" on" if enabled else " off")
        return enabled

    @app.get("/api/remote")
    async def remote(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        return {**info, "editable": desktop_admin(request), "password_set": bool(user_of(request).get("pw_hash")),
                "this_device_local": Auth.is_local(request), "public_url": public_url}

    @app.get("/api/connect")
    async def connect_info(request: Request):
        info = await remote(request)
        enabled = getattr(app.state, "listen_host", host) in ("0.0.0.0", "::")
        lan = lan_ip() if enabled else None
        return {"local_url": f"http://127.0.0.1:{port}",
                "lan_enabled": enabled,
                "lan_editable": desktop_admin(request),
                "lan_url": f"http://{lan}:{port}" if lan else None,
                "tailscale_url": info.get("url"),
                "tailscale": info if desktop_admin(request) else None,
                "public_url": public_url,
                "model": backend.name, "embeddings": embedder.status if embedder else "off",
                "embed_model": embedder.name if embedder else None,
                "this_device_local": Auth.is_local(request)}

    @app.post("/api/connect/lan")
    async def set_lan(request: Request, body: dict):
        enabled = sharing_request(request, body, "Home network")
        try:
            await app.state.set_lan(enabled)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except (OSError, ValueError):
            raise HTTPException(409, "Could not change network access. Check the port and settings file.")
        return {"lan_enabled": enabled}

    @app.post("/api/connect/tailscale")
    async def set_tailscale(request: Request, body: dict):
        enabled = sharing_request(request, body, "Tailscale")
        try:
            return await asyncio.to_thread(set_sharing, port, enabled)
        except ValueError as e:
            raise HTTPException(409, str(e))

    # ---------------------------------------------------------- backups (admin)
    @app.get("/api/backups")
    def list_backups():
        if not backups:
            return {"enabled": False, "backups": []}
        return {"enabled": True, "folder": backups.dest, "keep": backups.keep, "hour": backups.hour,
                "last": backups.last, "backups": backups.list()}

    @app.post("/api/backups")
    async def backup_now(complete: bool = False):
        """?complete=true puts the documents into the zip too, so that it can be moved alone."""
        if not backups:
            raise HTTPException(status_code=400, detail="Backups are off (no backup folder is set)")
        try:
            return await asyncio.to_thread(backups.run, complete=complete)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Backup failed: {e}")

    @app.get("/api/settings")
    def get_settings():
        args = getattr(backend, "args", None)
        return {"brave_key_set": bool(shared.SETTINGS.get("brave_api_key")),
                "search_provider": "brave" if shared.SETTINGS.get("brave_api_key") else "duckduckgo",   # the backup of the own index
                "parallel": state["sched"].parallel, "ctx": getattr(args, "ctx", None),
                "effective_ctx": backend.ctx,
                "can_cache": bool(getattr(args, "llama_server", None)),
                "kv_cache": getattr(args, "kv_cache", None),
                "prompt_cache_mb": getattr(args, "prompt_cache_mb", None),
                "auto_ctx": bool(getattr(args, "auto_ctx", False)),
                "gpu_engine": bool(getattr(args, "llama_server", None) and args.gpu_layers != 0),
                "adaptive_draft": bool(getattr(args, "adaptive_draft", False)),
                "can_parallel": bool(args) and (getattr(args, "llama_server", None) or args.model == "echo"),
                "status": getattr(backend, "status", "ok"),
                "settings_error": getattr(backend, "settings_error", None),
                "draft": getattr(backend, "draft", None) if getattr(args, "llama_server", None) else None}

    settings_lock = threading.Lock()

    # llama.cpp applies the draft depth at engine startup. Only tune a quiescent engine.
    last_tune = None

    def tune_idle():
        nonlocal last_tune
        sched = state["sched"]
        if app.state.draining or sched.active or sched.waiting or not settings_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if last_tune is not None and now - last_tune < tuning.COOLDOWN_SECONDS:
                sched.defer_idle(tuning.COOLDOWN_SECONDS - (now - last_tune))
                return
            if backend.status != "ok" or backend.configuring or not backend.args.adaptive_draft:
                return
            window = getattr(backend.backend, "draft_window", None)
            if not window:
                return
            report = window.snapshot()
            if report["depth"] == report["next_depth"]:
                return
            candidate = copy.copy(backend.args)
            candidate.draft_depth = report["next_depth"]
            if backend.reconfigure(candidate, lambda: None, sched):
                last_tune = now
                print(f"Idle draft adjustment: {report['depth']} -> {candidate.draft_depth} tokens")
        finally:
            settings_lock.release()

    state["sched"].on_idle = tune_idle

    def engine_changes(body):
        """Validate the complete request against a copy before stopping the running engine."""
        args = getattr(backend, "args", None)
        if not args or not (getattr(args, "llama_server", None) or args.model == "echo"):
            raise HTTPException(400, "Only available with the llama.cpp engine")
        candidate = copy.copy(args)
        changes = {}
        if body.keys() & {"kv_cache", "prompt_cache_mb"}:
            if not getattr(args, "llama_server", None):
                raise HTTPException(400, "Cache controls require llama.cpp")
            if "kv_cache" in body:
                if body["kv_cache"] not in KV_CACHE_TYPES:
                    raise HTTPException(400, "Unsupported KV cache type")
                candidate.kv_cache = candidate.requested_kv_cache = changes["kv_cache"] = body["kv_cache"]
            if "prompt_cache_mb" in body:
                mb = body["prompt_cache_mb"]
                if mb is not None and (type(mb) is not int or not 0 <= mb <= 8192):
                    raise HTTPException(400, "Prompt cache must be automatic or 0–8192 MiB")
                candidate.prompt_cache_mb = changes["prompt_cache_mb"] = mb
        for key in ("auto_ctx", "adaptive_draft"):
            if key not in body:
                continue
            if type(body[key]) is not bool or not getattr(args, "llama_server", None):
                raise HTTPException(400, f"{key} requires a boolean and a llama.cpp engine")
            if key == "auto_ctx" and body[key] and args.gpu_layers == 0:
                raise HTTPException(400, "Automatic context sizing requires a GPU")
            setattr(candidate, key, body[key])
            changes[key] = body[key]
        if "draft" in body or "draft_model" in body or getattr(candidate, "adaptive_draft", False) != getattr(args, "adaptive_draft", False):
            from .draft import DRAFT_N_MAX
            candidate.draft_depth = DRAFT_N_MAX
        for key in ("parallel", "ctx"):
            if key not in body:
                continue
            value = body[key]
            if type(value) is not int:
                raise HTTPException(400, f"{key} must be an integer")
            if key == "parallel" and value not in REPLIES:
                raise HTTPException(400, "Replies at once must be 1, 2, 3, 4, 6 or 8")
            if key == "ctx" and not 2048 <= value <= 131072:
                raise HTTPException(400, "Context must be between 2K and 128K tokens")
            changes[key] = value
            setattr(candidate, key, value)
        if "draft" in body or "draft_model" in body:
            from .backends import draft_plan
            if not getattr(args, "llama_server", None):
                raise HTTPException(400, "Drafts require the llama.cpp engine")
            enabled = body.get("draft", getattr(args, "draft", True))
            if type(enabled) is not bool:
                raise HTTPException(400, "draft must be true or false")
            path = getattr(args, "draft_model", None)
            if "draft_model" in body:
                name = body["draft_model"]
                if not isinstance(name, str):
                    raise HTTPException(400, "draft_model must be a model path or an empty string")
                try:
                    path = mgr().safe_path(name) if name else None
                except ValueError as e:
                    raise HTTPException(400, str(e))
                if path and (not os.path.isfile(path) or os.path.abspath(args.model) == path):
                    raise HTTPException(400, "Choose a different, installed draft model")
            candidate.draft, candidate.draft_model = enabled, path
            if enabled and path:
                plan = draft_plan(candidate)
                if not plan["use"]:
                    raise HTTPException(400, plan["reason"])
            changes.update(draft=enabled, draft_model=path or "")
        return candidate, changes

    def changed(changes, sched):
        """For the admin log. The page sends settings that stay the same too."""
        now = {**vars(getattr(backend, "args", None) or argparse.Namespace()), "parallel": sched.parallel}
        for k, v in changes.items():
            if k == "brave_api_key":
                yield "web search key " + ("set" if v else "removed")
            elif v != (now.get(k) or "" if k == "draft_model" else now.get(k)):
                yield f"{k.replace('_', ' ')} {os.path.basename(v) if k == 'draft_model' else v}"

    @app.post("/api/settings")
    def set_settings(body: dict, request: Request):
        with settings_lock:
            if getattr(backend, "configuring", False):
                raise HTTPException(409, "An engine settings change is still in progress")
            changes = {}
            restart = False
            sched = state["sched"]
            if body.keys() & set(PAGE):
                candidate, changes = engine_changes(body)
                if sched.active or sched.waiting:
                    raise HTTPException(409, "Wait for loading and replies to finish")
                restart = backend.status != "ok" or any(
                    getattr(candidate, k) != getattr(backend.args, k, None) for k in changes)
            if "brave_api_key" in body:
                changes["brave_api_key"] = str(body["brave_api_key"] or "").strip()

            request.state.about = ", ".join(changed(changes, sched)) or None

            def commit():
                if changes and auth.config_path:
                    update_json(auth.config_path, lambda cfg: cfg.update(changes), snapshot=True)
                if "brave_api_key" in changes:
                    shared.SETTINGS["brave_api_key"] = changes["brave_api_key"]
                if "parallel" in changes and changes["parallel"] != sched.parallel:
                    sched.resize(changes["parallel"])

            if restart:
                if not backend.reconfigure(candidate, commit, sched):
                    raise HTTPException(409, "Wait for loading and replies to finish")
            else:
                commit()
            return get_settings()

    # ---------------------------------------------------------- self-check (admin)
    def run_selfcheck() -> dict:
        cfg = read_json(auth.config_path) if auth.config_path else {}
        data = os.path.dirname(os.path.abspath(auth.config_path)) if auth.config_path else None
        server, nt = bool(cfg.get("server_mode")), os.name == "nt"
        if server:
            restart = ("restart the server (Restart-Service LLMServer, as administrator)" if nt
                       else "restart the server (sudo systemctl restart llm-server)")
        else:
            restart = ("restart the server (tray icon menu: Restart server)" if nt
                       else "restart the server (stop.sh, then run.sh in the app folder)")
        caddy = ("Restart it (Restart-Service LLMCaddy, as administrator) and read its log in "
                 + os.path.join(data or "", "caddy", "logs") + "." if nt else
                 "Restart it (sudo systemctl restart llm-caddy) and read its log (journalctl -u llm-caddy).")
        folders = [("data folder", data), ("models", manager.dir if manager else None),
                   ("backups", backups.dest if backups else None)]
        io = settings_io()
        checks = sc.run_all([
            lambda: sc.item("build", "Application build", "ok", f"v{VERSION} · {build_id()}"),
            lambda: sc.item("settings_io", "Settings access", "warn" if io["denied"] else "ok",
                            f'{io["retries"]} retries, {io["recovered"]} recovered, {io["denied"]} denied since start.',
                            "Check file permissions and other processes locking the settings file."),
            lambda: sc.check_engine(backend, restart),
            lambda: sc.check_model(backend),
            lambda: sc.check_draft(backend),
            lambda: sc.check_embeddings(embedder),
            lambda: sc.check_disk(folders),
            lambda: sc.check_backups(backups, server),
            lambda: sc.check_https(public_url, bool(cfg.get("tls_internal")), caddy),
            lambda: sc.check_tools(shared.TOOLS),
            lambda: sc.check_database(shared.DATABASE),
            lambda: sc.check_web_index(shared.OWN_SEARCH),
            lambda: sc.check_backup_search(shared.OWN_SEARCH, shared.SETTINGS.get("search_backup", True)),
        ])
        return {"checks": checks, "time": time.time(),
                "summary": next((s for s in ("fail", "warn") if any(c["status"] == s for c in checks)), "ok")}

    @app.get("/api/selfcheck")
    async def selfcheck():
        return await asyncio.to_thread(run_selfcheck)

    # ---------------------------------------------------------- model manager
    def mgr():
        if not manager:
            raise HTTPException(status_code=404, detail="Model manager is not enabled")
        return manager

    def body_path(body: dict) -> str:
        p = body.get("path")
        if not p or not isinstance(p, str):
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
    def activate(body: dict, request: Request):
        request.state.about = os.path.basename(body_path(body))
        with settings_lock:
            return activate_idle(body)

    def activate_idle(body):
        if state["sched"].active or state["sched"].waiting:
            raise HTTPException(status_code=409, detail="A reply is being generated; try again when it's done")
        try:
            mgr().activate(body_path(body))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/models/delete")
    def delete_model(body: dict, request: Request):
        request.state.about = os.path.basename(body_path(body))
        try:
            mgr().delete(body_path(body))
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/downloads")
    def start_download(body: dict, request: Request):
        m = mgr()
        request.state.about = f"{body.get('repo', '')}/{body.get('file', '')}"
        try:
            ids = [m.start_download(body.get("repo", ""), body.get("file", ""))]
            if body.get("mmproj"):  # vision file goes into the same folder
                ids.append(m.start_download(body["repo"], body["mmproj"]))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ids": ids}

    @app.post("/api/downloads/{did}/cancel")
    def cancel_download(did: str, request: Request):
        request.state.about = next((d["file"] for d in mgr().download_list() if d["id"] == did), None)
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
