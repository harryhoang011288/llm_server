"""Chaining a stored Response reuses the conversation, with new policies and accounting."""
import pytest

from conftest import FAKE_ENGINE


PATH = "/v1/responses"
LOOKUP = {"type": "function", "name": "lookup", "parameters": {"type": "object"}}


def test_oversized_history_rejected_before_generation(make_server):
    s = make_server("--model", "echo")
    r = s.post(PATH, json={"input": "x" * (2 * 1024 * 1024), "store": True, "max_output_tokens": 1})
    assert r.status_code == 413 and "store=false" in r.json()["error"]["message"]
    assert s.get("/health").json()["served"] == 0


def test_response_branches_keep_history_but_replace_instructions_and_tools(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    initial = [{"role": "developer", "content": "Be concise."}, {"role": "user", "content": "First"}]
    parent = s.post(PATH, json={"input": initial, "instructions": "First only", "tools": [LOOKUP],
                                "store": True}).raise_for_status().json()
    second = s.post(PATH, json={"previous_response_id": parent["id"], "input": "Second",
                                "instructions": "Second only", "store": True}).raise_for_status().json()
    branch = s.post(PATH, json={"previous_response_id": parent["id"], "input": "Alternative"}).raise_for_status().json()
    assert branch["previous_response_id"] == parent["id"] and branch["store"] is False
    assert s.post(PATH, json={"previous_response_id": branch["id"], "input": "Missing"}).status_code == 404

    # A stored child owns its complete history. Following it never reopens the deleted parent.
    s.client.delete(PATH + "/" + parent["id"]).raise_for_status()
    assert s.post(PATH, json={"previous_response_id": parent["id"], "input": "Deleted"}).status_code == 404
    third = s.post(PATH, json={"previous_response_id": second["id"], "input": "Third"}).raise_for_status().json()
    assert third["previous_response_id"] == second["id"] and not third["tools"]

    first, next_turn, sibling, last = s.engine_requests()
    assert first["system"] == "First only" and first["tools"] == ["lookup"]
    assert next_turn["system"] == "Second only"
    assert next_turn["roles"] == ["system", "developer", "user", "assistant", "user"]
    assert sibling["roles"] == ["developer", "user", "assistant", "user"]
    assert last["roles"] == [*sibling["roles"], "assistant", "user"]
    assert all(not req["tools"] for req in (next_turn, sibling, last))


def test_sdk_stored_function_accepts_only_matching_output(make_server):
    openai = pytest.importorskip("openai")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    with openai.OpenAI(base_url=s.url + "/v1", api_key="unused", max_retries=0) as client:
        if not hasattr(client, "responses"):
            pytest.skip("This OpenAI SDK predates Responses")
        response = client.responses.create(model="m.gguf", input="tool:lookup {}", tools=[LOOKUP], store=True)
        call, = response.output
        result = {"type": "function_call_output", "call_id": call.call_id, "output": "found"}
        with pytest.raises(openai.BadRequestError):
            client.responses.create(model="m.gguf", previous_response_id=response.id, input=[{**result, "call_id": "other"}])
        events = list(client.responses.create(model="m.gguf", previous_response_id=response.id,
                                              input=[result], stream=True))
        assert events[-1].type == "response.completed"
        assert events[-1].response.previous_response_id == response.id
        assert events[-1].response.output_text.endswith("[1].")
    _, reply = s.engine_requests()
    assert reply["roles"] == ["user", "assistant", "tool"] and not reply["tools"]
    assert reply["call_ids"] == reply["result_ids"] == [call.call_id] and reply["tool_text"] == "found"


def test_reused_history_counts_toward_token_quota(make_server):
    s = make_server("--model", "echo")
    key = s.post("/api/keys", json={"name": "limited", "scopes": ["generation:create"],
                                    "limits": {"tokens_per_day": 16}}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as app:
        first = app.post(PATH, json={"input": "one", "store": True}).raise_for_status().json()
        second = app.post(PATH, json={"input": "two", "previous_response_id": first["id"],
                                      "store": True}).raise_for_status().json()
        assert first["usage"]["total_tokens"] == 4
        assert second["usage"]["input_tokens"] == 5 and second["usage"]["total_tokens"] == 8
        # Four tokens remain, enough for a fresh turn but not the nine-token history.
        blocked = app.post(PATH, json={"input": "three", "previous_response_id": second["id"]})
        assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "insufficient_quota"
        assert app.post(PATH, json={"input": "three"}).is_success
    assert s.get("/api/keys").json()["keys"][0]["usage_today"] == {"requests": 3, "tokens": 16}


def test_only_the_originating_key_can_continue_a_stored_response(make_server):
    s = make_server("--model", "echo")

    def new_app(name):
        key = s.post("/api/keys", json={"name": name, "scopes": ["generation:create"]}).json()["key"]
        return s.remote(headers={"X-API-Key": key})

    with new_app("first") as app:
        rid = app.post(PATH, json={"input": "private", "store": True}).raise_for_status().json()["id"]
        key_id = s.get("/api/keys").json()["keys"][0]["id"]
        body = {"previous_response_id": rid, "input": "continue"}
        missing = app.post(PATH, json={**body, "previous_response_id": "resp_" + "0" * 32})
        assert missing.status_code == 404 and missing.json()["error"]["type"] == "not_found_error"
        assert app.post(PATH, json={**body, "previous_response_id": ""}).status_code in (400, 404)
        with new_app("second") as other:
            denied = other.post(PATH, json=body)
            assert denied.status_code == 404 and "private" not in denied.text
        s.client.delete("/api/keys/" + key_id).raise_for_status()
        assert app.post(PATH, json=body).status_code == 401
    with new_app("first") as replacement:
        assert replacement.post(PATH, json=body).status_code == 404
    assert s.get("/health").json()["served"] == 1
