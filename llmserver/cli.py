"""Command line: terminal chat, set-password and the other modes, main()."""

import argparse
import logging
import math
import os
import re
import sys
import threading
from typing import Optional

from . import handover, takeover
from . import state as shared
from .paths import HERE
from .releases import VERSION
from .accounts import Accounts, Auth, MIN_PASSWORD, is_loopback_name, read_json, split_host_port
from .api import build_app
from .backends import Backend, ModelHolder, load_backend
from .backups import Backups
from .embeddings import EmbedHolder
from .knowledge import KnowledgeBase
from .models import ModelManager
from .overflow import SecondEngine
from .settings import add_options, env, options
from .sql_server import SqlServer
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
        acc.set_second_step(u["id"], None)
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
    if u["second_step"]:    # the way back in after losing the phone and the recovery codes
        acc.set_second_step(u["id"], None)
        print("The second sign-in step is off now. Turn it on again in Settings.")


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


def search_dir(args) -> str:
    """The server's own web index: search\\ in the data folder. Backups leave it out, since it can be built again."""
    base = os.path.dirname(os.path.abspath(args.config)) if args.config else os.path.join(HERE, "..")
    return os.path.join(base, "search")


def start_web_index(args, settings):
    """Opens the web index and applies its settings (config web_index). Without it, web search asks the backup engine."""
    from . import web_settings
    from .web_answers import OwnSearch
    from .web_index import WebIndex
    try:
        index = WebIndex(search_dir(args))
        settings = web_settings.clean(settings)
        shared.SETTINGS["search_backup"] = settings["backup"]
        web_settings.apply(index, settings)
        shared.OWN_SEARCH = OwnSearch(index)
        if index.sites():
            threading.Thread(target=index.warm, daemon=True, name="web-warm").start()
    except Exception as e:      # a damaged file or a setting somebody wrote by hand: the server must still start
        print(f"The web index is off: {e}", flush=True)


def parse(argv=None):
    """The command line. Returns the arguments and a function that ends with an error about them."""
    p = argparse.ArgumentParser(description="Small self-hosted LLM server")
    p.add_argument("--version", action="version", version=f"LLM Server {VERSION}")
    p.add_argument("mode", choices=["serve", "chat", "set-password", "backup", "measure"], nargs="?",
                   default="serve", help="Also recommend, hardware and engine-pick, for the installers (see each one's --help)")
    add_options(p)  # settings.py
    p.add_argument("--remove", action="store_true", help="With set-password: remove the password")
    p.add_argument("--user", default=None, help="With set-password: whose password (default: the admin)")
    p.add_argument("--system", default=None, help="System prompt (chat mode)")
    p.add_argument("--no-cors", action="store_true", help="Don't let browser apps on other sites call the API")
    p.add_argument("--complete", action="store_true", help="With backup: put the documents into the zip too, so that it can be moved alone")
    p.add_argument("--save", action="store_true", help="With measure: use the settings it found")
    args = p.parse_args(argv)
    if args.mode == "measure" and args.config:  # like the installed server: with the settings of config.json
        args = p.parse_args(options(read_json(args.config)) + (sys.argv[1:] if argv is None else argv))
    if args.gpus and not re.fullmatch(r"\d+( *, *\d+)*", args.gpus):
        p.error("--gpus takes numbers, e.g. 0,1")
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
    return args, p.error


def stats_path(args):
    return args.stats_db or os.path.join(args.log_dir or os.path.join(HERE, "..", "logs"), "stats.db")


def make_backups(args):
    if not args.backup_dir:
        return None
    return Backups(args.backup_dir, args.config, stats_path(args), args.kb_dir or os.path.join(HERE, "..", "knowledge"),
                   args.backup_keep, args.backup_hour, args.log_dir)


def backup_now(args):
    """One backup now (also works while the server runs)."""
    if not args.config or not args.backup_dir:
        sys.exit("backup needs --config <settings.json> and --backup-dir <folder>")
    # The data folder is the one with config.json: its logs (stats.db) and knowledge base,
    # unless given (an install keeps them there; the app folder may be elsewhere).
    data = os.path.dirname(os.path.abspath(args.config))
    args.log_dir = args.log_dir or os.path.join(data, "logs")
    args.kb_dir = args.kb_dir or os.path.join(data, "knowledge")
    r = make_backups(args).run(complete=args.complete)
    print(f"Backup written: {os.path.join(args.backup_dir, r['file'])} ({r['size'] // 1024} KB)")


def main():
    args, error = parse()
    if args.mode == "set-password":
        set_password(args.config, args.remove, args.user)
    elif args.mode == "backup":
        backup_now(args)
    elif args.mode == "measure":
        from . import measure
        measure.main(args)
    elif args.mode == "chat":
        backend = load_backend(args)
        print(f"Model ready: {backend.name}")
        chat_loop(backend, args.system, args.max_tokens)
    else:
        serve(args, error)


def make_app(args, error):
    """The app with everything behind it: engines, accounts, usage, documents, tools and backups."""
    peer = None
    if env("INFERENCE_URL", None):
        from .routing import Peer
        try:
            peer = Peer(env("INFERENCE_URL", ""), env("INFERENCE_MODEL", ""),
                        os.environ.pop("LLM_INFERENCE_KEY", ""), max(0, int(env("INFERENCE_OVERFLOW", 0))))
        except ValueError as exc:
            error(str(exc))
    ready = takeover.take(args)  # engines an update has kept running
    backend = ModelHolder(args, ready.get("chat"))  # loads in the background
    if args.llama_server and args.gpu_layers != 0:
        backend.others = [SecondEngine(backend, gpu.strip()) for gpu in (args.gpus or "").split(",")[1:]]
    models_dir = args.models_dir or (os.path.dirname(os.path.abspath(args.model))
                                     if os.path.isfile(args.model) else os.path.join(HERE, "models"))
    manager = ModelManager(backend, models_dir, args.config)
    accounts = Accounts(accounts_path(args.config), args.config)
    saved = read_json(args.config)
    api_key = args.api_key or saved.get("api_key")
    auth = Auth(args.config, str(api_key) if api_key else None, args.password, accounts)
    if saved.get("brave_api_key"):
        shared.SETTINGS["brave_api_key"] = saved["brave_api_key"]
    start_web_index(args, saved.get("web_index"))
    stats = Stats(stats_path(args))
    embedder = EmbedHolder(args, ready.get("embed")) if args.embed_model else None
    shared.KB = KnowledgeBase(args.kb_dir or os.path.join(HERE, "..", "knowledge"), embedder)
    shared.DATABASE = SqlServer(os.path.dirname(os.path.abspath(args.config)) if args.config else None)
    shared.TOOLS = ToolRegistry(tools_dir(args), args.config)
    cfg = read_json(args.config) if args.config else {}
    try:
        shared.FILES = FileStore(files_dir(args), cfg.get("files_keep_days", 7), cfg.get("files_quota_mb", 200))
    except OSError as e:
        print(f"File storage for tools is off: {e}")
    if shared.FILES and shared.TOOLS.mcp_tools:
        from .office_worker import OfficePool
        shared.OFFICE_WORKER = OfficePool(args.mcp_worker_port, shared.FILES)
    shared.READ_URL_ANY = bool(read_json(args.config).get("read_url_any_link"))
    calls = cfg.get("mcp_calls_per_minute")
    shared.MCP_CALLS_PER_MINUTE = calls if isinstance(calls, int) else shared.MCP_CALLS_PER_MINUTE
    log_tool_calls()
    parallel = args.parallel if (args.llama_server or args.model == "echo") else 1
    backups = make_backups(args)
    if backups:
        backups.start_schedule()
    app = build_app(backend, auth.api_key, args.max_queue, args.max_tokens, manager, parallel, auth, args.port,
                    stats, embedder, args.host, not args.no_cors, args.public_url, backups,
                    embed_batch_ms=args.embed_batch_ms, adaptive_gpu=args.adaptive_gpu, peer=peer)
    return app, backend, embedder


def serve(args, error):
    import uvicorn
    from .server import Server
    if not 0 <= args.mcp_worker_port <= 65535 or (
            args.mcp_worker_port and args.mcp_worker_port in (args.port, args.proxy_port)):
        error("--mcp-worker-port must be 0-65535 and distinct from the API and proxy ports")
    if args.proxy_port:
        if not is_loopback_name(split_host_port(args.host)[0]):
            # Behind the proxy, the server itself must only be reachable from this machine.
            sys.exit(f"--proxy-port needs --host 127.0.0.1 (not {args.host}): the proxy is the only way in")
        if args.proxy_port == args.port:
            sys.exit("--proxy-port must differ from --port")
        Auth.proxy_port = args.proxy_port
    app, backend, embedder = make_app(args, error)
    print(f"LLM Server {VERSION}", flush=True)
    print(f"Web chat:  http://{args.host}:{args.port}/")
    # Forwarding headers are handled by Auth (only believed from the proxy's port), not by uvicorn.
    config = uvicorn.Config(app, host=args.host, port=args.port, proxy_headers=False,
                            timeout_graceful_shutdown=args.shutdown_grace + 1)
    if args.proxy_port:
        print(f"For the HTTPS proxy: http://127.0.0.1:{args.proxy_port}/" +
              (f"  (public address {args.public_url})" if args.public_url else ""))
    ports = [args.port] + ([args.proxy_port] if args.proxy_port else [])
    sockets = handover.take(args.log_dir, args.host, ports) or [
        *listen_or_exit(args.host, args.port), *(listen_or_exit("127.0.0.1", args.proxy_port) if args.proxy_port else [])]
    Server(config, args, backend, embedder).run(sockets=sockets)


def listen_or_exit(host: str, port: int):
    try:
        return handover.listen(host, port)
    except OSError as e:
        sys.exit(f"Can't listen on {host}:{port}: {e}")
