"""Writes constraints.txt: the exact version of every Python package the server and its tests use.

    python tools/lock.py              after a change to requirements.txt or requirements-dev.txt: keeps the other versions
    python tools/lock.py --upgrade    the newest versions those two files allow

One list for Windows and Linux and for Python 3.10 and newer. Needs uv (pip install uv). Both installers and
GitHub's checks install exactly these versions, so what was tested is what gets installed.
"""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "constraints.txt"
HEADER = "# Exact package versions. Written by tools/lock.py, don't edit.\n"

if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--upgrade"]):
        sys.exit(__doc__)
    subprocess.run([sys.executable, "-m", "uv", "pip", "compile", "requirements.txt", "requirements-dev.txt",
                    "--universal", "--python-version", "3.10", "--no-header", "--no-annotate", "--quiet",
                    "--output-file", LIST.name, *sys.argv[1:]], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    LIST.write_text(HEADER + LIST.read_text(encoding="utf-8").replace(HEADER, ""), encoding="utf-8", newline="\n")
