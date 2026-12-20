#!/usr/bin/env python3
"""Static checks for the PowerShell scripts (Windows PowerShell 5.1 reads BOM-less files as ANSI,
so they must be ASCII). Also checks brackets/quotes are balanced. On Windows, tests/test_scripts.py
additionally runs the real PowerShell parser. Usage: python tools/check_ps.py [files...]"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def problems(path: Path) -> list:
    raw = path.read_bytes()
    out = []
    bad = [i for i, b in enumerate(raw) if b > 127]
    if bad:
        line = raw[:bad[0]].count(b"\n") + 1
        out.append(f"non-ASCII byte at line {line} (PowerShell 5.1 would misread it)")
    s = raw.decode("ascii", errors="replace")
    s = re.sub(r'@"\r?\n.*?\r?\n"@', "", s, flags=re.S)   # here-strings
    s = re.sub(r"<#.*?#>", "", s, flags=re.S)              # block comments
    stack, i, line = [], 0, 1
    pairs = {")": "(", "}": "{", "]": "["}
    while i < len(s):
        c = s[i]
        if c == "\n":
            line += 1
        if c == "#":
            j = s.find("\n", i)
            i = len(s) if j < 0 else j
            continue
        if c in "\"'":
            q, i = c, i + 1
            while i < len(s) and not (s[i] == q and s[i - 1] != "`"):
                line += s[i] == "\n"
                i += 1
        elif c in "({[":
            stack.append((c, line))
        elif c in ")}]":
            if not stack or stack[-1][0] != pairs[c]:
                out.append(f"unmatched {c!r} at line {line}")
                return out
            stack.pop()
        i += 1
    if stack:
        out.append(f"unclosed {stack[-1][0]!r} from line {stack[-1][1]}")
    return out


def main(files) -> int:
    files = [Path(f) for f in files] or sorted((ROOT / "windows").glob("*.ps1")) + [ROOT / "dist" / "install.ps1"]
    failed = 0
    for f in files:
        p = problems(f)
        print(f"{'FAIL' if p else 'ok  '} {f.relative_to(ROOT) if f.is_relative_to(ROOT) else f}" +
              ("".join(f"\n     - {x}" for x in p)))
        failed += bool(p)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
