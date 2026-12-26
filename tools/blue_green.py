"""Switch stateless chat traffic between two isolated LLM Server replicas behind Caddy.

Run with the same three directories each time. Import the generated file once in
a dedicated Caddy site. Subsequent switches do not restart or reload the proxy.
See INSTALL.md for the deployment prerequisites.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import tempfile
import time

if __package__:
    from .rollback import health, trial_completion
else:
    from rollback import health, trial_completion


def replicas(blue, green, routes):
    dirs = [p.resolve() for p in (blue, green, routes)]
    if len(set(dirs)) != 3 or any(p in q.parents for p in dirs for q in dirs):
        raise ValueError("Use separate, non-nested data and routing directories")
    a, b = (json.loads((p / "config.json").read_text(encoding="utf-8-sig")) for p in dirs[:2])
    ports = [cfg[k] for cfg in (a, b) for k in ("port", "proxy_port")]
    if len(set(ports)) != 4 or any(type(n) is not int or not 0 < n <= 65535 for n in ports):
        raise ValueError("Set four different local API and proxy ports")
    if any(c.get("host") != "127.0.0.1" for c in (a, b)):
        raise ValueError("Both replicas must listen on loopback")
    if not a.get("api_key") or a["api_key"] != b.get("api_key"):
        raise ValueError("Configure the same dedicated API key on both replicas")
    return {"blue": a, "green": b}


def snippet(config, routes):
    root = routes.resolve().as_posix()
    if any(c in root for c in '"\r\n{}'):
        raise ValueError("Unsupported routing directory name")
    # Caddy checks a constant filename for each request. No user-supplied path
    # or header selects the upstream. Only proxy listeners receive traffic.
    def proxy(slot, matcher=""):
        port = config[slot]["proxy_port"]
        return f"""reverse_proxy {matcher}127.0.0.1:{port} {{
            header_up X-Forwarded-For {{remote_host}}
            flush_interval -1
        }}"""
    return f"""@inference path /v1/chat/completions /v1/models
handle @inference {{
    route {{
        @green file {{
            root "{root}"
            try_files /green.live
        }}
        {proxy('green', '@green ')}
        {proxy('blue')}
    }}
}}
handle {{
    respond 404
}}
"""


def verify(cfg):
    """Confirm the target can generate and that its Caddy listener enforces authentication."""
    port = cfg["port"]
    h = health(port)
    if not h or h.get("status") != "ok" or h.get("model") != os.path.basename(cfg["model"]) or not h.get("engine_pid"):
        raise ValueError("The selected model is not ready")
    if not trial_completion(port):
        raise ValueError("The selected model failed its test completion")
    conn = http.client.HTTPConnection("127.0.0.1", cfg["proxy_port"], timeout=5)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        response.read()
        if response.status != 401:
            raise ValueError("The proxy port must require authentication")
        conn.request("GET", "/health", headers={"Authorization": "Bearer " + cfg["api_key"]})
        response = conn.getresponse()
        other = json.load(response)
        if (response.status != 200 or other.get("local") is not False or other.get("status") != "ok"
                or other.get("engine_pid") != h["engine_pid"] or other.get("model") != h["model"]):
            raise ValueError("The proxy port did not reach the checked model")
    finally:
        conn.close()


def switch(action, blue, green, routes):
    config = replicas(blue, green, routes)
    path = routes / "inference.caddy"
    marker = routes / "green.live"
    content = snippet(config, routes)
    if action == "init":
        if marker.exists():
            raise ValueError("Routing is already configured")
        verify(config["blue"])
        routes.mkdir(exist_ok=True)
        with path.open("x", encoding="utf-8") as f:
            f.write(content)
        return
    if path.read_text(encoding="utf-8") != content:
        raise ValueError("Proxy configuration changed. Validate the Caddy site before switching")
    verify(config[action])
    if action == "green":
        with tempfile.NamedTemporaryFile(dir=routes, delete=False) as f:
            f.write(b"green\n")
        os.replace(f.name, marker)
    else:
        marker.unlink(missing_ok=True)
    # Existing streams remain attached to their original instance.
    old = config["blue" if action == "green" else "green"]
    started = time.monotonic()
    while True:
        state = health(old["port"])
        if not state or state.get("status") != "ok" or time.monotonic() - started > 30:
            print("Check the previous replica before stopping it. Its drain is unconfirmed.")
            break
        if state.get("active") == 0 and state.get("waiting") == 0:
            break
        time.sleep(0.25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "blue", "green"))
    for arg in ("blue", "green", "routes"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    try:
        switch(args.action, args.blue, args.green, args.routes)
    except (KeyError, ValueError, OSError, http.client.HTTPException) as exc:
        parser.exit(1, f"Cannot switch traffic. {exc}\n")
    print("Import inference.caddy in the dedicated site." if args.action == "init" else
          f"Selected {args.action}. Leave existing connections on the previous replica until they finish.")
