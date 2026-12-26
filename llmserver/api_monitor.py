"""/health, the live numbers of the Monitor page and /metrics."""
from fastapi import Request
from fastapi.responses import JSONResponse, Response

from . import state as shared
from .accounts import Auth
from .monitoring import prometheus
from .releases import VERSION


def register(app, deps):
    backend, embedder, auth, usage_db, state = deps.backend, deps.embedder, deps.auth, deps.usage_db, deps.state
    monitor, batches, args = deps.monitor, deps.batches, getattr(deps.backend, "args", None)

    def snapshot():
        s = state["sched"]
        return {**s.metrics.snapshot(s, monitor, batches, embedder),
                "database": {**app.state.runs.journal.metrics.snapshot(), **usage_db.metrics.snapshot(),
                             **auth.accounts.metrics.snapshot()},
                "run_followers": app.state.runs.follower_count,
                "storage": {**app.state.runs.storage(), **usage_db.storage()}}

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
                "waiting": s.waiting + s.held, "restart_waiting": s.held, "max_queue": s.max_queue, "served": s.served}
