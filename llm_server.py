#!/usr/bin/env python3
"""
llm_server.py - a small self-hosted LLM server.

Engines (picked from --model / --llama-server):
  * llama-server       --llama-server ./engine/llama-server.exe --model ./models/model.gguf
                       (runs the official llama.cpp server as the engine; used by the
                        Windows and Linux installers; --device cpu runs it without a GPU)
  * Echo (testing)     --model echo   (no model, repeats your message)

Features: chat web app at /, OpenAI- and Ollama-compatible APIs, web search and knowledge
base tools, accounts with per-member limits, API keys, request queue with parallel replies,
model manager, usage stats, backups. See README.md and CLAUDE.md.

Run:
  python llm_server.py serve --model echo
  python llm_server.py chat  --model ./models/model.gguf

Code layout: the application lives in the llmserver/ package next to this file, one module per
area (see llmserver/__init__.py). This file is the entry point the installers and scripts run,
and it preserves legacy exports, so `llm_server.<name>` works as before.
"""

# Standard library names historically available to scripts importing llm_server.
import argparse
import asyncio
import atexit
import hashlib
import hmac
import importlib
import json
import os
import re
import secrets
import shlex
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from typing import TYPE_CHECKING, Iterator, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:  # find the llmserver package next to this file, wherever we are started from
    sys.path.insert(0, HERE)

if __name__ == "__main__":  # the installers' questions need neither the app's packages nor its start-up time
    from llmserver import setup_info
    if sys.argv[1:2] and sys.argv[1] in setup_info.MODES:
        sys.exit(setup_info.main(sys.argv[1:]))
    if sys.argv[1:2] == ["write-settings"]:
        from llmserver import install_settings
        sys.exit(install_settings.main())
    if sys.argv[1:2] == ["restore"]:    # also works if the packages are broken
        from llmserver import backups
        sys.exit(backups.main(sys.argv[2:]))

# Keep the original single-file API stable when modules add imports or helpers.
# ruff: noqa: E402, F401
import llmserver
from llmserver import state as shared
from llmserver.backends import (
    Backend, text_only, EchoBackend, _free_port, _ENGINES, stop_all_engines, LlamaServerBackend,
    WATCHDOG_INTERVAL, WATCHDOG_MISSES, WATCHDOG_BACKOFF, WATCHDOG_MAX, WATCHDOG_WINDOW, ModelHolder,
    prompt_cache_mb, load_backend,
)
from llmserver.websearch import (
    BRAVE_ENDPOINT, DDG_ENDPOINT, WEB_TOOL, MAX_QUERIES, MAX_RESULTS, DDG_RETRY_PAUSE, UA, html_to_text,
    _RECENT, _YEAR, _FILLER, _SPACES, MAX_QUERY_CHARS, clean_query, _current_years, plan_queries,
    SearchBlocked, search_brave, search_ddg, BlockedAddress, public_ip, _fetch_exceptions, resolve_public,
    safe_get, fetch_page_text, search_one, web_search,
)
from llmserver.knowledge import KnowledgeBase, docs_tool
from llmserver.tools import (
    TOOL_ROUNDS, TOOL_CALLS, TOOL_TIMEOUT, TOOL_TIMEOUT_MAX, TOOL_OUTPUT, TOOL_OUTPUT_MAX, RESERVED_TOOLS, TOOL_NAME_RE,
    Tool, zone, ToolContext, AttachedFile, typed_text,
)
from llmserver.tool_files import FileStore, secrets_token
from llmserver.builtin_tools import (
    _CALC_FUNCS, _CALC_CONSTS, calculate, _tool_calculator, _tool_datetime, hosts_in, _same_site,
    _tool_read_url, builtin_tools,
)
from llmserver.tool_registry import TOOLS_README, load_plugin, ToolRegistry
from llmserver.tool_loop import _arg_summary, _add_usage, stream_with_tools
from llmserver.scheduler import _END, QueueFull, Scheduler
from llmserver.extract import (
    TEXT_EXTS, MAX_FILE_BYTES, MAX_FILE_CHARS, MAX_UNZIPPED_BYTES, MAX_XML_PART_BYTES, MAX_ZIP_ENTRIES,
    PREVIEW_ROWS, TABLE_EXTS, FileError, _decode_text, check_zip_size, extract_text, table_preview,
)
from llmserver.models import (
    HF_ENDPOINT, _SPLIT, gpu_memory, system_memory, physical_cores, detect_hardware, fit_label, HF_RESOLVE,
    VRAM_PRESETS, CPU_PRESETS, CPU_FALLBACK, recommend_cpu_settings, recommend_settings, ENGINE_DL,
    engine_asset_names, cuda_major_for_driver, ENGINE_TAG, ENGINE_CUDA_VERSIONS, ENGINE_SHA256, engine_for_tag,
    ModelManager,
)
from llmserver.accounts import (
    SESSION_DAYS, MIN_PASSWORD, LOCKOUT_FAILURES, LOCKOUT_SECONDS, hash_password, verify_password, read_json,
    write_json, _JSON_LOCK, update_json, DEFAULT_LIMITS, MESSAGE_ENDPOINTS, EXTRA_ENDPOINTS,
    EXTRAS_PER_MESSAGE, EXTRAS_FREE, Accounts, split_host_port, is_loopback_name, Auth, tailscale_exe,
    remote_info,
)
from llmserver.backups import Backups
from llmserver.stats import Stats
from llmserver.embeddings import EmbedHolder
from llmserver.ollama import ollama_time, ollama_messages, ollama_tool_calls, ThinkSplitter, lan_ip
from llmserver.api import build_app
from llmserver.cli import chat_loop, accounts_path, set_password, env, tools_dir, files_dir, log_tool_calls, main
from llmserver.state import SETTINGS, KB, TOOLS, FILES, READ_URL_ANY, MCP_CALLS_PER_MINUTE

if __name__ == "__main__":
    main()
