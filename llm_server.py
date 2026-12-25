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
area (see llmserver/__init__.py). This file is the entry point the installers and scripts run.
"""
import os
import sys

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

# The tests load this file and take these names from it. A script imports from llmserver/ itself, for example
# `from llmserver.scheduler import Scheduler`.
# ruff: noqa: E402, F401
from llmserver.backends import load_backend, prompt_cache_mb, text_only
from llmserver.websearch import (
    BlockedAddress, clean_query, fetch_page_text, html_to_text, plan_queries, public_ip, resolve_public, safe_get, search_ddg,
)
from llmserver.tools import ToolContext
from llmserver.tool_files import FileStore
from llmserver.builtin_tools import _same_site, _tool_datetime, _tool_read_url, calculate, hosts_in
from llmserver.tool_registry import ToolRegistry
from llmserver.extract import FileError, extract_text
from llmserver.raw_files import MAX_FILE_BYTES, MAX_UNZIPPED_BYTES, MAX_XML_PART_BYTES
from llmserver.models import (
    ENGINE_TAG, detect_hardware, engine_for_tag, fit_label, recommend_cpu_settings, recommend_settings,
)
from llmserver.accounts import (
    Accounts, Auth, hash_password, is_loopback_name, read_json, split_host_port, update_json, verify_password, write_json,
)
from llmserver.backups import Backups
from llmserver.stats import Stats
from llmserver.ollama import ThinkSplitter, ollama_messages
from llmserver.cli import main

if __name__ == "__main__":
    main()
