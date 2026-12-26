"""One app that sends many requests, or long background work, doesn't keep the others waiting."""
import asyncio
from collections import Counter
import random
import time
from types import SimpleNamespace

import pytest

from conftest import FAKE_ENGINE
from llmserver import admission, scheduler
from llmserver.admission import AGING_SECONDS, Rotation, Ticket, request_size
from llmserver.api_generation import way_in
from llmserver.scheduler import QueueFull, Scheduler


def make(max_queue=64, parallel=2, ctx=None):
    return Scheduler(SimpleNamespace(ctx=ctx), max_queue, parallel)


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)


class Crowd:
    """Requests that hold their place at the model until they are told to end."""

    def __init__(self, sched):
        self.sched, self.running, self.tasks = sched, [], []

    def ask(self, owner, workload="interactive", **ticket):
        async def go():
            end = asyncio.Event()
            async with self.sched.slot(ticket=Ticket(owner, workload, **ticket)):
                self.running.append((owner, end))
                await end.wait()
        self.tasks.append(asyncio.create_task(go()))
        return self.tasks[-1]

    async def finish_one(self):
        owner, end = self.running.pop(0)
        end.set()
        await settle()
        return owner

    def owners(self):
        return [owner for owner, _ in self.running]

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        s = self.sched
        assert not (s.active or s.waiting or s.occupied or s.parked or s.reserved
                    or s._background or s._background_seats or s._summaries)


def test_old_requests_of_a_busy_app_let_a_person_go_first(monkeypatch):
    async def run():
        s = make()
        crowd = Crowd(s)
        for _ in range(20):
            crowd.ask("app")
        await settle()
        for ticket in s._queue:  # they have waited for minutes, and the app was served all the time
            ticket.since -= 10 * AGING_SECONDS
        crowd.ask("person")
        await settle()
        assert "person" not in crowd.owners()
        await crowd.finish_one()
        assert "person" in crowd.owners()
        await crowd.close()
    asyncio.run(run())


def test_age_still_brings_a_forgotten_request_forward():
    r = Rotation()
    now = time.monotonic()
    r.grant(Ticket("busy"))
    forgotten = Ticket("quiet", "summary", since=now - AGING_SECONDS)
    old = Ticket("busy", since=now - 5 * AGING_SECONDS)
    assert r.rank(forgotten, now) < r.rank(old, now)
    # Without a turn for that long, the app's requests are old as well. Whoever waits longer goes first.
    later = now + AGING_SECONDS + 1
    assert r.rank(old, later)[0] == -1
    assert r.rank(forgotten, later) < r.rank(old, later)


def test_places_in_the_line_are_shared():
    async def run():
        s = make(max_queue=16)
        crowd = Crowd(s)

        async def flood(owner):
            places = 0
            while True:
                task = crowd.ask(owner)
                await settle()
                if task.done():
                    assert isinstance(task.exception(), QueueFull)
                    assert "your other requests" in task.exception().detail
                    return places
                places += 1

        assert await flood("one app") == 2 + 9  # two at the model, and as many places as it leaves free
        assert await flood("second app") == 4
        for person in ("a", "b"):               # there is still room
            assert not crowd.ask(person).done()
        await settle()
        assert s.waiting == 15
        crowd.ask("c")
        await settle()
        full = crowd.ask("d")
        await settle()
        assert "other requests" not in full.exception().detail
        await crowd.close()
    asyncio.run(run())


def test_background_bookings_share_the_burst_owners_limit():
    async def run():
        s = make(max_queue=96, parallel=1)
        crowd = Crowd(s)
        crowd.ask("sender")
        for _ in range(45):
            crowd.ask("sender", size=100)
        await settle()
        assert s.waiting == 45
        booked = [Ticket("sender", "background", size=250) for _ in range(4)]
        for ticket in booked:
            s.reserve_run(ticket)
        assert s.waiting_bytes == 5500
        with pytest.raises(QueueFull) as exc:
            s.reserve_run(Ticket("sender", "background"))
        assert exc.value.reason == "owner"
        s.check_capacity(Ticket("someone else"))
        s.unreserve_run(booked.pop())
        s.check_capacity(Ticket("sender"))
        for ticket in booked:
            s.unreserve_run(ticket)
        await crowd.close()
        assert not s.waiting_bytes and not s._booked

    asyncio.run(run())


def test_restart_queue_paces_an_entire_burst_then_returns_to_normal():
    async def run():
        s = make()
        s.pace_restart()
        seen = []

        async def one(i):
            async with s.slot(ticket=Ticket("app")):
                seen.append(i)
                assert s.active + s.waiting <= 8
                await asyncio.sleep(0.001)
        await asyncio.gather(*(one(i) for i in range(84)))
        assert sorted(seen) == list(range(84))
        assert s.served == 84 and not (s.held or s.waiting or s.active or s.restart.size or s.restart.active)
        s.restart.opened -= 4
        assert not s.restart.pacing()
    asyncio.run(run())


def test_restart_queue_limits_bytes_wait_and_size_and_handles_cancellation():
    async def run():
        q = admission.RestartQueue(1, 2, 10)
        assert await q.enter(Ticket("busy"))
        waiting = asyncio.create_task(q.enter(Ticket("busy", size=8)))
        await asyncio.sleep(0)
        assert not await q.enter(Ticket("other", size=3))
        next_person = asyncio.create_task(q.enter(Ticket("person", size=2)))
        await asyncio.sleep(0)
        assert not await q.enter(Ticket("too many"))
        q.leave()
        assert await asyncio.wait_for(next_person, 1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        q.deadline = time.monotonic()
        assert not await q.enter(Ticket("expired"))
        q.leave()
        assert not (q.waiters or q.size or q.active)
    asyncio.run(run())


def test_refusal_says_when_to_come_back():
    s = make(parallel=2)
    assert s.retry_after() == 1  # nothing known yet
    s._holds.extend([20, 20])
    s._queue.extend(Ticket(str(i)) for i in range(8))
    assert s.retry_after() == 40  # half of the line: 4 replies of 20 seconds, two at a time
    s._queue.extend(Ticket(str(i)) for i in range(40))
    assert s.retry_after() == 60  # the OpenAI library doesn't wait longer than a minute


def test_big_pictures_in_the_line_are_limited(monkeypatch):
    picture = [dict(role="user", content=[dict(type="text", text="abc"), dict(type="image_url", image_url=dict(url="x" * 1000))])]
    assert request_size(picture) == 1003
    assert request_size([dict(role="user", content="hello"), dict(role="assistant", content=None)]) == 5
    monkeypatch.setattr(scheduler, "WAITING_BYTES", 2500)

    async def run():
        crowd = Crowd(make(parallel=1))
        for i in range(3):
            crowd.ask(str(i), size=1000)
        await settle()
        assert crowd.sched.waiting == 2
        refused = crowd.ask("big", size=1000)
        small = crowd.ask("small", size=100)
        await settle()
        assert isinstance(refused.exception(), QueueFull) and not small.done()
        await crowd.close()
    asyncio.run(run())


def test_utf8_waiting_budget_includes_pending_runs_and_releases_on_cancel(monkeypatch):
    async def run():
        prompt = "cà phê ☕"
        size = len(prompt.encode("utf-8"))
        assert request_size([{"content": [{"type": "text", "text": prompt}]}]) == size
        monkeypatch.setattr(scheduler, "WAITING_BYTES", size + 20)
        s = make(max_queue=96, parallel=1)
        crowd = Crowd(s)
        crowd.ask("busy")
        await settle()
        ticket = Ticket("job", "background", size=20)
        s.reserve_run(ticket)
        waiting = crowd.ask("other", size=request_size([{"content": prompt}]))
        await settle()
        assert s.waiting_bytes == size + 20
        with pytest.raises(QueueFull) as exc:
            s.check_capacity(Ticket("late", size=1))
        assert exc.value.reason == "bytes"
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert s.waiting_bytes == 20
        s.unreserve_run(ticket)
        assert not s.waiting_bytes
        await crowd.close()

    asyncio.run(run())


@pytest.mark.parametrize("parallel", [2, 4])
def test_background_work_leaves_a_place_free(parallel):
    async def run():
        s = make(parallel=parallel)
        crowd = Crowd(s)
        for i in range(parallel + 2):
            crowd.ask(f"job {i}", "background")
        await settle()
        assert len(crowd.running) == parallel - 1 and s.waiting == 3
        assert not s.context_blocked_seconds
        crowd.ask("person")
        await settle()
        assert crowd.owners()[-1] == "person"
        crowd.running.reverse()
        assert await crowd.finish_one() == "person"
        assert len(crowd.running) == parallel - 1  # the free place stays free
        s.set_limit(1)
        while crowd.running:
            await crowd.finish_one()
            assert s.occupied <= max(1, parallel - 1)
        assert not s.waiting  # with one place left, background work uses it
        await crowd.close()
    asyncio.run(run())


def test_waiting_background_work_does_not_hold_up_a_small_request():
    async def run():
        s = make(parallel=3, ctx=16000)
        crowd = Crowd(s)
        crowd.ask("job", "background", tokens=6000)
        crowd.ask("job", "background", tokens=6000)
        await settle()
        crowd.ask("other job", "background", tokens=100)
        crowd.ask("long chat", tokens=9000)
        await settle()
        assert crowd.owners() == ["job", "job"]
        crowd.ask("short chat", tokens=200)
        await settle()
        assert crowd.owners()[-1] == "short chat"  # not the background work, which is as small
        await crowd.close()
    asyncio.run(run())


def test_background_chats_with_tools_leave_room_for_others():
    async def run():
        s = make(parallel=2)
        crowd = Crowd(s)
        for i in range(12):
            crowd.ask(f"job {i}", "background", prepare=True)
        await settle()
        assert s.active == s.seats // 2
        crowd.ask("person", prepare=True)
        await settle()
        assert crowd.owners()[-1] == "person"
        await crowd.close()
    asyncio.run(run())


def test_later_rounds_of_background_work_count_as_background():
    ticket = Ticket("job", "background")
    ticket.workload = "continuation"
    s = make(parallel=2)
    s._background.add(Ticket("other", "background"))
    assert s._held_back(ticket) and not s._held_back(Ticket("person", "continuation"))


def test_random_crowds_are_all_served(monkeypatch):
    """Whatever arrives and whoever leaves: nobody is forgotten, and no count is left over."""
    monkeypatch.setattr(admission, "AGING_SECONDS", .02)
    monkeypatch.setattr(scheduler, "AGING_SECONDS", .02)

    async def run(seed):
        rnd = random.Random(seed)
        s = make(max_queue=rnd.choice([4, 16, 64]), parallel=rnd.choice([1, 2, 4]), ctx=16384)
        done, refused = Counter(), Counter()

        async def one(owner):
            await asyncio.sleep(rnd.random() / 10)
            workload = rnd.choice(["interactive", "interactive", "background", "summary"])
            try:
                async with s.slot(ticket=Ticket(owner, workload, rnd.choice([0, 100, 5000, 20000]))):
                    assert s.occupied <= s.limit and s.reserved <= s.capacity
                    assert s.limit == 1 or len(s._background) < s.limit
                    await asyncio.sleep(rnd.random() / 200)
                    done[owner] += 1
            except QueueFull:
                refused[owner] += 1

        tasks = [asyncio.create_task(one(rnd.choice(["app", "app", "app", "a", "b", "c"]))) for _ in range(120)]
        await asyncio.sleep(.05)
        for task in rnd.sample(tasks, 20):
            task.cancel()
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 20)
        assert all(r is None or isinstance(r, asyncio.CancelledError) for r in results), results
        assert not (s.active or s.waiting or s.occupied or s.reserved or s._background or s._background_seats)
        assert sum(done.values()) + sum(refused.values()) >= 100
    for seed in range(8):
        asyncio.run(run(seed))


def test_people_and_apps_take_turns_apart():
    def way(adapter, key=None):
        return way_in(SimpleNamespace(state=SimpleNamespace(key_id=key)), adapter)
    assert len({way("web"), way("openai"), way("openai", "k1"), way("ollama chat", "k2")}) == 4
    assert way("openai", "k1") == way("responses", "k1")
    assert way("openai") == way("ollama chat")


def test_an_app_that_fills_the_line_leaves_room_for_the_page(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "1", "--max-queue", "4")
    key = s.post("/api/keys", json={"name": "app"}).json()["key"]
    body = {"messages": [{"role": "user", "content": "stall after token"}], "stream": True, "queue_updates": True}
    path, app = "/v1/chat/completions", {"X-API-Key": key}
    streams, lines = [], []

    def first_line(url, headers=None):
        streams.append(s.client.stream("POST", url, json=body, headers=headers))
        lines.append(streams[-1].__enter__().iter_lines())  # kept: the connection ends with it
        return next(lines[-1]).replace(" ", "")

    try:
        for expected in ('"assistant"', '"queue_position":1', '"queue_position":2', '"queue_position":3'):
            assert expected in first_line(path, app)
        for url in (path, "/api/chat"):
            r = s.post(url, json={**body, "stream": False}, headers=app)
            assert r.status_code == 503 and "your other requests" in r.json()["detail"]
            assert 1 <= int(r.headers["retry-after"]) <= 60
        assert '"queue_position":1' in first_line("/app/v1/chat/completions")
    finally:
        for stream in reversed(streams):
            stream.__exit__(None, None, None)
