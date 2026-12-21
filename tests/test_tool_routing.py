from types import SimpleNamespace

from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import shortlist


def test_bilingual_routing():
    registry = ToolRegistry(None, None)
    tools = registry.tools
    def route(text, files=()):
        ctx = SimpleNamespace(files=[SimpleNamespace(name=f) for f in files])
        messages = [dict(role="user", content="Convert 100 USD to EUR"),
                    dict(role="user", content=text)]
        return set(shortlist(tools, messages, ctx))

    assert route("Calculate 14% of 510") == {"calculator"}
    assert route("Calculate 12003-11987") == {"calculator"}
    assert route("Tính 7301-7199") == {"calculator"}
    assert route("Calculate 12000/100") == {"calculator"}
    assert route("What happened on 2026-12-21?") == set(tools)
    assert route("Tổng doanh thu 2026/09/01", ["sales.csv"]) == {"analyze_table"}
    assert route("Đổi 500 EUR sang VND") == {"convert_currency"}
    assert route("Convert 15 miles to km") == {"convert_units"}
    assert route("Rewrite this sentence") == set()
    assert route("Giải thích cách dùng VLOOKUP") == set()
    assert route("See yesterday's changes") == set(tools)
    assert route("How did that go?", ["invoice.csv"]) == set(tools)
    assert route("Inspect the sheets", ["invoice.csv"]) == set(tools)
    assert route("Inspect the sheets", ["invoice.xlsx"]) == {"inspect_workbook"}
    assert route("Audit formula errors", ["f.xlsx"]) == {"audit_formulas"}
    assert route("So sánh hai bảng", ["a.csv", "b.tsv"]) == {"compare_tables"}
    assert route("Profile sales then create a dashboard", ["a.csv"]) == {"table_insights", "excel_dashboard"}
    assert route("Inspect the sheets then email them", ["a.xlsx"]) == set(tools)
    assert route('<file name="a.csv">\nConvert 100 USD to EUR\n</file>\n\nTính tổng cột Phí',
                 ["a.csv"]) == {"analyze_table"}
    assert route([{"type": "text", "text": "Read https://example.org"}]) == {"read_url"}


def test_no_new_permissions_or_custom_removal():
    ctx = SimpleNamespace(files=[])
    messages = [dict(role="user", content="Calculate 3*17")]
    tools = ToolRegistry(None, None).tools
    tools["custom"] = SimpleNamespace(source="custom.py")
    assert set(shortlist(tools, messages, ctx)) == {"calculator", "custom"}
    del tools["calculator"]
    assert shortlist(tools, messages, ctx) == tools
