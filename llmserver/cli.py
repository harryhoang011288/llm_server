"""Command line: terminal chat, set-password and the other modes, main()."""

import argparse
import logging
import math
import os
import sys
import threading
import time
from typing import Optional

from . import handover, takeover
from . import state as shared
from .paths import HERE
from .releases import VERSION
from .accounts import Accounts, Auth, MIN_PASSWORD, is_loopback_name, read_json, split_host_port
from .api import build_app
from .backends import DEFAULT_KV_CACHE, KV_CACHE_TYPES, Backend, ModelHolder, load_backend
from .backups import Backups
from .embeddings import EmbedHolder
from .knowledge import KnowledgeBase
from .models import ModelManager
from .stats import Stats
from .tool_files import FileStore
from .tool_registry import ToolRegistry


def log_tool_calls():
    """Print the Office tools' audit lines (account, operation, outcome; never arguments or file contents).
    Python drops INFO messages unless a handler asks for them."""
    audit = logging.getLogger("llmserver.office_mcp")
    if sys.stdout and not audit.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        audit.addHandler(handler)
        audit.setLevel(logging.INFO)
        audit.propagate = False


def chat_loop(backend: Backend, system: Optional[str], max_tokens: int):
    history = [{"role": "system", "content": system}] if system else []
    print("Type your message. Commands: /reset, /quit")
    while True:
        try:
            user = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user:
            continue
        if user == "/quit":
            break
        if user == "/reset":
            history = history[:1] if system else []
            print("(history cleared)")
            continue
        history.append({"role": "user", "content": user})
        print("AI: ", end="", flush=True)
        reply = ""
        for piece in backend.stream(history, threading.Event(), max_tokens=max_tokens):
            if isinstance(piece, dict):
                continue
            print(piece, end="", flush=True)
            reply += piece
        print()
        if "</think>" in reply:  # keep only the answer in the history
            reply = reply.split("</think>", 1)[1].strip()
        history.append({"role": "assistant", "content": reply})


# =============================================================== main

def accounts_path(config_path: Optional[str]) -> str:
    """accounts.db lives next to the settings file (or in ../data)."""
    base = os.path.dirname(os.path.abspath(config_path)) if config_path else os.path.join(HERE, "..", "data")
    return os.path.join(base, "accounts.db")


def set_password(config_path: Optional[str], remove: bool = False, username: Optional[str] = None):
    """Sets a user's sign-in password (the admin's by default)."""
    import getpass
    if not config_path:
        sys.exit("set-password needs --config <settings.json>")
    acc = Accounts(accounts_path(config_path), config_path)
    u = acc.by_name(username) if username else acc.admin()
    if not u:
        sys.exit(f"No user named {username}")
    if remove:
        acc.set_password(u["id"], None)
        print(f"Password removed for {u['username']}.")
        return
    pw = os.environ.get("LLM_NEW_PASSWORD")
    if pw is not None:
        if len(pw) < MIN_PASSWORD:
            sys.exit(f"Password must be at least {MIN_PASSWORD} characters")
    else:
        print(f"Setting the password for '{u['username']}' (use this name to sign in).")
        while True:
            pw = getpass.getpass(f"New password (at least {MIN_PASSWORD} characters): ")
            if len(pw) < MIN_PASSWORD:
                print("Too short, try again.")
                continue
            if getpass.getpass("Repeat it: ") != pw:
                print("They don't match, try again.")
                continue
            break
    acc.set_password(u["id"], pw)
    print(f"Password saved for '{u['username']}'. Devices signed in as {u['username']} must sign in again.")


def env(name, default):
    return os.environ.get(f"LLM_{name}", default)


def tools_dir(args) -> str:
    """The plugin folder: --tools-dir, else tools\\ in the data folder (next to config.json)."""
    if args.tools_dir:
        return args.tools_dir
    base = os.path.dirname(os.path.abspath(args.config)) if args.config else os.path.join(HERE, "..")
    return os.path.join(base, "tools")


def files_dir(args) -> str:
    """Files for tools (kept attachments, files tools made): files\\ in the data folder."""
    if os.environ.get("LLM_FILES_DIR"):
        return os.environ["LLM_FILES_DIR"]
    base = os.path.dirname(os.path.abspath(args.config)) if args.config else os.path.join(HERE, "..")
    return os.path.join(base, "files")


def main():
    p = argparse.ArgumentParser(description="Small self-hosted LLM server")
    p.add_argument("--version", action="version", version=f"LLM Server {VERSION}")
    p.add_argument("mode", choices=["serve", "chat", "set-password", "backup"], nargs="?", default="serve",
                   help="Also recommend, hardware and engine-pick, for the installers (see each one's --help)")
    p.add_argument("--model", default=env("MODEL", "echo"),
                   help="Path to a .gguf file (with --llama-server), or 'echo' for testing")
    p.add_argument("--ctx", type=int, default=int(env("CTX", 16384)),
                   help="Context length")
    p.add_argument("--gpu-layers", type=int, default=int(env("GPU_LAYERS", -1)),
                   help="Model layers to put on the GPU (-1 = all)")
    p.add_argument("--device", choices=["gpu", "cpu"], default=env("DEVICE", "gpu"),
                   help="cpu = no GPU: the engine runs on the processor (same as --gpu-layers 0)")
    p.add_argument("--threads", type=int, default=int(env("THREADS", 0)),
                   help="CPU threads for the engine (0 = automatic, respects Linux CPU limits)")
    p.add_argument("--kv-cache", choices=list(KV_CACHE_TYPES), default=env("KV_CACHE", DEFAULT_KV_CACHE),
                   help="KV cache type for the chat engine: q8_0 (default) takes about half the memory "
                        "of f16, so the same memory holds about twice the context")
    p.add_argument("--host", default=env("HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(env("PORT", 8000)))
    p.add_argument("--mcp-worker-port", type=int, default=int(env("MCP_WORKER_PORT", 8002)),
                   help="Private loopback port for Office execution (0 picks an available port)")
    p.add_argument("--api-key", default=env("API_KEY", None) or None)
    p.add_argument("--password", default=env("PASSWORD", None) or None,
                   help="Sign-in password for other devices (better: set-password with --config)")
    p.add_argument("--remove", action="store_true", help="With set-password: remove the password")
    p.add_argument("--user", default=None, help="With set-password: whose password (default: the admin)")
    p.add_argument("--parallel", type=int, default=int(env("PARALLEL", 2)), choices=[1, 2, 3, 4],
                   help="Replies generated at the same time (llama-server engine; context becomes a shared pool)")
    p.add_argument("--max-queue", type=int, default=int(env("MAX_QUEUE", 16)),
                   help="Max requests waiting before new ones get HTTP 503")
    p.add_argument("--auto-ctx", action=argparse.BooleanOptionalAction,
                   default=env("AUTO_CTX", "0").lower() in ("1", "true", "yes", "on"),
                   help="Use --ctx as a ceiling and reduce it on GPU memory pressure at startup")
    p.add_argument("--adaptive-draft", action=argparse.BooleanOptionalAction,
                   default=env("ADAPTIVE_DRAFT", "0").lower() in ("1", "true", "yes", "on"),
                   help="Tune speculative decoding on idle engine reloads using recent acceptance")
    p.add_argument("--adaptive-gpu", action=argparse.BooleanOptionalAction,
                   default=env("ADAPTIVE_GPU", "0").lower() in ("1", "true", "yes", "on"),
                   help="Temporarily reduce admission when GPU memory is nearly full")
    p.add_argument("--shutdown-grace", type=int, default=env("SHUTDOWN_GRACE", "12"),
                   help="Seconds for accepted requests to finish at shutdown (1-15)")
    p.add_argument("--prompt-cache-mb", type=int, default=env("PROMPT_CACHE_MB", None),
                   help="Chat prompt cache in MB (default: automatic, 0 disables reuse)")
    p.add_argument("--embed-batch-ms", type=float, default=env("EMBED_BATCH_MS", "4"),
                   help="Window for combining API embedding requests in milliseconds (0 disables)")
    p.add_argument("--first-token-timeout", type=float, default=env("FIRST_TOKEN_TIMEOUT", None),
                   help="Seconds to first engine output per round (GPU 180, CPU 600)")
    p.add_argument("--idle-timeout", type=float, default=env("IDLE_TIMEOUT", None),
                   help="Seconds between engine outputs (GPU 60, CPU 120)")
    p.add_argument("--max-tokens", type=int, default=int(env("MAX_TOKENS", 1024)),
                   help="Default reply length limit")
    p.add_argument("--system", default=None, help="System prompt (chat mode)")
    p.add_argument("--llama-server", default=env("LLAMA_SERVER", None),
                   help="Path to llama-server(.exe): use the official llama.cpp server as engine")
    p.add_argument("--llama-args", default=env("LLAMA_ARGS", ""),
                   help="Extra arguments passed to llama-server")
    p.add_argument("--auto-batch", action=argparse.BooleanOptionalAction,
                   default=env("AUTO_BATCH", "0").lower() in ("1", "true", "yes", "on"),
                   help="Choose GPU prompt batches on startup and reduce them on allocation failure")
    p.add_argument("--batch-size", type=int, default=env("BATCH_SIZE", None),
                   help="llama.cpp prompt batch tokens (use with --ubatch-size)")
    p.add_argument("--ubatch-size", type=int, default=env("UBATCH_SIZE", None),
                   help="Physical prompt microbatch tokens (defaults to engine tuning)")
    p.add_argument("--mmproj", default=env("MMPROJ", None),
                   help="Vision projector .gguf for llama-server (enables images)")
    p.add_argument("--draft-model", default=env("DRAFT_MODEL", None),
                   help="Small .gguf of the main model's family that guesses ahead (faster replies on a GPU)")
    p.add_argument("--no-draft", dest="draft", action="store_false",
                   help="Don't use the draft model (it stays set up; Settings can turn it on)")
    p.add_argument("--models-dir", default=env("MODELS_DIR", None),
                   help="Folder the model manager uses (default: the model's folder)")
    p.add_argument("--config", default=env("CONFIG", None),
                   help="JSON settings file to update when you switch models")
    p.add_argument("--embed-model", default=env("EMBED_MODEL", None),
                   help="Embedding .gguf for /v1/embeddings (runs a second, small llama-server)")
    p.add_argument("--stats-db", default=env("STATS_DB", None),
                   help="SQLite file for usage stats (default: logs/stats.db)")
    p.add_argument("--kb-dir", default=env("KB_DIR", None),
                   help="Folder for the knowledge base (default: ../knowledge next to the app)")
    p.add_argument("--tools-dir", default=env("TOOLS_DIR", None),
                   help="Folder with tool plugins (*.py) (default: tools next to --config)")
    p.add_argument("--no-cors", action="store_true", help="Don't let browser apps on other sites call the API")
    p.add_argument("--log-dir", default=env("LOG_DIR", None),
                   help="Where llama-server.log is written")
    p.add_argument("--proxy-port", type=int, default=int(env("PROXY_PORT", 0)) or None,
                   help="Also listen on 127.0.0.1:<port> for an HTTPS reverse proxy (Caddy). Requests there "
                        "never get this PC's admin trust; their address comes from X-Forwarded-For")
    p.add_argument("--public-url", default=env("PUBLIC_URL", None),
                   help="The server's public https:// address (shown in Connect an app)")
    p.add_argument("--backup-dir", default=env("BACKUP_DIR", None),
                   help="Folder for daily backups (off when not set)")
    p.add_argument("--backup-keep", type=int, default=int(env("BACKUP_KEEP", 14)),
                   help="How many backups to keep")
    p.add_argument("--backup-hour", type=int, default=int(env("BACKUP_HOUR", 3)),
                   help="Hour of the day (local time) for the daily backup")
    args = p.parse_args()
    if args.batch_size is not None or args.ubatch_size is not None:
        if not (args.batch_size and args.ubatch_size and 1 <= args.ubatch_size <= args.batch_size <= args.ctx):
            p.error("Require 1 <= ubatch-size <= batch-size <= ctx")
    if not 1 <= args.shutdown_grace <= 15:
        p.error("--shutdown-grace must be between 1 and 15 seconds")
    if args.prompt_cache_mb is not None and args.prompt_cache_mb < 0:
        p.error("--prompt-cache-mb must be non-negative")
    if not 0 <= args.embed_batch_ms <= 1000:
        p.error("--embed-batch-ms must be between 0 and 1000")
    for name in ("first_token_timeout", "idle_timeout"):
        value = getattr(args, name)
        if value is not None and (not math.isfinite(value) or value <= 0):
            p.error(f"--{name.replace('_', '-')} must be a finite positive number")
    if args.device == "cpu":
        args.gpu_layers = 0

    if args.mode == "set-password":
        set_password(args.config, args.remove, args.user)
        return

    def stats_path():
        return args.stats_db or os.path.join(args.log_dir or os.path.join(HERE, "..", "logs"), "stats.db")

    def make_backups():
        if not args.backup_dir:
            return None
        return Backups(args.backup_dir, args.config, stats_path(),
                       args.kb_dir or os.path.join(HERE, "..", "knowledge"),
                       args.backup_keep, args.backup_hour, args.log_dir)

    if args.mode == "backup":  # one backup now (also works while the server runs)
        if not args.config or not args.backup_dir:
            sys.exit("backup needs --config <settings.json> and --backup-dir <folder>")
        # The data folder is the one with config.json: its logs (stats.db) and knowledge base,
        # unless given (an install keeps them there; the app folder may be elsewhere).
        data = os.path.dirname(os.path.abspath(args.config))
        args.log_dir = args.log_dir or os.path.join(data, "logs")
        args.kb_dir = args.kb_dir or os.path.join(data, "knowledge")
        r = make_backups().run()
        print(f"Backup written: {os.path.join(args.backup_dir, r['file'])} ({r['size'] // 1024} KB)")
        return

    if args.mode == "chat":
        backend = load_backend(args)
        print(f"Model ready: {backend.name}")
        chat_loop(backend, args.system, args.max_tokens)
        return

    import asyncio
    import uvicorn
    if not 0 <= args.mcp_worker_port <= 65535 or (
            args.mcp_worker_port and args.mcp_worker_port in (args.port, args.proxy_port)):
        p.error("--mcp-worker-port must be 0-65535 and distinct from the API and proxy ports")
    if args.proxy_port:
        if not is_loopback_name(split_host_port(args.host)[0]):
            # Behind the proxy, the server itself must only be reachable from this machine.
            sys.exit(f"--proxy-port needs --host 127.0.0.1 (not {args.host}): the proxy is the only way in")
        if args.proxy_port == args.port:
            sys.exit("--proxy-port must differ from --port")
        Auth.proxy_port = args.proxy_port
    peer = None
    if env("INFERENCE_URL", None):
        from .routing import Peer
        try:
            peer = Peer(env("INFERENCE_URL", ""), env("INFERENCE_MODEL", ""),
                        os.environ.pop("LLM_INFERENCE_KEY", ""))
        except ValueError as exc:
            p.error(str(exc))
    ready = takeover.take(args)  # engines an update has kept running
    backend = ModelHolder(args, ready.get("chat"))  # loads in the background
    models_dir = args.models_dir or (os.path.dirname(os.path.abspath(args.model))
                                     if os.path.isfile(args.model) else os.path.join(HERE, "models"))
    manager = ModelManager(backend, models_dir, args.config)
    accounts = Accounts(accounts_path(args.config), args.config)
    auth = Auth(args.config, args.api_key, args.password, accounts)
    if read_json(args.config).get("brave_api_key"):
        shared.SETTINGS["brave_api_key"] = read_json(args.config)["brave_api_key"]
    stats = Stats(stats_path())
    embedder = EmbedHolder(args, ready.get("embed")) if args.embed_model else None
    shared.KB = KnowledgeBase(args.kb_dir or os.path.join(HERE, "..", "knowledge"), embedder)
    shared.TOOLS = ToolRegistry(tools_dir(args), args.config)
    cfg = read_json(args.config) if args.config else {}
    try:
        shared.FILES = FileStore(files_dir(args), cfg.get("files_keep_days", 7), cfg.get("files_quota_mb", 200))
    except OSError as e:
        print(f"File storage for tools is off: {e}")
    if shared.FILES and shared.TOOLS.mcp_tools:
        from .office_worker import OfficeWorker
        shared.OFFICE_WORKER = OfficeWorker(args.mcp_worker_port, shared.FILES)
    shared.READ_URL_ANY = bool(read_json(args.config).get("read_url_any_link"))
    calls = cfg.get("mcp_calls_per_minute")
    shared.MCP_CALLS_PER_MINUTE = calls if isinstance(calls, int) else shared.MCP_CALLS_PER_MINUTE
    log_tool_calls()
    parallel = args.parallel if (args.llama_server or args.model == "echo") else 1
    backups = make_backups()
    if backups:
        backups.start_schedule()
    app = build_app(backend, args.api_key, args.max_queue, args.max_tokens, manager, parallel, auth, args.port,
                    stats, embedder, args.host, not args.no_cors, args.public_url, backups,
                    embed_batch_ms=args.embed_batch_ms, adaptive_gpu=args.adaptive_gpu, peer=peer)
    print(f"LLM Server {VERSION}", flush=True)
    print(f"Web chat:  http://{args.host}:{args.port}/")
    # Forwarding headers are handled by Auth (only believed from the proxy's port), not by uvicorn.
    class Server(uvicorn.Server):
        door = asked = None

        async def startup(self, sockets=None):
            await super().startup(sockets=[])   # the Door accepts instead of uvicorn's own listeners
            loop = asyncio.get_running_loop()

            def protocol():
                return self.config.http_protocol_class(config=self.config, server_state=self.server_state,
                                                       app_state=self.lifespan.state, _loop=loop)
            self.door = handover.Door(sockets, protocol, loop)
            self._log_started_message(sockets)

        def idle(self):
            sched = app.state.scheduler
            # Requests still being read or answered count too, but not a page's endless event stream.
            return not (sched.active or sched.waiting or
                        (self.server_state.tasks and time.monotonic() < self.handed_over + 5))

        def port_changed(self, given):
            """The update's helper holds the port now: visitors who are still connected come back through it."""
            self.handed_over = time.monotonic()
            takeover.handed(given)
            close = (b"connection", b"close")
            for place, name in ((self.config, "encoded_headers"), (self.server_state, "default_headers")):
                setattr(place, name, [h for h in getattr(place, name) if h != close] + [close] * given)

        async def shutdown(self, sockets=None):
            if self.door:
                await asyncio.to_thread(self.door.close)
            app.state.draining = True
            timer = asyncio.get_running_loop().call_later(args.shutdown_grace, app.state.router.expire)
            try:
                await super().shutdown(sockets=sockets)
            finally:
                timer.cancel()

        async def on_tick(self, counter):
            # A Windows desktop supervisor runs without a console for Ctrl+Break.
            if os.name == "nt" and args.log_dir and counter % 5 == 0:
                marker = os.path.join(args.log_dir, f"stop-{os.getpid()}.request")
                if os.path.isfile(marker):
                    try:
                        os.remove(marker)
                    except OSError:
                        pass  # stop.ps1 also removes the marker
                    return True
            if args.log_dir and counter % 5 == 0 and getattr(backend, "status", "ok") == "ok":
                note = handover.read(args.log_dir)  # an update asks for the port
                if note and not note.get("held") and note.get("name") != self.asked:
                    self.asked = note.get("name")
                    threading.Thread(target=handover.offer, daemon=True,
                                     args=(args.log_dir, self.door, self.idle, self.port_changed,
                                           lambda pid: takeover.offer(pid, backend, embedder))).start()
            return await super().on_tick(counter)

    config = uvicorn.Config(app, host=args.host, port=args.port, proxy_headers=False,
                            timeout_graceful_shutdown=args.shutdown_grace + 1)
    if args.proxy_port:
        print(f"For the HTTPS proxy: http://127.0.0.1:{args.proxy_port}/" +
              (f"  (public address {args.public_url})" if args.public_url else ""))
    ports = [args.port] + ([args.proxy_port] if args.proxy_port else [])
    sockets = handover.take(args.log_dir, args.host, ports) or [
        *listen_or_exit(args.host, args.port), *(listen_or_exit("127.0.0.1", args.proxy_port) if args.proxy_port else [])]
    Server(config).run(sockets=sockets)


def listen_or_exit(host: str, port: int):
    try:
        return handover.listen(host, port)
    except OSError as e:
        sys.exit(f"Can't listen on {host}:{port}: {e}")
