"""Who may call which address: a new one is for admins, unless the list below says that it is for everybody."""
import re

from conftest import set_password

# For everybody who may use the server: members, and apps with a key (scopes.py can narrow a key further).
# /mcp and the files under /static/ aren't in the server's list of addresses.
EVERYBODY = {
    "/": "get", "/login": "get post", "/logout": "post", "/health": "get", "/sw.js": "get", "/manifest.webmanifest": "get",
    # a member's own account, chats and files
    "/api/me": "get", "/api/me/password": "post", "/api/me/second-step": "post delete", "/api/me/second-step/new": "post",
    "/api/stats": "get", "/api/tools": "get",
    "/api/chats": "get patch", "/api/chats/{cid}": "get put delete",
    "/api/files": "get", "/api/files/{fid}": "get delete",
    "/api/kb": "get", "/api/kb/file/{did}": "get",
    # the chat page
    "/app/v1/models": "get", "/app/v1/chat/completions": "post",
    "/app/v1/conversations": "get patch", "/app/v1/conversations/{cid}": "get put delete",
    "/app/v1/conversations/{cid}/runs": "get post", "/app/v1/conversations/{cid}/messages/{rid}": "get",
    "/app/v1/runs": "get post", "/app/v1/runs/{rid}": "get", "/app/v1/runs/{rid}/events": "get",
    "/app/v1/runs/{rid}/approve": "post", "/app/v1/runs/{rid}/cancel": "post", "/app/v1/runs/{rid}/pause": "post",
    "/app/v1/runs/{rid}/resume": "post", "/app/v1/runs/{rid}/retry": "post",
    "/app/v1/files": "get", "/app/v1/files/{fid}": "get delete", "/app/v1/files/extract": "post",
    "/app/v1/kb": "get", "/app/v1/kb/file/{did}": "get",
    # apps, like OpenAI
    "/v1/models": "get", "/v1/models/{model_id}": "get", "/v1/chat/completions": "post", "/v1/embeddings": "post",
    "/v1/responses": "post", "/v1/responses/{response_id}": "get delete", "/v1/responses/{response_id}/input_items": "get",
    "/v1/files/extract": "post", "/v1/kb/search": "post",
    # apps, like Ollama
    "/api/chat": "post", "/api/generate": "post", "/api/embed": "post", "/api/embeddings": "post", "/api/show": "post",
    "/api/ps": "get", "/api/tags": "get", "/api/version": "get",
}


def test_every_other_address_is_for_admins(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-password-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).raise_for_status()
    key = s.post("/api/keys", json={"name": "app"}).raise_for_status().json()["key"]
    visitors = {"a member": s.login("maria", "maria-password-1"),
                "an app's key": s.remote(headers={"Authorization": "Bearer " + key})}
    paths = s.get("/openapi.json").raise_for_status().json()["paths"]
    everybody = {(method, path) for path, methods in EVERYBODY.items() for method in methods.split()}
    addresses = {(method, path) for path, methods in paths.items() for method in methods}
    assert not everybody - addresses, "Gone from the server: take them out of EVERYBODY"
    for_admins = addresses - everybody
    assert len(for_admins) > 30
    let_in = []
    for method, path in sorted(for_admins):
        for name, visitor in visitors.items():
            r = visitor.request(method.upper(), re.sub(r"{\w+}", "x", path))
            if r.status_code != 403 or "admin" not in r.text:
                let_in.append(f"{method.upper()} {path} answers {name}: {r.status_code}")
    assert not let_in, ("Add these to ADMIN_PATHS in llmserver/api_guard.py (/app/v1/ addresses also where it reads them as "
                        "/api/), or to EVERYBODY if members may use them:\n" + "\n".join(let_in))
