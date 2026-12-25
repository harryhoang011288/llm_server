"""Many chats that search, read files or use Office tools at once wait for their turn instead of failing."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading
import time

import httpx
import pytest

from llmserver import office_worker, workers
from llmserver.admission import Ticket
from llmserver.generation import Generation
from llmserver.office_worker import OfficePool
from llmserver.scheduler import Scheduler
from llmserver.tool_registry import ToolRegistry
from llmserver.tools import Tool, ToolContext
from llmserver.workers import apart


class Searcher:
    """A model that searches the web once and then answers with what it was told."""
    name, ctx = "searcher", 65536

    def stream(self, messages, cancel, tools=None, **_):
        if messages[-1]["role"] == "tool":
            yield str(messages[-1]["content"])
        elif tools:
            yield {"tool_calls": [{"id": "c", "type": "function",
                                   "function": {"name": "web_search", "arguments": '{"query": "news today"}'}}]}
        yield {"finish_reason": "stop"}


async def ignore(*_):
    pass


def generation(sched, owner, **opts):
    return Generation(sched, [dict(role="user", content="What is in the news today?")], dict(max_tokens=100, **opts),
                      owner, "interactive", ignore)


def idle(sched):
    return not (sched.active or sched.waiting or sched.parked or sched.occupied or sched._seated)


def test_twelve_searches_at_once_all_get_an_answer(monkeypatch):
    most = 0

    def search(queries):
        nonlocal most
        most = max(most, workers.snapshot()["lookup"]["active"])
        time.sleep(.05)
        return [dict(title="News", url="https://example.org/a", snippet="Rain today", text="Rain today")]

    monkeypatch.setattr("llmserver.tool_loop.web_search", search)

    async def run():
        sched = Scheduler(Searcher(), 64, 4)
        answers = await asyncio.gather(*(generation(sched, str(i), web=True).collect() for i in range(12)))
        assert all("Rain today" in a.text for a in answers)
        assert idle(sched)
    asyncio.run(run())
    assert most == workers._LIMITS["lookup"]
    assert workers.snapshot()["lookup"]["active"] == workers.snapshot()["lookup"]["waiting"] == 0


def test_a_stopped_chat_does_not_wait_for_its_search(monkeypatch):
    entered, release, ended = threading.Event(), threading.Event(), threading.Event()

    def search(queries):
        entered.set()
        release.wait(10)
        ended.set()
        return []

    monkeypatch.setattr("llmserver.tool_loop.web_search", search)

    async def run():
        sched = Scheduler(Searcher(), 4, 1)
        task = asyncio.create_task(generation(sched, "a", web=True).collect())
        assert await asyncio.to_thread(entered.wait, 3)
        began = time.monotonic()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert time.monotonic() - began < 1 and not ended.is_set() and idle(sched)
        assert workers.snapshot()["lookup"]["active"] == 1  # the search itself still counts
        release.set()
        assert await asyncio.to_thread(ended.wait, 3)
    try:
        asyncio.run(run())
    finally:
        release.set()


def test_the_engine_connection_ends_before_the_next_reply_starts():
    order = []

    class Engine:
        ctx = 4096

        def stream(self, messages, cancel, **_):
            try:
                order.append("start")
                while True:
                    yield "word"
                    time.sleep(.01)
            finally:
                time.sleep(.1)
                order.append("closed")

    async def run():
        sched = Scheduler(Engine(), 4, 1)
        for _ in range(2):
            stream = sched.stream([])
            await anext(stream)
            await stream.aclose()
        assert order == ["start", "closed"] * 2 and idle(sched)
    asyncio.run(run())


def test_chats_in_a_long_step_leave_the_model_to_others():
    release = threading.Event()

    class Step:
        def stream(self, *_):
            yield "working"
            release.wait(10)

    class Plain:
        name, ctx = "plain", 4096

        def stream(self, messages, cancel, **_):
            yield "answer"

    async def run():
        sched = Scheduler(Plain(), 64, 2)
        busy = [asyncio.create_task(generation(sched, str(i), office=Step()).collect()) for i in range(12)]
        while sched.active < 12:
            await asyncio.sleep(.01)
        assert (await asyncio.wait_for(generation(sched, "person").collect(), 2)).text == "answer"
        release.set()
        await asyncio.gather(*busy)
        assert idle(sched)
    try:
        asyncio.run(run())
    finally:
        release.set()


def test_one_app_cannot_take_all_seats():
    async def run():
        sched, end = Scheduler(SimpleNamespace(ctx=None), 64, 2), asyncio.Event()

        async def sit(owner):
            async with sched.slot(ticket=Ticket(owner, prepare=True)):
                await end.wait()

        tasks = [asyncio.create_task(sit("app")) for _ in range(30)]
        await asyncio.sleep(.05)
        assert sched.active == sched.seats // 2 + 1 and sched.waiting == 30 - sched.active
        tasks += [asyncio.create_task(sit(f"person {i}")) for i in range(4)]
        await asyncio.sleep(.05)
        assert sum(sched._seated[f"person {i}"] for i in range(4)) == 4
        end.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 3)
        assert idle(sched)
    asyncio.run(run())


def test_apart_waits_times_out_and_reports_errors():
    release = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        with workers.capacity("plugin"), workers.capacity("plugin"):
            waiting = pool.submit(apart, "plugin", threading.Event(), lambda x: x + 1, 1)
            time.sleep(.1)
            assert not waiting.done()
        assert waiting.result(2) == 2
    with pytest.raises(TimeoutError, match="0.1 s"):
        apart("plugin", None, release.wait, 5, timeout=.1)
    with pytest.raises(ZeroDivisionError):
        apart("plugin", None, lambda: 1 / 0)
    release.set()
    deadline = time.monotonic() + 3
    while workers.snapshot()["plugin"]["active"]:
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_built_in_tool_waits_and_stops():
    release, stop = threading.Event(), threading.Event()
    slow = Tool("slow", "Takes long", {"type": "object", "properties": {}}, lambda args, ctx: release.wait(5) and "done", "built-in")
    ctx = ToolContext({"id": "me"})
    with ThreadPoolExecutor(6) as pool:
        jobs = [pool.submit(ToolRegistry.run, slow, {}, ctx) for _ in range(6)]
        time.sleep(.1)
        assert workers.snapshot()["builtin"]["active"] == 4
        stop.set()
        with pytest.raises(workers.Cancelled):
            ToolRegistry.run(slow, {}, ctx, stop)
        release.set()
        assert [job.result(3) for job in jobs] == ["done"] * 6


def test_twelve_uploads_at_once(make_server):
    server = make_server("--model", "echo")

    async def run():
        async with httpx.AsyncClient(base_url=server.url, timeout=90) as client:
            return await asyncio.gather(*(client.post("/v1/files/extract", files={"file": (f"{i}.txt", f"Note {i}".encode())})
                                          for i in range(12)))
    replies = asyncio.run(run())
    assert [r.status_code for r in replies] == [200] * 12
    assert [r.json()["text"] for r in replies] == [f"Note {i}" for i in range(12)]


def pool_of(monkeypatch, count):
    """Office workers without processes: a job lasts until `release` is set."""
    release, ran = threading.Event(), []

    def once(self):
        self._target = (self.port, "token")
        self._first.set()
        self._stop.wait(20)
        self._target = None

    def request(self, body, target, op):
        ran.append((self.port, op))
        release.wait(5)
        return {"success": True, "data": {}}, b""

    monkeypatch.setattr(office_worker.OfficeWorker, "_run_once", once)
    monkeypatch.setattr(office_worker.OfficeWorker, "_request", request)
    pool = OfficePool(1, None, count)
    for i, worker in enumerate(pool.workers):
        worker.port = i + 1
    return pool, release, ran


def wait_until(check):
    deadline = time.monotonic() + 5
    while not check():
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_office_jobs_at_once_go_to_different_processes(monkeypatch):
    office, release, ran = pool_of(monkeypatch, 3)
    office.start()
    account = SimpleNamespace(user="me")
    try:
        wait_until(lambda: office.snapshot()["processes"] == 3)
        assert office.snapshot()["limit"] == 3
        with ThreadPoolExecutor(8) as threads:
            jobs = [threads.submit(office.call, "pdf_ocr", {}, account) for _ in range(2)]
            wait_until(lambda: ran == [(1, "pdf_ocr")])
            for n in (2, 3):
                jobs.append(threads.submit(office.call, "file_list", {}, account))
                wait_until(lambda n=n: len(ran) == n)
            assert sorted(ran) == [(1, "pdf_ocr"), (2, "file_list"), (3, "file_list")]  # the second scan waits
            stopped = SimpleNamespace(user="me", cancel=threading.Event())
            waiting = threads.submit(office.call, "file_list", {}, stopped)
            time.sleep(.1)
            stopped.cancel.set()
            with pytest.raises(office_worker.OfficeError, match="Stopped"):
                waiting.result(3)
            release.set()
            assert all(job.result(5)["success"] for job in jobs)
        snapshot = office.snapshot()
        assert snapshot["completed"] == 4 and not snapshot["active"] and not snapshot["ocr_active"]
    finally:
        release.set()
        office.close()


def test_no_other_office_process_without_the_first(monkeypatch):
    office, _, _ = pool_of(monkeypatch, 2)

    def fail(self):
        self._first.set()
        raise OSError("port in use")
    monkeypatch.setattr(office_worker.OfficeWorker, "_run_once", fail)
    office.start()
    office._helper.join(3)
    assert office.snapshot()["status"] == "unavailable" and not office.workers[1]._thread.is_alive()
    with pytest.raises(office_worker.OfficeError, match="unavailable"):
        office.call("file_list", {}, SimpleNamespace(user="me"))
    office.close()
