"""Read and manage the private Tailscale Serve route for a desktop installation."""

import json
import os
import re
import subprocess
import sys
import threading
from typing import Optional


def tailscale_exe() -> Optional[str]:
    import shutil
    if os.environ.get("LLM_TAILSCALE"):  # override (tests use a fake)
        return os.environ["LLM_TAILSCALE"]
    exe = shutil.which("tailscale")
    if not exe and os.name == "nt":
        p = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        exe = p if os.path.exists(p) else None
    return exe


_change_lock = threading.Lock()


def _run(exe, *args):
    launcher = [sys.executable, exe] if exe.lower().endswith(".py") else [exe]
    result = subprocess.run([*launcher, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
    return result.stdout


def _route(config, dns, port):
    """Only the current node's private HTTPS root may be changed. Leave custom routes alone."""
    target = f"{dns}:443"
    proxy = re.compile(rf"http://(?:127\.0\.0\.1|localhost):{port}/?")
    web = config.get("Web") or {}
    tcp = config.get("TCP") or {}
    if (config.get("AllowFunnel") or {}).get(target):
        return None, "Tailscale Funnel is public on port 443. Manage it in Tailscale first."
    for fg in (config.get("Foreground") or {}).values():
        if "443" in (fg.get("TCP") or {}) or target in (fg.get("Web") or {}):
            return None, "A foreground Tailscale session is using port 443."
    matches = []
    for key, site in web.items():
        name, _, service = key.rpartition(":")
        if name != dns or not service.isdigit():
            continue
        for path, handler in site["Handlers"].items():
            if proxy.fullmatch(handler.get("Proxy", "")):
                matches.append((key, path))
    if matches == [(target, "/")] and (tcp.get("443") or {}).get("HTTPS"):
        return f"https://{dns}", None
    if matches:
        key, path = matches[0]
        secure = (tcp.get(key.rpartition(":")[2]) or {}).get("HTTPS")
        url = f"https://{key}" if secure and path == "/" else None
        return url, "This chat uses a custom Tailscale route. Manage it in Tailscale."
    if "443" in tcp or any(key.endswith(":443") for key in web):
        return None, "Another Tailscale service uses port 443. Its settings are unchanged."
    return None, None


def remote_info(port: int) -> dict:
    """Report live state, including why a switch must be read-only."""
    exe = tailscale_exe()
    info = {"installed": bool(exe), "logged_in": False, "checked": False, "enabled": False, "url": None}
    if not exe:
        return {**info, "problem": "Install Tailscale on this PC and sign in, then refresh."}
    try:
        status = json.loads(_run(exe, "status", "--json"))
        if status.get("BackendState") != "Running":
            return {**info, "problem": "Connect and sign in to Tailscale on this PC, then refresh."}
        info["logged_in"] = True
        dns = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", dns):
            return {**info, "problem": "Check this PC's DNS name and MagicDNS in Tailscale."}
        config = json.loads(_run(exe, "serve", "status", "--json"))
        url, problem = _route({} if config is None else config, dns, port)
        return {**info, "checked": True, "enabled": bool(url), "url": url, "problem": problem}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, KeyError):
        return {**info, "problem": "Cannot read Tailscale status. Check that Tailscale is running and refresh."}


def set_sharing(port: int, enabled: bool) -> dict:
    """Serialize updates across tabs and verify the CLI actually applied the requested state."""
    with _change_lock:
        before = remote_info(port)
        if before.get("problem"):
            raise ValueError(before["problem"])
        if before["enabled"] == enabled:
            return before
        exe = tailscale_exe()
        if not exe:
            raise ValueError("Install Tailscale on this PC first.")
        # Without --set-path, 'off' applies to every handler on the port.
        args = ["--https=443", "--set-path=/"]
        try:
            if enabled:
                _run(exe, "serve", "--bg", *args, f"http://127.0.0.1:{port}")
            else:
                _run(exe, "serve", *args, "off")
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Tailscale Serve could not apply the change. Check permissions and HTTPS setup in Tailscale.") from None
        after = remote_info(port)
        if not after["checked"] or after["enabled"] != enabled:
            raise ValueError("Could not confirm the change. Check Tailscale Serve status and refresh.")
        return after
