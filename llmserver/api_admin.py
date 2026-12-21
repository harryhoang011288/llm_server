"""Admin areas: tools, settings, connect info, backups, the model manager."""

import asyncio
import os
import time

from fastapi import HTTPException, Request

from . import state as shared
from .accounts import Auth, read_json, remote_info, update_json
from . import selfcheck as sc
from .ollama import lan_ip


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

    @app.get("/api/settings")
    def get_settings():
        args = getattr(backend, "args", None)
        return {"brave_key_set": bool(shared.SETTINGS.get("brave_api_key")),
                "search_provider": "brave" if shared.SETTINGS.get("brave_api_key") else "duckduckgo",
                "parallel": state["sched"].parallel, "ctx": getattr(args, "ctx", None),
                "can_parallel": bool(args) and (getattr(args, "llama_server", None) or args.model == "echo"),
                "status": getattr(backend, "status", "ok"),
                "draft": getattr(backend, "draft", None) if getattr(args, "llama_server", None) else None}

    @app.post("/api/settings")
    def set_settings(body: dict):
        if "parallel" in body or "ctx" in body:
            apply_performance(body)
        if "draft" in body or "draft_model" in body:
            apply_draft(body)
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

    def apply_draft(body: dict):
        """Turns the draft model on or off, or picks another one (a path in the models folder,
        "" for none); restarts the engine like the performance settings."""
        args = getattr(backend, "args", None)
        if not args or not getattr(args, "llama_server", None):
            raise HTTPException(status_code=400, detail="Only available with the llama.cpp engine")
        on = bool(body.get("draft", getattr(args, "draft", True)))
        path = getattr(args, "draft_model", None)
        if "draft_model" in body:
            path = None
            if body["draft_model"]:
                try:
                    path = mgr().safe_path(str(body["draft_model"]))
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
                if not os.path.isfile(path):
                    raise HTTPException(status_code=400, detail="Model file not found")
                if path == os.path.abspath(args.model):
                    raise HTTPException(status_code=400, detail="That's the model in use; pick a smaller one of its family")
        sched = state["sched"]
        if sched.active or sched.waiting:
            raise HTTPException(status_code=409, detail="Replies are being generated; try again when they're done")
        if backend.status == "loading":
            raise HTTPException(status_code=409, detail="The model is still loading; try again when it's ready")
        if on == getattr(args, "draft", True) and path == getattr(args, "draft_model", None):
            return
        args.draft, args.draft_model = on, path
        backend.switch(args.model, args.mmproj)  # restarts the engine with or without the draft
        if auth.config_path:
            update_json(auth.config_path, lambda cfg: cfg.update(draft=on, draft_model=path or ""))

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
        checks = sc.run_all([
            lambda: sc.check_engine(backend, restart),
            lambda: sc.check_model(backend),
            lambda: sc.check_draft(backend),
            lambda: sc.check_embeddings(embedder),
            lambda: sc.check_disk(folders),
            lambda: sc.check_backups(backups, server),
            lambda: sc.check_https(public_url, bool(cfg.get("tls_internal")), caddy),
            lambda: sc.check_tools(shared.TOOLS),
        ])
        return {"checks": checks, "time": time.time(),
                "summary": next((s for s in ("fail", "warn") if any(c["status"] == s for c in checks)), "ok")}

    @app.get("/api/selfcheck")
    async def selfcheck():
        return await asyncio.to_thread(run_selfcheck)

    @app.get("/api/remote")
    async def remote(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        info["password_set"] = await asyncio.to_thread(lambda: auth.has_password)
        info["this_device_local"] = Auth.is_local(request)
        info["public_url"] = public_url
        return info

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
