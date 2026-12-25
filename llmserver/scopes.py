"""Positive grants for per-app keys. Missing scopes preserve pre-scope keys."""
from fastapi import HTTPException

SCOPES = (
    "inference:remote", "models:read", "generation:create", "embeddings:create", "conversations:read",
    "conversations:write", "files:read", "files:write", "knowledge:search",
    "tools:web", "tools:server", "tools:office", "mcp:invoke",
)
ROUTES = {
    "models:read": {"/api/ps", "/api/version", "/api/show", "/api/tags", "/v1/models", "/app/v1/models"},
    "generation:create": {"/api/chat", "/api/generate", "/v1/chat/completions", "/v1/responses"},
    "embeddings:create": {"/api/embed", "/api/embeddings", "/v1/embeddings"},
    "knowledge:search": {"/v1/kb/search"},
    "files:write": {"/v1/files/extract", "/app/v1/files/extract"},
}
MCP_OFFICE = {"tools:office", "files:read", "files:write"}  # besides mcp:invoke, for the Office tools on /mcp


def parse_scopes(body):
    if "scopes" not in body:
        return None
    values = body["scopes"]
    if not isinstance(values, list) or any(v not in SCOPES for v in values):
        raise HTTPException(400, "Supply a list of supported key scopes")
    return sorted(set(values))


def allowed(request):
    scopes = request.state.scopes
    if scopes is None:
        return True
    path = request.scope["path"].rstrip("/")
    if request.method == "GET" and path.startswith("/v1/models/"):
        return "models:read" in scopes
    if path.startswith("/v1/responses/"):
        if path.count("/") == 3 and request.method in ("GET", "DELETE"):
            return "generation:create" in scopes
        if path.count("/") == 4 and path.endswith("/input_items") and request.method == "GET":
            return "generation:create" in scopes
    if path.startswith("/app/v1/conversations/") and path.count("/") == 5 and path.endswith("/runs"):
        return False
    if path == "/mcp":
        # Either is enough to connect. OfficeEndpoint offers only the tools these scopes cover.
        return "mcp:invoke" in scopes and ("knowledge:search" in scopes or MCP_OFFICE <= scopes)
    for prefix, resource in (("/api/chats", "conversations"), ("/app/v1/conversations", "conversations"),
                             ("/api/files", "files"), ("/app/v1/files", "files")):
        if path == prefix or path.startswith(prefix + "/"):
            op = "read" if request.method in ("GET", "HEAD") else "write"
            return f"{resource}:{op}" in scopes
    return any(path in paths and scope in scopes for scope, paths in ROUTES.items())


def check_features(scopes, req):
    from .generation import GenerationError
    if scopes is None:
        return
    needed = set()
    if req.web_search:
        needed.add("tools:web")
    if req.knowledge_base:
        needed.add("knowledge:search")
    if req.file_ids or req.office_file_ids:
        needed.add("files:read")
    if req.server_tools:
        needed.update(("tools:server", "files:read", "files:write"))
    if req.office_tools:
        needed.update(("tools:office", "files:read", "files:write"))
    if needed - scopes:
        raise GenerationError(403, "Missing key scopes: " + ", ".join(sorted(needed - scopes)))
