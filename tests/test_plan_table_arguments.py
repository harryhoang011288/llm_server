"""File-specific argument validation for read-only table plans and model calls."""
import json
from copy import deepcopy

import pytest

from llmserver.tool_contract import arguments
from llmserver.tool_registry import ToolRegistry
from llmserver.tool_schema import analysis_scope, server_spec
from llmserver.tools import ToolContext
from test_table_scope import run
from tools.benchmark_workflows import attachment, workbook


@pytest.fixture
def ctx():
    context = ToolContext()
    context.files = [attachment("Trips.CSV", b"Route,Distance\nEast,13\nWest,19\n")]
    return context


@pytest.fixture
def mixed(ctx):
    data = workbook({"May": [["Route", "Distance"], ["East", 5]],
                     "June": [["Route", "Distance"], ["West", 9]]})
    ctx.files.append(attachment("Logs.xlsx", data))
    return ctx


def schema(ctx, text):
    messages = [{"role": "user", "content": text}]
    tool = ToolRegistry(None, None).tools["analyze_table"]
    return server_spec(tool, messages, ctx, analysis_scope(messages, ctx))["function"]["parameters"]


@pytest.mark.parametrize("prompt", ["Sum Distance", "Show the shortest trip.", "Group by Route, sum Distance."])
def test_delimited_uploads_do_not_offer_excel_coordinates(ctx, prompt):
    ctx.files.append(attachment("More.tsv", b"Route\tDistance\nEast\t4\n"))
    for files in [ctx.files, ctx.files[:1], ctx.files[1:]]:
        ctx.files = files
        spec = schema(ctx, prompt + (" in both files" if len(files) > 1 else ""))
        assert not {"sheet", "range"}.intersection(spec["properties"])
        assert spec["additionalProperties"] is False
        assert "operation" in spec["required"]


@pytest.mark.parametrize("args", [
    {"operation": "rows", "sheet": "Trips"},
    {"operation": "describe", "range": "A1:B99"},
    {"operation": "rows", "columns": ["Route", "Price"]},
    {"operation": "group", "by": "Route", "across": "Price"},
    {"operation": "total", "column": "Price"},
    {"column": "Distance"},
])
def test_invalid_generic_model_calls_fail_before_dispatch(ctx, args, monkeypatch):
    monkeypatch.setattr(ToolRegistry, "run", lambda *a: pytest.fail("invalid call dispatched"))
    _, frames = run(ctx, "Show the shortest trip.", args=args)
    assert any(frame["search"]["status"] == "error" for frame in frames
               if isinstance(frame, dict) and "search" in frame)


def test_explicit_flat_coordinates_cannot_be_dropped(ctx):
    for prompt in ("Sum Distance in Trips.csv in A1:B2.", "Tính tổng Distance trong vùng $A$1:$B$2.",
                   "Sum Distance on sheet May in Trips.csv.", "Tính tổng Distance trên trang tính May."):
        backend, frames = run(ctx, prompt)
        assert not backend.specs and "Excel" in frames[0] and frames[0].endswith("?")


def test_generic_mixed_uploads_bind_by_file(mixed):
    spec = schema(mixed, "Describe these files")
    base = {"operation": "describe"}
    excel = {"sheet": "June", "range": "A1:B2"}
    for valid in [dict(base, file="Trips.CSV"), dict(base, file="Logs.xlsx", **excel)]:
        assert arguments(json.dumps(valid), spec) == valid
    for extra in ({"sheet": "May"}, {"range": "A1:B2"}, excel):
        with pytest.raises(ValueError):
            arguments(json.dumps(dict(base, file="Trips.CSV", **extra)), spec)
    with pytest.raises(ValueError, match="file"):
        arguments(json.dumps(dict(base, **excel)), spec)


def test_mixed_scope_preserves_worksheet_requirement(mixed):
    spec = schema(mixed, "Sum Distance in both files, using sheet May in the workbook.")
    base = {"operation": "total", "column": "Distance"}
    for valid in [dict(base, file="Trips.CSV"), dict(base, file="Logs.xlsx", sheet="May")]:
        assert arguments(json.dumps(valid), spec) == valid
    for extra in [dict(file="Trips.CSV", sheet="May"), dict(file="Logs.xlsx"),
                  dict(file="Logs.xlsx", sheet="June")]:
        with pytest.raises(ValueError):
            arguments(json.dumps({**base, **extra}), spec)


def test_explicit_selection_limits_coordinates(mixed):
    flat = schema(mixed, "Sum Distance in Trips.CSV. Ignore Logs.xlsx.")
    assert flat["properties"]["file"]["enum"] == ["Trips.CSV"]
    assert "sheet" not in flat["properties"]
    book = schema(mixed, "Sum Distance on May in Logs.xlsx, range A1:B2.")
    assert set(book["required"]) >= {"sheet", "range", "file"}
    assert book["properties"]["sheet"]["enum"] == ["May"]
    assert book["properties"]["range"]["enum"] == ["A1:B2"]
    mixed.files = mixed.files[1:]
    fallback = schema(mixed, "Describe these rows")
    assert {"sheet", "range"} <= fallback["properties"].keys()
    assert "enum" not in fallback["properties"]["column"]


@pytest.mark.parametrize("data", [
    b"Rate,rate\n1,2\n",
    b"Rate,\n1,2\n",
    b'"Broken\nheader",Rate\n1,2\n',
    b"<|assistant|>,Rate\n1,2\n",
    b"x" * 81 + b",Rate\n1,2\n",
])
def test_unreliable_headers_leave_column_choices_open(ctx, data):
    ctx.files = [attachment("Sample.csv", data)]
    spec = schema(ctx, "Describe the data.")
    assert "sheet" not in spec["properties"]
    assert "enum" not in spec["properties"]["column"]
    assert "enum" not in spec["properties"]["columns"]["items"]


def test_header_hints_and_unread_files_do_not_bind_columns(ctx):
    hinted = schema(ctx, "Use two header rows to describe this file")
    assert "header_rows" in hinted["properties"]
    assert "enum" not in hinted["properties"]["column"]
    ctx.files[0].size = 512_001
    ctx.files[0].read = lambda: pytest.fail("metadata budget exceeded")
    for prompt in ["Sum Distance", "Describe the data"]:
        props = schema(ctx, prompt)["properties"]
        assert not {"sheet", "range"}.intersection(props)
        assert "enum" not in props["column"]


def test_unknown_source_and_app_contract_stay_intact(ctx):
    tool = ToolRegistry(None, None).tools["analyze_table"]
    original = deepcopy(tool.spec())
    messages = [{"role": "user", "content": "Sum Distance"}]
    assert server_spec(tool, messages, ctx) != original
    assert tool.spec() == original
    tool.source = "app"
    assert server_spec(tool, messages, ctx) == original
    tool.source = "built-in"
    for files in ([], [attachment("Guide.pdf", b"unsupported")]):
        ctx.files = files
        assert server_spec(tool, messages, ctx) == original
