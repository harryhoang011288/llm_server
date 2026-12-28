#!/usr/bin/env python3
"""Check the llm-server-dev skill, then run tools/check.py with the supplied arguments."""

import os
import re
import subprocess
import sys
from pathlib import Path

from select_tests import CLAUDE_SKILL, ROOT, select, test_map

SKILL = Path(__file__).resolve().parents[1]


def check_skill():
    """Catch broken local links, stale test patterns and errors in representative selections."""
    entry = SKILL / "SKILL.md"
    text = entry.read_text(encoding="utf-8")
    header, end, _ = text.partition("\n---\n")
    if not header.startswith("---\n") or not end:
        raise ValueError("Missing frontmatter in SKILL.md")
    if f"name: {SKILL.name}" not in header.splitlines() or not re.search(r"(?m)^description: +\S", header):
        raise ValueError("Check the skill name and description in SKILL.md")
    if f"${SKILL.name}" not in (SKILL / "agents/openai.yaml").read_text(encoding="utf-8"):
        raise ValueError("The default prompt should name this skill")

    claude = ROOT / CLAUDE_SKILL / "SKILL.md"
    wrapper = claude.read_text(encoding="utf-8")
    if not wrapper.startswith(header + end):
        raise ValueError("Keep the Claude Code and Codex skill frontmatter in sync")
    target = Path(os.path.relpath(entry, claude.parent)).as_posix()
    if f"]({target})" not in wrapper:
        raise ValueError(f"Link the Claude Code entry to {target}")

    guides = sorted((SKILL / "references").glob("*.md"))
    for guide in guides:
        if f"](references/{guide.name})" not in text:
            raise ValueError(f"Link {guide.name} from SKILL.md")
    for page in [entry, *guides]:
        body = page.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)#\s]+)", body):
            if "://" not in link and not (page.parent / link).exists():
                raise ValueError(f"Broken link in {page.name} to {link}")

    for source, patterns in test_map():
        for pattern in patterns:
            if not any((ROOT / "tests").glob(pattern)):
                raise ValueError(f"{source} refers to missing tests matching {pattern}")

    cases = {
        "llmserver/web_ranking.py": ["test_web_index.py"],
        "llmserver/scheduler.py": ["test_load_policy.py", "test_document_queue.py"],
        "llmserver/api_search.py": ["test_access.py", "test_web_index.py"],
        "static/app-settings.js": ["test_ui.py"],
        "office_tools/_tables.py": ["test_workbook.py", "test_chat_tools.py"],
        "tests/test_docs.py": ["test_docs.py"],
    }
    for source, expected in cases.items():
        files, _ = select([source])
        for name in expected:
            if f"tests/{name}" not in files:
                raise ValueError(f"Expected {name} for {source}")
    print(f"Skill checks passed ({len(guides)} guides, {len(cases)} test selections).", flush=True)


def run_as_subreaper(command):
    """Collect orphaned test engines in Linux containers whose PID 1 never waits for them."""
    if sys.platform != "linux":
        sys.exit("--subreaper requires Linux")
    import ctypes

    # This affects only the lifetime of this helper and descendants of its own test run.
    PR_SET_CHILD_SUBREAPER = 36
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        sys.exit(f"Cannot enable child reaping. {os.strerror(ctypes.get_errno())}")
    os.chdir(ROOT)
    runner = os.spawnv(os.P_NOWAIT, command[0], command)
    while True:
        pid, status = os.wait()
        if pid == runner:
            return os.waitstatus_to_exitcode(status)


def main(args):
    if args == ["--help"] or args == ["-h"]:
        print(__doc__)
        print("Use --skill-only to skip repository builds and tests.")
        print("Put --subreaper first to collect orphaned processes in a Linux container.\n", flush=True)
    else:
        try:
            check_skill()
        except (OSError, ValueError) as exc:
            print(f"Skill check failed. {exc}", file=sys.stderr)
            return 1
        if args == ["--skill-only"]:
            return 0
    if args[:1] == ["--subreaper"]:
        return run_as_subreaper([sys.executable, "tools/check.py", *args[1:]])
    return subprocess.call([sys.executable, "tools/check.py", *args], cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
