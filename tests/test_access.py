"""Who may call which address: a new one is for admins, unless the list below says that it is for everybody."""
import re

import pytest

from conftest import set_password

# For everybody who may use the server: members, and apps with a key (scopes.py can narrow a key further).
# /mcp and the files under /static/ aren't in the server's list of addresses. The chat page writes /app/v1/kb for /api/kb: that
# is the same address, and the list has it once.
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
    "/app/v1/conversations/{cid}/summary": "post",
    "/app/v1/runs": "get post", "/app/v1/runs/{rid}": "get", "/app/v1/runs/{rid}/events": "get",
    "/app/v1/runs/{rid}/cancel": "post", "/app/v1/runs/{rid}/pause": "post",
    "/app/v1/runs/{rid}/resume": "post", "/app/v1/runs/{rid}/retry": "post",
    "/app/v1/files/extract": "post",
    # apps, like OpenAI
    "/v1/models": "get", "/v1/models/{model_id}": "get", "/v1/chat/completions": "post", "/v1/embeddings": "post",
    "/v1/responses": "post", "/v1/responses/{response_id}": "get delete", "/v1/responses/{response_id}/input_items": "get",
    "/v1/files/extract": "post", "/v1/kb/search": "post",
    # apps, like Ollama
    "/api/chat": "post", "/api/generate": "post", "/api/embed": "post", "/api/embeddings": "post", "/api/show": "post",
    "/api/ps": "get", "/api/tags": "get", "/api/version": "get",
}


@pytest.fixture
def server(make_server):
    """A server and who may come to it: a member, an app, an app that may only read files, and somebody without a password."""
    s = make_server("--model", "echo")
    set_password(s, "admin-password-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-password-1"}).raise_for_status()
    keys = [s.post("/api/keys", json={"name": name, **scopes}).raise_for_status().json()["key"] for name, scopes in (("app", {}), ("reader", {"scopes": ["files:read"]}))]
    app, reader = (s.remote(headers={"Authorization": "Bearer " + key}) for key in keys)
    return s, {"a member": s.login("maria", "maria-password-1"), "an app's key": app, "an app that reads files": reader, "a stranger": s.remote()}


def second_spelling(path):
    """/app/v1/kb for /api/kb, or the same path again where the page has an address of its own."""
    from llmserver.api_guard import one_address
    other = path.replace("/api/", "/app/v1/", 1)
    return other if one_address(other) == path else path


def test_every_other_address_is_for_admins(server):
    s, visitors = server
    paths = s.get("/openapi.json").raise_for_status().json()["paths"]
    everybody = {(method, path) for path, methods in EVERYBODY.items() for method in methods.split()}
    addresses = {(method, path) for path, methods in paths.items() for method in methods}
    assert not everybody - addresses, "Gone from the server: take them out of EVERYBODY"
    for_admins = addresses - everybody
    assert len(for_admins) > 30
    let_in = []
    for method, path in sorted(for_admins):
        for spelling in dict.fromkeys((path, second_spelling(path))):
            for name in ("a member", "an app's key"):
                r = visitors[name].request(method.upper(), re.sub(r"{\w+}", "x", spelling))
                if r.status_code != 403 or "admin" not in r.text:
                    let_in.append(f"{method.upper()} {spelling} answers {name}: {r.status_code}")
    assert not let_in, ("Add these to ADMIN_PATHS in llmserver/api_guard.py, or to EVERYBODY if members may use them:\n" + "\n".join(let_in))


# What the page and apps call as /app/v1/..., with something to send that changes nothing.
PAGE = [("GET", "users"), ("POST", "users"), ("PATCH", "users/x"), ("DELETE", "users/x"), ("GET", "settings"), ("POST", "settings"),
        ("GET", "files"), ("GET", "files/x"), ("DELETE", "files/x"), ("GET", "monitor"),
        ("GET", "kb"), ("POST", "kb/collections"), ("PATCH", "kb/collections/x"), ("DELETE", "kb/collections/x"), ("POST", "kb/upload"),
        ("DELETE", "kb/docs/x"), ("POST", "kb/docs/x/reindex"), ("GET", "kb/file/x")]


def test_both_spellings_are_one_address(server):
    s, visitors = server
    for method, path in PAGE:
        for name, visitor in {"the admin": s.client, **visitors}.items():
            page, api = (visitor.request(method, prefix + path, json={}) for prefix in ("/app/v1/", "/api/"))
            assert page.status_code == api.status_code, f"{method} {path}, {name}"
            if path != "monitor":       # its numbers change all the time
                assert page.text == api.text, f"{method} {path}, {name}"
            if name == "the admin":     # there is an endpoint, and it answered
                assert page.status_code != 405 and page.json() != {"detail": "Not Found"}, f"{method} {path}"
    assert visitors["an app that reads files"].get("/app/v1/files").status_code == 200
    assert visitors["an app that reads files"].get("/app/v1/kb").status_code == 403


def test_the_page_reaches_its_own_addresses(server):
    """An endpoint under /app/v1/ gets no requests unless the rule at the door names it as one of the page's own."""
    from llmserver.api_guard import one_address
    paths = server[0].get("/openapi.json").json()["paths"]
    own = [path for path in paths if path.startswith("/app/v1/")]
    assert len(own) > 10
    assert not [path for path in own if one_address(path) != path], "name them in SECOND_SPELLING in llmserver/api_guard.py"
