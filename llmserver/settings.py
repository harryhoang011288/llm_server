"""The server's settings, each defined once.

The command line (cli.py), the supervisor that starts an installed server from config.json (supervise.py) and the
check whether a running engine can stay after an update (takeover.py) all read this table. To add a setting, add a
line here and use args.<name>. This module imports nothing of the server, so the supervisor stays small."""
import argparse
import os
from typing import NamedTuple, Optional

DEFAULT_KV_CACHE = "q8_0"
KV_CACHE_TYPES = ("f16", "q8_0", "q4_0")
REPLIES = (1, 2, 3, 4, 6, 8)  # at the same time


class Setting(NamedTuple):
    name: str                       # in config.json and in args. The option is --name-with-dashes, LLM_NAME sets it too
    default: object
    help: str
    kind: type = str                # int, float, str, or bool for --name / --no-name
    choices: Optional[tuple] = None
    engine: tuple = ()              # the engines that must restart when it changes: "chat", "embed"
    page: bool = False              # Settings in the web page can change it, and restarts the engine for it
    config: bool = True             # an installed server takes it from config.json
    file: bool = False              # a file: an installed server leaves it out while it's missing

    @property
    def option(self):
        return "--" + self.name.replace("_", "-")


SETTINGS = [
    Setting("model", "echo", "Path to a .gguf file (with --llama-server), or 'echo' for testing"),
    Setting("ctx", 16384, "Context length", int, engine=("chat",), page=True),
    Setting("parallel", 2, "Replies generated at the same time (llama-server engine; context becomes a shared pool)", int,
            choices=REPLIES, engine=("chat",), page=True),
    Setting("host", "127.0.0.1", None),
    Setting("port", 8000, None, int),
    Setting("max_tokens", 1024, "Default reply length limit", int),
    Setting("max_queue", 96, "Max waiting requests across callers (0 for immediate starts only)", int),
    Setting("device", "gpu", "cpu = no GPU: the engine runs on the processor (same as --gpu-layers 0)", choices=("gpu", "cpu")),
    Setting("gpu_layers", -1, "Model layers to put on the GPU (-1 = all)", int, engine=("chat", "embed")),
    Setting("gpus", None, "One engine on each of these GPUs, by their numbers in nvidia-smi, e.g. 0,1. The model must fit "
            "on each. The first gets the requests, the others what it has no room for", engine=("chat",)),
    Setting("threads", 0, "CPU threads for the engine (0 = automatic, respects Linux CPU limits)", int, engine=("chat", "embed")),
    Setting("kv_cache", DEFAULT_KV_CACHE, "KV cache type for the chat engine: q8_0 (default) takes about half the memory "
            "of f16, so the same memory holds about twice the context", choices=KV_CACHE_TYPES, engine=("chat",), page=True),
    Setting("auto_ctx", False, "Use --ctx as a ceiling and reduce it on GPU memory pressure at startup", bool,
            engine=("chat",), page=True),
    Setting("auto_batch", False, "Choose GPU prompt batches on startup and reduce them on allocation failure", bool, engine=("chat",)),
    Setting("batch_size", None, "llama.cpp prompt batch tokens (use with --ubatch-size)", int, engine=("chat",)),
    Setting("ubatch_size", None, "Physical prompt microbatch tokens (defaults to engine tuning)", int, engine=("chat",)),
    Setting("adaptive_draft", False, "Tune speculative decoding on idle engine reloads using recent acceptance", bool,
            engine=("chat",), page=True),
    Setting("adaptive_gpu", False, "Temporarily reduce admission when GPU memory is nearly full", bool),
    Setting("prompt_cache_mb", None, "Chat prompt cache in MB (default: automatic, 0 disables reuse)", int,
            engine=("chat",), page=True),
    Setting("first_token_timeout", None, "Seconds to first engine output per round (GPU 180, CPU 600)", float, engine=("chat",)),
    Setting("idle_timeout", None, "Seconds between engine outputs (GPU 60, CPU 120)", float, engine=("chat",)),
    Setting("embed_batch_ms", 4.0, "Window for combining API embedding requests in milliseconds (0 disables)", float),
    Setting("shutdown_grace", 12, "Seconds for accepted requests to finish at shutdown (1-15)", int),
    Setting("mcp_worker_port", 8002, "Private loopback port for Office execution (0 picks an available port)", int),
    Setting("llama_server", None, "Path to llama-server(.exe): use the official llama.cpp server as engine"),
    Setting("llama_args", "", "Extra arguments passed to llama-server", engine=("chat",)),
    Setting("mmproj", None, "Vision projector .gguf for llama-server (enables images)", file=True),
    Setting("draft_model", None, "Small .gguf of the main model's family that guesses ahead (faster replies on a GPU)", page=True),
    Setting("draft", True, "Use the draft model (--no-draft leaves it set up; Settings can turn it on)", bool,
            engine=("chat",), page=True),
    Setting("embed_model", None, "Embedding .gguf for /v1/embeddings (runs a second, small llama-server)", file=True),
    Setting("read_scans", True, "Let the chat model read scanned pages of the knowledge base when it has time", bool),
    Setting("api_key", None, None, config=False),  # cli.py reads it from config.json: other programs can see a command line
    Setting("proxy_port", 0, "Also listen on 127.0.0.1:<port> for an HTTPS reverse proxy (Caddy). Requests there "
            "never get this PC's admin trust; their address comes from X-Forwarded-For", int),
    Setting("public_url", None, "The server's public https:// address (shown in Apps and devices)"),
    Setting("backup_dir", None, "Folder for daily backups (off when not set)"),
    Setting("backup_keep", 14, "How many backups to keep", int),
    Setting("backup_hour", 3, "Hour of the day (local time) for the daily backup", int),
    # An installed server gets these from its own folders, not from config.json.
    Setting("password", None, "Sign-in password for other devices (better: set-password with --config)", config=False),
    Setting("config", None, "JSON settings file to update when you switch models", config=False),
    Setting("models_dir", None, "Folder the model manager uses (default: the model's folder)", config=False),
    Setting("kb_dir", None, "Folder for the knowledge base (default: ../knowledge next to the app)", config=False),
    Setting("tools_dir", None, "Folder with tool plugins (*.py) (default: tools next to --config)", config=False),
    Setting("stats_db", None, "SQLite file for usage stats (default: logs/stats.db)", config=False),
    Setting("log_dir", None, "Where llama-server.log is written", engine=("chat", "embed"), config=False),
]
PAGE = tuple(s.name for s in SETTINGS if s.page)
# For an installed server whose config.json lacks them. LLM_HOST and the like in the environment don't change these.
INSTALLED = {"ctx": 16384, "parallel": 2, "host": "127.0.0.1", "port": 8000, "max_tokens": 4096, "backup_keep": 14, "backup_hour": 3}


def env(name, default):
    return os.environ.get(f"LLM_{name}", default)


def engine_settings(kind):
    return tuple(s.name for s in SETTINGS if kind in s.engine)


def add_options(parser):
    """The command line options, with LLM_<NAME> in the environment as their defaults."""
    for s in SETTINGS:
        given = env(s.name.upper(), None)
        if s.kind is bool:
            default = s.default if given is None else given.lower() in ("1", "true", "yes", "on")
            parser.add_argument(s.option, action=argparse.BooleanOptionalAction, default=default, help=s.help)
        else:  # argparse converts a default that is text, and reports one that doesn't fit
            parser.add_argument(s.option, type=s.kind, choices=s.choices, default=given or s.default, help=s.help)


def options(cfg):
    """The same settings from config.json, as command line options."""
    out = []
    if not (cfg.get("batch_size") and cfg.get("ubatch_size")):    # the server refuses one without the other
        cfg = {k: v for k, v in cfg.items() if k not in ("batch_size", "ubatch_size")}
    for s in SETTINGS:
        value = cfg.get(s.name, INSTALLED.get(s.name))
        if not s.config or value is None or value == "" or (s.file and not os.path.exists(value)):
            continue
        if s.kind is bool:
            if isinstance(value, bool):
                out.append(s.option if value else "--no-" + s.option[2:])
            continue
        value = str(int(value) if s.kind is int and isinstance(value, float) else value)
        out += [f"{s.option}={value}"] if value.startswith("-") else [s.option, value]
    return out
