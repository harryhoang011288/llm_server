"""Stage installer payloads, undo a failed update and restore the previous app, using only Python's standard library."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import urllib.request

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


def undo(stage, data):
    """After a failed update: the app, engine, scripts and settings from before it. Stop the server first."""
    root = stage.parent
    app, previous, engine = root / "app", root / "app.previous", root / "engine"
    if not (stage / "app").exists() and not (stage / "failed").exists():    # the new app is in place
        old = stage / "old" if (stage / "old").exists() else previous
        if (app / "DATA_FORMAT").read_text() != (old / "DATA_FORMAT").read_text():
            raise ValueError("The new version may have changed the data format. Restore a backup instead.")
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
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def wait_idle(port, seconds=30):
    """Lets running replies finish before an update. True if the server works, so an update can be compared to it."""
    end, told = time.monotonic() + seconds, False
    while True:
        report = health(port)
        if not report or report.get("status") != "ok":
            return False
        if not (report.get("active") or report.get("waiting")) or time.monotonic() > end:
            return True
        if not told:
            print("    Waiting for running replies to finish (up to 30 seconds)...", flush=True)
            told = True
        time.sleep(0.5)


def wait_page(port, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if health(port):
            return True
        time.sleep(0.25)
    return False


def wait_healthy(port, seconds=300):
    """False if the server doesn't answer or its model can't load. A slow disk isn't a failure."""
    if not wait_page(port, 60):
        return False
    end, failures = time.monotonic() + seconds, 0
    while time.monotonic() < end:
        report = health(port)
        if report and report.get("status") == "ok":
            return True
        failures = failures + 1 if not report or report.get("status") == "error" else 0
        if failures >= 10:
            return False
        time.sleep(1)
    return True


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
    for name in ("--undo-staged", "--finish-staged"):
        mode.add_argument(name, metavar="DATA_FOLDER", type=Path, help=argparse.SUPPRESS)
    for name in ("--wait-idle", "--wait-page", "--wait-healthy"):
        mode.add_argument(name, metavar="PORT", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent
    for wait, port in ((wait_idle, args.wait_idle), (wait_page, args.wait_page), (wait_healthy, args.wait_healthy)):
        if port is not None:
            parser.exit(0 if wait(port) else 1)
    try:
        if args.restore:
            rollback(folder)
        elif not folder.name.startswith(".install-"):
            raise ValueError("Expected an installer staging directory")
        elif args.undo_staged:
            undo(folder, args.undo_staged)
        elif args.finish_staged:
            finish(folder, args.finish_staged)
        else:
            install(folder)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Cannot switch application: {exc}\n")
