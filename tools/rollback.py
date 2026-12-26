"""Stage installer payloads, undo a failed update and restore the previous app, using only Python's standard library."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

SAVED_CONFIG = "config.json.before-update"


def metadata(app):
    if app.is_symlink() or not (app / "llm_server.py").is_file() or not (app / "static/index.html").is_file():
        raise ValueError(f"Not an application directory: {app}")
    version = (app / "VERSION").read_text(encoding="ascii").strip()
    schema = (app / "DATA_FORMAT").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version) or not re.fullmatch(r"[1-9][0-9]*", schema):
        raise ValueError("Invalid version or data format")
    return tuple(map(int, version.split("."))), int(schema)


def move(source, target):
    """Windows can hold a program's files for a moment after it has ended."""
    for attempt in range(20):
        try:
            source.rename(target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.5)


def replace_app(app, incoming, outgoing):
    """Keep the old directory recoverable until the new one is in place."""
    if outgoing.exists():
        raise ValueError(f"Destination already exists: {outgoing}")
    move(app, outgoing)
    try:
        move(incoming, app)
    except OSError:
        move(outgoing, app)
        raise


def verify_payload(app):
    """Catch damaged upgrades before discarding the displaced app."""
    metadata(app)
    for path in [app / "llm_server.py", *(app / "llmserver").glob("*.py"), *(app / "office_tools").glob("*.py")]:
        compile(path.read_bytes(), str(path), "exec")
    if not (app / "static/index.html").stat().st_size:
        raise ValueError("Empty chat page")


def install(stage):
    root = stage.parent
    app, previous, incoming = root / "app", root / "app.previous", stage / "app"
    new, schema = metadata(incoming)
    if app.is_symlink() or previous.is_symlink():
        raise ValueError("Expected real application directories")
    if previous.exists():
        metadata(previous)
    current = None
    if app.exists():
        if (app / "VERSION").exists() or (app / "DATA_FORMAT").exists():
            current, old_schema = metadata(app)
            if schema < old_schema or new < current:
                raise ValueError("Downgrade refused. Use rollback.py with a compatible snapshot.")
        elif any(app.iterdir()) and not (app / "llm_server.py").is_file():
            raise ValueError("Unrecognized app directory")
    saved = stage / "files"
    saved.mkdir(exist_ok=True)
    for file in list(stage.iterdir()):
        if file.is_file():
            dest = root / file.name
            if dest.is_symlink() or dest.is_dir():
                raise ValueError(f"Invalid installer destination: {dest}")
            if dest.exists():
                shutil.copy2(dest, saved / file.name)
            shutil.copy2(file, dest)
    if not app.exists():
        verify_payload(incoming)
        incoming.rename(app)
    else:
        replace_app(app, incoming, stage / "old")
        try:
            verify_payload(app)
        except Exception:
            replace_app(app, stage / "old", stage / "failed")
            raise
        if current != new:
            if previous.exists():
                previous.rename(stage / "obsolete")
            if current:
                (stage / "old").rename(previous)


def data_format(app):
    """None for an app from before versions."""
    try:
        return (app / "DATA_FORMAT").read_text(encoding="ascii").strip()
    except OSError:
        return None


def backups_of(app):
    """The app's backup code (standard library only)."""
    sys.path.insert(0, str(app))
    from llmserver import backups
    return backups


def backup(stage, data, stopped):
    """Backs up the data before an update. Normally while the server still runs; if the data format changes,
    after it has stopped, because then going back needs every last change."""
    changes = (stage.parent / "app").exists() and data_format(stage.parent / "app") != data_format(stage / "app")
    if changes != stopped or not (data / "config.json").exists():
        return
    print("    Backing up your settings, accounts, chats and knowledge base...", flush=True)
    config = json.loads((data / "config.json").read_text(encoding="utf-8-sig"))
    folder = config.get("backup_dir")
    made = backups_of(stage / "app").Backups(
        str(folder or data / "backups"), str(data / "config.json"), str(data / "logs/stats.db"), str(data / "knowledge"),
        config.get("backup_keep", 14) if folder else 3, log_dir=str(data / "logs"))
    try:    # someone may go back to the version before, so it must be able to restore this backup
        shared = "llm-backup-documents" in (stage.parent / "app/llmserver/backups.py").read_text(encoding="utf-8")
    except OSError:
        shared = False
    file = Path(made.dest) / made.run(complete=not shared)["file"]
    if os.name != "nt":
        os.chmod(file, 0o600)
    print(f"    Backup: {file}")
    if stopped:
        (stage / "backup").mkdir(exist_ok=True)
        (stage / "backup/path.txt").write_text(str(file), encoding="utf-8")


def trial_python(root):
    """The Python the server itself runs with: pythonw.exe on a Windows PC, python.exe in a Windows service.
    An antivirus checks every file the first time a program opens it (seconds, measured with Defender). With
    the same program that is over before the old server stops."""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    if os.name == "nt" and windowless.exists() and not (root / "llmserver-service.exe").exists():
        return str(windowless)
    return sys.executable


def try_staged(stage, seconds=120):
    """Starts the new version next to the running one, with an empty data folder, the built-in test model and
    a free port. Run by the environment's Python, with new packages (if any) only visible to this trial."""
    print("    Trying the new version...", flush=True)
    trial, wheels = stage / "trial", Path(sys.prefix) / "llmserver-wheels"
    trial.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "PYTHON"))}
    env["PYTHONIOENCODING"] = "utf-8"
    pins = wheels / "pins.txt"
    if (wheels / "complete.txt").exists() and pins.exists() and pins.stat().st_size:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps",
                        "--no-index", "--find-links", str(wheels), "--target", str(trial / "packages"), "-r", str(pins)],
                       check=True)
        env["PYTHONPATH"] = str(trial / "packages")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (trial / "config.json").write_text(json.dumps({"port": port}))
    group = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with open(trial / "server.log", "wb") as log:
        server = subprocess.Popen(
            [trial_python(stage.parent), str(stage / "app/llm_server.py"), "serve", "--model", "echo", "--port", str(port),
             "--mcp-worker-port", "0", "--config", str(trial / "config.json"), "--log-dir", str(trial / "logs"),
             "--kb-dir", str(trial / "knowledge"), "--models-dir", str(trial / "models")],
            cwd=trial, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **group)
    problem = "it didn't answer in time"
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if server.poll() is not None:
                problem = f"it ended with code {server.returncode}"
                break
            if (health(port) or {}).get("status") == "ok":
                problem = try_requests(f"http://127.0.0.1:{port}")
                break
            time.sleep(0.25)
    finally:
        if os.name == "nt":     # the environment's python.exe has the real one as a child
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(server.pid)], capture_output=True)
        else:
            try:
                os.killpg(server.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        server.wait(30)
    if problem:
        lines = (trial / "server.log").read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        raise ValueError("\n      ".join([f"the new version doesn't work here: {problem}", *lines]))


def try_requests(url):
    """What is wrong with this server's page or chat, or None."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/", timeout=30) as r:
            if b"<html" not in r.read().lower():
                return "its chat page is empty"
        body = json.dumps({"messages": [{"role": "user", "content": "trial"}]}).encode()
        with opener.open(urllib.request.Request(url + "/v1/chat/completions", body, {"Content-Type": "application/json"}),
                         timeout=30) as r:
            if "trial" not in json.load(r)["choices"][0]["message"]["content"]:
                return "its chat gives a wrong reply"
    except (OSError, ValueError, LookupError, TypeError) as exc:
        return f"a request failed ({exc})"


def undo(stage, data):
    """After a failed update: the app, engine, scripts and settings from before it. Stop the server first."""
    root = stage.parent
    app, previous, engine = root / "app", root / "app.previous", root / "engine"
    if not (stage / "app").exists() and not (stage / "failed").exists():    # the new app is in place
        old = stage / "old" if (stage / "old").exists() else previous
        if data_format(app) != data_format(old):    # the new version may have converted the data
            saved = stage / "backup/path.txt"
            if not saved.exists():
                raise ValueError("The new version may have changed the data format. Restore a backup instead.")
            kept = backups_of(app).restore(saved.read_text(encoding="utf-8"), data)
            print(f"    Your data is back as it was before the update. What the new version left is in {kept}.")
        replace_app(app, old, stage / "failed")
        if (stage / "obsolete").exists():
            move(stage / "obsolete", previous)
    if (root / "engine.replaced").exists():
        if engine.exists():
            move(engine, stage / "engine")
        move(root / "engine.replaced", engine)
    for file in (stage / "files").glob("*"):
        shutil.copy2(file, root / file.name)
    if (data / SAVED_CONFIG).exists():
        os.replace(data / SAVED_CONFIG, data / "config.json")


def finish(stage, data):
    """The update works: delete what undo() would have needed."""
    (data / SAVED_CONFIG).unlink(missing_ok=True)
    for folder in (stage.parent / "engine.replaced", stage.parent / "venv/llmserver-wheels", stage):
        shutil.rmtree(folder, ignore_errors=True)


def health(port):
    """The server's status report, or None if it doesn't answer."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            report = json.load(r)
            return report if isinstance(report, dict) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def wait_idle(port, seconds=30):
    """A health sample alone cannot authorize a stop. This only observes the queue."""
    end, told = time.monotonic() + seconds, False
    while True:
        report = health(port)
        if not report or report.get("status") != "ok":
            return False
        if report.get("active") == 0 and report.get("waiting") == 0:
            return True
        if time.monotonic() >= end:
            return False
        if not told:
            print("    Waiting for running replies to finish (up to 30 seconds)...", flush=True)
            told = True
        time.sleep(0.5)


def stopped(port, logs):
    """No handover. Both the supervisor lock and API listener must be free.
    Missing or malformed health information alone never authorizes a stop."""
    # Windows can spend more than two seconds retrying a refused connection.
    # Test ownership directly, without connecting or accepting any traffic.
    try:
        with socket.socket() as listener:
            option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
            listener.setsockopt(socket.SOL_SOCKET, option, 1)
            listener.bind(("127.0.0.1", port))
    except (OSError, OverflowError):
        return False
    try:
        with (logs / "supervisor.lock").open("rb") as f:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def wait_page(port, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if health(port):
            return True
        time.sleep(0.25)
    return False


def trial_completion(port):
    """A first install has no port helper to run the private engine check."""
    body = {"messages": [{"role": "user", "content": "Say hello"}], "temperature": 0, "max_tokens": 12}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=30) as r:
            reply = json.load(r)
        choice = reply["choices"][0]
        return bool(not reply.get("error") and choice.get("finish_reason") in ("stop", "length")
                    and (choice["message"].get("content") or "").strip())
    except (OSError, ValueError, LookupError, TypeError, AttributeError, http.client.HTTPException):
        return False


def wait_healthy(port, seconds=300, data=None, restoring=False):
    """Only a working model can commit a switch. A timeout keeps recovery files."""
    expected, note = None, None
    if data:
        try:
            expected = os.path.basename(json.loads((data / "config.json").read_text(encoding="utf-8-sig"))["model"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        note = data / "logs" / "handover.json"
    end, failures = time.monotonic() + seconds, 0
    startup = time.monotonic() + 60
    while time.monotonic() < end:
        state = {}
        if note and note.exists():
            try:
                state = json.loads(note.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            if state.get("held") and state.get("probe") != "ready":
                if not restoring and time.monotonic() >= state.get("rollback_at", end):
                    print("    The new model took too long. Reserving time for rollback.", flush=True)
                    return False
                # During undo the old process still has to replace the failed candidate's status.
                if state.get("probe") == "failed" and not restoring:
                    return False
                if not state.get("candidate") and time.monotonic() >= startup:
                    return False
                time.sleep(0.1)
                continue
        report = health(port)
        if report and report.get("status") == "ok":
            if not data:
                return True
            if report.get("model") != expected:
                return False
            return state.get("probe") == "ready" or trial_completion(port)
        if not report and time.monotonic() >= startup:
            return False
        failures = failures + 1 if report and report.get("status") == "error" else 0
        if failures >= 3:
            return False
        time.sleep(0.5)
    print("    Model readiness timed out. Check the server log before retrying.", flush=True)
    return False


def rollback(root):
    app, previous = root / "app", root / "app.previous"
    current, schema = metadata(app)
    target, prior_schema = metadata(previous)
    if schema != prior_schema or target >= current:
        raise ValueError("Rollback requires an older release with the same data format")
    # Rename on the same filesystem. Keep the displaced app for recovery.
    temp = Path(tempfile.mkdtemp(prefix=".rollback-", dir=root))
    replace_app(app, previous, temp / "old")
    (temp / "old").rename(previous)
    temp.rmdir()
    print("Restored LLM Server", ".".join(map(str, target)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stop the server and back up your data before rollback.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--install-staged", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--restore", action="store_true", help="Restore the previous compatible app")
    mode.add_argument("--try-staged", action="store_true", help=argparse.SUPPRESS)
    for name in ("--undo-staged", "--finish-staged", "--backup-running", "--backup-stopped"):
        mode.add_argument(name, metavar="DATA_FOLDER", type=Path, help=argparse.SUPPRESS)
    for name in ("--wait-idle", "--wait-page", "--wait-healthy"):
        mode.add_argument(name, metavar="PORT", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--require-stopped", metavar="LOGS", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--check-model", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--restoring", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.wait_healthy is not None:
        parser.exit(0 if wait_healthy(args.wait_healthy, data=args.check_model, restoring=args.restoring) else 1)
    if args.require_stopped is not None:
        if args.wait_idle is None or not stopped(args.wait_idle, args.require_stopped):
            parser.exit(2, "Update deferred. The running server could not confirm that all requests finished. "
                        "Try again when quiet. For an older version, stop it during a maintenance window.\n")
        parser.exit(0)
    folder = Path(__file__).resolve().parent
    for wait, port in ((wait_idle, args.wait_idle), (wait_page, args.wait_page)):
        if port is not None:
            parser.exit(0 if wait(port) else 1)
    try:
        if args.restore:
            rollback(folder)
        elif not folder.name.startswith(".install-"):
            raise ValueError("Expected an installer staging directory")
        elif args.try_staged:
            try_staged(folder)
        elif args.backup_running or args.backup_stopped:
            backup(folder, args.backup_running or args.backup_stopped, bool(args.backup_stopped))
        elif args.undo_staged:
            undo(folder, args.undo_staged)
        elif args.finish_staged:
            finish(folder, args.finish_staged)
        else:
            install(folder)
    except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Cannot switch application: {exc}\n")
