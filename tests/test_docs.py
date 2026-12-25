"""The documents for developers stay true: the areas in CLAUDE.md, what each file says about itself, sections and links that exist."""
import re
from pathlib import Path

import pytest

from tools import code_map

ROOT = Path(__file__).resolve().parents[1]
DOCS = sorted(ROOT.glob("*.md"))


def text(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_file_says_what_it_is():
    """`python tools/code_map.py` prints it. Start a new file with one sentence on what it is for."""
    assert len(code_map.files()) > 300
    assert not [path.name for path in code_map.files() if len(code_map.about(path)) < 15]


def test_every_module_is_in_an_area():
    """The table under "Where things are" in CLAUDE.md. A new module goes into the row where somebody would look for it."""
    table = text("CLAUDE.md").partition("## Where things are")[2].partition("\n## ")[0]
    rows = [line.split("|")[1:4] for line in table.split("\n") if line.startswith("| ")][1:]
    assert len(rows) > 10
    named = set()
    for area, files, tests in rows:
        for folder, cell in ("llmserver", files), ("tests", tests):
            for name in re.findall(r"`([\w/*.-]+\.\w+|\w+/\*)`", cell):
                found = {*ROOT.glob(name), *(ROOT / folder).glob(name)}
                assert found, f"{area.strip()}: there is no {name}"
                named |= found
    missing = {path for folder in ("llmserver", "office_tools") for path in (ROOT / folder).glob("*.py")} - named - {ROOT / "llmserver/__init__.py"}
    assert not missing, "add them to the table under \"Where things are\" in CLAUDE.md"


def test_sections_that_are_referred_to_exist():
    """§ means a section of TECHNICAL.md, everywhere."""
    sections = set(re.findall(r"(?m)^#{2,3} (\d+(?:\.\d+)?)[. ]", text("TECHNICAL.md")))
    assert len(sections) > 60
    files = [*DOCS, *(path for path in code_map.files() if path.name != "test_docs.py")]
    wrong = [f"{path.name}: §{number}" for path in files for number in re.findall(r"§ ?(\d+(?:\.\d+)?)", path.read_text(encoding="utf-8-sig")) if number not in sections]
    assert not wrong


@pytest.mark.parametrize("path", DOCS, ids=lambda path: path.name)
def test_links_between_the_documents(path):
    def anchors(name):
        lines = re.sub(r"(?ms)^```.*?^```", "", text(name))
        heads = [re.sub(r"[^\w\- ]", "", head.lower()).strip().replace(" ", "-") for head in re.findall(r"(?m)^#{1,6} (.+)$", lines)]
        return {*heads, *(f"{head}-{n}" for head in heads for n in range(1, heads.count(head))), *re.findall(r'<a (?:id|name)="([^"]+)"', lines)}
    wrong = []
    for name, anchor in re.findall(r"\]\((?!https?:|mailto:)([^)#\s]*)#?([^)\s]*)\)", path.read_text(encoding="utf-8")):
        target = name or path.name
        if not (ROOT / target).exists() or anchor and target.endswith(".md") and anchor not in anchors(target):
            wrong.append(f"{name}#{anchor}")
    assert not wrong
