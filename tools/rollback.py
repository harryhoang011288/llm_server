"""Stage installer payloads and restore the previous app offline, using only Python's standard library."""
import argparse
from pathlib import Path
import re
import shutil
import tempfile


def metadata(app):
    if app.is_symlink() or not (app / "llm_server.py").is_file() or not (app / "static/index.html").is_file():
        raise ValueError(f"Not an application directory: {app}")
    version = (app / "VERSION").read_text(encoding="ascii").strip()
    schema = (app / "DATA_FORMAT").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version) or not re.fullmatch(r"[1-9][0-9]*", schema):
        raise ValueError("Invalid version or data format")
    return tuple(map(int, version.split("."))), int(schema)


def replace_app(app, incoming, outgoing):
    """Keep the old directory recoverable until the new one is in place."""
    if outgoing.exists():
        raise ValueError(f"Destination already exists: {outgoing}")
    app.rename(outgoing)
    try:
        incoming.rename(app)
    except OSError:
        outgoing.rename(app)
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
    for file in stage.iterdir():
        if file.is_file():
            dest = root / file.name
            if dest.is_symlink() or dest.is_dir():
                raise ValueError(f"Invalid installer destination: {dest}")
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
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent
    try:
        if args.install_staged:
            if not folder.name.startswith(".install-"):
                raise ValueError("Expected an installer staging directory")
            install(folder)
        else:
            rollback(folder)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Cannot switch application: {exc}\n")
