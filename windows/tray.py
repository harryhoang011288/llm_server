"""
Windows tray icon for LLM Server.

  pythonw tray.py          start the tray (and the server, if it isn't running)
  pythonw tray.py --open   same, then open the chat page; if the tray is already
                           running, just make sure the server is up and open the page

Left-click opens the chat. Hover shows server status and GPU memory.
The icon is green when ready, amber while loading, red on error, grey when stopped.
Once a day it checks for a newer llama.cpp engine; "Update engine" installs it and
puts the old one back automatically if the new one fails to load the model.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from typing import Optional

APP_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALL_DIR = os.path.dirname(APP_DIR)


def _pointer_data_dir():
    """The data folder named in data-dir.txt (installer -DataDir), or None (= install folder)."""
    try:
        with open(os.path.join(INSTALL_DIR, "data-dir.txt"), encoding="utf-8-sig") as f:
            return f.read().strip() or None
    except OSError:
        return None


DATA_DIR = _pointer_data_dir()


def data_dir():
    return DATA_DIR or INSTALL_DIR


LOGS = os.path.join(data_dir(), "logs")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def log(msg):
    """Never raises: the tray must go on when the disk is full, because then its messages matter most."""
    try:
        os.makedirs(LOGS, exist_ok=True)
        with open(os.path.join(LOGS, "tray.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def config():
    try:
        with open(os.path.join(data_dir(), "config.json"), encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def base_url():
    return f"http://127.0.0.1:{config().get('port', 8000)}"


def health():
    """Server status dict, or None if the server isn't running."""
    try:
        with urllib.request.urlopen(base_url() + "/health", timeout=2) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def gpu_memory():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW).stdout
        used, total = [float(x) for x in out.strip().splitlines()[0].split(",")]
        return used / 1024, total / 1024
    except Exception:
        return None


def run_script(name, *args, wait=False):
    """Runs one of the install folder's PowerShell scripts without a window."""
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
           "-File", os.path.join(INSTALL_DIR, name), *args]
    p = subprocess.Popen(cmd, creationflags=NO_WINDOW)
    if wait:
        p.wait(120)


def start_server(wait=False):
    run_script("run.ps1", wait=wait)


def stop_server(wait=False):
    run_script("stop.ps1", wait=wait)


def wait_idle(seconds=30):
    """Lets running replies finish before the server stops for an engine update."""
    end = time.time() + seconds
    while time.time() < end:
        h = health()
        if not h or not (h.get("active") or h.get("waiting")):
            return
        time.sleep(0.5)


def wait_until_up(seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        if health():
            return True
        time.sleep(0.5)
    return False


def open_chat():
    if not health():
        start_server()
        if not wait_until_up():
            log("server did not start; see server.err.log")
            os.startfile(LOGS) if hasattr(os, "startfile") else None
            return
    webbrowser.open(base_url())


def tooltip(h, gpu):
    if h is None:
        status = "stopped"
    elif h.get("status") == "loading":
        status = "loading model…"
    elif h.get("status") == "error":
        status = "model failed to load"
    else:
        status = "ready"
        if h.get("active"):
            status += f", answering ({h['active']} active, {h.get('waiting', 0)} waiting)"
    lines = [f"LLM Server: {status}"]
    if h and h.get("model"):
        lines.append(h["model"])
    if gpu:
        lines.append(f"GPU memory: {gpu[0]:.1f} / {gpu[1]:.1f} GB")
    elif h and h.get("device") == "cpu":
        lines.append("Running on the CPU (no GPU)")
    return "\n".join(lines)[:127]  # Windows tooltip limit


# ---------------------------------------------------------------- engine updates

GITHUB_API = os.environ.get("LLM_GITHUB_API",
                            "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15")
ASSET = re.compile(r"^llama-(b\d+)-bin-win-cuda-(?:cu)?(\d+(?:\.\d+)+)-x64\.zip$")
CPU_ASSET = re.compile(r"^llama-(b\d+)-bin-win-cpu-x64\.zip$")  # no NVIDIA GPU (config device = cpu)


def engine_dir():
    return os.path.join(INSTALL_DIR, "engine")


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "llm-server-tray",
                                               "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def driver_major() -> int:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW).stdout
        return int(out.strip().splitlines()[0].split(".")[0])
    except Exception:
        return 0


def pick_release(releases, prefer_major, cpu=False):
    """Newest release with a Windows CUDA build (+ its cudart zip), same rules as the installer.
    With cpu=True: the newest release with the Windows CPU build (no cudart)."""
    vkey = lambda v: tuple(int(x) for x in v.split("."))
    for rel in releases:
        if rel.get("draft"):
            continue
        if cpu:
            a = next((a for a in rel.get("assets", []) if CPU_ASSET.match(a.get("name", ""))), None)
            if a:
                return {"tag": rel["tag_name"], "ver": "cpu", "main": a["browser_download_url"],
                        "main_digest": a.get("digest"),
                        "cudart": None, "label": f"{rel['tag_name']} cpu"}
            continue
        found = []
        for a in rel.get("assets", []):
            m = ASSET.match(a.get("name", ""))
            if not m:
                continue
            ver = m.group(2)
            cud = next((c for c in rel["assets"] if re.match(
                r"^cudart-.*win-cuda-(?:cu)?" + re.escape(ver) + r"-x64\.zip$", c["name"])), None)
            if cud:
                found.append({"tag": rel["tag_name"], "ver": ver, "main": a["browser_download_url"],
                              "cudart": cud["browser_download_url"],
                              "main_digest": a.get("digest"), "cudart_digest": cud.get("digest")})
        for major in (prefer_major, 12):
            same = sorted((f for f in found if f["ver"].split(".")[0] == str(major)),
                          key=lambda f: vkey(f["ver"]), reverse=True)
            if same:
                same[0]["label"] = f"{same[0]['tag']} cuda-{same[0]['ver']}"
                return same[0]
    return None


def installed_engine() -> str:
    try:
        with open(os.path.join(engine_dir(), "VERSION.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return ""


def check_update():
    """The newer engine to offer, or None if already up to date."""
    with http_get(GITHUB_API) as r:
        releases = json.loads(r.read().decode())
    cpu = config().get("device") == "cpu"
    pick = pick_release(releases, 13 if driver_major() >= 580 else 12, cpu=cpu)
    if pick and pick["label"] != installed_engine():
        return pick
    return None


def _download(url, dest, digest=None):
    """digest: "sha256:<hex>" from GitHub's release data; a file that doesn't match is refused."""
    sha = hashlib.sha256()
    with http_get(url, timeout=60) as r, open(dest, "wb") as f:
        while chunk := r.read(1024 * 1024):
            sha.update(chunk)
            f.write(chunk)
    if digest and digest != "sha256:" + sha.hexdigest():
        raise ValueError(f"{os.path.basename(url)} failed its checksum")


def _read_config_strict() -> dict:
    """config.json, or an error: unlike config(), never {} for a file that is there but can't be read."""
    with open(os.path.join(data_dir(), "config.json"), encoding="utf-8-sig") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("config.json is not a JSON object")
    return cfg


def _set_engine_path(path):
    """Changes only llama_server in config.json, written in one step (temporary file, then a rename,
    as the server does), so the password, keys and other settings can't be lost."""
    cfg_path = os.path.join(data_dir(), "config.json")
    cfg = _read_config_strict()
    cfg["llama_server"] = path
    tmp = cfg_path + ".tray.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    try:
        os.chmod(tmp, os.stat(cfg_path).st_mode & 0o777)
    except OSError:
        pass
    for i in range(40):
        try:
            os.replace(tmp, cfg_path)
            return
        except PermissionError:  # Windows: another program is reading the file this moment
            if i == 39:
                os.remove(tmp)
                raise
            time.sleep(0.05)


def _rename(src, dst, tries=10):
    for i in range(tries):  # files can stay locked for a moment after the engine stops
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(1)


def _wait_ready(seconds=300) -> bool:
    end, seen = time.time() + seconds, time.time()
    while time.time() < end:
        h = health()
        if h and h.get("status") == "ok":
            return True
        if h and h.get("status") == "error":
            return False
        if h is None and time.time() - seen > 90:  # server never came up
            return False
        if h:
            seen = time.time()
        time.sleep(2)
    return False


def _cuda_files(label) -> list:
    """NVIDIA's three runtime files of the installed engine, if it was built for the same CUDA version.
    They are 400 MB, and the same files in every llama.cpp release for that version."""
    if installed_engine().split(" ")[1:] != label.split(" ")[1:]:
        return []
    for folder, _, names in os.walk(engine_dir()):
        found = [os.path.join(folder, n) for n in names if re.fullmatch(r"(cudart|cublas|cublasLt)64_\d+\.dll", n)]
        if len(found) == 3:
            return found
    return []


def install_update(pick) -> str:
    """Downloads, swaps in and tests a new engine; rolls back on failure. Returns a message."""
    import zipfile
    eng, new, old = engine_dir(), engine_dir() + ".new", engine_dir() + ".old"
    tmp = os.path.join(INSTALL_DIR, "engine.download")
    for d in (new, tmp):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(tmp)
    _download(pick["main"], os.path.join(tmp, "main.zip"), pick.get("main_digest"))
    cuda = _cuda_files(pick["label"]) if pick.get("cudart") else []
    if pick.get("cudart") and not cuda:
        _download(pick["cudart"], os.path.join(tmp, "cudart.zip"), pick.get("cudart_digest"))
    with zipfile.ZipFile(os.path.join(tmp, "main.zip")) as z:
        z.extractall(new)
    exe = next((os.path.join(r, f) for r, _, fs in os.walk(new) for f in fs
                if f.lower() == "llama-server.exe"), None)
    if not exe:
        shutil.rmtree(new, ignore_errors=True)
        return "Update failed: llama-server.exe was not in the download."
    for file in cuda:
        shutil.copy2(file, os.path.dirname(exe))
    if pick.get("cudart") and not cuda:
        with zipfile.ZipFile(os.path.join(tmp, "cudart.zip")) as z:
            z.extractall(os.path.dirname(exe))
    with open(os.path.join(new, "VERSION.txt"), "w", encoding="utf-8") as f:
        f.write(pick["label"])
    shutil.rmtree(tmp, ignore_errors=True)

    try:  # checked before anything changes: the swap below has to write the new path into it
        old_path = _read_config_strict().get("llama_server", "")
    except (OSError, ValueError) as e:
        shutil.rmtree(new, ignore_errors=True)
        return f"Update failed: the settings file (config.json) couldn't be read ({e}). Nothing was changed."
    wait_idle()
    stop_server(wait=True)
    time.sleep(2)
    shutil.rmtree(old, ignore_errors=True)
    moved = False
    try:
        _rename(eng, old)
        moved = True
        _rename(new, eng)
        _set_engine_path(os.path.join(eng, os.path.relpath(exe, new)))
    except (OSError, ValueError) as e:  # a locked file, for example: go on with the engine that worked
        log(f"engine swap failed: {e}")
        if moved:
            shutil.rmtree(eng, ignore_errors=True)
            _rename(old, eng)
        shutil.rmtree(new, ignore_errors=True)
        start_server()
        return f"Update failed: {e}. The previous engine is still used."
    start_server()
    if _wait_ready():
        shutil.rmtree(old, ignore_errors=True)
        log(f"engine updated to {pick['label']}")
        return f"Engine updated to {pick['label']}."
    # Roll back to the engine that worked.
    log(f"engine {pick['label']} failed to load; rolling back")
    stop_server(wait=True)
    time.sleep(2)
    shutil.rmtree(eng + ".failed", ignore_errors=True)
    _rename(eng, eng + ".failed")
    _rename(old, eng)
    _set_engine_path(old_path)
    start_server()
    return f"Engine {pick['label']} didn't work with your model, so the previous version was restored."


# ---------------------------------------------------------------- watchdog + start before login

def watchdog_state() -> dict:
    """What the supervisor (outer watchdog) wrote: server restarts, gave up, ..."""
    try:
        with open(os.path.join(LOGS, "watchdog-state.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def watchdog_news(prev: dict, h: Optional[dict], sup: dict) -> list:
    """Messages to show for new watchdog events since the last check.
    prev keeps counters between calls (updated in place)."""
    msgs = []
    w = (h or {}).get("watchdog") or {}
    eng = w.get("restarts", 0)
    started = sup.get("started")
    if not prev:  # first look: only remember where things stand
        prev.update(started=started, server_restarts=sup.get("server_restarts", 0), engine_restarts=eng,
                    engine_gave_up=bool(w.get("gave_up")), sup_gave_up=bool(sup.get("gave_up")))
        return msgs
    if started != prev.get("started"):  # a new supervisor (or the server restarted by hand)
        prev.update(started=started, server_restarts=sup.get("server_restarts", 0), sup_gave_up=False)
    if eng < prev.get("engine_restarts", 0):  # server restarted: its counter starts again
        prev["engine_restarts"] = 0
    if eng > prev.get("engine_restarts", 0):
        last = w.get("last") or {}
        msgs.append(f"Watchdog: {last.get('reason', 'the model engine had a problem')}. It was restarted automatically.")
    prev["engine_restarts"] = eng
    if w.get("gave_up") and not prev.get("engine_gave_up"):
        msgs.append("The model engine keeps failing, so the watchdog stopped restarting it. "
                    "Check the logs, then use Restart server.")
    prev["engine_gave_up"] = bool(w.get("gave_up"))
    srv = sup.get("server_restarts", 0)
    if srv > prev.get("server_restarts", 0):
        last = sup.get("last") or {}
        msgs.append(f"Watchdog: {last.get('reason', 'the server crashed')}. It was restarted automatically.")
    prev["server_restarts"] = srv
    if sup.get("gave_up") and not prev.get("sup_gave_up"):
        msgs.append("The server keeps crashing, so the watchdog gave up. Check the logs, then use Restart server.")
    prev["sup_gave_up"] = bool(sup.get("gave_up"))
    return msgs


def boot_enabled() -> bool:
    return bool(config().get("start_at_boot"))


def toggle_boot():
    """Turns the start-before-login task on or off (Windows asks for admin approval)."""
    args = ["-Quiet"] + (["-Off"] if boot_enabled() else [])
    run_script("enable-boot.ps1", *args, wait=True)


def single_instance() -> bool:
    """True if no other tray is running (Windows named mutex)."""
    if os.name != "nt":
        return True
    import ctypes
    k32 = ctypes.windll.kernel32
    single_instance.handle = k32.CreateMutexW(None, False, "Local\\LLMServerTray")
    return k32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def make_icon(color):
    from PIL import Image, ImageDraw
    s = 64
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 6, 60, 46), radius=12, fill=color)       # speech bubble
    d.polygon([(16, 44), (30, 44), (14, 58)], fill=color)            # bubble tail
    for x in (18, 32, 46):                                            # three dots
        d.ellipse((x - 4, 22, x + 4, 30), fill=(255, 255, 255, 255))
    return img


COLORS = {"ok": (47, 140, 110, 255), "loading": (215, 150, 30, 255),
          "error": (200, 60, 60, 255), "stopped": (130, 130, 130, 255)}


def main():
    want_open = "--open" in sys.argv

    if not single_instance():  # tray already running: just open the chat
        if want_open:
            open_chat()
        return

    import pystray
    from pystray import Menu, MenuItem

    state = {"status": None, "running": True, "update": None, "updating": False, "checked": 0,
             "news": {}, "boot": boot_enabled()}
    icons = {k: make_icon(c) for k, c in COLORS.items()}

    def act(fn):
        return lambda icon, item: threading.Thread(target=fn, daemon=True).start()

    def restart():
        stop_server(wait=True)
        time.sleep(1)
        start_server()

    def check_now(quiet=False):
        try:
            state["update"] = check_update()
            state["checked"] = time.time()
            if state["update"]:
                icon.notify(f"A newer llama.cpp engine is available ({state['update']['label']}). "
                            "Right-click the tray icon > Update engine.", "LLM Server")
            elif not quiet:
                icon.notify(f"The engine is up to date ({installed_engine() or 'unknown version'}).", "LLM Server")
        except Exception as e:
            log("update check failed: " + str(e))
            if not quiet:
                icon.notify("Couldn't check for updates (no internet?).", "LLM Server")
        icon.update_menu()

    def update_action():
        if state["updating"]:
            return
        if not state["update"]:
            check_now()
            return
        state["updating"] = True
        icon.update_menu()
        icon.notify(f"Updating the engine to {state['update']['label']}… the chat is unavailable for a minute.",
                    "LLM Server")
        try:
            msg = install_update(state["update"])
            if msg.startswith("Engine updated"):
                state["update"] = None
        except Exception as e:
            log(traceback.format_exc())
            msg = f"Update failed: {e}"
        state["updating"] = False
        icon.update_menu()
        icon.notify(msg, "LLM Server")

    def update_label(item):
        if state["updating"]:
            return "Updating engine…"
        if state["update"]:
            return f"Update engine to {state['update']['label']}"
        return "Check for engine updates"

    def exit_tray(icon, stop):
        state["running"] = False
        if stop:
            stop_server(wait=True)
        icon.stop()

    menu = Menu(
        MenuItem("Open chat", act(open_chat), default=True),
        Menu.SEPARATOR,
        MenuItem("Start server", act(start_server), enabled=lambda i: state["status"] == "stopped"),
        MenuItem("Stop server", act(stop_server), enabled=lambda i: state["status"] not in (None, "stopped")),
        MenuItem("Restart server", act(restart)),
        MenuItem("Open logs folder", act(lambda: os.startfile(LOGS))),
        MenuItem(update_label, act(update_action), enabled=lambda i: not state["updating"]),
        MenuItem("Start before login", act(lambda: (toggle_boot(), state.update(boot=boot_enabled()),
                                                   icon.update_menu(), icon.notify(
                                                       "The server will start with Windows, before anyone logs in."
                                                       if state["boot"] else "Start before login is off.",
                                                       "LLM Server"))),
                 checked=lambda i: state["boot"]),
        Menu.SEPARATOR,
        MenuItem("Exit and stop server", lambda icon, item: exit_tray(icon, True)),
        MenuItem("Exit (keep server running)", lambda icon, item: exit_tray(icon, False)),
    )
    icon = pystray.Icon("llm-server", icons["stopped"], "LLM Server", menu)

    def updater(icon):
        icon.visible = True
        try:
            if not health():
                start_server()
            if want_open:
                open_chat()
        except Exception:
            log(traceback.format_exc())
        start = time.time()
        while state["running"]:
            # First update check a minute after start, then once a day.
            if (not state["checked"] and time.time() - start > 60) or \
               (state["checked"] and time.time() - state["checked"] > 86400):
                state["checked"] = time.time()
                threading.Thread(target=check_now, args=(True,), daemon=True).start()
            try:
                h = health()
                status = "stopped" if h is None else h.get("status", "ok")
                if status != state["status"]:
                    state["status"] = status
                    icon.icon = icons.get(status, icons["ok"])
                    icon.update_menu()
                icon.title = tooltip(h, gpu_memory())
                for msg in watchdog_news(state["news"], h, watchdog_state()):
                    log("watchdog: " + msg)
                    icon.notify(msg, "LLM Server")
            except Exception:
                log(traceback.format_exc())
            time.sleep(4)

    icon.run(setup=updater)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log(traceback.format_exc())
        raise
