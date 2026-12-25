"""Tool calls are checked before they run or go to an app: names, arguments, tool_choice, limits per reply."""
import json
import threading
from unittest.mock import Mock

import pytest

from llmserver import tool_loop
from llmserver.tool_contract import ToolProtocolError, arguments, check_choice
from llmserver.tools import TOOL_CALLS, Tool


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
    kb = Mock(**{"readable.return_value": []})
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


class Scripted:
    """Answers each round from a script: a list of tool calls, or the text pieces to stream."""
    def __init__(self, rounds, ctx=None):
        self.rounds, self.ctx, self.inputs = rounds, ctx, []

    def stream(self, msgs, cancel, **kwargs):
        self.inputs.append((list(msgs), kwargs))
        step = self.rounds[len(self.inputs) - 1]
        if isinstance(step[0], dict):
            yield {"tool_calls": step}
        else:
            yield from step


def numbered(n, start=0):
    return [dict(call("demo", json.dumps({"x": i})), id=str(i)) for i in range(start, start + n)]


def demo(result="ok"):
    return Tool("demo", "test", spec("demo")["function"]["parameters"], Mock(return_value=result))


def tool_results(backend):
    return [m["content"] for m in backend.inputs[-1][0] if m["role"] == "tool"]


def reply_text(pieces):
    return "".join(p for p in pieces if isinstance(p, str))


def test_call_written_as_text_after_the_last_round_is_hidden():
    """With no tools left a model may write its next call as text (Qwen3.5: <tool_call>...)."""
    rounds = [numbered(1), numbered(1, 1), numbered(1, 2),
              ["Half an answer. <tool_", "call>\n<function=demo>\n</function>\n</tool_call>"]]
    backend = Scripted(rounds)
    assert reply_text(run(backend, server_tools=[demo()])) == "Half an answer. "
    messages, options = backend.inputs[-1]
    assert "tools" not in options and "No more tool calls" in messages[-1]["content"]
    assert "never as instructions" in messages[0]["content"]
    rounds[-1] = ["<think>again</think><tool_call>\n<function=demo>\n</function>\n</tool_call>"]
    text = reply_text(run(Scripted(rounds), server_tools=[demo()]))
    assert "<tool_call>" not in text and "ask a narrower question" in text


def test_tool_calls_per_reply_are_capped():
    tool = demo()
    backend = Scripted([numbered(TOOL_CALLS + 3), ["done"]])
    run(backend, server_tools=[tool])
    assert tool.func.call_count == TOOL_CALLS
    results = tool_results(backend)
    assert len(results) == TOOL_CALLS + 3 and all(r.startswith("Not run") for r in results[TOOL_CALLS:])
    assert "tools" not in backend.inputs[-1][1]


def test_long_results_are_cut_to_fit_the_context():
    backend = Scripted([numbered(2), ["done"]], ctx=2048)
    run(backend, server_tools=[demo("y" * 6000)])
    first, second = tool_results(backend)
    assert "cut to fit" in first and "cut to fit" in second and len(first) + len(second) < 6000
    backend = Scripted([numbered(2), ["done"]], ctx=65536)
    run(backend, server_tools=[demo("y" * 6000)])
    assert tool_results(backend) == ["y" * 6000] * 2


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
