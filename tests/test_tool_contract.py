import json
import threading
from unittest.mock import Mock

import pytest

from llmserver import tool_loop
from llmserver.tool_contract import ToolProtocolError, arguments, check_choice
from llmserver.tools import Tool


def spec(name):
    return dict(type="function", function=dict(name=name, parameters={
        "type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}))


def call(name, raw='{"x":1}'):
    return dict(id="id", type="function", function=dict(name=name, arguments=raw))


class Backend:
    def __init__(self, *calls):
        self.calls = calls
        self.inputs = []

    def stream(self, msgs, cancel, **kwargs):
        self.inputs.append((list(msgs), kwargs))
        if self.calls and len(self.inputs) == 1:
            yield {"tool_calls": list(self.calls)}
        else:
            yield "unguarded text"


def run(backend, **opts):
    return list(tool_loop.stream_with_tools(backend, [{"role": "user", "content": "test"}],
                                            threading.Event(), **opts))


def test_named_choice_and_required():
    tools = [spec("first"), spec("second")]
    for bad in (spec("absent"), {"function": []}, "other"):
        with pytest.raises(ValueError):
            check_choice(bad, tools, False)
    with pytest.raises(ValueError):
        check_choice("required", [], False)
    with pytest.raises(ToolProtocolError):
        run(Backend(call("second")), client_tools=tools, tool_choice=spec("first"))
    for thinking in (True, False):
        backend = Backend()
        with pytest.raises(ToolProtocolError):
            run(backend, client_tools=tools, tool_choice="required", template_kwargs={"enable_thinking": thinking})
        assert ("tool_choice" in backend.inputs[0][1]) is not thinking
    backend = Backend()
    run(backend, client_tools=tools, web=True, tool_choice="none")
    assert "tools" not in backend.inputs[0][1]


def test_client_output_is_atomic():
    with pytest.raises(ToolProtocolError):
        run(Backend(call("a"), call("a", "{}")), client_tools=[spec("a")])
    with pytest.raises(ToolProtocolError):
        run(Backend(call("a"), call("a")), client_tools=[spec("a")], parallel_tool_calls=False)


def test_no_scope_expansion(monkeypatch):
    kb = Mock()
    monkeypatch.setattr(tool_loop.shared, "KB", kb)
    pieces = run(Backend(call("search_documents", '{"query":"budget","collection":"Hrr"}')),
                 kb_collections=["HR", "IT"])
    kb.search.assert_not_called()
    assert any(isinstance(p, dict) and p["search"]["status"] == "error" for p in pieces)


def test_validation_before_execution():
    func = Mock()
    tool = Tool("demo", "test", spec("demo")["function"]["parameters"], func)
    for raw in ("[]", "{", "{}", '{"x":true}', '{"x":1.5}', '{"x":NaN}', '{"x":1,"x":2}'):
        run(Backend(call("demo", raw)), server_tools=[tool])
    func.assert_not_called()


def test_schema_subset():
    schema = {"type": "object", "additionalProperties": False, "required": ["values"],
              "properties": {"values": {"type": "array", "minItems": 1, "maxItems": 2,
                                        "items": {"type": "number", "minimum": 1, "maximum": 5}},
                             "mode": {"enum": ["one", "two"]}}}
    for bad in [{"values": x} for x in ([], [1, 2, 3], [False], [0], [6], [None])] + [
            {"values": [1], "extra": 5}, {"values": [1], "mode": "three"}]:
        with pytest.raises(ValueError):
            arguments(json.dumps(bad), schema)
    assert arguments('{"values":[1,4.5]}', schema) == {"values": [1, 4.5]}


def test_choice_http(make_server):
    from conftest import FAKE_ENGINE
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    assert server.chat("hi", tools=[spec("a")], tool_choice=spec("b")).status_code == 400
    assert server.chat("hi", tool_choice="required").status_code == 400
    for message in ("hi", "tool:a {}"):
        response = server.chat(message, tools=[spec("a")], tool_choice="required")
        assert response.status_code == 502 and response.json()["error"]["type"] == "invalid_tool_call"
    text, events = server.stream("hi", tools=[spec("a")], tool_choice="required")
    assert not text and any("error" in e for e in events)
