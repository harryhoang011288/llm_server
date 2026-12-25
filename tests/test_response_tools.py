"""Client function round trips with explicit, stateless Responses history."""
import json

import pytest

from conftest import FAKE_ENGINE


PATH = "/v1/responses"
CALC = {"type": "function", "name": "calculator", "description": "Evaluate an expression", "strict": True,
        "parameters": {"type": "object", "properties": {"expression": {"type": "string"}},
                       "required": ["expression"], "additionalProperties": False}}
LOOKUP = {"type": "function", "name": "lookup", "parameters": {"type": "object"}}


@pytest.fixture
def server(make_server):
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")


def test_stateless_parallel_functions_are_returned_to_the_client(server):
    key = server.post("/api/keys", json={"name": "app", "scopes": ["generation:create"]}).json()["key"]
    user = {"role": "user", "content": 'tool:calculator {"expression":"6*7"} tool:lookup {}'}
    body = {"model": "m.gguf", "input": [user], "tools": [CALC, LOOKUP], "parallel_tool_calls": True}
    with server.remote(headers={"X-API-Key": key}) as app:
        response = app.post(PATH, json=body).raise_for_status().json()
        calc, lookup = response["output"]
        assert [calc["name"], lookup["name"]] == ["calculator", "lookup"]
        assert calc["call_id"] != lookup["call_id"]
        assert all(c["type"] == "function_call" and c["status"] == "completed" and c["id"] != c["call_id"]
                   for c in (calc, lookup))
        assert json.loads(calc["arguments"]) == {"expression": "6*7"}
        # A name collision with a built-in must not cause the server to run it.
        first, = server.engine_requests()
        assert first["parallel_tool_calls"] and first["tools"] == ["calculator", "lookup"]
        history = [user, *response["output"],
                   {"type": "function_call_output", "call_id": lookup["call_id"], "output": "from the app"},
                   {"type": "function_call_output", "call_id": calc["call_id"],
                    "output": [{"type": "input_text", "text": "42"}]}]
        answer = app.post(PATH, json={"model": "m.gguf", "input": history}).raise_for_status().json()
        assert answer["status"] == "completed" and answer["output"][-1]["type"] == "message"
        last = server.engine_requests()[-1]
        assert last["roles"] == ["user", "assistant", "tool", "tool"]
        assert last["call_ids"] == [calc["call_id"], lookup["call_id"]] == last["result_ids"][::-1]
        assert last["tool_text"] == "42"
        assert last["call_args"] == [calc["arguments"], lookup["arguments"]]


def test_sdk_streamed_function_choice_and_replay(server):
    openai = pytest.importorskip("openai")
    user = {"role": "user", "content": 'tool:calculator {"expression":"3*3"}'}
    with openai.OpenAI(base_url=server.url + "/v1", api_key="unused", max_retries=0) as client:
        if not hasattr(client, "responses"):
            pytest.skip("This OpenAI SDK predates Responses")
        events = list(client.responses.create(
            model="m.gguf", input=[user], tools=[CALC, LOOKUP], parallel_tool_calls=False,
            tool_choice={"type": "function", "name": "calculator"}, stream=True, store=False))
        assert events[-1].type == "response.completed"
        call, = events[-1].response.output
        assert call.type == "function_call" and call.name == "calculator"
        assert json.loads(call.arguments) == {"expression": "3*3"}
        deltas = [e for e in events if e.type == "response.function_call_arguments.delta"]
        done, = [e for e in events if e.type == "response.function_call_arguments.done"]
        assert all(e.item_id == call.id and e.output_index == 0 for e in [*deltas, done])
        assert "".join(e.delta for e in deltas) == done.arguments == call.arguments
        sent, = server.engine_requests()
        assert sent["tools"] == ["calculator"] and sent["tool_choice"] == "required"
        assert sent["parallel_tool_calls"] is False
        answer = client.responses.create(model="m.gguf", input=[
            user, call, {"type": "function_call_output", "call_id": call.call_id, "output": "9"}])
        assert answer.output_text.endswith("[1].")


def test_invalid_model_calls_are_not_returned_as_actions(server):
    for path, body in ((PATH, {"input": "unsolicited call"}),
                       ("/v1/chat/completions", {"messages": [{"role": "user", "content": "unsolicited call"}]})):
        response = server.post(path, json=body)
        assert response.status_code == 502 and response.json()["error"]["type"] == "invalid_tool_call"
    failed = server.post(PATH, json={"input": "unsolicited call", "stream": True})
    assert "event: response.failed" in failed.text and "response.function_call_arguments" not in failed.text
    for prompt in ('tool:calculator {}', 'tool:calculator {"expression":"3+2"} tool:lookup {}'):
        response = server.post(PATH, json={"model": "m.gguf", "input": prompt, "tools": [CALC, LOOKUP],
                                           "parallel_tool_calls": False})
        assert response.status_code == 502 and response.json()["error"]["type"] == "invalid_tool_call"


def test_invalid_function_requests_stop_before_inference(server):
    user = {"role": "user", "content": "hello"}
    call = {"type": "function_call", "name": "lookup", "arguments": "{}", "call_id": "abc"}
    result = {"type": "function_call_output", "output": "ok", "call_id": "abc"}
    bad = [
        {"tools": [{"type": "web_search"}]}, {"tools": [{"type": "code_interpreter"}]},
        {"tools": [{"type": "function", "function": {"name": "nested"}}]},
        {"tools": [{**LOOKUP, "parameters": []}]}, {"tools": [{**LOOKUP, "strict": "false"}]},
        {"tools": [LOOKUP, LOOKUP]}, {"tool_choice": "required"},
        {"tools": [LOOKUP], "tool_choice": {"type": "function", "name": "other"}},
    ]
    for items in ([call], [result], [call, result, result], [call, result, call, result],
                  [call, user, result], [call, {**result, "call_id": "wrong"}],
                  [call, {**result, "output": [{"type": "input_file"}]}],
                  [{**call, "arguments": "[]"}, result], [{**call, "arguments": '{"x":1,"x":2}'}, result]):
        bad.append({"input": [user, *items]})
    for options in bad:
        response = server.post(PATH, json={"model": "m.gguf", "input": [user], **options})
        assert response.status_code == 400 and response.json()["error"]["type"] == "invalid_request_error", response.text
    assert not server.engine_requests()
