"""build_app(): puts the FastAPI app together from its parts.

api_guard     who may call what, and how large a request may be
api_usage     whose request it is, daily limits, what was used
api_requests  the files, tools and pictures a request names
api_engines   waiting for a model that loads, embeddings
api_monitor   /health, the Monitor page's numbers, /metrics
The other endpoints live in api_<area>.py modules (accounts, roles, kb, admin, database, ollama, files, chat). Each has
register(app, deps), where deps holds the shared objects and helpers put together here."""

import asyncio
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace
from typing import TYPE_CHECKING, Optional

from . import state as shared, workers
from .paths import HERE
from .releases import VERSION
from .accounts import Auth
from .api_errors import error_response, public_api, validation_response
from .backends import Backend, stop_all_engines
from .chat_service import BAD_UNICODE
from .embeddings import EmbedHolder, EmbeddingBatcher
from .folders import FolderWatch
from .models import ModelManager
from .monitoring import ResourceMonitor
from .scans import ScanReader
from .scheduler import Scheduler
from .runs import Runs
from .routing import Router
from .stats import AccountingUnavailable, Stats
from .web_crawler import CrawlerProcess

TIDY_SECONDS = 3600  # how often expired files are deleted
# For database work, waiting uploads and everything else in asyncio.to_thread. Python's own pool has 8 threads on 4
# processors, so a few slow jobs held up every request, even the check who is asking.
THREADS = 64


if TYPE_CHECKING:  # only named in a quoted type hint
    from .backups import Backups


async def recover_usage(usage_db):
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


async def index_chats(accounts):
    """Prepares chats saved by an older version for searching, a little at a time."""
    try:
        while await asyncio.to_thread(accounts.index_chats):
            await asyncio.sleep(0.1)
    except sqlite3.Error as exc:
        print(f"Preparing older chats for search stopped: {exc}. They are still found, only slower.", flush=True)


def lifespan(deps):
    """What runs beside the requests, and the order in which everything ends."""
    @asynccontextmanager
    async def running(app):
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(THREADS, "work"))
        poller = asyncio.create_task(deps.monitor.poll()) if deps.use_gpu else None
        helpers = [asyncio.create_task(job) for job in
                   (recover_usage(deps.usage_db), tidy(), index_chats(deps.auth.accounts), *(r.run() for r in deps.readers))]
        worker = shared.OFFICE_WORKER
        crawler = CrawlerProcess(shared.OWN_SEARCH.index) if shared.OWN_SEARCH else None
        try:
            if worker:
                await asyncio.to_thread(worker.start)
            if crawler:
                crawler.start()
            yield
        finally:
            app.state.draining = True
            app.state.responses.clear()
            workers.shutdown()
            await app.state.runs.close()
            for helper in helpers:
                helper.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            if deps.usage_db.degraded:
                await asyncio.gather(asyncio.to_thread(deps.usage_db.flush), return_exceptions=True)
            if poller:
                poller.cancel()
                await asyncio.gather(poller, return_exceptions=True)
            # Uvicorn has drained accepted work or cancelled it at the deadline.
            # Stop engines first so a stuck embedding read cannot delay cleanup.
            closers = [obj.close for obj in (deps.backend, deps.embedder, worker, crawler) if hasattr(obj, "close")]
            await asyncio.gather(*(asyncio.to_thread(close) for close in closers))
            if deps.batches:
                await deps.batches.close()
            await asyncio.to_thread(stop_all_engines)
            await asyncio.to_thread(app.state.plans.close)
    return running


def answer_errors(app):
    """Plain answers to requests the server can't take."""
    from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
    from starlette.exceptions import HTTPException as StarletteHTTPException
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse

    @app.exception_handler(AccountingUnavailable)
    @app.exception_handler(workers.WorkerBusy)
    async def worker_busy(request, exc):
        return error_response(request.scope["path"], 503, str(exc))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        path = request.scope["path"]
        if public_api(path):
            return error_response(path, exc.status_code, exc.detail, headers=exc.headers,
                                  code=getattr(exc, "code", None))
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        """Keep prompts and non-JSON inputs (NaN, Infinity) out of public validation errors."""
        if request.scope["path"].startswith("/v1/"):
            return validation_response(exc)
        try:
            return await request_validation_exception_handler(request, exc)
        except ValueError:
            errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
            return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(UnicodeEncodeError)
    async def invalid_text(request, exc):
        """Half an emoji in a name or an id: the database can't look it up or store it."""
        return error_response(request.scope["path"], 400, BAD_UNICODE)


def owner_only(request):
    from fastapi import HTTPException
    if getattr(request.state, "via", "") == "key":
        raise HTTPException(status_code=403, detail="API keys can't manage keys; use the web page")


def build_app(backend: Backend, api_key: Optional[str], max_queue: int,
              default_max_tokens: int, manager: Optional[ModelManager] = None,
              parallel: int = 1,
              auth: Optional[Auth] = None, port: int = 8000,
              stats: Optional[Stats] = None, embedder: Optional[EmbedHolder] = None,
              host: str = "127.0.0.1", cors: bool = True, public_url: Optional[str] = None,
              backups: Optional["Backups"] = None, embed_batch_ms: float = 4, adaptive_gpu: bool = False, peer=None):
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from . import api_accounts, api_admin, api_chat, api_database, api_files, api_kb, api_monitor, api_ollama, api_requests, api_responses, api_roles, api_search, api_second_step
    from .api_engines import Engines
    from .api_guard import add_guard
    from .api_usage import Usage
    from .chat_service import GenerationService
    from .office_endpoint import OfficeEndpoint

    args = getattr(backend, "args", None)
    use_gpu = bool(getattr(args, "llama_server", None) and args.model != "echo" and args.gpu_layers != 0)
    batches = EmbeddingBatcher(embedder, embed_batch_ms) if embedder else None
    others = [*getattr(backend, "others", ()), *([peer] if peer and peer.parallel else [])]
    scheduler = Scheduler(backend, max_queue, parallel, others)  # needs Python 3.10+
    auth = auth or Auth(None, api_key, None)
    usage_db = stats or Stats(os.path.join(HERE, "..", "logs", "stats.db"))
    deps = SimpleNamespace(
        backend=backend, embedder=embedder, batches=batches, manager=manager, backups=backups, auth=auth, usage_db=usage_db,
        monitor=ResourceMonitor(scheduler, adaptive_gpu and use_gpu), use_gpu=use_gpu, state={"sched": scheduler},
        port=port, host=host, public_url=public_url, default_max_tokens=default_max_tokens, owner_only=owner_only)

    app = FastAPI(title="llm_server", version=VERSION, lifespan=lifespan(deps))
    app.state.draining = False
    app.state.scheduler = scheduler
    app.state.router = Router(scheduler, peer)
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    answer_errors(app)
    add_guard(app, auth, cors)

    usage_db.recover()
    usage = Usage(usage_db, auth.accounts, backend)
    app.add_middleware(usage.quota_lifetime)
    app.state.runs = Runs(usage_db.path, usage.release, auth.accounts, scheduler.metrics.samples["follower_read_seconds"])
    app.state.runs.register(app)
    engines = Engines(app, backend, embedder, batches, usage, max_queue)
    vars(deps).update(
        user_of=usage.user_of, rec=usage.rec, enforce=usage.enforce, reserve=usage.reserve,
        check_member=usage.check_member, usage_recorder=usage.usage_recorder,
        allowed_collections=lambda request: api_requests.allowed_collections(usage.user_of(request)),
        server_tools_for=lambda request, wanted: api_requests.server_tools_for(usage.user_of(request), wanted),
        attached_files=api_requests.attached_files, user_text=api_requests.user_text, has_images=api_requests.has_images,
        clean_client_tools=api_requests.clean_client_tools, require_model=engines.require_model, do_embed=engines.do_embed)
    deps.generation = GenerationService(app.state.router, deps)
    deps.readers = [FolderWatch(shared.KB)] if shared.KB else []
    if shared.KB:
        shared.KB.index_busy = lambda: scheduler.interactive_pressure
    if shared.KB and getattr(args, "read_scans", True):
        deps.readers.append(ScanReader(shared.KB, backend, scheduler))
    for area in (api_monitor, api_accounts, api_roles, api_second_step, api_kb, api_admin, api_database, api_search, api_ollama, api_files, api_chat, api_responses):
        area.register(app, deps)
    app.add_route("/mcp", OfficeEndpoint(deps), methods=["POST"])
    return app
