"""A second GPU, or a trusted second server, takes the requests that the first engine has no room for."""
import asyncio
import json
import os
import random
import signal
import threading
import time

import pytest

from conftest import FAKE_ENGINE
from llmserver import overflow
from llmserver.backends import EngineError
from llmserver.overflow import Extra
from llmserver.scheduler import Scheduler

ASK = [{"role": "user", "content": "word " * 100}]
PICTURE = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}]


class First:
    name, ctx, status = "first", 1000, "ok"

    def __init__(self, seconds=.02):
        self.now = self.most = self.served = 0
        self.seconds, self.error, self.lock = seconds, None, threading.Lock()

    def stream(self, messages, cancel, **opts):
        with self.lock:
            self.now, self.served = self.now + 1, self.served + 1
            self.most = max(self.most, self.now)
        try:
            if self.error:
                raise self.error
            time.sleep(self.seconds)
            yield self.name
        finally:
            with self.lock:
                self.now -= 1


class Other(Extra, First):
    name = label = "other"
    parallel, vision = 2, False

    def takes(self, ticket):
        return self.vision or not ticket.pictures


async def ask(sched, messages=ASK, limit=100):
    return "".join([p async for p in sched.stream(messages, max_tokens=limit)])


def test_the_other_engine_takes_the_overflow_only():
    async def run():
        first, other = First(), Other()
        sched = Scheduler(first, 64, 2, [other])
        for _ in range(3):
            assert await ask(sched) == "first"               # there is room at the first one
        assert sorted(await asyncio.gather(*(ask(sched) for _ in range(4)))) == ["first"] * 2 + ["other"] * 2
        await asyncio.gather(*(ask(sched, limit=600) for _ in range(12)))     # only one of these fits into each context
        assert (first.most, other.most) == (2, 2)
        assert set(await asyncio.gather(*(ask(sched, PICTURE) for _ in range(5)))) == {"first"}
        await clean(sched)
    asyncio.run(run())


async def clean(sched):
    place = sched.others[0]
    assert not (sched.active or sched.occupied or sched.reserved or sched.parked or place.occupied or place.reserved)


def test_a_picture_that_waits_leaves_the_other_engine_to_the_next():
    async def run():
        first, other = First(.2), Other(.01)
        sched = Scheduler(first, 64, 1, [other])
        running = asyncio.create_task(ask(sched, PICTURE))
        await asyncio.sleep(.05)
        picture = asyncio.create_task(ask(sched, PICTURE))
        await asyncio.sleep(.02)
        assert await asyncio.wait_for(ask(sched), .1) == "other" and not picture.done()
        assert await running == await picture == "first"
        await clean(sched)
    asyncio.run(run())


@pytest.mark.parametrize("error, rests", [(ConnectionError("gone"), True), (EngineError(503, "busy"), True),
                                          (EngineError(400, "too long"), False)])
def test_the_first_engine_does_what_the_other_one_failed_at(error, rests):
    async def run():
        first, other = First(), Other()
        sched = Scheduler(first, 64, 1, [other])
        other.error = error
        assert await asyncio.gather(*(ask(sched) for _ in range(3))) == ["first"] * 3
        tried = other.served
        assert tried in (1, 2) and other.ready is not rests
        await asyncio.gather(ask(sched), ask(sched))
        assert (other.served > tried) is not rests
        if rests:                                            # after a while it is tried again
            other.until -= overflow.REST
            other.error = None
            assert sorted(await asyncio.gather(ask(sched), ask(sched))) == ["first", "other"]
        await clean(sched)
    asyncio.run(run())


def test_the_other_engine_goes_on_while_the_first_one_starts_again():
    async def run():
        first, other = First(), Other()
        sched = Scheduler(first, 64, 2, [other])
        first.status = "loading"
        assert await ask(sched) == "other"
        first.status = "ok"
        assert await ask(sched) == "first"
    asyncio.run(run())


@pytest.mark.parametrize("flaky", [False, True])
def test_random_crowds_keep_the_books(flaky, monkeypatch):
    async def run():
        rnd = random.Random(5)
        first, other = First(.002), Other(.002)
        if flaky:  # it can stop being ready between any two looks
            monkeypatch.setattr(Other, "ready", property(lambda self: rnd.random() < .7))
        sched = Scheduler(first, 500, 3, [other])

        async def one():
            await asyncio.sleep(rnd.random() * .2)
            work = asyncio.create_task(ask(sched, rnd.choice((ASK, PICTURE)), rnd.randrange(1, 900)))
            stays = rnd.random() >= .2
            if not stays:
                await asyncio.sleep(rnd.random() * .02)
                work.cancel()
            answer, = await asyncio.gather(work, return_exceptions=True)
            assert answer in ("first", "other") or not stays
            place = sched.others[0]
            assert 0 <= sched.occupied <= 3 and 0 <= place.occupied <= 2
            assert sched.reserved <= sched.capacity and place.reserved <= place.capacity
        await asyncio.gather(*(one() for _ in range(300)))
        assert first.most <= 3 and other.most == 2
        await clean(sched)
    asyncio.run(run())


def engines(server):
    """What the engine of each GPU was asked, from their logs."""
    def read(name):
        path = server.dir / "logs" / name
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.startswith('{"event"')] if path.exists() else []
        return [row.get("gpu") for row in rows if row["event"] == "start"], sum(row["event"] == "chat" for row in rows)
    return read("llama-server.log"), read("llama-server-gpu1.log")


def others(server):
    return server.get("/api/monitor").json()["others"]


def until(check, seconds=15):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end
        time.sleep(.05)


def two_at_once(server):
    slow = threading.Thread(target=server.chat, args=("pause:1.5",))
    slow.start()
    until(lambda: server.get("/api/monitor").json()["active"])
    began = time.monotonic()
    assert server.chat("repeat:quick one").json()["choices"][0]["message"]["content"].strip() == "quick one"
    seconds = time.monotonic() - began
    slow.join()
    return seconds


def test_an_engine_on_each_gpu(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1", "--gpus", "0,1")
    until(lambda: others(s)[0]["ready"])
    assert two_at_once(s) < 1
    assert engines(s) == ((["0"], 1), (["1"], 1))
    assert others(s) == [dict(name="GPU 1", ready=True, active=0, limit=1, served=1)]

    assert s.post("/api/settings", json={"ctx": 8192}).status_code == 200     # the second one follows the first
    until(lambda: s.get("/health").json()["ctx"] == 8192 and others(s)[0]["ready"])
    assert "-c 8192" in s.log().split("Starting engine:")[-1]
    assert two_at_once(s) < 1

    if os.name != "nt":                                      # its engine is gone: the first one does the work
        pid = next(int(p) for p in os.listdir("/proc") if p.isdigit() and holds(p, s))
        os.kill(pid, signal.SIGKILL)
        assert two_at_once(s) > .5
        until(lambda: others(s)[0]["ready"], 20)             # and the watchdog starts it again
    s.stop()
    if os.name != "nt":
        assert not [p for p in os.listdir("/proc") if p.isdigit() and holds(p, s)]


def holds(pid, server):
    """An engine of the second GPU of this server, by its log file."""
    try:
        return os.readlink(f"/proc/{pid}/fd/1").startswith(str(server.dir / "logs" / "llama-server-gpu1.log"))
    except OSError:
        return False


def test_a_second_server_takes_the_overflow(make_server):
    engine = ("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1")
    second = make_server(*engine)
    key = second.post("/api/keys", json={"name": "first server", "scopes": ["generation:create"]}).json()["key"]
    first = make_server(*engine, env={"LLM_INFERENCE_URL": second.url, "LLM_INFERENCE_MODEL": "m.gguf",
                                      "LLM_INFERENCE_KEY": key, "LLM_INFERENCE_OVERFLOW": "1"})
    assert two_at_once(first) < 1
    assert len(second.engine_requests()) == 1 and others(first)[0]["served"] == 1

    # A key that may not send text to another server stays here.
    local = first.post("/api/keys", json={"name": "local", "scopes": ["generation:create"]}).json()["key"]
    slow = threading.Thread(target=first.chat, args=("pause:1",))
    slow.start()
    until(lambda: first.get("/api/monitor").json()["active"])
    with first.remote(headers={"X-API-Key": local}) as app:
        assert first.chat("hi", client=app).status_code == 200
    slow.join()
    assert len(second.engine_requests()) == 1

    second.stop()
    assert two_at_once(first) > .5                           # the second server is gone, and nothing is lost
