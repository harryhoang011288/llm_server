#!/usr/bin/env python3
"""Suggest pytest files for llm_server changes using the area table maintained in CLAUDE.md."""

import argparse
import os
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SKILL = Path(__file__).resolve().parents[1].relative_to(ROOT).as_posix()
CLAUDE_SKILL = f".claude/skills/{Path(SKILL).name}"

# Cross-cutting checks beyond the area table. Use the repository's test names.
EXTRA = {
    "*.md": "test_docs.py",
    "llmserver/__init__.py": "test_imports.py",
    "llmserver/admission.py": "test_admission_deadlines.py test_run_admission.py",
    "llmserver/api_guard.py": "test_auth.py test_role_managers.py test_server_mode.py",
    "llmserver/api_ollama.py": "test_tools.py",
    "llmserver/office_pool.py": "test_document_queue.py",
    "llmserver/office_worker.py": "test_document_queue.py",
    "llmserver/roles.py": "test_access.py",
    "llmserver/scheduler.py": "test_document_queue.py test_slot_capacity.py test_admission_deadlines.py",
    "llmserver/settings.py": "test_install_settings.py test_takeover.py",
    "llmserver/worker*.py": "test_document_queue.py",
    "VERSION": "test_releases.py test_installer_checks.py",
    "DATA_FORMAT": "test_releases.py test_backups.py test_durability.py",
}


def changed_files():
    """Include both sides of renames, staged and unstaged edits and new non-ignored files."""
    def git(*args):
        data = subprocess.check_output(["git", *args, "-z"], cwd=ROOT)
        return {os.fsdecode(path) for path in data.split(b"\0") if path}

    return git("diff", "--name-only", "--no-renames", "HEAD") | git("ls-files", "--others", "--exclude-standard")


def test_map():
    """Mirror tests/test_docs.py. Ignore prose and live benchmark tools in the test column."""
    doc = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    table = doc.partition("## Where things are")[2].partition("\n## ")[0]
    rules = []
    for line in table.splitlines():
        if not line.startswith("| "):
            continue
        _, sources, checks = line.strip("|").split("|")
        tests = re.findall(r"`(test_[\w*]+\.py)`", checks)
        for name in re.findall(r"`([\w/*.-]+\.\w+|\w+/\*)`", sources):
            if "/" not in name and name != "llm_server.py":
                name = "llmserver/" + name
            rules.append((name, tests))
    if not rules:
        raise ValueError("Cannot read the area table in CLAUDE.md. Check tests/test_docs.py.")
    rules.extend((name, tests.split()) for name, tests in EXTRA.items())
    return rules


def select(paths):
    rules = test_map()
    available = {p.name for p in (ROOT / "tests").glob("test_*.py")
                 if p.is_file() and re.fullmatch(r"test_\w+\.py", p.name)}
    selected, unmapped = set(), []
    for path in sorted(paths):
        patterns = set()
        if path.startswith("tests/") and path[6:] in available:
            patterns.add(path[6:])
        same_name = "test_" + Path(path).name.lstrip("_")
        if path.startswith(("llmserver/", "office_tools/")) and same_name in available:
            patterns.add(same_name)
        for source, checks in rules:
            if path.count("/") == source.count("/") and fnmatchcase(path, source):
                patterns.update(checks)
        matched = {test for test in available if any(fnmatchcase(test, pattern) for pattern in patterns)}
        if not matched:
            unmapped.append(path)
        selected.update(matched)
    return ["tests/" + name for name in sorted(selected)], unmapped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", help="repository-relative paths (default: local Git changes)")
    parser.add_argument("--run", action="store_true", help="run the selected files with this Python interpreter")
    args = parser.parse_args()
    try:
        paths = {Path(p.replace("\\", "/")).as_posix() for p in args.paths} or changed_files()
        skill_paths = {p for p in paths if p.startswith((SKILL + "/", CLAUDE_SKILL + "/"))}
        if skill_paths:
            print(f"For the skill, run python {SKILL}/scripts/project_check.py --skill-only")
            paths -= skill_paths
        tests, unmapped = select(paths)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(f"{exc}. Check the checkout or supply repository-relative paths.")

    if unmapped:
        print("No focused mapping for " + ", ".join(unmapped) + ". Review these and run python tools/check.py.",
              file=sys.stderr)
    if not tests:
        print("No pytest files selected.")
        return 2 if args.run or unmapped else 0
    if "tests/test_ui.py" in tests:
        print("Browser tests selected. Check Playwright and Chromium availability.")
    print("python -m pytest -q " + " ".join(tests), flush=True)
    if args.run:
        return subprocess.call([sys.executable, "-m", "pytest", "-q", *tests], cwd=ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
