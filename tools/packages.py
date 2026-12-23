"""Installs requirements.txt into the environment that runs this file. Both installers use it, standard library only.

  get      downloads what is missing or outdated and changes nothing, so the server can keep running
  install  installs what "get" downloaded, or downloads it now if "get" didn't run

Both do nothing if the same list was installed in the last 30 days and every package is still there.
After 30 days they look for newer versions again, for the security fixes.
"""
import importlib.metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

REQUIREMENTS = Path(__file__).resolve().with_name("requirements.txt")
STAMP = Path(sys.prefix) / "llmserver-packages.txt"     # the list that was installed
WHEELS = Path(sys.prefix) / "llmserver-wheels"          # "get" leaves its downloads here for "install"
MAX_AGE = 30 * 24 * 3600


def pip(*args):
    subprocess.run([sys.executable, "-m", "pip", *args, "--quiet", "--disable-pip-version-check"], check=True)


def wanted():
    return REQUIREMENTS.read_text(encoding="utf-8")


def names():
    lines = (line.split("#")[0].strip() for line in wanted().splitlines())
    return [re.split(r"[\s\[<>=!~;]", line)[0] for line in lines
            if line and not (line.endswith('sys_platform == "win32"') and sys.platform != "win32")]


def current():
    try:
        if STAMP.read_text(encoding="utf-8") != wanted() or time.time() - STAMP.stat().st_mtime > MAX_AGE:
            return False
        for name in names():
            importlib.metadata.version(name)
    except (OSError, ValueError, importlib.metadata.PackageNotFoundError):
        return False
    return True


def get():
    shutil.rmtree(WHEELS, ignore_errors=True)
    version = tuple(int(n) for n in importlib.metadata.version("pip").split(".")[:2])
    if current() or version < (22, 2):    # older pip can't say what it would install: left to "install"
        return
    print("    Downloading Python packages...", flush=True)
    WHEELS.mkdir()
    report = WHEELS / "report.json"
    pip("install", "--dry-run", "--upgrade", "--report", str(report), "-r", str(REQUIREMENTS))
    found = [p["metadata"] for p in json.loads(report.read_text(encoding="utf-8"))["install"]]
    pins = [f"{p['name']}=={p['version']}" for p in found]
    if pins:
        pip("download", "--no-deps", "--dest", str(WHEELS), *pins)
    (WHEELS / "pins.txt").write_text("\n".join(pins), encoding="utf-8")
    (WHEELS / "complete.txt").write_text(wanted(), encoding="utf-8")    # last: this download can be used


def install():
    if current():
        print("    Python packages are up to date.")
        return
    print("    Installing Python packages...", flush=True)
    STAMP.unlink(missing_ok=True)
    try:
        ready = (WHEELS / "complete.txt").read_text(encoding="utf-8") == wanted()
    except OSError:
        ready = False
    if not ready:
        pip("install", "--upgrade", "-r", str(REQUIREMENTS))
    elif (WHEELS / "pins.txt").stat().st_size:
        pip("install", "--no-deps", "--no-index", "--find-links", str(WHEELS), "-r", str(WHEELS / "pins.txt"))
    STAMP.write_text(wanted(), encoding="utf-8")
    shutil.rmtree(WHEELS, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["get"], ["install"]):
        sys.exit(__doc__)
    try:
        get() if sys.argv[1] == "get" else install()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Python packages: {exc}")
