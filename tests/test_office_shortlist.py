"""Fallback menus are projections of the current session's authorized readers."""

import asyncio
from copy import deepcopy
from itertools import combinations

import pytest

from llmserver import office_agent
from llmserver.office_mcp import catalog, model_schema, public_schema
from llmserver.office_pool import FAMILIES
from llmserver.office_shortlist import narrow
from llmserver.tool_contract import arguments


@pytest.fixture()
def readers():
    return {t.name: {"type": "function", "function": {
        "name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in catalog() if not t.writes and t.requires != "web"}


@pytest.mark.parametrize("extension, first, en, vi", [
    ("xlsx", "read_file", "show me cell a5", "đọc giúp mình ô a5"),
    ("xlsx", "inspect_file", "how many tabs?", "có bao nhiêu trang tính?"),
    ("csv", "profile_data", "how many missing entries?", "có bao nhiêu giá trị bị thiếu?"),
    ("docx", "review_document", "look over the lease", "xem các điều khoản hợp đồng"),
    ("pptx", "read_file", "what do the speaker notes say?", "đọc ghi chú cho mình"),
    ("pdf", "inspect_file", "how many pages?", "pdf này dài mấy trang?"),
    ("txt", "summarize_email", "summarize this email", "tóm tắt chuỗi thư này"),
])
def test_bilingual_priority(readers, extension, first, en, vi):
    original = deepcopy(readers)
    for prompt in en, vi:
        for cap in 3, 5:
            menu = narrow(readers, prompt, extension, limit=cap)
            assert len(menu) == cap and next(iter(menu)) == first
            assert menu.keys() <= readers.keys()
    assert readers == original


@pytest.mark.parametrize("prompt", [
    "could you elaborate on this?", "can you compare both versions?",
    "show headers and find a phrase", "xem ô a3 và kiểm tra công thức",
    "read the notes then create a report", "xem tiêu đề rồi lưu bản sao",
    "the first tab has a note", "list my saved files",
])
def test_weak_or_competing_evidence_keeps_safe_menu(readers, prompt):
    assert narrow(readers, prompt, "xlsx") is readers


def test_narrowing_preserves_an_explicit_tool_subset_and_external_constraints(readers):
    selected = deepcopy({k: readers[k] for k in ("read_file", "inspect_file")})
    custom = selected["read_file"]["function"]["parameters"]
    custom["properties"]["file_id"]["maxLength"] = 17
    menu = narrow(selected, "show cell c8", "xlsx")
    assert set(menu) == set(selected)
    assert menu["read_file"]["function"]["parameters"] == custom
    assert narrow(selected, "show cell c8", "other") is selected


@pytest.mark.parametrize("flat", [False, True], ids=["catalog", "tools-list"])
def test_each_partial_mode_grant_is_respected(readers, flat):
    names = FAMILIES["read_file"]
    item = readers["read_file"]["function"]
    for n in range(1, len(names) + 1):
        for modes in combinations(names, n):
            granted = public_schema("read_file", [names[m] for m in modes])
            item["parameters"] = model_schema(granted) if flat else granted
            result = narrow(readers, "show cell b7", "xlsx")
            schema = result["read_file"]["function"]["parameters"]
            assert set(schema["properties"]["mode"]["enum"]) <= set(modes)
            if "excel" in modes:
                assert schema["properties"]["mode"]["enum"] == ["excel"]
                assert "cell_range" in schema["required"]
            else:
                assert result is readers


def test_custom_conditions_are_not_flattened_for_comparison(readers):
    item = readers["read_file"]["function"]
    custom = model_schema(item["parameters"])
    custom["allOf"] = [{"properties": {"file_id": {"maxLength": 17}}}]
    item["parameters"] = custom
    menu = narrow(readers, "show cell c8", "xlsx")
    assert menu["read_file"]["function"]["parameters"] == custom


def test_removed_modes_cannot_be_selected_or_inferred(readers):
    menu = narrow(readers, "show me cell c9", "xlsx")
    schema = menu["read_file"]["function"]["parameters"]
    assert "page_number" not in schema["properties"]
    for raw in ('{"file_id":"file1234","mode":"pdf"}', '{"file_id":"file1234","cell_range":"C9"}'):
        with pytest.raises(ValueError):
            arguments(raw, schema)
    assert arguments('{"file_id":"file1234","cell_range":"C9","mode":"excel"}', schema)["cell_range"] == "C9"


def test_unoffered_family_is_rejected_before_dispatch(make_server, tmp_path, monkeypatch):
    from test_office_mcp import sales
    from test_office_preflight import scripted_calls
    server = make_server("--model", "echo")
    path = tmp_path / "Stock.xlsx"
    path.write_bytes(sales())

    async def fallback(*args, **kwargs):
        return None

    monkeypatch.setattr(office_agent, "planned_request", fallback)
    sent = scripted_calls(monkeypatch, "find_files", [{"mode": "list"}, None])
    calls = []
    asyncio.run(office_agent.run(server.url, "Show me cell C9.", upload=path,
                                 trace=lambda name, result: calls.append(name)))
    assert len(sent) == 2 and not calls
    assert "offered tools" in sent[1]["content"]


@pytest.mark.parametrize("prompt", ["what's the median in f2:f20?", "trung vị của vùng f2:f20 là bao nhiêu?"])
def test_uncertain_calculation_limits_model_to_authorized_readers(readers, prompt):
    original = deepcopy(readers)
    menu = narrow(readers, prompt, "xlsx")
    assert next(iter(menu)) == "profile_data" and len(menu) <= 3
    assert menu["profile_data"]["function"]["parameters"]["properties"]["mode"]["enum"] == ["analyze"]
    assert readers == original
    readers["profile_data"]["function"]["parameters"] = public_schema("profile_data", ["data_profile"])
    assert "profile_data" not in narrow(readers, prompt, "xlsx")
