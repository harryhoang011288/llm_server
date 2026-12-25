"""Stored Responses expose stable, paginated inputs independently of their output."""
import pytest

from llmserver.api_responses import message
from llmserver.response_items import normalize_items
from llmserver.response_tools import input_messages


PATH = "/v1/responses"


def test_normalized_history_preserves_text_and_removes_extra_fields():
    items = [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "id": "duplicate", "content": [
            {"type": "input_text", "text": "first", "extra": "ignored"}, {"type": "input_text", "text": "second"}]},
        {"role": "assistant", "id": "duplicate", "content": "Checking."},
        {"type": "function_call", "call_id": "c", "name": "lookup", "arguments": '{"x":1}', "extra": "ignored"},
        {"type": "function_call_output", "call_id": "c", "output": [
            {"type": "input_text", "text": "ok", "extra": "ignored"}, {"type": "input_text", "text": "42"}]},
    ]
    normalized = normalize_items(items)
    assert input_messages(normalized, message) == input_messages(items, message)
    assert len({item["id"] for item in normalized}) == len(items)
    assert "duplicate" not in str(normalized) and "ignored" not in str(normalized)
    assert normalized[2]["content"] == [{"type": "output_text", "text": "Checking.", "annotations": []}]
    assert normalized[3]["call_id"] == normalized[4]["call_id"] == "c"


def test_input_item_cursors_and_order(make_server):
    s = make_server("--model", "echo")
    items = [{"role": "user", "content": str(i)} for i in range(21)]
    res = s.post(PATH, json={"store": True, "input": items}).raise_for_status().json()
    path = f"{PATH}/{res['id']}/input_items"

    def page(**params):
        return s.get(path, params=params).raise_for_status().json()

    all_items = page(order="asc", limit=100)["data"]
    assert [m["content"][0]["text"] for m in all_items] == [i["content"] for i in items]
    first = page()
    assert first["object"] == "list" and first["has_more"] and first["data"] == all_items[:0:-1]
    assert first["first_id"] == all_items[-1]["id"] and first["last_id"] == all_items[1]["id"]
    last = page(after=first["last_id"])
    assert last["data"] == all_items[:1] and not last["has_more"]
    # Same items, but no earlier page in the backwards direction.
    assert page(before=last["first_id"]) == {**first, "has_more": False}
    middle = page(order="asc", limit=2, before=all_items[5]["id"])
    assert middle["data"] == all_items[3:5] and middle["has_more"]
    assert page(order="asc", limit=2, after=all_items[2]["id"]) == middle
    empty = {"object": "list", "data": [], "has_more": False, "first_id": None, "last_id": None}
    assert page(before=first["first_id"]) == page(after=last["last_id"]) == empty
    for params in ({"after": ""}, {"before": "unknown"}, {"after": res["output"][0]["id"]},
                   {"after": first["first_id"], "before": first["last_id"]}, {"order": "invalid"},
                   {"limit": "1.5"}, {"limit": 0}, {"limit": 101}):
        error = s.get(path, params=params)
        assert error.status_code == 400 and error.json()["error"]["type"] == "invalid_request_error"
    assert s.get("/health").json()["served"] == 1


def test_input_items_keep_tool_history_private_to_the_original_key(make_server):
    s = make_server("--model", "echo")
    history = [{"role": "user", "content": "private prompt"},
               {"type": "function_call", "name": "lookup", "call_id": "abc", "arguments": "{}"},
               {"type": "function_call_output", "call_id": "abc", "output": "private result"},
               {"role": "user", "content": "continue"}]
    key = s.post("/api/keys", json={"name": "app", "scopes": ["generation:create"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as app:
        rid = app.post(PATH, json={"store": True, "input": history}).raise_for_status().json()["id"]
        path = f"{PATH}/{rid}/input_items"
        denied = s.get(path)
        assert denied.status_code == 404 and "private" not in denied.text
        items = app.get(path, params={"order": "asc"}).raise_for_status().json()["data"]
        assert items[1]["type"] == "function_call" and items[1]["name"] == "lookup"
        assert items[2]["type"] == "function_call_output" and items[2]["output"] == "private result"
        assert items[1]["call_id"] == items[2]["call_id"] == "abc"
        app.delete(f"{PATH}/{rid}").raise_for_status()
        assert app.get(path).status_code == 404


def test_sdk_lists_chained_history_across_pages(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--model", "echo")
    with openai.OpenAI(api_key="unused", base_url=s.url + "/v1", max_retries=0) as client:
        if not hasattr(getattr(client, "responses", None), "input_items"):
            pytest.skip("This SDK predates Responses input item listing")
        first = client.responses.create(model="echo", input="hello", store=True)
        original, = client.responses.input_items.list(first.id)
        second = client.responses.create(model="echo", input="next", previous_response_id=first.id, store=True)
        history = list(client.responses.input_items.list(second.id, order="asc", limit=1))
        assert [m.role for m in history] == ["user", "assistant", "user"]
        assert [m.content[0].text for m in history] == ["hello", first.output_text, "next"]
        assert [m.id for m in history[:2]] == [original.id, first.output[0].id]
        assert [m.id for m in client.responses.input_items.list(second.id, limit=2)] == [m.id for m in reversed(history)]
