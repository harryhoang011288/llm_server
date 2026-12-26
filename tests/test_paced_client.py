"""Submission limits apply to the whole response and the time spent waiting."""
import asyncio

import httpx
import pytest

from conftest import FAKE_ENGINE
from tools.paced_client import LocalQueueFull, PacedClient


def test_backlog_is_bounded_and_cancelled_submissions_do_not_send():
    async def run():
        sent = []
        def respond(request):
            sent.append(request)
            return httpx.Response(200, json={"ok": True})

        async with httpx.AsyncClient(base_url="https://test", transport=httpx.MockTransport(respond)) as http:
            c = PacedClient(http, limit=1, max_pending=1, pending_bytes=20)

            async def send(body=None, timeout=1):
                async with c.stream(body or {}, timeout=timeout) as r:
                    assert r.status_code == 200

            async with c.stream({}):
                with pytest.raises(LocalQueueFull):
                    await send({"text": "🌐" * 5})
                with pytest.raises(TimeoutError):
                    await send(timeout=.03)
                waiting = asyncio.create_task(send())
                await asyncio.sleep(0)
                assert (c.active, c.waiting, c.waiting_bytes) == (1, 1, 2)
                with pytest.raises(LocalQueueFull):
                    await send()
                waiting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiting
                assert not c.waiting and not c.waiting_bytes
            await send()
            assert len(sent) == 2 and c.active == 0
            with pytest.raises(TimeoutError):
                async with c.stream({}, timeout=.03):
                    await asyncio.sleep(.2)
            assert not c.active
    asyncio.run(run())


def test_paced_burst_on_a_single_slot(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1)

    async def run():
        async with httpx.AsyncClient(base_url=s.url) as http:
            c = PacedClient(http)
            async def send(i):
                body = {"messages": [{"role": "user", "content": f"repeat:id{i}"}]}
                async with c.stream(body, timeout=25) as r:
                    await r.aread()
                    assert r.status_code == 200
                    return r.json()["choices"][0]["message"]["content"].strip()

            jobs = [asyncio.create_task(send(i)) for i in range(47)]
            await asyncio.sleep(0)
            assert c.active == 8 and c.waiting == 39
            assert await asyncio.gather(*jobs) == [f"id{i}" for i in range(47)]
            assert not c.waiting and not c.active
    asyncio.run(run())
