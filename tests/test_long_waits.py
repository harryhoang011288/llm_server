"""An app that waits long hears from the server, and one that stops reading gives up its place."""
import asyncio
import json
import threading
import time

import httpx
import pytest

from conftest import FAKE_ENGINE
from llmserver import api_generation
from llmserver.api_generation import GenerationResponse
from llmserver.generation import Generation, Kind
from llmserver.scheduler import Scheduler


class Model:
    name, ctx = "stand-in", 65536

    def __init__(self, words=3):
        self.words = words

    def stream(self, messages, cancel, **opts):
        yield from ["word "] * self.words
        yield {"finish_reason": "stop"}


async def record(*_):
    pass


def reply(sched, owner="app", **options):
    async def render(events):
        async for event in events:
            if event.kind == Kind.TEXT:
                yield event.data
    return GenerationResponse(Generation(sched, [{"role": "user", "content": "hi"}], dict(max_tokens=9999), owner, "interactive", record),
                              render, media_type="text/event-stream", **options)


async def never():
    await asyncio.Event().wait()


def test_signs_of_life_while_waiting(monkeypatch):
    monkeypatch.setattr(api_generation, "ALIVE_SECONDS", .05)

    async def run():
        sched, sent = Scheduler(Model(), 4, 1), []

        async def send(message):
            sent.append(message)
        async with sched.slot():
            waiting = asyncio.create_task(reply(sched)({}, never, send))
            await asyncio.sleep(.3)
            assert sched.waiting == 1 and sent[0]["type"] == "http.response.start" and sent[0]["status"] == 200
            assert len(sent) >= 4 and {m["body"] for m in sent[1:]} == {b": waiting\n\n"}
        await waiting
        assert b"".join(m["body"] for m in sent[1:]).replace(b": waiting\n\n", b"") == b"word word word "
        assert [m["more_body"] for m in sent[1:]] == [True] * (len(sent) - 2) + [False]
        assert sum(m["type"] == "http.response.start" for m in sent) == 1

        sent.clear()                       # without a wait the app gets nothing but its reply
        await reply(sched)({}, never, send)
        assert b"".join(m["body"] for m in sent[1:]) == b"word word word "
    asyncio.run(run())


def test_a_reader_that_stops_gives_up_its_place(monkeypatch):
    monkeypatch.setattr(api_generation, "READER_SECONDS", .5)

    async def run():
        sched, sent = Scheduler(Model(5000), 4, 1), []

        async def stops(message):
            sent.append(message)
            if len(sent) > 5:
                await never()
        stalled = asyncio.create_task(reply(sched)({}, never, stops))
        while sched.occupied or len(sent) < 6:
            await asyncio.sleep(.01)
        assert not stalled.done() and sched.active == 1     # all is written, so the model is free for others
        assert len([p async for p in sched.stream([])]) == 5001
        await asyncio.wait_for(stalled, 5)
        assert not sched.active and not sched.reserved
    asyncio.run(run())


def test_estimated_wait():
    sched = Scheduler(Model(), 4, 2)
    assert sched.wait_for(3) == {}
    sched._holds.extend([10, 20])
    assert sched.wait_for(1) == dict(wait_seconds=8) and sched.wait_for(3) == dict(wait_seconds=23)


@pytest.fixture
def busy(make_server):
    """A server with one place at the model, taken for three seconds."""
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1", env={"LLM_ALIVE_SECONDS": "0.4"})
    server.chat("hello")
    first = threading.Thread(target=server.chat, args=("pause:3",))
    first.start()
    while not server.get("/api/monitor").json()["active"]:
        time.sleep(.05)
    yield server
    first.join()


def test_apps_understand_it(busy):
    openai = pytest.importorskip("openai")
    with openai.OpenAI(base_url=busy.url + "/v1", api_key="none", max_retries=0, timeout=httpx.Timeout(30, read=1.5)) as client:
        chunks = list(client.chat.completions.create(model="m", messages=[{"role": "user", "content": "repeat:one two"}], stream=True))
    assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == "one two "     # more than the 1.5 s it waits


def test_ollama_apps_understand_it(busy):
    began, got = time.monotonic(), []
    body = {"model": "m", "messages": [{"role": "user", "content": "repeat:one two"}]}
    with busy.client.stream("POST", "/api/chat", json=body, timeout=httpx.Timeout(30, read=1.5)) as r:
        for line in r.iter_lines():
            got.append((time.monotonic() - began, json.loads(line)))
    assert got[0][0] < 1.5 and got[0][1]["message"]["content"] == "" and not got[0][1]["done"]
    assert "".join(j["message"]["content"] for _, j in got) == "one two " and got[-1][1]["done"]


def test_the_page_sees_its_place_and_the_time(busy):
    body = {"messages": [{"role": "user", "content": "repeat:one"}], "stream": True, "queue_updates": True}
    with busy.client.stream("POST", "/v1/chat/completions", json=body) as r:
        first = json.loads(next(line for line in r.iter_lines() if line.startswith("data: "))[6:])
        assert first["queue_position"] == 1 and first["wait_seconds"] >= 1
