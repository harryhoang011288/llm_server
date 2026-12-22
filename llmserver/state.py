"""Objects shared by the whole server, set up by cli.main() at start.

Modules import this as `from . import state as shared` and use shared.KB, shared.TOOLS, ...
(never `from .state import KB`), so every module sees the object main() put there."""

import os

SETTINGS = {"brave_api_key": os.environ.get("BRAVE_API_KEY", "")}  # filled from the settings file
KB = None  # the server's KnowledgeBase, set at startup
TOOLS = None             # the server's ToolRegistry, set at startup
FILES = None  # the server's FileStore, set at startup
OFFICE_WORKER = None  # supervised private executor for both Office entry points
READ_URL_ANY = False  # config read_url_any_link: let read_url open any public link, not only pasted ones
