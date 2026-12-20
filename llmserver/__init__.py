"""The llm_server application, one module per area. llm_server.py (next to this folder) is the
entry point and re-exports every name, so `llm_server.<name>` keeps working."""

MODULES = ['backends', 'websearch', 'knowledge', 'tools', 'tool_files', 'builtin_tools', 'tool_registry', 'tool_loop', 'scheduler', 'extract', 'models', 'accounts', 'backups', 'stats', 'embeddings', 'ollama', 'api', 'cli']
