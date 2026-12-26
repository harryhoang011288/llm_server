"""Installs requirements.txt, in the exact versions of constraints.txt, into the environment that runs this file.
Both installers use it, standard library only.

  get      downloads what is missing or outdated and changes nothing, so the server can keep running
  install  installs what "get" downloaded, or downloads it now if "get" didn't run
  restore  puts back the versions that "install" replaced, without a network

The first two do nothing if the same versions were installed before and every package is still there.
"""
import importlib.metadata
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

REQUIREMENTS = Path(__file__).resolve().with_name("requirements.txt")
CONSTRAINTS = REQUIREMENTS.with_name("constraints.txt")
STAMP = Path(sys.prefix) / "llmserver-packages.txt"     # what was installed: both lists
WHEELS = Path(sys.prefix) / "llmserver-wheels"          # "get" leaves its downloads here for "install"


def pip(*args):
    subprocess.run([sys.executable, "-m", "pip", *args, "--quiet", "--disable-pip-version-check"], check=True)


def wanted():
    return REQUIREMENTS.read_text(encoding="utf-8") + CONSTRAINTS.read_text(encoding="utf-8")


def names():
    lines = (line.split("#")[0].strip() for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines())
    return [re.split(r"[\s\[<>=!~;]", line)[0] for line in lines
            if line and not (line.endswith('sys_platform == "win32"') and sys.platform != "win32")]


def current():
    try:
        if STAMP.read_text(encoding="utf-8") != wanted():
            return False
        # Use the same environment markers as pip (including per-Python pins).
        try:
            from packaging.requirements import Requirement
        except ImportError:  # a new venv may have only pip
            from pip._vendor.packaging.requirements import Requirement
        installed = {name.lower().replace("_", "-"): importlib.metadata.version(name) for name in names()}
        for line in CONSTRAINTS.read_text(encoding="utf-8").splitlines():
            line = line.partition("#")[0].strip()
            if not line:
                continue
            pin = Requirement(line)
            actual = installed.get(pin.name.lower().replace("_", "-"))
            if actual and (not pin.marker or pin.marker.evaluate()) and actual not in pin.specifier:
                return False
    except (OSError, ImportError, ValueError, importlib.metadata.PackageNotFoundError):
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
    pip("install", "--dry-run", "--upgrade", "--report", str(report), "-r", str(REQUIREMENTS), "-c", str(CONSTRAINTS))
    found = [p["metadata"] for p in json.loads(report.read_text(encoding="utf-8"))["install"]]
    pins = [f"{p['name']}=={p['version']}" for p in found]
    if pins:
        pip("download", "--no-deps", "--dest", str(WHEELS), *pins)
        save_replaced([p["name"] for p in found])
    (WHEELS / "pins.txt").write_text("\n".join(pins), encoding="utf-8")
    (WHEELS / "complete.txt").write_text(wanted(), encoding="utf-8")    # last: this download can be used


def save_replaced(changing):
    """The installed versions of these packages, for "restore". An update goes on without them."""
    old = []
    for name in changing:
        try:
            old.append(f"{name}=={importlib.metadata.version(name)}")
        except importlib.metadata.PackageNotFoundError:
            pass  # a new package: harmless to the version before
    try:
        if old:
            pip("download", "--no-deps", "--dest", str(WHEELS / "replaced"), *old)
            (WHEELS / "replaced.txt").write_text("\n".join(old), encoding="utf-8")
    except subprocess.CalledProcessError:
        print("    The current package versions couldn't be saved; going back would keep the new ones.", flush=True)


def restore():
    STAMP.unlink(missing_ok=True)    # the next update looks at every package again
    if (WHEELS / "replaced.txt").exists():
        pip("install", "--no-deps", "--no-index", "--find-links", str(WHEELS / "replaced"), "-r", str(WHEELS / "replaced.txt"))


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
        pip("install", "--upgrade", "-r", str(REQUIREMENTS), "-c", str(CONSTRAINTS))
    elif (WHEELS / "pins.txt").stat().st_size:
        pip("install", "--no-deps", "--no-index", "--find-links", str(WHEELS), "-r", str(WHEELS / "pins.txt"))
    STAMP.write_text(wanted(), encoding="utf-8")


if __name__ == "__main__":
    commands = {"get": get, "install": install, "restore": restore}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        commands[sys.argv[1]]()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Python packages: {exc}")
