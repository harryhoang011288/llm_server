"""Mode-specific discovery and preflight. No worker or model needed."""
import json
from itertools import combinations
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jsonschema import Draft202012Validator

from llmserver import office_mcp as mcp
from llmserver.office_pool import FAMILIES, MODE, PUBLIC
from llmserver.tool_contract import arguments

FILE = "exampleID"
FILTER = {"column": "Sales", "operator": "gt", "value": 50}


def value(field):
    if "anyOf" in field:
        return value(field["anyOf"][0])
    if field["type"] == "array":
        return [value(field["items"]) for _ in range(max(1, field.get("minItems", 0)))]
    return {"string": FILE, "integer": 1, "object": {"label": "value"}}[field["type"]]


def sample(name, op):
    schema = mcp.public_schema(name, [op])
    args = {k: value(schema["properties"][k]) for k in schema["required"] if k != "mode"}
    if len(FAMILIES[name]) > 1:
        args["mode"] = MODE[op]
    if op == "excel_batch":
        args["changes"] = [{"kind": "set", "cell": "A2", "value": "x"}]
    if op == "data_analyze":
        args["analysis"] = {"kind": "median", "column": "Sales"}
    if op == "data_filter":
        args["sort_by"] = "Sales"
    return args


def test_all_grant_sets_and_per_mode_requirements():
    """Every legal mode and every field that was lost by intersecting required lists."""
    omissions = set()
    for name, modes in FAMILIES.items():
        examples = {op: sample(name, op) for op in modes.values()}
        for count in range(1, len(modes) + 1):
            for allowed in combinations(modes.values(), count):
                family = mcp.family(name, allowed)
                schema = family.parameters
                Draft202012Validator.check_schema(schema)
                check = Draft202012Validator(schema)
                flat = family.spec()["function"]["parameters"]
                assert flat == mcp.model_schema(schema)
                assert not {"if", "allOf", "then", "else", "anyOf"}.intersection(flat)
                for op, args in examples.items():
                    if op not in allowed:
                        assert not check.is_valid(args)
                        with pytest.raises(mcp.OfficeError) as exc:
                            mcp.validate_call(name, args, schema)
                        assert exc.value.code == "PERMISSION_DENIED"
                        continue
                    assert check.is_valid(args), (name, op, allowed, args)
                    assert arguments(json.dumps(args), schema) == args
                    mcp.validate_call(name, args, schema)
                    for key in set(mcp.public_schema(name, [op])["required"]) - set(schema["required"]):
                        missing = {k: v for k, v in args.items() if k != key}
                        assert not check.is_valid(missing), (name, op, key)
                        with pytest.raises(ValueError):
                            arguments(json.dumps(missing), schema)
                        with pytest.raises(mcp.OfficeError):
                            mcp.validate_call(name, missing, schema)
                        omissions.add((op, key))
    assert len(omissions) == 33 and len({op for op, _ in omissions}) == 23


@pytest.fixture
def gateway(monkeypatch):
    registry = SimpleNamespace(office_operations=lambda user: mcp.operations())
    worker = Mock()
    worker.call.return_value = {"success": True, "data": {}}
    monkeypatch.setattr(mcp.shared, "TOOLS", registry)
    monkeypatch.setattr(mcp.shared, "OFFICE_WORKER", worker)
    return worker.call


@pytest.mark.parametrize("name, args", [
    ("find_files", {"mode": "list", "query": "Memo"}),
    ("write_excel", {"mode": "create", "rows": [[1]], "file_id": FILE}),
    ("write_excel", {"rows": [[1]], "start_cell": "A3"}),
    ("write_excel", {"rows": [[1]], "file_id": FILE}),
    ("read_file", {"mode": "excel", "file_id": FILE, "cell_range": "A1", "limit": 5}),
    ("read_file", {"mode": "pdf", "file_id": FILE, "page_number": 0}),
    ("read_file", {"mode": "ocr", "file_id": FILE, "page_number": 0}),
    ("create_report", {"mode": "executive", "file_ids": [FILE], "title": "a" * 151}),
    ("create_report", {"mode": "word", "file_ids": [FILE], "title": "Q1", "content": "Net sales"}),
    ("organize_pdf", {"mode": "split", "file_ids": [FILE, FILE], "pages": [1]}),
    ("edit_word", {"mode": "replace", "file_id": FILE, "comment": "OK", "find": "A", "replacement": "B"}),
    ("query_data", {"mode": "filter", "file_id": FILE, "filter": FILTER, "group_by": "Team", "metric": "Sales"}),
    ("query_data", {"file_id": FILE, "filter": FILTER, "sort": "desc"}),
    ("query_data", {"file_id": FILE, "group_by": "Team", "metric": "Sales", "limit": None}),
    ("query_data", {"file_id": FILE, "group_by": "Team", "metric": "Sales", "filter": dict(FILTER, value=True)}),
    ("web_research", {"mode": "news", "query": "Weather", "domain": "example.com"}),
])
def test_invalid_modes_never_reach_worker(gateway, name, args):
    schema = mcp.public_schema(name, tuple(FAMILIES[name].values()))
    assert not Draft202012Validator(schema).is_valid(args)
    with pytest.raises(mcp.OfficeError) as exc:
        mcp.validate_call(name, args, schema)
    assert exc.value.code == "INVALID_ARGUMENT"
    result = mcp.invoke({"id": "member"}, name, args, None)
    assert result["error"]["code"] == "INVALID_ARGUMENT"
    gateway.assert_not_called()


@pytest.mark.parametrize("op, args", [
    ("file_list", {}),
    ("file_search", {"query": "Memo"}),
    ("excel_write", {"file_id": FILE, "start_cell": "A2", "rows": [[42]]}),
    ("excel_create", {"rows": [["Title"]]}),
    ("excel_inspect", {"file_id": FILE}),
    ("excel_read", {"file_id": FILE, "cell_range": "A2"}),
    ("data_filter", {"file_id": FILE, "sort_by": "Sales", "limit": None}),
    ("data_aggregate", {"file_id": FILE, "metric": "Sales", "group_by": "Team", "filter": FILTER}),
    ("web_search_advanced", {"query": "Weather", "filters": {"domain": "example.org"}}),
    ("word_create", {"mode": "word", "title": "a" * 160, "content": "Sales"}),
])
def test_legal_public_calls_and_implicit_modes(gateway, op, args):
    name = PUBLIC[op]
    schema = mcp.public_schema(name, tuple(FAMILIES[name].values()))
    assert Draft202012Validator(schema).is_valid(args)
    mcp.validate_call(name, args, schema)
    store = SimpleNamespace(get=lambda key: {"name": "Sales.xlsx"})
    assert mcp.invoke({"id": "member"}, name, args, store)["success"]
    gateway.assert_called_once()
    assert gateway.call_args.args[0] == op


def test_implicit_mode_rechecks_owned_metadata_without_permission_fallback(gateway, monkeypatch):
    args = {"file_id": FILE}
    # Remote client cannot tell whether this is a text file or workbook.
    schema = mcp.public_schema("read_file", ("file_read_text", "excel_read"))
    mcp.validate_call("read_file", args, schema)
    store = SimpleNamespace(get=lambda key: {"name": "Sales.xlsx"})
    assert mcp.invoke({"id": "member"}, "read_file", args, store)["error"]["code"] == "INVALID_ARGUMENT"
    monkeypatch.setattr(mcp.shared.TOOLS, "office_operations", lambda user: {"file_read_text"})
    assert mcp.invoke({"id": "member"}, "read_file", args, store)["error"]["code"] == "PERMISSION_DENIED"
    gateway.assert_not_called()


@pytest.mark.parametrize("field", ["title", "content"])
def test_legacy_and_planned_writes_reject_blank_drafts(gateway, field):
    args = {"title": "Draft", "content": "Summary", field: " \t\n"}
    with pytest.raises(mcp.OfficeError):
        mcp.validate_operation("word_create", args)
    user = {"id": "member"}
    assert mcp.invoke(user, "word_create", args, None)["error"]["code"] == "INVALID_ARGUMENT"
    gateway.assert_not_called()
    assert mcp.invoke(user, "word_create", {**args, field: "Text"}, None)["success"]
    gateway.assert_called_once()
