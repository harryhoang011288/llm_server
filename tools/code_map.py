#!/usr/bin/env python3
"""The code map: every source file with the first sentence that it says about itself.

    python tools/code_map.py                 # all files
    python tools/code_map.py office chat     # only the lines with all of these words

There is no list to keep up to date. tests/test_docs.py fails for a file that says nothing."""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("llm_server.py", "llmserver/*.py", "office_tools/*.py", "static/app-*.js", "static/sw.js", "windows/*.py", "windows/*.ps1",
         "linux/*.py", "linux/*.sh", "tools/*.py", "tools/*.js", "tools/*.sh", "tests/*.py", "tests/fakes/*.py")


def about(path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".py":
        words = ast.get_docstring(ast.parse(text)) or ""
    else:       # the comment at the top, without the lines for the shell and its checkers
        text = re.sub(r"\A(?:#!.*\n|#Requires.*\n|# shellcheck.*\n|#?\s*\n)+", "", text)
        block = re.match(r"\s*<#(.*?)#>|(?:(?://|#).*\n)+", text, re.S if text.lstrip().startswith("<#") else 0)
        words = "" if not block else block[1] or re.sub(r"(?m)^(?://|#) ?", "", block[0])
    first = " ".join(words.strip().split("\n\n")[0].split())
    return re.split(r"(?<=\.)\s+(?=[A-Z`-])", first)[0]


def files():
    return [path for pattern in FILES for path in sorted(ROOT.glob(pattern))]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for path in files():
        line = f"{path.relative_to(ROOT).as_posix()}: {about(path)}"
        if all(word.casefold() in line.casefold() for word in sys.argv[1:]):
            print(line)
