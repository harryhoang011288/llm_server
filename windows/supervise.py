"""
supervise.py - keeps the LLM server running (the outer half of the watchdog).

Starts llm_server.py with the settings in config.json and restarts it if it crashes or stops answering:
at most 5 times in 10 minutes, waiting 5 s, 15 s, 30 s, 1 min, 2 min, then gives up.
(The server itself watches the llama.cpp engine the same way.)

Used at login (run.ps1), at boot by the "start before login" task (PC mode), and as the
program the Windows service runs (server mode, LLM_SERVICE=1). On Linux it is what the
llm-server systemd service (server mode) or run.sh / the user service (desktop) runs.
A lock file makes sure only one supervisor runs, even across Windows sessions or users.

Data (config.json, accounts.db, models, knowledge, logs) lives in the data folder: LLM_DATA_DIR,
else the folder named in data-dir.txt next to the app folder, else the install folder itself.

State for the tray icon: logs/watchdog-state.json. History: logs/watchdog.log.
"""
import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALL_DIR = os.environ.get("LLM_INSTALL_DIR") or os.path.dirname(APP_DIR)


def find_data_dir(install_dir: str) -> str:
    if os.environ.get("LLM_DATA_DIR"):
        return os.environ["LLM_DATA_DIR"]
    try:
        with open(os.path.join(install_dir, "data-dir.txt"), encoding="utf-8-sig") as f:
            d = f.read().strip()
        if d:
            return d
    except OSError:
        pass
    return install_dir


DATA_DIR = find_data_dir(INSTALL_DIR)
LOGS = os.path.join(DATA_DIR, "logs")
BACKOFF = [float(x) for x in os.environ.get("LLM_WATCHDOG_BACKOFF", "5,15,30,60,120").split(",")]
MAX_RESTARTS, WINDOW, HEALTHY_AFTER = 5, 600, 600
# A server that runs but answers nothing: looked at every 30 seconds, restarted after six misses (three minutes).
CHECK_EVERY = float(os.environ.get("LLM_SERVER_CHECK_INTERVAL", 30))
CHECK_MISSES = int(os.environ.get("LLM_SERVER_CHECK_MISSES", 6))
HUNG = "hung"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# As a Windows service the service wrapper (WinSW) restarts us when we give up, after a delay,
# so a broken GPU driver or disk at boot is retried later instead of leaving the server off.
SERVICE = os.environ.get("LLM_SERVICE") == "1"
STOP = threading.Event()   # set when we're asked to stop (Ctrl+C, Ctrl+Break, SIGTERM)


def log(msg: str):
    """Never raises: a full disk or a locked file must not end the watchdog."""
    try:
        os.makedirs(LOGS, exist_ok=True)
        with open(os.path.join(LOGS, "watchdog.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def write_state(**kw):
    """For the tray icon only, so like log() it never raises."""
    path = os.path.join(LOGS, "watchdog-state.json")
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.update(kw)
    tmp = path + ".tmp"
    for _ in range(20):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, indent=2)
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: the tray is reading the file this moment
            time.sleep(0.05)
        except OSError as e:
            log(f"can't write {path}: {e}")
            return
    log(f"can't write {path}: it stayed locked")


def take_lock():
    """An exclusive lock on a file; None if another supervisor holds it."""
    os.makedirs(LOGS, exist_ok=True)
    f = open(os.path.join(LOGS, "supervisor.lock"), "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def read_config() -> dict:
    with open(os.path.join(DATA_DIR, "config.json"), encoding="utf-8-sig") as f:
        return json.load(f)


def server_command(cfg: dict) -> list:
    """The same options run.ps1 used to pass, built from config.json."""
    j = lambda *p: os.path.join(DATA_DIR, *p)
    cmd = [sys.executable, os.path.join(APP_DIR, "llm_server.py"), "serve",
           "--model", cfg["model"],
           "--ctx", str(cfg.get("ctx", 16384)),
           "--parallel", str(cfg.get("parallel", 2)),
           "--host", str(cfg.get("host", "127.0.0.1")),
           "--port", str(cfg.get("port", 8000)),
           "--max-tokens", str(cfg.get("max_tokens", 4096)),
           "--log-dir", LOGS,
           "--models-dir", j("models"),
           "--config", j("config.json"),
           "--kb-dir", j("knowledge")]
    for key in ("first_token_timeout", "idle_timeout", "prompt_cache_mb", "embed_batch_ms", "shutdown_grace"):
        if cfg.get(key) is not None:
            cmd += ["--" + key.replace("_", "-"), str(cfg[key])]
    for key in ("auto_ctx", "adaptive_draft"):
        if isinstance(cfg.get(key), bool):
            cmd.append(("--" if cfg[key] else "--no-") + key.replace("_", "-"))
    if isinstance(cfg.get("adaptive_gpu"), bool):
        cmd.append("--adaptive-gpu" if cfg["adaptive_gpu"] else "--no-adaptive-gpu")
    if cfg.get("llama_server"):
        cmd += ["--llama-server", cfg["llama_server"]]
    if cfg.get("device") == "cpu":  # no NVIDIA GPU: the engine runs on the processor
        cmd += ["--device", "cpu"]
    elif cfg.get("gpu_layers") is not None:
        cmd += ["--gpu-layers", str(int(cfg["gpu_layers"]))]
    if cfg.get("kv_cache"):  # f16 | q8_0 | q4_0 (the server's default is q8_0)
        cmd += ["--kv-cache", str(cfg["kv_cache"])]
    if int(cfg.get("threads") or 0) > 0:
        cmd += ["--threads", str(int(cfg["threads"]))]
    if cfg.get("api_key"):
        cmd += ["--api-key", cfg["api_key"]]
    if cfg.get("embed_model") and os.path.exists(cfg["embed_model"]):
        cmd += ["--embed-model", cfg["embed_model"]]
    if cfg.get("mmproj") and os.path.exists(cfg["mmproj"]):
        cmd += ["--mmproj", cfg["mmproj"]]
    if cfg.get("draft_model"):  # the server itself checks that it fits the model (draft.py)
        cmd += ["--draft-model", cfg["draft_model"]]
    if cfg.get("draft") is False:
        cmd += ["--no-draft"]
    if cfg.get("proxy_port"):  # server mode: Caddy forwards the public HTTPS traffic here
        cmd += ["--proxy-port", str(cfg["proxy_port"])]
    if cfg.get("public_url"):
        cmd += ["--public-url", str(cfg["public_url"])]
    if cfg.get("backup_dir"):
        cmd += ["--backup-dir", str(cfg["backup_dir"]),
                "--backup-keep", str(cfg.get("backup_keep", 14)),
                "--backup-hour", str(cfg.get("backup_hour", 3))]
    return cmd


def ask_to_stop(*_):
    STOP.set()


def kill_leftovers(p):
    """Linux/macOS: the server runs in its own process group with its engines. After it has
    exited (stopped, or crashed and so couldn't stop them), anything left in the group (llama-server
    engines holding GPU memory or RAM) is killed. Windows: nothing to do here."""
    if os.name == "nt":
        return
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def stop_server(p):
    """Asks the server to shut down cleanly (it then stops its engines), then forces it."""
    if p.poll() is not None:
        kill_leftovers(p)
        return
    try:
        if os.name == "nt":
            p.send_signal(signal.CTRL_BREAK_EVENT)  # needs CREATE_NEW_PROCESS_GROUP, see main()
        else:
            p.terminate()
        p.wait(20)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        p.kill()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass
    kill_leftovers(p)


def answers(cfg: dict) -> bool:
    """Does the server answer at all? An error page counts too."""
    host = str(cfg.get("host") or "").strip("[]")
    conn = http.client.HTTPConnection("127.0.0.1" if host in ("", "0.0.0.0", "::") else host,
                                      int(cfg.get("port", 8000)), timeout=5)
    try:
        conn.request("GET", "/health")
        conn.getresponse()
        return True
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def updating() -> bool:
    """An installer holds the port right now (llmserver/handover.py: ten minutes at most)."""
    try:
        return time.time() - os.path.getmtime(os.path.join(LOGS, "handover.json")) < 900
    except OSError:
        return False


def wait_or_stop(p, cfg: dict):
    """Waits for the server to exit and returns its exit code; None if we were asked to stop first, HUNG if it
    no longer answers. Before its first answer it may still be starting, so only misses after that count."""
    seen, misses, due = False, 0, time.monotonic() + CHECK_EVERY
    while True:
        try:
            return p.wait(timeout=0.5)  # short waits, so a stop request is noticed on Windows too
        except subprocess.TimeoutExpired:
            if STOP.is_set():
                stop_server(p)
                return None
        if time.monotonic() < due:
            continue
        if answers(cfg):
            seen, misses = True, 0
        elif seen and not updating():
            misses += 1
            if misses >= CHECK_MISSES:
                stop_server(p)
                return HUNG
        due = time.monotonic() + CHECK_EVERY


def rotate(path: str, limit: int = 5 * 1024 * 1024):
    try:
        if os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
    except OSError:
        pass


def tail(path: str, n: int = 6) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:]).strip()
    except OSError:
        return ""


def main() -> int:
    lock = take_lock()
    if not lock:
        log("another supervisor is already running; exiting")
        return 0
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), ask_to_stop)
            except (OSError, ValueError):
                pass
    write_state(supervisor_pid=os.getpid(), started=time.time(), server_restarts=0,
                gave_up=False, last=None, session=os.environ.get("SESSIONNAME", ""), service=SERVICE)
    log(f"supervisor started (pid {os.getpid()})")
    recent, total, unreadable = [], 0, 0
    while True:
        try:
            cfg = read_config()  # re-read: settings may have changed
            unreadable = 0
        except (OSError, ValueError) as e:
            unreadable += 1
            if unreadable < 5:  # another program may hold it for a moment
                if STOP.wait(1):
                    return 0
                continue
            log(f"can't read config.json: {e}")
            write_state(gave_up=True, last={"time": time.time(), "reason": "config.json is missing or broken"})
            return 1 if SERVICE else 0  # as below: a service is started again later
        out_path, err_path = os.path.join(LOGS, "server.out.log"), os.path.join(LOGS, "server.err.log")
        rotate(out_path), rotate(err_path)
        t0 = time.time()
        # As a service the server shares our hidden console in its own process group, so we
        # can send it Ctrl+Break for a clean stop. Otherwise it gets no window at all.
        flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if SERVICE else NO_WINDOW)
        with open(out_path, "a", encoding="utf-8") as out, open(err_path, "a", encoding="utf-8") as err:
            p = subprocess.Popen(server_command(cfg), stdout=out, stderr=err, cwd=DATA_DIR,
                                 creationflags=flags, start_new_session=(os.name != "nt"))
            write_state(server_pid=p.pid)
            rc = wait_or_stop(p, cfg)
            kill_leftovers(p)  # e.g. engines of a server that crashed
        if rc is None or STOP.is_set():
            log("asked to stop; server stopped")
            return 0
        if rc in (0, -15, -2):  # normal exit, or asked to stop (SIGTERM / Ctrl+C)
            log("server stopped normally")
            return 0
        now = time.time()
        if now - t0 > HEALTHY_AFTER:
            recent = []  # it ran fine for a while: start counting afresh
        recent = [t for t in recent if now - t < WINDOW]
        reason = "the server stopped answering" if rc == HUNG else f"the server exited unexpectedly (code {rc})"
        if len(recent) >= MAX_RESTARTS:
            log(f"{reason}; giving up after {MAX_RESTARTS} restarts in 10 minutes")
            write_state(gave_up=True, last={"time": now, "reason": reason, "detail": tail(err_path)})
            # Task Scheduler: exit 0 so it doesn't loop. Service: exit 1 so WinSW / systemd try again later.
            return 1 if SERVICE else 0
        delay = BACKOFF[min(len(recent), len(BACKOFF) - 1)]
        recent.append(now)
        total += 1
        log(f"{reason}; restarting in {delay:.0f} s")
        write_state(server_restarts=total, last={"time": now, "reason": reason, "detail": tail(err_path)})
        if STOP.wait(delay):
            log("asked to stop while waiting to restart")
            return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # never die silently
        log(f"supervisor error: {e!r}")
        raise
