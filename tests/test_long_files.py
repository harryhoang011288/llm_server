"""A file that is longer than the limit for one reply. The engine stops in the middle of the tool call then."""
import io
import json
import threading
from types import SimpleNamespace

import docx
import pytest

from conftest import FAKE_ENGINE
from llmserver.tool_contract import CutOff
from llmserver.tool_loop import _fitted
from test_office_chat import done
from test_office_split import PAGE

RULES = "\n\n".join(f"## Rule {i}\n" + "Please be kind to everybody at home and keep quiet late at night. " * 4 for i in range(1, 12))
CALL = json.dumps({"title": "House rules", "content": RULES})  # about 780 tokens
WORD = {"Office step": "Create a Word document about our house rules tool:create_report " + CALL,
        "normal chat": "Soạn nội quy nhà bằng file Word tool:make_file " + CALL.replace("{", '{"format": "docx", ', 1)}


def tries(server):
    """The limit of each engine call that could write the file"""
    return [r["max_tokens"] for r in server.engine_requests() if {"create_report", "make_file"} & set(r["tools"])
            and r["role"] == "user"]


def finish(events):
    return next(ev["choices"][0]["finish_reason"] for ev in events if ev.get("choices") and ev["choices"][0]["finish_reason"])


@pytest.fixture
def server(make_server):
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")


@pytest.mark.parametrize("where", WORD)
def test_a_long_file_is_written_again_with_more_room(server, where):
    text, events = server.stream(WORD[where], **{**PAGE, "max_tokens": 512})
    assert tries(server) == [512, 1024] and finish(events) == "stop"
    file = done(events)[0]["files"][0]
    saved = docx.Document(io.BytesIO(server.get("/api/files/" + file["id"]).content))
    assert [p.text for p in saved.paragraphs if p.text.startswith("Rule")] == [f"Rule {i}" for i in range(1, 12)]
    assert next(ev["usage"]["completion_tokens"] for ev in reversed(events) if ev.get("usage")) > 512  # both tries count


@pytest.mark.parametrize("where", WORD)
@pytest.mark.parametrize("plan, limits", [(PAGE, [300, 600]), (dict(PAGE, plan_continuations=0), [300]),
                                          (dict(server_tools=True, office_tools=True), [300])])
def test_a_file_that_is_too_long(server, where, plan, limits):
    """Before, it was written up to three times. The reason was "expected valid JSON"."""
    text, events = server.stream(WORD[where], **{**plan, "max_tokens": 300})
    assert text.endswith(str(CutOff())) and finish(events) == "length" and tries(server) == limits
    assert any(ev.get("stage") == "waiting" for ev in events) and not done(events)
    assert not server.get("/api/files").json()["files"]


def test_an_app_learns_that_its_call_was_cut(server):
    tool = {"type": "function", "function": {"name": "save_note", "parameters": {"type": "object", "properties": {}}}}
    r = server.post("/v1/chat/completions", json=dict(max_tokens=100, tools=[tool], messages=[
        {"role": "user", "content": "tool:save_note " + CALL}]))
    assert r.status_code == 200
    assert r.json()["choices"][0]["finish_reason"] == "length" and "tool_calls" not in r.json()["choices"][0]["message"]


@pytest.mark.parametrize("second, text", [
    (["I'll write ", "the file.", {"tool_calls": [{"id": "2"}]}], "I'll write the file."),
    (["It is too long for a file."], "I'll write the file.\n\nIt is too long for a file.")])
def test_what_comes_before_the_call_is_shown_once(second, text):
    """The model starts its reply from the beginning when a cut call runs again, so the chat showed that sentence twice."""
    tries = [["I'll write the file.", {"tool_calls": [{"id": "1"}]}, {"finish_reason": "length"}],
             [*second, {"finish_reason": "stop"}]]
    engine = SimpleNamespace(ctx=16384, stream=lambda prompt, cancel, **opts: iter(tries.pop(0)))
    out = list(_fitted(engine, [], threading.Event(), set(), SimpleNamespace(continuations=2), max_tokens=512))
    assert "".join(p for p in out if isinstance(p, str)) == text and not tries
    assert [p["tool_calls"] for p in out if isinstance(p, dict) and "tool_calls" in p] == [p["tool_calls"] for p in second if "tool_calls" in p]
