"""What an Office step reports about its files is taken only from its own calls and links."""
import asyncio
import json

from pptx import Presentation

from llmserver.office_mcp import artifact_reply, completed_write
from test_office_mcp import call, connect, download, sales, upload


def test_native_receipts(make_server):
    server = make_server("--model", "echo")
    source = upload(server, "Revenue.xlsx", sales())

    async def workflow():
        async with connect(server) as session:
            table = await call(session, "data_aggregate", file_id=source, group_by="Department",
                               column="Revenue", limit=2)
            deck = await call(session, "ppt_create", title="Training",
                              content="## Title Slide\nWelcome\n## Basics\n- Tour\n## Safety\n- Drill")
            return table, deck

    table, deck = asyncio.run(workflow())
    assert deck["slide_count"] == len(Presentation(download(server, deck)).slides) == 3
    for name, data in (("data_aggregate", table), ("ppt_create", deck)):
        messages = [{"role": "user", "content": "Make a file"},
                    {"role": "assistant", "tool_calls": [{"id": "call_1", "type": "function",
                     "function": {"name": name, "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "call_1",
                     "content": json.dumps({"success": True, "data": data})}]
        for stream in (False, True):
            response = server.post("/v1/chat/completions", json={"messages": messages, "stream": stream})
            response.raise_for_status()
            if stream:
                assert "data: [DONE]" in response.text
                answer = json.loads(response.text.splitlines()[0][6:])["choices"][0]["delta"]["content"]
            else:
                answer = response.json()["choices"][0]["message"]["content"]
            assert data["url"] in answer and "https:" not in answer and "$" not in answer
            if name == "ppt_create":
                assert "3 slides" in answer
            else:
                assert "1900" in answer and "1700" in answer and "Sum of Revenue" in answer


def test_reject_unrelated_calls_and_foreign_links():
    data = {"kind": "made", "file_id": "demo1234", "url": "https://example.org/demo1234"}
    assert artifact_reply("word_create", data) is None
    data["url"] = "/api/files/demo1234"
    messages = [{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "word_create"}}]},
                {"role": "tool", "tool_call_id": "b", "content": json.dumps({"success": True, "data": data})}]
    assert completed_write(messages, None, "demo") is None
    messages[0]["tool_calls"][0]["function"]["name"] = "file_info"
    messages[1]["tool_call_id"] = "a"
    assert completed_write(messages, None, "demo") is None
