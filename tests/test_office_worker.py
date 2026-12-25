"""Exercise real private listeners with isolated test accounts and files."""
import asyncio
import os
import re
import select
import signal
import socket
import time

import httpx

from conftest import FAKE_ENGINE
from test_office_chat import CHAT, done
from test_office_mcp import call, connect, operation, upload


def status(server):
    """Once the worker has started or failed to: the server doesn't wait for it."""
    deadline = time.monotonic() + 30
    while True:
        worker = server.get("/health").raise_for_status().json()["mcp_worker"]
        if worker["status"] != "starting" or time.monotonic() > deadline:
            return worker
        time.sleep(0.1)


def test_server_answers_before_the_worker_and_early_calls_wait(monkeypatch, tmp_path):
    import threading
    from llmserver import office_worker

    release = threading.Event()

    def slow_start(self):
        release.wait(10)
        self._target = (1, "token")
        self._first.set()
        self._stop.wait(10)

    monkeypatch.setattr(office_worker.OfficeWorker, "_run_once", slow_start)
    monkeypatch.setattr(office_worker.OfficeWorker, "_request", lambda *_: ({"success": True, "data": {}}, b""))
    worker = office_worker.OfficeWorker(0, None)
    began = time.monotonic()
    worker.start()
    assert time.monotonic() - began < 1 and worker.snapshot()["status"] == "starting"
    threading.Timer(0.5, release.set).start()

    class Account:
        user = "me"
    try:
        assert worker.call("file_list", {}, Account())["success"]  # waited instead of failing
        assert time.monotonic() - began >= 0.5 and worker.snapshot()["status"] == "ok"
    finally:
        worker.close()


def test_steps_do_not_wait(tmp_path):
    """Every step on an open connection took 40 ms longer: the system held back the end of the answer until its
    start was confirmed (TCP_NODELAY was missing on the connections the worker accepts)."""
    from llmserver.office_worker import OfficeWorker
    from llmserver.tool_files import FileStore
    from office_tools._mcp_files import Store

    store = Store(FileStore(str(tmp_path), 7), "me")
    worker = OfficeWorker(0, store.files)
    worker.start()
    times = []
    try:
        for _ in range(21):
            start = time.perf_counter()
            assert worker.call("file_list", {}, store)["success"]
            times.append(time.perf_counter() - start)
    finally:
        worker.close()
    assert worker.snapshot()["reused"] == 20 and sorted(times)[10] < 0.03, times


def test_graceful_stop_releases_worker_port(make_server):
    server = make_server("--model", "echo")
    worker = status(server)
    assert worker["status"] == "ok"
    if os.name == "nt":
        # Exercise the desktop supervisor's stop path without also sending
        # CTRL_BREAK to the child, which can mask pipe closure errors.
        pid = re.search(r"Started server process \[(\d+)\]", server.log())[1]
        (server.dir / "logs" / f"stop-{pid}.request").touch()
    else:
        server.proc.terminate()
    server.proc.wait(15)
    assert "Traceback" not in server.log()
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(("127.0.0.1", worker["port"])) != 0


def test_only_gateway_can_execute_and_both_routes_use_worker(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    worker = status(server)
    assert worker["status"] == "ok" and worker["port"] != server.port
    assert worker["pid"] and worker["pid"] != server.proc.pid
    with httpx.Client(base_url=f"http://127.0.0.1:{worker['port']}", trust_env=False) as private:
        assert private.post("/mcp").status_code == 404
        assert private.post("/execute", json={}).status_code == 403
        assert private.post("/execute", headers={"Authorization": "Bearer fake"}).status_code == 403
        assert private.post("/execute", headers={"Origin": "https://foreign.example"}).status_code == 403
    assert status(server)["completed"] == 0
    fid = upload(server, "Memo.txt", b"Only my file.")

    async def run():
        async with connect(server) as session:
            assert (await call(session, "file_info", file_id=fid))["name"] == "Memo.txt"
    asyncio.run(run())
    assert status(server)["completed"] == 1
    _, events = server.stream("List my saved files tool:find_files {}", **CHAT)
    assert [operation(e) for e in done(events)] == ["file_list"]
    stats = status(server)
    assert stats["completed"] == 2 and stats["reused"] >= 1
    assert stats["timings"]["worker_execution"]["count"] == 2


def test_occupied_port_fails_closed_without_disabling_chat(make_server):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        server = make_server("--model", "echo", "--mcp-worker-port", occupied.getsockname()[1])
        assert status(server)["status"] == "unavailable"
        assert server.chat("healthy").status_code == 200

        async def run():
            async with connect(server) as session:
                await call(session, "word_create", "WORKER_UNAVAILABLE", title="Test", content="No write")
        asyncio.run(run())
        assert not server.get("/api/files").json()["files"]
        assert not select.select([occupied], [], [], 0.1)[0]


def test_worker_crash_recovery_preserves_files_and_gateway(make_server):
    server = make_server("--model", "echo")
    fid = upload(server, "Before.txt", b"survives")

    async def run():
        async with connect(server) as session:
            assert (await call(session, "file_read_text", file_id=fid))["text"] == "survives"
    asyncio.run(run())
    before = status(server)
    assert before["status"] == "ok" and before["pid"] != server.proc.pid
    os.kill(before["pid"], signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        after = status(server)
        if after["status"] == "ok" and after["pid"] != before["pid"]:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(after)
    assert after["restarts"] == 1 and after["port"] == before["port"]
    assert server.proc.poll() is None

    asyncio.run(run())
    assert status(server)["completed"] == 2

def test_checkpoint_expiry_and_reuse(tmp_path):
    import pytest
    from llmserver.plan_store import PlanStore
    from llmserver.tool_contract import ToolProtocolError

    plans = PlanStore(str(tmp_path / "stats.db"))
    try:
        plans.save("a", "owner", {"ok": True})
        with plans.connection() as db:
            assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
            db.execute("UPDATE plans SET ts=0")
        with pytest.raises(ToolProtocolError):
            plans.read("a", "owner")
        with plans.connection() as again:
            assert again is db
    finally:
        plans.close()


def test_table_cache_checks_ownership_and_copies_rows(tmp_path):
    import pytest
    from office_tools._mcp_files import Store
    from office_tools._mcp_tables import table
    from llmserver.tool_files import FileStore
    from llmserver.office_mcp import OfficeError

    files = FileStore(str(tmp_path))
    owner = Store(files, "owner")
    other = Store(files, "other")
    owner.cache_tables = other.cache_tables = True
    fid = files.save("owner", "data.csv", b"Col\nrow")["id"]
    table(owner, fid)[1][0][0] = "changed"
    assert table(owner, fid)[1] == [["row"]]
    with pytest.raises(OfficeError):
        table(other, fid)
    files.delete("owner", fid)
    with pytest.raises(OfficeError):
        table(owner, fid)


def test_correct_translation_once_before_write():
    from threading import Event
    from llmserver.office_workflows import translate_segments

    class Translator:
        replies = iter(["Jour 3", "Jour 2"])

        def stream(self, *args, **kwargs):
            yield next(self.replies)

    args = {"language": "French"}
    list(translate_segments(["Day 2"], args, Translator(), Event(), {}, lambda _: None))
    assert args["translations"] == ["Jour 2"]
