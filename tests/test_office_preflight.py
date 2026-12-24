"""Check the reference client's boundary between model correction and execution."""
import asyncio
import json
from types import SimpleNamespace

import httpx2
import pytest

from llmserver import office_agent
from llmserver.tool_contract import arguments
from test_office_mcp import upload


def scripted_calls(monkeypatch, name, proposals):
    original = httpx2.AsyncClient.post
    sent = []

    async def respond(client, url, **kwargs):
        if url != "/v1/chat/completions":
            return await original(client, url, **kwargs)
        number = len(sent)
        sent.append(kwargs["json"]["messages"][-1])
        request = httpx2.Request("POST", str(client.base_url) + url)
        proposal = proposals[number]
        if proposal == 502:
            return httpx2.Response(502, json={"error": {"type": "invalid_tool_call"}}, request=request)
        message = {"role": "assistant", "content": "Done"}
        if proposal is not None:
            message["tool_calls"] = [{"id": f"call_{number}", "type": "function",
                                      "function": {"name": name, "arguments": json.dumps(proposal)}}]
        return httpx2.Response(200, request=request, json={"choices": [{"message": message, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx2.AsyncClient, "post", respond)
    return sent


@pytest.mark.parametrize("bad", [{"mode": "list", "query": "Memo"}, 502])
def test_general_loop_corrects_only_before_dispatch(make_server, monkeypatch, bad):
    server = make_server("--model", "echo")
    upload(server, "Memo.txt", b"One")
    sent = scripted_calls(monkeypatch, "find_files", [bad, {"mode": "search", "query": "Memo"}, None])
    calls = []
    asyncio.run(office_agent.run(server.url, "Continue please.", names=["find_files"],
                                 trace=lambda name, result: calls.append(result)))
    assert len(sent) == 3 and len(calls) == 1
    assert calls[0]["data"]["files"][0]["name"] == "Memo.txt"
    assert sent[2]["tool_call_id"] == "call_1"


def test_invalid_write_can_only_be_corrected_once(make_server, monkeypatch):
    server = make_server("--model", "echo")
    bad = {"mode": "create", "file_id": "madeupID", "rows": [[1]]}
    sent = scripted_calls(monkeypatch, "write_excel", [bad, bad])
    calls = []
    with pytest.raises(Exception) as caught:
        # Exercise fallback correction with an explicit write request. A vague
        # continuation no longer authorizes exposing a writer.
        asyncio.run(office_agent.run(server.url, "Write 1 into a new table.", names=["write_excel"],
                                     trace=lambda name, result: calls.append(result)))
    exc = caught.value
    while getattr(exc, "exceptions", None):
        exc, = exc.exceptions
    assert isinstance(exc, ValueError) and "valid Office call" in str(exc)
    assert len(sent) == 2 and not calls
    assert not server.get("/api/files").json()["files"]


def test_continuation_cannot_authorize_a_write(make_server, monkeypatch):
    server = make_server("--model", "echo")
    sent = scripted_calls(monkeypatch, "write_excel", [])
    for prompt in ("Continue please.", "Tiếp tục nhé."):
        result = asyncio.run(office_agent.run(server.url, prompt, names=["write_excel"]))
        assert not result["artifacts"] and "clarify" in result["answer"]
    assert not sent and not server.get("/api/files").json()["files"]


def test_guided_report_does_not_replay_a_submitted_write():
    from llmserver.office_mcp import catalog
    offers = {t.name: t.spec() for t in catalog()}
    calls = []

    async def execute(name, params):
        calls.append(name)
        if name == "inspect_file":
            return SimpleNamespace(is_error=False, structured_content={"success": True, "data": {}})
        return SimpleNamespace(is_error=True, structured_content={"success": False, "error": {"code": "COLUMN_NOT_FOUND"}},
                               content=[SimpleNamespace(text="Missing column")])

    async def post(url, **kwargs):
        args = dict(sheet="Sales", group_by="Team", metric="Revenue", aggregation="sum", sort="desc", limit=5)
        fn = {"name": "query_data", "arguments": json.dumps(args)}
        choice = {"message": {"tool_calls": [{"function": fn}]}, "finish_reason": "tool_calls"}
        return httpx2.Response(200, request=httpx2.Request("POST", "http://test/"), json={"choices": [choice]})

    with pytest.raises(RuntimeError, match="Missing column"):
        asyncio.run(office_agent.ranked_report(SimpleNamespace(post=post), SimpleNamespace(call_tool=execute),
                                               offers, "Rank teams.", "exampleID", None))
    assert calls == ["inspect_file", "query_data"]


def test_unknown_condition_does_not_select_a_branch():
    schema = {"if": {"properties": {"name": {"pattern": "^x"}}}, "then": False, "else": False}
    assert arguments('{"name":"x"}', schema) == {"name": "x"}
