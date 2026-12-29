"""Tool basics: limits, the Tool and ToolContext types, attached files."""

import re
import threading
from typing import List, Optional

from . import state as shared
from .tool_files import FileStore
from .websearch import UA, safe_get


#
# Server tools are the ones that find sources (lookups.py) and the plugin tools
# below (three built in, more from Python files in the data folder's tools\ folder). Client tools
# are the OpenAI `tools` an app sends: the model's calls to them go back to the app.

TOOL_ROUNDS = 3          # rounds of server tool calls per reply; the round after that must answer
TOOL_CALLS = 10          # server tool calls per reply, over all rounds
TOOL_TIMEOUT = 15        # seconds per call (a plugin may set TIMEOUT, up to TOOL_TIMEOUT_MAX)
TOOL_TIMEOUT_MAX = 120
TOOL_OUTPUT = 6000       # characters of one result the model sees (plugin MAX_OUTPUT, up to TOOL_OUTPUT_MAX)
TOOL_OUTPUT_MAX = 20000
TOOL_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


class Tool:
    """One server-side tool: an OpenAI function definition plus the Python function that runs it."""

    office_file = False  # Bundled tools that save a file. Normal chat hides them when nobody asked for one.
    lane = "builtin"     # whose places it takes while it runs (workers.py)

    def __init__(self, name: str, description: str, parameters: Optional[dict], run, source: str = "built-in",
                 timeout: float = TOOL_TIMEOUT, max_output: int = TOOL_OUTPUT, requires: Optional[str] = None,
                 default_on: bool = True):
        if not isinstance(name, str) or not TOOL_NAME_RE.fullmatch(name):
            raise ValueError(f"bad tool name {name!r}: use letters, digits, _ or -, starting with a letter")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"tool {name} needs a DESCRIPTION")
        parameters = parameters if parameters is not None else {"type": "object", "properties": {}}
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ValueError(f"tool {name}: PARAMETERS must be a JSON schema with \"type\": \"object\"")
        if not callable(run):
            raise ValueError(f"tool {name} needs a run(args, ctx) function")
        if requires not in (None, "web", "database"):
            raise ValueError(f"tool {name}: REQUIRES may only be \"web\" or \"database\"")
        self.name, self.description, self.parameters, self.func = name, description.strip(), parameters, run
        self.source, self.requires, self.default_on = source, requires, bool(default_on)
        self.timeout = max(1.0, min(float(timeout or TOOL_TIMEOUT), TOOL_TIMEOUT_MAX))
        self.max_output = max(200, min(int(max_output or TOOL_OUTPUT), TOOL_OUTPUT_MAX))

    def offered(self) -> bool:
        """Whether it can be used at all, such as a tool that needs a connection."""
        return True

    def spec(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


def zone(name: str):
    """A time zone by its IANA name (Asia/Ho_Chi_Minh, Europe/London, UTC)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(str(name).strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown time zone {name!r}; use a name like Europe/London or Asia/Tokyo")


def _typed(content: str) -> str:
    """One user message without what the chat put before the typed text: saved chat notes and
    attached files. A file can hold "</file>" itself, so only what follows the last one counts."""
    if content.startswith("Earlier chat notes"):
        content = content.rpartition("\nCurrent conversation:\n")[2]
    return content.rpartition("</file>")[2]


def typed_text(messages: List[dict]) -> str:
    """What the person typed in this chat. Links that are only in a file or in notes aren't theirs."""
    out = []
    for m in messages:
        if m.get("role") == "user":
            body = m.get("content")
            if isinstance(body, list):
                body = "\n".join(p.get("text", "") for p in body if p.get("type") == "text")
            out.append(_typed(str(body or "")))
    return "\n".join(out)


class ToolContext:
    """The second argument of a tool's run(args, ctx): who is asking, and a few safe helpers."""

    def __init__(self, user: Optional[dict] = None, timezone: Optional[str] = None, user_text: str = "",
                 files: Optional[List[dict]] = None, typed_text: Optional[str] = None, database_only: bool = False):
        self.user = (user or {}).get("username", "")   # who is chatting
        self.role = (user or {}).get("role", "")
        self._user_id = (user or {}).get("id")
        self.files = [AttachedFile(f) for f in (files or [])]   # originals attached in this chat
        self.made: List[dict] = []                      # files this request's tools saved
        self.inside = set()                             # people whom a question to the company's database named (sql_lookup.py)
        self.database_only = database_only              # SQL mode: the page shows the statements that ran (sql_lookup.py)
        self.statements: List[str] = []
        self.sql_answer = None          # verified short answer and optional read-only follow-up arguments
        self.sql_request = None         # only the latest typed message can authorize a workbook
        self._made_lock = threading.Lock()
        self.timezone = None                            # their time zone (from their browser), if known
        if timezone:
            try:
                zone(timezone)
                self.timezone = str(timezone).strip()
            except ValueError:
                pass
        self.user_text = user_text or ""                # their messages, attached files' text included
        # Only what they typed: the links read_url may open.
        self.typed_text = typed_text if typed_text is not None else _typed(self.user_text)

    def now(self, tz: Optional[str] = None):
        """The current time, aware: in tz, else the user's time zone, else the server's."""
        import datetime as dt
        name = tz or self.timezone
        return dt.datetime.now(zone(name)) if name else dt.datetime.now().astimezone()

    @staticmethod
    def fetch(url: str, timeout: float = 10, max_bytes: int = 3_000_000):
        """GET a public web address (never this machine or the local network); an httpx.Response."""
        return safe_get(url, headers=UA, timeout=timeout, max_bytes=max_bytes)

    def save_file(self, name: str, data: bytes, mime: str = "application/octet-stream", *,
                  preserve_existing: bool = False) -> dict:
        """Keeps a file for the user to download (shown as a download button under the reply).
        Returns {id, name, size, url}. Files expire (FileStore.keep_days)."""
        if shared.FILES is None or self._user_id is None:
            raise RuntimeError("file downloads aren't available on this server")
        meta = shared.FILES.save(self._user_id, name, data, mime, kind="made", preserve_existing=preserve_existing)
        info = FileStore.public(meta)
        with self._made_lock:
            self.made.append(info)
        return info

    def take_made(self) -> List[dict]:
        with self._made_lock:
            out, self.made = self.made, []
        return out

    def take_statements(self) -> List[str]:
        with self._made_lock:
            out, self.statements = self.statements, []
        return out


class AttachedFile:
    """A file the user attached in this chat, as tools see it: .name, .size, .mime, .read()."""

    def __init__(self, meta: dict):
        self.id, self.name, self.size, self.mime = meta["id"], meta["name"], meta["size"], meta.get("mime", "")
        self._path = meta["path"]

    def read(self) -> bytes:
        with open(self._path, "rb") as f:
            return f.read()

    def __repr__(self):
        return f"<AttachedFile {self.name} {self.size} bytes>"
