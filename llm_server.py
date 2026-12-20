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
and it re-exports every name, so `llm_server.<name>` works as before.
"""

import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:  # find the llmserver package next to this file, wherever we are started from
    sys.path.insert(0, HERE)

import llmserver  # noqa: E402

for _name in llmserver.MODULES + ["state", "paths"]:
    _mod = importlib.import_module("llmserver." + _name)
    globals().update({k: v for k, v in vars(_mod).items() if not k.startswith("__")})

from llmserver.cli import main  # noqa: E402,F401

if __name__ == "__main__":
    main()
