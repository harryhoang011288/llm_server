"""Self-check (admin): looks at the engine, the model, the draft model, the embedding engine, disk
space, backups and (on a public server) the HTTPS certificate, and says in plain words what is
wrong and how to fix it. Each check returns {"id", "name", "status", "detail", "fix"}, status
ok | warn | fail | off (not set up, nothing wrong). GET /api/selfcheck runs them all."""

import os
import shutil
import socket
import ssl
import tempfile
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional
from urllib.parse import urlparse

from . import web_topics

GB = 1024 ** 3
DISK_FAIL_GB, DISK_WARN_GB = 2, 10       # free space: below 2 GB things break, below 10 GB downloads may not fit
BACKUP_MAX_AGE_H = 26                    # daily backups: older than this means one was missed
CERT_WARN_DAYS = 14                      # Caddy renews about 30 days before expiry
DRAFT_LOW, DRAFT_MIN_SAMPLE = 0.35, 300  # the model keeps fewer than 35% of the draft's guesses
TLS_PORT = int(os.environ.get("LLM_SELFCHECK_TLS_PORT", 443))  # tests point this at a test TLS server


def item(id_: str, name: str, status: str, detail: str, fix: str = "", **extra) -> dict:
    return {"id": id_, "name": name, "status": status, "detail": detail, "fix": fix, **extra}


def _ago(seconds: float) -> str:
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 48 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def _gb(n: float) -> str:
    return f"{n / GB:.1f} GB" if n < 100 * GB else f"{n / GB:.0f} GB"


# ---------------------------------------------------------------- the checks

def check_engine(backend, restart_hint: str) -> dict:
    name = "Engine"
    engine = getattr(backend, "backend", None)
    proc, base = getattr(engine, "proc", None), getattr(engine, "base", None)
    if proc is not None and proc.poll() is not None:    # the status is "loading" then
        return item("engine", name, "fail", f"The engine has stopped (exit code {proc.returncode}).",
                    f"The watchdog restarts it within a minute; if it doesn't, {restart_hint}.")
    status = getattr(backend, "status", "ok")
    if status == "loading":
        return item("engine", name, "warn", "The model is still loading.",
                    "Wait a minute and check again; a large model can take a few minutes to load.")
    if status == "error":
        err = (getattr(backend, "error", "") or "unknown error").strip()
        return item("engine", name, "fail", "The model isn't running: " + err[:400],
                    "Read logs/llama-server.log in the data folder for the engine's own message. Common causes: "
                    "not enough GPU memory (pick a smaller model or context in Settings), or a damaged model "
                    f"file (download it again in Models). Then {restart_hint}.")
    if proc is None or base is None:
        return item("engine", name, "ok", f"Running ({getattr(engine, 'name', 'test model')}).")
    t0 = time.time()
    try:
        r = engine.client.get(base + "/health", timeout=5)
        ms = round((time.time() - t0) * 1000)
    except Exception as e:
        return item("engine", name, "fail", f"The engine doesn't answer ({type(e).__name__}).",
                    f"It may be stuck; the watchdog restarts it after about a minute. If it stays like this, {restart_hint}.")
    if r.status_code != 200:
        return item("engine", name, "warn", f"The engine answers but isn't ready (HTTP {r.status_code}).",
                    "Check again in a minute.")
    detail = f"Running (process {proc.pid}), answered in {ms} ms."
    warning = getattr(backend, "settings_error", None)
    if warning:
        return item("engine", name, "warn", detail + " " + warning,
                    "Check the engine log, available memory and configuration file permissions before retrying.")
    requested = getattr(engine, "requested_kv_cache", None)
    if requested and requested != engine.kv_cache:
        return item("engine", name, "warn",
                    f"{detail} The {requested} KV cache failed to load. Running with {engine.kv_cache}.",
                    "Reduce context size if memory is tight. Check engine support for quantized cache and flash attention.")
    watch = getattr(backend, "watch", {}) or {}
    last = watch.get("last")
    if last and time.time() - last["time"] < 24 * 3600:
        return item("engine", name, "warn",
                    detail + f" The watchdog restarted it {_ago(time.time() - last['time'])} because "
                    f"{last['reason']} ({watch.get('restarts', 0)} restarts since the server started).",
                    "One restart can be a one-off; Usage > Server performance shows restarts as they happen. If it "
                    "keeps happening, read logs/llama-server.log.1, the log from before the last restart: "
                    "running out of GPU memory is the usual cause "
                    "(a smaller context or fewer replies at once in Settings helps).")
    return item("engine", name, "ok", detail)


def check_model(backend) -> dict:
    args = getattr(backend, "args", None)
    model = getattr(args, "model", "echo")
    if not args or model == "echo":
        return item("model", "Model", "ok", "Test model (echo): replies repeat your message.")
    name = os.path.basename(model)
    if not os.path.isfile(model):
        return item("model", "Model", "fail", f"The model file is missing: {model}",
                    "Pick or download a model in Models (it restarts the engine with it).")
    actual = getattr(backend, "ctx", None) or args.ctx or 0
    context = f"context {round(actual / 1024)}K"
    if args.ctx and actual != args.ctx:
        context += f" (requested {round(args.ctx / 1024)}K)"
    parts = [f"{name} ({_gb(os.path.getsize(model))})", context,
             f"{getattr(args, 'parallel', 1)} replies at once"]
    mm = getattr(args, "mmproj", None)
    if mm and not os.path.isfile(mm):
        return item("model", "Model", "warn", ", ".join(parts) + f". Its vision file is missing ({os.path.basename(mm)}), "
                    "so it can't read images.", "Download the model again in Models: its vision file comes with it.")
    parts.append("reads images" if getattr(backend, "vision", False) else "text only")
    return item("model", "Model", "ok", ", ".join(parts) + ".")


def check_draft(backend) -> Optional[dict]:
    d = getattr(backend, "draft", None)
    args = getattr(backend, "args", None)
    if d is None or not getattr(args, "llama_server", None):
        return None
    name = "Draft model (faster replies)"
    if not d.get("model"):
        return item("draft", name, "off", "Not set up. On a GPU, a small model of the same family can make "
                    "replies faster.", "In Models, download Qwen3.5-0.8B (Q8_0) and press Use as draft.")
    if d.get("use"):
        n, ok = d.get("drafted", 0), d.get("accepted", 0)
        rate = f" The model kept {round(100 * ok / n)}% of its guesses so far." if n else ""
        if n >= DRAFT_MIN_SAMPLE and ok / n < DRAFT_LOW:
            return item("draft", name, "warn", f"In use: {d['model']}.{rate} That's low: it may not save time.",
                        "Turn the draft model off in Settings and compare the speed shown under replies.")
        return item("draft", name, "ok", f"In use: {d['model']}.{rate}")
    if not d.get("enabled", True):
        return item("draft", name, "off", f"{d['model']} is set up but turned off in Settings.")
    reason = d.get("reason") or "Not used."
    if d.get("depth") == 0:
        return item("draft", name, "off", reason)
    if reason.startswith("The engine didn't start"):
        return item("draft", name, "warn", f"Running without {d['model']}. {reason}",
                    "Check engine support for speculative decoding and available memory. Try a smaller context.")
    if reason.startswith(("Starts with the model", "Only with")):
        return item("draft", name, "off", reason)
    return item("draft", name, "warn", f"{d['model']} isn't used. {reason}",
                "Pick a smaller model of the main model's family as the draft in Models, or turn the draft off in Settings.")


def check_embeddings(embedder) -> dict:
    name = "Embedding engine (knowledge base)"
    if not embedder:
        return item("embeddings", name, "off", "Not installed: knowledge-base search matches words only, "
                    "and /v1/embeddings is off.", "Run the installer again without the no-embeddings option to add it.")
    st = embedder.status
    if st == "ok":
        return item("embeddings", name, "ok", f"Running ({embedder.name}).")
    if st == "loading":
        return item("embeddings", name, "warn", "Still starting.", "Check again in a minute.")
    err = (getattr(embedder, "error", "") or "").strip()
    return item("embeddings", name, "fail", "Not running" + (f": {err[:300]}" if err else "."),
                "Read logs/llama-server-embeddings.log in the data folder. Knowledge-base search falls back to "
                "matching words until it runs again. The server retries it up to 5 times in 10 minutes; "
                "after that, restart the server.")


def check_disk(folders: List[tuple]) -> dict:
    """folders: (label, path) pairs; one line per disk."""
    seen, lines, worst = {}, [], "ok"
    for label, path in folders:
        if not path:
            continue
        p = path
        while p and not os.path.exists(p):  # a folder that isn't made yet: its disk
            parent = os.path.dirname(p)
            p = parent if parent != p else None
        if not p:
            continue
        try:
            dev = os.stat(p).st_dev
            if dev in seen:
                seen[dev]["labels"].append(label)
                continue
            u = shutil.disk_usage(p)
        except OSError:
            continue
        seen[dev] = {"labels": [label], "free": u.free, "total": u.total, "path": p}
    for d in seen.values():
        free = d["free"]
        st = "fail" if free < DISK_FAIL_GB * GB else ("warn" if free < DISK_WARN_GB * GB else "ok")
        worst = st if (st == "fail" or (st == "warn" and worst == "ok")) else worst
        lines.append(f"{_gb(free)} free of {_gb(d['total'])} ({', '.join(d['labels'])})")
    if not lines:
        return item("disk", "Disk space", "warn", "Couldn't read the free space.")
    fix = ""
    if worst != "ok":
        fix = ("Free up space: delete models you don't use in Models, or old files in the backups folder. "
               f"Model downloads need several GB; below {DISK_FAIL_GB} GB chats, backups and logs can fail.")
    return item("disk", "Disk space", worst, "; ".join(lines) + ".", fix)


def check_backups(backups, server_mode: bool) -> dict:
    name = "Backups"
    if not backups:
        if server_mode:
            return item("backups", name, "fail", "Off: no backup folder is set.",
                        "Run the installer again with a backup folder (server mode sets one by default).")
        return item("backups", name, "off", "Daily backups are off.",
                    "To turn them on, run the installer again with a folder for them "
                    "(-BackupDir on Windows, --backup-dir on Linux).")
    last = backups.last
    if last and not last.get("ok"):
        return item("backups", name, "fail", f"The last backup failed {_ago(time.time() - last['time'])}: "
                    f"{last.get('error', 'unknown error')}",
                    f"Check that {backups.dest} exists, is writable and has space, then press Back up now.",
                    action="backup")
    files = backups.list()
    if not files:
        return item("backups", name, "warn", f"No backup yet in {backups.dest}.",
                    "Press Back up now to make the first one.", action="backup")
    newest = files[0]  # newest first
    if not backups.verify(newest["file"]):
        return item("backups", name, "fail", f"The newest backup ({newest['file']}) is unreadable, empty or damaged.",
                    "Keep an older working copy and check disk space before making a new backup.", action="backup")
    age = time.time() - newest["time"]
    detail = (f"Archive integrity verified. Newest {_ago(age)} ({newest['file']}); {len(files)} kept, daily at "
              f"{backups.hour:02d}:00, in {backups.dest}.")
    if age > BACKUP_MAX_AGE_H * 3600:
        return item("backups", name, "warn", detail + " A daily backup was missed.",
                    "The server makes one at start-up when the newest is older than a day; press Back up now, "
                    "and check logs/backup.log if it fails.", action="backup")
    return item("backups", name, "ok", detail)


def _cert_info(der: bytes) -> dict:
    """notAfter and names of a certificate (Python's own decoder; no extra package)."""
    pem = ssl.DER_cert_to_PEM_cert(der)
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(pem)
        return ssl._ssl._test_decode_cert(path)  # noqa: SLF001 (stable since Python 3.2)
    finally:
        os.remove(path)


def _get_cert(host: str, sni: str, timeout: float = 5) -> tuple:
    """(der, verify_error or None) from host:TLS_PORT, asking for the name sni."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, TLS_PORT), timeout=timeout) as s:
            with ctx.wrap_socket(s, server_hostname=sni) as t:
                return t.getpeercert(binary_form=True), None
    except ssl.SSLCertVerificationError as e:
        err = e.verify_message or str(e)
    insecure = ssl.create_default_context()
    insecure.check_hostname, insecure.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection((host, TLS_PORT), timeout=timeout) as s:
        with insecure.wrap_socket(s, server_hostname=sni) as t:
            return t.getpeercert(binary_form=True), err


def check_https(public_url: Optional[str], tls_internal: bool, caddy_help: str,
                now: Optional[float] = None) -> Optional[dict]:
    if not public_url:
        return None
    name = "HTTPS certificate"
    domain = urlparse(public_url).hostname or ""
    try:  # Caddy on this machine, asked for the public name
        der, verify_err = _get_cert("127.0.0.1", domain)
    except (OSError, ssl.SSLError) as e:
        return item("https", name, "fail", f"Caddy doesn't answer on port {TLS_PORT} on this machine ({type(e).__name__}).",
                    caddy_help)
    try:
        cert = _cert_info(der)
        until = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    except Exception:
        return item("https", name, "warn", "Caddy answers, but its certificate couldn't be read.",
                    "Open the public address in a browser and look at the padlock.")
    days = (until.timestamp() - (now or time.time())) / 86400
    when = f"valid until {until:%Y-%m-%d} ({max(0, int(days))} days left)"
    if days <= 0:
        return item("https", name, "fail", f"The certificate for {domain} expired on {until:%Y-%m-%d}.",
                    "Caddy renews it automatically; it needs ports 80 and 443 open to the internet and the domain "
                    f"pointing at this server. {caddy_help}")
    if verify_err and tls_internal:
        return item("https", name, "warn", f"Caddy's own test certificate (tls internal), {when}: browsers "
                    "show a warning.", "For a trusted certificate, run the installer again without the "
                    "tls-internal option; the domain must point at this server and ports 80 and 443 be open.")
    if verify_err:
        return item("https", name, "fail", f"The certificate for {domain} isn't trusted: {verify_err}.",
                    "Caddy gets a trusted one automatically when the domain points at this server and ports 80 and "
                    f"443 are open to the internet. {caddy_help}")
    if days <= CERT_WARN_DAYS:
        return item("https", name, "warn", f"Trusted, but {when}; Caddy usually renews a month ahead.",
                    "Check that ports 80 and 443 are open to the internet. " + caddy_help)
    detail = f"Trusted, {when}."
    try:  # the public name: does it lead back here? (some clouds block this from the machine itself)
        socket.getaddrinfo(domain, TLS_PORT)
    except OSError:
        return item("https", name, "fail", detail + f" But {domain} doesn't resolve to any address.",
                    "Point the domain's DNS (an A record) at this server's public IP address.")
    try:
        _get_cert(domain, domain, timeout=4)
    except (OSError, ssl.SSLError):
        return item("https", name, "warn", detail + f" But {domain} couldn't be reached from the server itself.",
                    "Open the public address from your phone. If it fails there too, check that the domain points "
                    "at this server and that the cloud firewall allows ports 80 and 443. (Some clouds block a "
                    "server from reaching its own public address even when everything works.)")
    return item("https", name, "ok", detail + f" {domain} reaches this server.")


def check_tools(tools) -> Optional[dict]:
    problems = getattr(tools, "problems", None) or []
    if not problems:
        return None
    first = problems[0]
    text = first if isinstance(first, str) else f"{first.get('file') or first.get('name', '')}: {first.get('error', '')}"
    return item("tools", "Tools", "warn", f"{len(problems)} tool file(s) couldn't be loaded, e.g. {text[:200]}",
                "Fix or remove the file in the tools folder, then press Reload in Tools.")


def check_database(database) -> Optional[dict]:
    """The connection to a SQL Server, if there is one."""
    if not database or not database.ready:
        return None
    wrong = database.status()
    if not wrong:
        return item("database", "SQL Server", "ok", f"Connected, read-only. {len(database.known)} table(s) can be asked about.")
    return item("database", "SQL Server", "fail", wrong, "Questions about its tables can't be answered. Look at Settings > SQL Server.")


def check_web_index(own) -> Optional[dict]:
    """The server's own web index, once an admin has started it."""
    if not own:
        return None
    name, index = "Web index", own.index
    try:
        sites, now = [s for s in index.sites() if not s["gone"]], index.options()
        if not sites:
            return None
        size = index.bytes()
    except Exception as e:
        return item("web_index", name, "fail", f"Its file can't be read: {e}",
                    "Stop the server, delete the folder search in the data folder, and start it again. The index then fills anew.")
    test, alive, said = now.get("test") or {}, now.get("alive") or 0, [f"{size / 1e9:.1f} of {now.get('max_gb', 5):g} GB used."]
    if test.get("asked"):
        said.append(f"It found {test['found']} of {test['asked']} of its own pages by their titles, in {test['ms'] / 1000:.1f} s each ({_ago(time.time() - test['at'])}).")
    if test.get("problem") or test.get("asked", 0) >= 10 and test["found"] < .6 * test["asked"]:
        return item("web_index", name, "warn", " ".join(said) + (f" The last test failed: {test['problem']}" if test.get("problem") else ""),
                    "Its list of words may be damaged. Web search still asks the backup search engine. To fill it anew, stop the server, delete the folder "
                    "search in the data folder, and start it again.")
    if now.get("offline") and time.time() - alive < 1800:
        return item("web_index", name, "warn", f"{' '.join(said)} No website can be reached. The last one answered {_ago(time.time() - now['offline'])}. The index still answers questions.",
                    "Check this computer's internet connection. The visits go on by themselves.")
    if not now.get("paused") and time.time() - alive > 1800:
        return item("web_index", name, "warn", f"{' '.join(said)} Nothing has visited websites for {_ago(time.time() - alive).removesuffix(' ago') if alive else 'a while'}.",
                    "Look for lines with “Web index” in the server's log, and restart the server.")
    noted = [s for s in sites if s.get("note") and s["url"] not in web_topics.ALL]      # nobody chose those one by one, and the topic has others
    if noted:
        first = noted[0]["url"].partition("://")[2].strip("/") or {"*": "The wider web"}.get(noted[0]["url"], noted[0]["url"])
        return item("web_index", name, "warn", f"{' '.join(said)} {first}: {noted[0]['note']}." + (f" {len(noted) - 1} more can't be read either." if noted[1:] else ""),
                    "See Settings > Tools and web search > Web search.")
    if now.get("full"):
        said.append("It is full, so new pages take the place of the least useful ones. More disk space keeps more.")
    return item("web_index", name, "ok", " ".join(said))


def check_backup_search(own, wanted=True) -> Optional[dict]:
    """Whether the search engine that the web search falls back on answers this server. DuckDuckGo turns some away: whole networks, or for a while."""
    if not own or not wanted:
        return None
    try:
        now, has_index = own.index.searches("duckduckgo", 2), any(not s["gone"] for s in own.index.sites())
    except Exception:
        return None     # check_web_index says what is wrong with the file
    asked, bad = sum(now.values()), max(now["refused"], now["failed"])
    if not asked:
        return None
    said = f"DuckDuckGo answered {now['answered']} of {asked} searches since yesterday."
    if bad < 3 or bad < asked / 2:
        return item("backup_search", "Backup search", "ok", said)
    if now["refused"] >= now["failed"]:
        return item("backup_search", "Backup search", "warn", said + " It asks this server to prove that it is a human, so " +
                    ("only your own web index answers." if has_index else "those searches found nothing."),
                    "It often passes after some hours. A web index of your own with Wikipedia in it answers most questions about facts, and a Brave Search key takes DuckDuckGo's place. "
                    "Both are in Settings > Tools and web search > Web search.")
    return item("backup_search", "Backup search", "warn", said + " It couldn't be reached.", "Check this computer's internet connection, and whether it may open html.duckduckgo.com.")


def run_all(checks: List[Callable[[], Optional[dict]]]) -> List[dict]:
    """Runs each check; a check that crashes becomes a warning instead of breaking the page."""
    out = []
    for c in checks:
        try:
            r = c()
        except Exception as e:  # pragma: no cover - a bug in a check
            r = item(getattr(c, "__name__", "check"), "Check", "warn", f"This check failed: {e}")
        if r:
            out.append(r)
    return out
