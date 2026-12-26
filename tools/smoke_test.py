#!/usr/bin/env python3
"""Checks a real installed server from the outside, the way a user and an app would.
Used by the install tests on GitHub (.github/workflows/install-tests.yml); works by hand too:

    python tools/smoke_test.py --local http://127.0.0.1:8000 --public https://localhost \
        --password "<admin password>" --insecure

Standard library only, so it runs with any Python 3.8+, before or after the app's venv exists.
--local   the server on the machine itself (admin without sign-in)
--public  the HTTPS address through Caddy (needs sign-in); --insecure accepts Caddy's local
          certificate authority (tls internal / localhost)
Exit code 0 only if every check passed.
"""
import argparse
import http.cookiejar
import json
import ssl
import sys
import time
import urllib.error
import urllib.request

FAILED = []


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    if not ok:
        FAILED.append(name)
    return ok


def opener(insecure=False):
    ctx = ssl.create_default_context()
    if insecure:
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), NoRedirect(),
                                       urllib.request.HTTPCookieProcessor(jar))


def call(op, url, body=None, timeout=180, headers=None):
    """(status, headers, text); never raises for HTTP errors."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def call_when_up(op, url, seconds=90):
    """The first answer. Caddy listens, and gets its certificate, a few seconds after the installer is done."""
    end = time.time() + seconds
    while True:
        try:
            return call(op, url)
        except OSError:
            if time.time() > end:
                raise
            time.sleep(2)


def wait_ready(op, base, minutes):
    end, last = time.time() + minutes * 60, ""
    while time.time() < end:
        try:
            s, _, t = call(op, base + "/health", timeout=10)
            if s == 200:
                last = t
                if json.loads(t).get("status") == "ok":
                    return json.loads(t)
        except (OSError, ValueError) as e:
            last = str(e)
        time.sleep(3)
    check(f"{base}/health says ok within {minutes} min", False, last[:300])
    return None


def chat_checks(op, base, label):
    # Verify installed assets and metadata API locally and through the signed-in proxy.
    # Do not log conversation names or create data on a live installation.
    s, _, t = call(op, base + "/api/chats?favorites=true")
    try:
        listing = json.loads(t)
        ok = (s == 200 and isinstance(listing["folders"], list) and isinstance(listing["chats"], list)
              and all(c["favorite"] is True and "data" not in c for c in listing["chats"]))
    except (ValueError, KeyError, TypeError):
        ok = False
    check(f"{label}: favorite chat metadata", ok, f"HTTP {s}")
    s, _, t = call(op, base + "/app/v1/runs?status=active")
    check(f"{label}: background run journal", s == 200 and isinstance(json.loads(t).get("runs"), list), f"HTTP {s}")
    s, _, t = call(op, base + "/static/app-organize.js")
    check(f"{label}: chat organization script", s == 200 and "refreshChats" in t, f"HTTP {s}")
    s, _, t = call(op, base + "/static/app-messages.js")
    check(f"{label}: source validation script", s == 200 and "linkCitations" in t, f"HTTP {s}")
    s, _, t = call(op, base + "/static/app-memory.js")
    check(f"{label}: long-chat memory script", s == 200 and "ensureMemory" in t, f"HTTP {s}")
    body = {"messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 12, "temperature": 0}
    s, _, t = call(op, base + "/app/v1/chat/completions", body)
    response = json.loads(t) if s == 200 else {}
    check(f"{label}: Web Chat application protocol", response.get("type") == "answer.finished"
          and response.get("version") == 1 and "text" in response, f"HTTP {s}")
    s, _, t = call(op, base + "/v1/chat/completions", body)
    ok = s == 200
    try:
        j = json.loads(t)
        ok = ok and j["choices"][0]["message"]["role"] == "assistant" and j.get("usage", {}).get("completion_tokens", 0) > 0
    except (ValueError, KeyError, IndexError, TypeError):
        ok = False
    check(f"{label}: chat reply", ok, f"HTTP {s} {t[:200]}")
    s, _, t = call(op, base + "/v1/chat/completions",
                   dict(body, quality_profile="precise", knowledge_base=True, temperature=0))
    check(f"{label}: document chat with precise profile", s == 200 and '"choices"' in t, f"HTTP {s}")
    s, h, t = call(op, base + "/v1/chat/completions", dict(body, stream=True, quality_profile="balanced", top_k=20, min_p=0.02, repeat_penalty=1.0))
    check(f"{label}: streamed chat reply", s == 200 and "event-stream" in h.get("Content-Type", "")
          and '"content"' in t and t.rstrip().endswith("data: [DONE]"), f"HTTP {s} {t[-200:]}")
    s, _, t = call(op, base + "/api/chat", {"messages": [{"role": "user", "content": "hi"}], "stream": False,
                                            "options": {"num_predict": 8}})
    check(f"{label}: Ollama-style chat", s == 200 and json.loads(t).get("done") is True if s == 200 else False,
          f"HTTP {s} {t[:200]}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--local", default="http://127.0.0.1:8000")
    p.add_argument("--public", default="")
    p.add_argument("--password", default="")
    p.add_argument("--insecure", action="store_true")
    p.add_argument("--wait", type=float, default=10, help="minutes to wait for the model to load")
    p.add_argument("--embeddings", action="store_true", help="also expect /v1/embeddings to work")
    a = p.parse_args()

    local = opener()
    h = wait_ready(local, a.local, a.wait)
    if h:
        check("engine runs (/health engine_pid)", bool(h.get("engine_pid")), json.dumps(h)[:300])
        chat_checks(local, a.local, "this machine")
        s, _, t = call(local, a.local + "/api/me")
        check("this machine is admin without sign-in", s == 200 and json.loads(t)["user"]["role"] == "admin", t[:200])
        if a.embeddings:
            s, _, t = call(local, a.local + "/v1/embeddings", {"input": ["hello world", "good morning"]})
            ok = s == 200 and len(json.loads(t)["data"]) == 2 and len(json.loads(t)["data"][0]["embedding"]) > 16
            check("embeddings", ok, f"HTTP {s} {t[:200]}")
        s, _, t = call(local, a.local + "/api/tools")
        check("tools list", s == 200 and "calculator" in t and "analyze_table" in t, f"HTTP {s} {t[:200]}")
        s, _, t = call(local, a.local + "/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "installation-check", "version": "1"}}},
            headers={"Accept": "application/json, text/event-stream"})
        check("Office MCP initializes", s == 200 and "tools" in json.loads(t).get("result", {}).get("capabilities", {}),
              f"HTTP {s} {t[:200]}")

        s, _, t = call(local, a.local + "/v1/chat/completions", {
            "messages": [{"role": "user", "content": "tool contract probe"}],
            "tools": [{"type": "function", "function": {"name": "offered"}}],
            "tool_choice": {"type": "function", "function": {"name": "missing"}}})
        check("reject unavailable named tool", s == 400 and "tool_choice" in t, f"HTTP {s} {t[:200]}")

    if a.public:
        pub = opener(a.insecure)
        s, hd, _ = call_when_up(pub, a.public + "/")
        check("public address: page asks for sign-in", s in (302, 303, 307) and "/login" in (hd.get("Location") or ""),
              f"HTTP {s} {hd.get('Location')}")
        s, hd, _ = call(pub, a.public + "/api/me")
        check("public address: API refuses without sign-in", s == 401, f"HTTP {s}")
        s, hd, t = call(pub, a.public + "/login", {"username": "admin", "password": a.password})
        check("public address: admin can sign in", s == 200, f"HTTP {s} {t[:200]}")
        hsts = (hd.get("Strict-Transport-Security") or "") if hd else ""
        check("public address: HTTPS sets HSTS", "max-age" in hsts, hsts)
        if s == 200:
            chat_checks(pub, a.public, "public address, signed in")

    print()
    print("ALL SMOKE CHECKS PASSED" if not FAILED else f"{len(FAILED)} check(s) failed: " + "; ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
