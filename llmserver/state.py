"""Objects shared by the whole server, set up by cli.main() at start.

Modules import this as `from . import state as shared` and use shared.KB, shared.TOOLS, ...
(never `from .state import KB`), so every module sees the object main() put there."""

import os

SETTINGS = {"brave_api_key": os.environ.get("BRAVE_API_KEY", "")}  # filled from the settings file
SEARCHES = None  # counts how the search engines answer (search_counts.SearchCounts), set at startup
KB = None  # the server's KnowledgeBase, set at startup
TOOLS = None             # the server's ToolRegistry, set at startup
FILES = None  # the server's FileStore, set at startup
DATABASE = None  # the connection to a SQL Server (sql_server.py), set at startup
OFFICE_WORKER = None  # supervised private executor for both Office entry points
READ_URL_ANY = False  # config read_url_any_link: let read_url open any public link, not only pasted ones
MCP_CALLS_PER_MINUTE = 120  # config mcp_calls_per_minute: tool calls per account on /mcp, 0 = no limit
