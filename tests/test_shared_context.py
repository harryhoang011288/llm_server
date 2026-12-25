"""Chats share the context by what they are likely to need, and a reply that the engine pauses isn't cut off."""
import asyncio
import math
import time
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE
from llmserver.admission import estimate_tokens
from llmserver.scheduler import GROWTH, USUAL_REPLY, Scheduler

LETTERS = [{"role": "user", "content": "word " * 4000}]  # 20,000 letters, about 5,000 tokens
PICTURE = [{"role": "user", "content": [{"type": "text", "text": "What is it?"}, {"type": "image_url", "image_url": {"url": "x"}}]}]


class Engine:
    """Writes `words` words to each chat and counts how many it wrote at the same time."""
    ctx = 16384
    name = "stand-in"

    def __init__(self, pauses, words=40):
        self.pauses, self.words, self.now, self.most = pauses, words, 0, 0

    def stream(self, messages, cancel, **opts):
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            for _ in range(self.words):
                time.sleep(.001)
                yield "word"
            yield {"usage": {"prompt_tokens": 5000, "completion_tokens": self.words}}
        finally:
            self.now -= 1


@pytest.mark.parametrize("pauses, together", [(True, 2), (False, 1)])
def test_two_long_chats_at_once(pauses, together):
    async def run():
        sched = Scheduler(Engine(pauses), 64, 2)

        async def ask():
            return [p async for p in sched.stream(LETTERS, max_tokens=8192)]
        await asyncio.gather(*(ask() for _ in range(6)))
        assert sched.backend.most == together        # an engine that would end both gets them one after the other
        assert not sched.reserved and not sched.occupied
    asyncio.run(run())


def test_a_longer_reply_reserves_more_as_it_grows():
    async def run():
        sched = Scheduler(Engine(True, USUAL_REPLY + 2 * GROWTH - 10), 64, 2)
        sched.backend.stream = lambda *a, **k: iter(["word"] * sched.backend.words)
        prompt = estimate_tokens(LETTERS, {})
        seen = []
        async for _ in sched.stream(LETTERS, max_tokens=8192):
            seen.append(sched.reserved)
        assert seen[0] == prompt + USUAL_REPLY and max(seen) == prompt + USUAL_REPLY + 2 * GROWTH
        assert not sched.reserved

        sched._learn(None)
        for tokens in [300] * 7 + [2000]:
            assert sched.usual == USUAL_REPLY
            sched._learn(tokens)
        assert sched.usual == 300                     # three of four were not longer
        assert sched.cost(LETTERS, dict(max_tokens=8192)) == (prompt + 300, 300)
        assert sched.cost(LETTERS, dict(max_tokens=50)) == (prompt + 50, 50)
        assert sched.cost(PICTURE, dict(max_tokens=8192)) == (estimate_tokens(PICTURE, dict(max_tokens=8192)), math.inf)
        for _ in range(64):
            sched._learn(10)
        assert sched.usual == GROWTH

        ticket = SimpleNamespace(held=sched.capacity - 100, reply=300)
        sched.reserved = ticket.held
        sched._grow(ticket)
        assert ticket.held == sched.reserved == sched.capacity
    asyncio.run(run())


def test_numbers_count_by_their_digits():
    table = "\n".join(",".join(str(100000 + 7919 * i % 899999) for i in range(8 * row, 8 * row + 8)) for row in range(24))
    assert 1000 < estimate_tokens([{"role": "user", "content": table}], {}) < 1500       # the model counts about 1,300


def test_a_paused_reply_is_waited_for(make_server):
    def server(build):
        return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--idle-timeout", "0.8", env={"FAKE_BUILD": build})
    s = server("b13528-0ff1ce")
    assert s.chat("pause:2.5").json()["choices"][0]["message"]["content"] == "started, finished"
    r = s.chat("stall after token")                   # silent, but not paused
    assert r.status_code == 504 and "next token" in r.text
    r = server("b13000-0ff1ce").chat("pause:2.5")      # this engine doesn't pause anything
    assert r.status_code == 504 and "next token" in r.text
