"""Circles of files that import each other, also inside functions: the ones there are, and that no other file joins them."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# A file in a circle can't be read, tried or moved without the others. These are left from before. Make them smaller, never larger.
CIRCLES = [
    # The table reader, and the Excel work that it calls and that reads tables with it.
    {"llmserver.extract", "llmserver.tool_files", "office_tools._excel_analysis", "office_tools._excel_arithmetic",
     "office_tools._excel_edits", "office_tools._excel_formulas", "office_tools._excel_headers", "office_tools._excel_layout",
     "office_tools._excel_navigation", "office_tools._excel_preserve", "office_tools._excel_quality", "office_tools._excel_rows",
     "office_tools._excel_rules", "office_tools._mcp_archive", "office_tools._mcp_files", "office_tools._mcp_ppt",
     "office_tools._mcp_reports", "office_tools._mcp_tables", "office_tools._mcp_word", "office_tools._office_print"},
    {"llmserver.backends", "llmserver.embeddings", "llmserver.monitoring", "llmserver.takeover", "llmserver.workers"},
    # What a request about a workbook means.
    {"llmserver.office_excel", "llmserver.office_excel_filters", "llmserver.office_excel_language",
     "llmserver.office_excel_router", "llmserver.office_excel_styles", "llmserver.office_intent"},
    {"office_tools._xlsx", "office_tools.analyze_table", "office_tools.spreadsheets"},
    {"llmserver.office_catalog", "llmserver.office_mcp"},
]


def imports():
    """{file: the files of this project that it imports}, by their names in Python."""
    files = {f"{folder}.{path.stem}": path for folder in ("llmserver", "office_tools") for path in (ROOT / folder).glob("*.py")}
    found = {}
    for name, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):  # imports for type hints never run
            if isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING"):
                node.body = []
        found[name] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found[name].update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(([name.split(".")[0]] if node.level else []) + ([node.module] if node.module else []))
                found[name].update([base, *(f"{base}.{alias.name}" for alias in node.names)])
        found[name] = (found[name] & files.keys()) - {name}
    return found


def reach(graph, start):
    seen, left = set(), [start]
    while left:
        new = graph[left.pop()] - seen
        seen |= new
        left += new
    return seen


def test_no_new_file_in_a_circle():
    graph = imports()
    assert len(graph) > 150
    ahead = {name: reach(graph, name) for name in graph}
    circles = {frozenset(other for other in ahead[name] if name in ahead[other]) for name in graph if name in ahead[name]}
    new = [sorted(circle) for circle in circles if circle not in CIRCLES]
    joined = {name for circle in circles for name in circle} - {name for circle in CIRCLES for name in circle}
    assert not new, (f"{', '.join(sorted(joined)) or 'These files'} now import each other in a circle. Move what they share into a file "
                     "that imports none of them, as llmserver/office_base.py does. If a circle got smaller, update CIRCLES.")
    assert len(circles) == len(CIRCLES), "a circle is gone: take it out of CIRCLES"
