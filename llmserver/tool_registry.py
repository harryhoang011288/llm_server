"""Plugin tools in the data folder and the ToolRegistry (on/off, permissions)."""

import json
import os
import re
import sys
import threading
from typing import List, Optional

from .paths import HERE
from .workers import capacity, run_job
from .office_pool import FAMILIES, PUBLIC
from .accounts import read_json, update_json
from .builtin_tools import builtin_tools
from .tools import RESERVED_TOOLS, TOOL_OUTPUT, TOOL_TIMEOUT, Tool, ToolContext


# ---------------------------------------------------------- plugin folder

TOOLS_README = """Tools for llm_server: put one Python file per tool in this folder, then press Reload
in Manage tools (or restart the server). Only the admin should be able to write here: a tool
runs in a fresh worker with the server’s rights. Module state is not shared between calls.

Example (dice.py):

    NAME = "roll_dice"
    DESCRIPTION = "Roll dice. Use it when the user asks for a random dice roll."
    PARAMETERS = {"type": "object",
                  "properties": {"sides": {"type": "integer", "description": "Sides per die"},
                                 "count": {"type": "integer", "description": "How many dice"}},
                  "required": ["sides"]}
    TIMEOUT = 5            # optional, seconds (default 15, max 120)
    MAX_OUTPUT = 2000      # optional, characters the model sees (default 6000)
    # REQUIRES = "web"     # optional: only for people allowed to use web search
    # ENABLED = False      # optional: start switched off until the admin turns it on

    def run(args, ctx):
        import random
        n = max(1, min(int(args.get("count", 1)), 20))
        return [random.randint(1, int(args["sides"])) for _ in range(n)]

run(args, ctx) gets the model's arguments (a dict) and returns text, or a list/dict (sent as JSON).
ctx.user and ctx.role say who is chatting, ctx.timezone their time zone, ctx.now() the time,
ctx.fetch(url) reads a public web address (never this machine or the local network).
Raise an exception to report an error to the model. Several tools in one file: TOOLS = [dict(name=...,
description=..., parameters=..., run=...), ...]. Files starting with _ are skipped.
"""


def load_plugin(path: str, source=None) -> List[Tool]:
    """Imports one plugin file and returns its tools (raises on any problem)."""
    import importlib.util
    stem = os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location("llm_tool_" + re.sub(r"\W", "_", stem), path)
    mod = importlib.util.module_from_spec(spec)
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the data folder
    try:
        if source is None:
            spec.loader.exec_module(mod)
        else:
            exec(compile(source, path, "exec"), mod.__dict__)
    finally:
        sys.dont_write_bytecode = old
    src = os.path.basename(path)
    if hasattr(mod, "TOOLS"):
        items = list(mod.TOOLS)
    elif hasattr(mod, "NAME"):
        items = [{"name": mod.NAME, "description": getattr(mod, "DESCRIPTION", ""),
                  "parameters": getattr(mod, "PARAMETERS", None), "run": getattr(mod, "run", None),
                  "timeout": getattr(mod, "TIMEOUT", TOOL_TIMEOUT), "max_output": getattr(mod, "MAX_OUTPUT", TOOL_OUTPUT),
                  "requires": getattr(mod, "REQUIRES", None), "enabled": getattr(mod, "ENABLED", True)}]
    else:
        raise ValueError("no NAME (or TOOLS list) in this file")
    out = []
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("each entry of TOOLS must be a dict")
        out.append(Tool(it.get("name"), it.get("description", ""), it.get("parameters"), it.get("run"), src,
                        it.get("timeout", TOOL_TIMEOUT), it.get("max_output", TOOL_OUTPUT), it.get("requires"),
                        it.get("enabled", True)))
    return out


def format_result(tool, out):
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
    if len(text) > tool.max_output:
        text = text[:tool.max_output] + "\n... (cut: the result was longer)"
    return text


def discover(path):
    path = os.path.abspath(path)
    digest, definitions = run_job("plugin", {"path": path}, TOOL_TIMEOUT)
    tools = []
    for definition in definitions:
        tool = Tool(**definition, run=_isolated)
        tool.plugin = (path, digest)
        tools.append(tool)
    return tools


def _isolated(*args):
    raise RuntimeError("Use the tool registry to execute an installed plugin")


def run_plugin(tool, args, ctx, cancel):
    path, digest = tool.plugin
    files = [dict(id=f.id, name=f.name, size=f.size, mime=f.mime, path=f._path) for f in ctx.files]
    context = dict(user=dict(id=ctx._user_id, username=ctx.user, role=ctx.role),
                   timezone=ctx.timezone, user_text=ctx.user_text, files=files)
    job = dict(path=path, digest=digest, name=tool.name, context=context, args=args)
    return run_job("plugin", job, tool.timeout, cancel, ctx=ctx)


# Bundled tools that never save a file.
READ_ONLY = {"convert_units", "convert_currency", "analyze_table", "audit_formulas", "table_insights",
             "inspect_workbook"}


class ToolRegistry:
    """The server's tools: built-in ones plus plugin files, each switched on or off by the admin
    (config.json tool_settings). Members get the ones their limits allow (limits.tools)."""

    def __init__(self, folder: Optional[str], config_path: Optional[str]):
        self.folder, self.config_path = folder, config_path
        self.lock = threading.Lock()
        self.tools: dict = {}
        self.mcp_tools: dict = {}
        self.problems: List[dict] = []
        self._settings = (read_json(config_path).get("tool_settings") or {}) if config_path else {}
        self.load()

    def load(self) -> dict:
        tools, problems = {t.name: t for t in builtin_tools()}, []
        mcp_tools = {}
        bundled = os.path.join(HERE, "office_tools")   # tools that ship with the app
        if os.path.isdir(bundled):
            from .office_mcp import catalog
            try:
                mcp_tools = {t.name: t for t in catalog()}
            except Exception as exc:
                problems.append({"file": "Office MCP", "error": str(exc)[:500]})
            for fn in sorted(os.listdir(bundled)):
                if not fn.endswith(".py") or fn.startswith(("_", ".")):
                    continue
                try:
                    for t in load_plugin(os.path.join(bundled, fn)):
                        t.source = "built-in"
                        t.office_file = t.name not in READ_ONLY
                        tools.setdefault(t.name, t)
                except BaseException as e:
                    problems.append({"file": "office_tools/" + fn, "error": f"{type(e).__name__}: {e}"[:500]})
        if self.folder:
            try:
                os.makedirs(self.folder, exist_ok=True)
                readme = os.path.join(self.folder, "README.txt")
                if not os.path.exists(readme):
                    with open(readme, "w", encoding="utf-8") as f:
                        f.write(TOOLS_README)
                names = sorted(os.listdir(self.folder))
            except OSError as e:
                names = []
                problems.append({"file": self.folder, "error": f"can't read the tools folder: {e}"})
            for fn in names:
                if not fn.endswith(".py") or fn.startswith(("_", ".")):
                    continue
                try:
                    found = discover(os.path.join(self.folder, fn))
                except BaseException as e:  # a broken plugin must never stop the server
                    problems.append({"file": fn, "error": f"{type(e).__name__}: {e}"[:500]})
                    continue
                for t in found:
                    if t.name in RESERVED_TOOLS or t.name in tools or t.name in mcp_tools or t.name in PUBLIC:
                        problems.append({"file": fn, "error": f"the name {t.name} is already taken"})
                        continue
                    tools[t.name] = t
        with self.lock:
            self.tools, self.mcp_tools, self.problems = tools, mcp_tools, problems
        if problems:
            print("Tool problems:", "; ".join(f"{p['file']}: {p['error']}" for p in problems))
        return {"tools": len(tools) + len(mcp_tools), "problems": problems}

    def enabled(self, t: Tool) -> bool:
        return bool((self._settings.get(t.name) or {}).get("enabled", t.default_on))

    def set_enabled(self, name: str, on: bool):
        if name not in self.tools and name not in self.mcp_tools and name not in PUBLIC:
            raise KeyError(name)
        with self.lock:
            self._settings[name] = {**(self._settings.get(name) or {}), "enabled": bool(on)}
            if self.config_path:
                update_json(self.config_path, lambda cfg: cfg.update(tool_settings=self._settings))

    def listing(self) -> List[dict]:
        return [{"name": t.name, "description": t.description, "source": t.source, "enabled": self.enabled(t),
                 "requires": t.requires, "parameters": t.parameters, "timeout": t.timeout}
                for t in (*self.tools.values(), *self.mcp_tools.values())]

    def office_operations(self, user):
        """Intersect member and admin grants before building the visible schema and on every call."""
        if not self.mcp_tools:
            return {}
        from .office_mcp import operations
        limits = (user.get("limits") or {}) if user.get("role") != "admin" else {}
        granted = limits.get("tools")
        if not limits.get("uploads", True):
            return {}
        permitted = {}
        for op, t in operations().items():
            name = PUBLIC[op]
            if not self.enabled(t) or not self.enabled(self.mcp_tools[name]):
                continue
            if t.requires == "web" and (user.get("restrict_web") or (limits and not limits.get("web"))):
                continue
            # The previous research-only grant has the same spelling as the new family.
            grant = "web_research:*" if name == "web_research" else name
            if granted is None or op in granted or grant in granted:
                permitted[op] = t
        return permitted

    def for_user(self, user: dict, *, mcp=False) -> List[Tool]:
        """Enabled tools this account may use."""
        if mcp:
            from .office_mcp import family
            permitted = self.office_operations(user)
            return [family(name, allowed) for name, modes in FAMILIES.items()
                    if (allowed := tuple(op for op in modes.values() if op in permitted))]
        out = []
        lim = user.get("limits") or {} if user.get("role") != "admin" else {}
        for t in self.tools.values():
            if not self.enabled(t):
                continue
            if t.requires == "web" and user.get("restrict_web"):
                continue
            if lim:
                if lim.get("tools") is not None and t.name not in lim["tools"]:
                    continue
                if t.requires == "web" and not lim.get("web"):
                    continue
            out.append(t)
        return out

    @staticmethod
    def run(tool: Tool, args: dict, ctx: ToolContext, cancel=None) -> str:
        if getattr(tool, "plugin", None):
            return run_plugin(tool, args, ctx, cancel)
        # Lightweight built-ins share gateway state. Hold capacity in the
        # executing thread until it exits, even after a caller timeout.
        box = {}

        def target():
            try:
                with capacity("builtin"):
                    box["out"] = tool.func(args, ctx)
            except BaseException as e:
                box["err"] = e

        th = threading.Thread(target=target, daemon=True, name=f"tool-{tool.name}")
        th.start()
        th.join(tool.timeout)
        if th.is_alive():
            raise TimeoutError(f"no answer within {tool.timeout:g} s")
        if "err" in box:
            raise box["err"]
        return format_result(tool, box.get("out"))
