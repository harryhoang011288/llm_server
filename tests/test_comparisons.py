"""Questions that compare two things find passages about both, with any accents and spelling."""
import unicodedata

from llmserver.grounding import select_evidence
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import shortlist


def test_comparison_includes_second_identifier():
    rows = [{"text": code + " " + "long " * 95, "name": "guide", "page": page}
            for page, code in enumerate(["ERR71", "ERR71 detail", "ERR72"], 1)]
    chosen = select_evidence(rows, "Compare ERR71 and ERR72", 500)
    assert [row["page"] for row in chosen] == [1, 3]
    assert select_evidence([rows[0]] * 8 + [rows[2]], "ERR71 vs ERR72", 500) == chosen


def test_combining_marks_and_british_spelling():
    tools = {t.name: t for t in ToolRegistry(None, None).for_user({"role": "admin"})}
    for text in ("Chuyển 25 mét sang cm", "Convert 15 metres to feet"):
        items = [{"role": "user", "content": unicodedata.normalize("NFD", text)}]
        assert set(shortlist(tools, items, None)) == {"convert_units"}
