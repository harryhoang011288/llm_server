"""Request-scoped schemas, bilingual routing and scoring regressions."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from llmserver.tool_registry import ToolRegistry
from llmserver.tool_routing import shortlist
from llmserver.tool_schema import server_spec
from tools import benchmark_tools as bench


@pytest.fixture
def catalog():
    return ToolRegistry(None, None).tools


def upload(name, data):
    return SimpleNamespace(name=name, size=len(data), read=lambda: data)


def question(prompt):
    return [{"role": "user", "content": prompt}]


@pytest.mark.parametrize("prompt,expected", [
    ("Convert 5 kg to lb and 20 USD to VND", {"convert_units", "convert_currency"}),
    ("Đổi 5 kg sang lb và 20 USD sang VND", {"convert_units", "convert_currency"}),
    ("Filter sales.xlsx to Region East and show matching rows", {"analyze_table"}),
    ("Lọc các dòng có Amount > 100 và hiển thị kết quả", {"analyze_table"}),
    ("Filter by Region", {"transform_table", "analyze_table"}),
    ("Filter by Region and export", {"transform_table", "make_file"}),
    ("Lọc theo khu vực và xuất Excel", {"transform_table", "make_file"}),
])
def test_shortlists(catalog, prompt, expected):
    ctx = SimpleNamespace(files=[upload("sales.xlsx", b"")])
    assert set(shortlist(catalog, question(prompt), ctx)) == expected


def test_schema_is_local(catalog):
    tool = catalog["analyze_table"]
    original = deepcopy(tool.spec())
    ctx = SimpleNamespace(files=[upload("sales.xlsx", bench.workbook("Orders", "Amount", "123"))])
    props = server_spec(tool, question("Sum Amount"), ctx)["function"]["parameters"]["properties"]
    assert set(props) == {"file", "sheet", "operation", "column", "function", "where"}
    assert props["file"]["enum"] == ["sales.xlsx"]
    assert props["sheet"]["enum"] == ["Orders"]
    assert props["column"]["enum"] == ["Amount", "Region"]
    assert props["operation"]["enum"] == ["total"]
    assert tool.spec() == original
    tool.source = "custom.py"
    assert server_spec(tool, question("Sum Amount"), ctx) == original


def test_csv_and_fallbacks(catalog):
    tool = catalog["analyze_table"]
    csv = upload("orders.csv", b"Amount,Team\n3,Red\n")
    ctx = SimpleNamespace(files=[csv])

    def fields(prompt):
        return server_spec(tool, question(prompt), ctx)["function"]["parameters"]["properties"]

    assert fields("Group by Team")["by"]["enum"] == ["Amount", "Team"]
    assert fields("Filter orders.csv and show rows")["operation"]["enum"] == ["rows"]
    assert fields("Inspect orders.csv, then sum Amount")["operation"]["enum"] == ["total"]
    assert "range" in fields("Sum Amount then count by Team")
    assert "function" not in fields("Top 5 Amount")
    assert "range" in fields("Sum Amount in range A1:B3")
    assert "column" in fields("Tính tổng Amount")
    ctx.files.append(upload("other.csv", b"X,Y\n1,2\n"))
    assert "enum" not in fields("Sum Amount")["column"]
    ctx.files = [upload("bad.xlsx", b"bad")]
    assert "enum" not in fields("Sum Amount")["column"]
    ctx.files = [SimpleNamespace(name="big.xlsx", size=10**7, read=lambda: pytest.fail("unexpected read"))]
    assert "enum" not in fields("Sum Amount")["column"]


def test_multiple_sheets_and_duplicate_headers(catalog):
    book = Workbook()
    book.active.title = "Sales"
    book.active.append(["Amount", "Team"])
    book.create_sheet("Other").append(["Key", "Value"])
    data = BytesIO()
    book.save(data)
    book.close()
    ctx = SimpleNamespace(files=[upload("sales.xlsx", data.getvalue())])
    tool = catalog["analyze_table"]
    props = server_spec(tool, question("Sum Amount"), ctx)["function"]["parameters"]["properties"]
    assert props["sheet"]["enum"] == ["Sales", "Other"]
    assert "enum" not in props["column"]
    ctx.files = [upload("sales.csv", b"Amount,Amount\n1,2\n")]
    props = server_spec(tool, question("Sum Amount"), ctx)["function"]["parameters"]["properties"]
    assert "enum" not in props["column"]


def test_strict_total():
    expected = dict(operation="total", column="Amount")
    assert bench.matches("analyze_table", dict(expected, function="sum"), expected)
    for extra in (dict(function="average"), dict(where="Region = East"), dict(range="A1:B2")):
        assert not bench.matches("analyze_table", dict(expected, **extra), expected)


def test_argument_guidance_is_local(catalog):
    ctx = SimpleNamespace(files=[])
    calc = catalog["calculator"]
    original = deepcopy(calc.spec())
    spec = server_spec(calc, question("Tính (8 + 10) × 12"), ctx)
    schema = spec["function"]["parameters"]
    assert "(8 + 10) * 12" in schema["properties"]["expression"]["description"]
    assert schema["additionalProperties"] is False
    assert calc.spec() == original
    prose = server_spec(calc, question("Calculate 12*8 then add 1"), ctx)
    assert "12*8" not in prose["function"]["parameters"]["properties"]["expression"]["description"]
    tool = catalog["excel_template"]
    original = deepcopy(tool.spec())
    spec = server_spec(tool, question("Tạo mẫu hóa đơn bằng tiếng Anh"), ctx)
    assert "requested output language" in spec["function"]["parameters"]["properties"]["language"]["description"]
    assert tool.spec() == original
    for tool in (calc, tool):
        tool.source = "custom.py"
        assert server_spec(tool, question("Calculate 1+2"), ctx) == tool.spec()


@pytest.mark.parametrize("prompt", [
    "First inspect report.xlsx, then sum Cost on Q1",
    "Xem cấu trúc report.xlsx trước, rồi tính tổng Cost trên Q1",
    'Inspect the workbook "Report.xlsx", then count rows on Q1',
])
def test_whole_workbook_before_sheet_analysis(catalog, prompt):
    tool = catalog["inspect_workbook"]
    ctx = SimpleNamespace(files=[upload("Report.xlsx", b"")])
    original = deepcopy(tool.spec())
    schema = server_spec(tool, question(prompt), ctx)["function"]["parameters"]
    assert set(schema["properties"]) == {"file"}
    assert schema["additionalProperties"] is False
    assert tool.spec() == original
    analysis = server_spec(catalog["analyze_table"], question(prompt), ctx)
    assert "sheet" in analysis["function"]["parameters"]["properties"]


@pytest.mark.parametrize("prompt", [
    "First inspect report.xlsx sheet Q2, then sum Cost on Q1",
    "Xem cấu trúc trang Q2 trong report.xlsx trước, rồi tính tổng Cost trên Q1",
    "Inspect report.xlsx",
    "Inspect a different workbook, then show details",
])
def test_keep_sheet_when_scope_is_unclear_or_explicit(catalog, prompt):
    tool = catalog["inspect_workbook"]
    ctx = SimpleNamespace(files=[upload("report.xlsx", b"")])
    assert server_spec(tool, question(prompt), ctx) == tool.spec()


def test_wrong_calculation_fails_even_when_model_echoes_code(catalog, monkeypatch):
    case = next(c for c in bench.cases() if c["prompt"].startswith("Sum "))
    monkeypatch.setattr(bench, "analyze", lambda args, ctx: "sum of Cost0: **999**")
    row = bench.evaluate(case, [catalog["analyze_table"]])
    assert row["arguments"] and row["answer"]
    assert not row["calculation"] and not row["success"] and not row["result_present"]
