#!/usr/bin/env python3
"""One command for "is it done?": style check, script checks, both installer builds and the tests.

    python tools/check.py            # everything except the browser tests (about 6 min on GitHub's 4 CPUs)
    python tools/check.py --fast     # unit tests + fast API tests, no slow/browser
    python tools/check.py --all      # also the browser tests (needs Playwright + Chromium)
    python tools/check.py --serial   # tests one at a time (default: side by side with pytest-xdist)
    python tools/check.py -- -k ollama   # extra arguments after -- go to pytest
    python tools/check.py -- --part 1/2  # half of the test files: GitHub runs both halves at once

Run it from anywhere; it works in the folder above tools/. Exit code 0 only if every step passed.
The builds write dist/install.ps1 and dist/install.sh. Git ignores that folder: GitHub builds the
downloads itself, from main (.github/workflows/newest.yml) and from version tags (release.yml).
"""
import argparse
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(name: str, cmd: list, results: list, optional_tool: str = None):
    """Runs one step and records (name, status, seconds)."""
    if optional_tool and not shutil.which(optional_tool):
        results.append((name, f"skipped ({optional_tool} not installed)", 0.0))
        print(f"\n== {name}: skipped, {optional_tool} not installed")
        return
    print(f"\n== {name}: {' '.join(cmd)}", flush=True)
    t0 = time.time()
    code = subprocess.call(cmd, cwd=ROOT)
    results.append((name, "ok" if code == 0 else f"FAILED (exit {code})", time.time() - t0))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--fast", action="store_true", help="skip slow and browser tests")
    g.add_argument("--all", action="store_true", help="include the browser tests")
    p.add_argument("--no-tests", action="store_true", help="only style, scripts and builds")
    p.add_argument("--serial", action="store_true", help="run tests one at a time, not side by side")
    p.add_argument("pytest_args", nargs="*", help="after --: passed to pytest")
    args = p.parse_args()

    py = sys.executable
    results = []

    try:
        import ruff  # noqa: F401  (the package ships the ruff binary)
        ruff_cmd = [py, "-m", "ruff"]
    except ImportError:
        ruff_cmd = ["ruff"] if shutil.which("ruff") else None
    if ruff_cmd:
        run("style (ruff, see ruff.toml)", ruff_cmd + ["check", "."], results)
    else:
        results.append(("style (ruff)", "FAILED (not installed: pip install -r requirements-dev.txt)", 0.0))

    run("build dist/install.ps1", [py, "windows/build.py"], results)
    run("build dist/install.sh", [py, "linux/build.py"], results)
    run("PowerShell 5.1 rules", [py, "tools/check_ps.py"], results)
    run("page scripts load in order", ["node", "tools/check_page.js"], results, optional_tool="node")
    run("bash syntax of dist/install.sh", ["bash", "-n", "dist/install.sh"], results, optional_tool="bash")
    sh = sorted(os.path.join("linux", f) for f in os.listdir(os.path.join(ROOT, "linux")) if f.endswith(".sh"))
    run("shellcheck linux/*.sh", ["shellcheck", "-S", "warning", *sh], results, optional_tool="shellcheck")

    if not args.no_tests:
        if args.all:
            marker = []
        elif args.fast:
            marker = ["-m", "not browser and not slow"]
        else:
            marker = ["-m", "not browser"]
        workers = []
        if not args.serial:
            try:
                import xdist  # noqa: F401  (pytest-xdist: tests side by side, one process per CPU)
                workers = ["-n", "auto"]
            except ImportError:
                print("\n(pytest-xdist not installed: tests run one at a time; pip install -r requirements-dev.txt)")
        run("tests (pytest " + " ".join(marker + workers or ["all"]) + ")",
            [py, "-m", "pytest", "-q", "--durations=30", *workers, *marker, *args.pytest_args], results)

    print("\n" + "=" * 72)
    width = max(len(n) for n, _, _ in results)
    for name, status, secs in results:
        print(f"{name.ljust(width)}  {status}" + (f"  ({secs:.0f} s)" if secs >= 1 else ""))
    failed = [n for n, s, _ in results if s.startswith("FAILED")]
    print("=" * 72)
    print("ALL CHECKS PASSED" if not failed else f"{len(failed)} step(s) failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
