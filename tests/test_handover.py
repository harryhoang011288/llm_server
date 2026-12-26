"""An update keeps the port open: requests wait for the new server and its model instead of failing."""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest

from conftest import FAKE_ENGINE, ROOT, free_port
from llmserver import handover
from tools import check_continuity


def test_install_traffic_check_counts_partial_200_as_failure():
    class Response(list):
        status = 200

    text = b'data: {"choices":[{"delta":{"content":"began"}}]}'
    error = b'data: {"error":{"message":"Server shutting down"}}'
    finish = b'data: {"choices":[{"finish_reason":"stop"}]}'
    done = b'data: [DONE]'
    for chunks in ([text, error, done], [text, done], [text, finish], [finish, done], [text, finish, done, done]):
        with pytest.raises(ValueError):
            check_continuity.completion(Response(chunks), True)
    assert check_continuity.completion(Response([text, finish, done]), True)


def test_install_traffic_check_does_not_hide_installer_failure(make_server):
    s = make_server("--model", "echo")
    report = s.dir / "continuity.json"
    assert check_continuity.run([sys.executable, "-c", "raise SystemExit(2)"], s.port, None, 12, report) == 2
    data = json.loads(report.read_text())
    rows = data["requests"]
    assert data["counts"] == {"complete": len(rows)} and len(rows) >= 5
    assert len({row["request_id"] for row in rows}) == len(rows)
    assert all(row["attempts"] == 1 and row["seconds"] >= row["local_seconds"] for row in rows)


def test_continuity_reports_refused_and_stalled_replies_separately():
    import io

    refused = io.BytesIO(b'{"error":{"code":"queue_full"}}')
    refused.status = 503
    with pytest.raises(check_continuity.FailedReply, match="queue_full"):
        check_continuity.completion(refused, False)
    stalled = io.BytesIO(b'data: {"error":{"message":"Timed out waiting for next token"}}\n')
    stalled.status = 200
    with pytest.raises(check_continuity.FailedReply, match="engine_timeout"):
        check_continuity.completion(stalled, True)


def hold(server, installer=None):
    """What the installers run before they stop the server. True once the port is held."""
    r = subprocess.run([sys.executable, "-I", str(ROOT / "llmserver/handover.py"), "hold", str(server.dir / "logs"),
                        str(installer or os.getpid())], capture_output=True, text=True, timeout=90)
    assert r.returncode in (0, 1) and not r.stderr, r.stderr
    return r.returncode == 0


def release(server):
    handover.release(str(server.dir / "logs"))
    end = time.time() + 5
    while (server.dir / "logs/handover.json").exists():
        assert time.time() < end, "the helper is still there"
        time.sleep(0.05)


class Visitors:
    """Apps that keep sending requests, half of them on connections they reuse."""

    def __init__(self, server, n=6):
        self.answered, self.failed, self.done = 0, [], threading.Event()
        self.url = server.url + "/v1/chat/completions"
        self.threads = [threading.Thread(target=self.run, args=(i % 2,)) for i in range(n)]

    def run(self, reuse):
        with httpx.Client(timeout=60) as client:
            while not self.done.is_set():
                try:
                    r = (client if reuse else httpx).post(self.url, timeout=60, json={
                        "messages": [{"role": "user", "content": "hi"}]})
                    if r.status_code == 200:
                        self.answered += 1
                    else:
                        self.failed.append(r.text)
                except httpx.HTTPError as e:
                    self.failed.append(repr(e))
                time.sleep(0.05)

    def __enter__(self):
        for t in self.threads:
            t.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        for t in self.threads:
            t.join(70)


def test_short_replies_do_not_wait(make_server):
    """The end of every reply on an open connection waited 40 ms: the system held it back until the visitor's
    computer had confirmed the start (TCP_NODELAY was missing on the connections the Door accepts)."""
    s = make_server("--model", "echo")
    times = []
    for _ in range(21):
        start = time.perf_counter()
        s.get("/health").raise_for_status()
        times.append(time.perf_counter() - start)
    assert sorted(times)[10] < 0.03, times


def test_defer_when_a_rollback_would_exceed_the_client_timeout(monkeypatch):
    monkeypatch.setenv("LLM_UPDATE_CLIENT_TIMEOUT", "42")
    monkeypatch.setenv("LLM_UPDATE_START_SECONDS", "20")
    with pytest.raises(ValueError, match="Insufficient"):
        handover.timing()
    monkeypatch.setenv("LLM_UPDATE_CLIENT_TIMEOUT", "46")
    assert handover.timing() == (4, 46, 20)


def test_no_request_fails_while_servers_are_replaced(make_server):
    s = make_server("--model", "echo", name="live")
    with Visitors(s) as visitors:
        for _ in range(2):
            time.sleep(1)
            assert hold(s)
            s.stop()
            before = visitors.answered
            time.sleep(1)
            assert visitors.answered == before      # nobody serves, nobody is refused
            s = make_server("--model", "echo", name="live", port=s.port)
            release(s)
            time.sleep(1)
            assert visitors.answered > before
    assert not visitors.failed, visitors.failed[:3]


def test_a_visitor_who_just_connected_is_answered(make_server):
    """The request of a connection from the moment before the switch was still on its way when the server closed it."""
    s = make_server("--model", "echo", name="live")
    body = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode()
    request = b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body
    silent = socket.create_connection(("127.0.0.1", s.port), timeout=20)        # such as one that a browser opens in advance
    visitors, held = [], []
    installer = threading.Thread(target=lambda: held.append(hold(s)))
    installer.start()
    while not handover.read(str(s.dir / "logs")).get("held"):
        visitors.append(socket.create_connection(("127.0.0.1", s.port), timeout=20))
        time.sleep(0.02)
    taken = time.time()
    for visitor in visitors[-10:]:
        visitor.sendall(request)
    installer.join(30)
    assert held == [True] and time.time() - taken < 6
    s.stop()
    new = make_server("--model", "echo", name="live", port=s.port)
    release(new)
    answers = [visitor.recv(65536) for visitor in visitors[-10:]]
    assert all(answer.startswith(b"HTTP/1.1 200") for answer in answers), answers
    for visitor in (silent, *visitors):
        visitor.close()


def test_an_update_that_goes_back_keeps_the_port_too(make_server):
    old = make_server("--model", "echo", name="live")
    assert hold(old)
    old.stop()
    make_server("--model", "echo", name="live", port=old.port).stop()   # the new version doesn't work out
    with socket.create_connection(("127.0.0.1", old.port), timeout=5):
        pass
    back = make_server("--model", "echo", name="live", port=old.port)
    release(back)
    assert back.chat().status_code == 200


def test_the_server_goes_on_if_the_installer_is_closed(make_server):
    s = make_server("--model", "echo")
    installer = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert hold(s, installer.pid)
        with pytest.raises(httpx.TimeoutException):
            httpx.get(s.url + "/health", timeout=1)
    finally:
        installer.communicate(b"\n")
    assert httpx.get(s.url + "/health", timeout=20).status_code == 200
    assert "connection" not in httpx.get(s.url + "/health").headers
    assert hold(s)      # and the next update works
    release(s)
    assert s.chat().status_code == 200


def test_a_changed_port_frees_the_old_one(make_server):
    s = make_server("--model", "echo", name="live")
    assert hold(s)
    s.stop()
    new = make_server("--model", "echo", name="live", port=free_port())
    assert new.chat().status_code == 200
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", s.port), timeout=3).close()


def test_without_a_server_the_installer_goes_on(tmp_path):
    (tmp_path / "logs").mkdir()
    r = subprocess.run([sys.executable, str(ROOT / "llmserver/handover.py"), "hold", str(tmp_path / "logs"), str(os.getpid())],
                       timeout=30)
    assert r.returncode == 1 and not (tmp_path / "logs/handover.json").exists()
    (tmp_path / "logs/handover.json").write_text(json.dumps(
        {"address": "nowhere", "key": "00", "pid": 1, "name": "x", "held": True}))      # left by a crash
    assert handover.take(str(tmp_path / "logs"), "127.0.0.1", [free_port()]) is None


@pytest.mark.parametrize("service", [False, True])
def test_busy_upgrade_defers_and_resumes_without_stopping(make_server, monkeypatch, service):
    from concurrent.futures import ThreadPoolExecutor
    from tools.rollback import stopped
    proxy = free_port()
    extra = ["--proxy-port", proxy] if service else []
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1, *extra)
    logs = s.dir / "logs"
    monkeypatch.setenv("LLM_UPDATE_DRAIN_SECONDS", "0.25")

    def ask(prompt, stream=False):
        return httpx.post(s.url + "/v1/chat/completions", timeout=20,
                          json={"messages": [{"role": "user", "content": prompt}], "stream": stream})

    def until(field):
        end = time.time() + 5
        while not s.get("/health").json()[field]:
            assert time.time() < end
            time.sleep(0.05)

    with ThreadPoolExecutor(2) as pool:
        active = pool.submit(ask, "pause:3", True)
        until("active")
        queued = pool.submit(ask, "repeat:second")
        until("waiting")
        assert not handover.hold(str(logs), os.getpid(), service=service)
        assert not stopped(s.port, logs)
        assert s.get("/health").json()["engine_pid"] == s.health["engine_pid"]
        reply = active.result()
        assert reply.status_code == 200 and "started," in reply.text and "finished" in reply.text
        assert "[DONE]" in reply.text and '"error"' not in reply.text
        assert queued.result().json()["choices"][0]["message"]["content"].strip() == "second"
    assert handover.hold(str(logs), os.getpid(), service=service)
    release(s)
    assert s.chat().status_code == 200


def test_apps_wait_for_a_loading_model(make_server, tmp_path):
    gate = tmp_path / "loading"
    gate.touch()
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"FAKE_LOADING_WHILE": str(gate)},
                    wait_status=("loading",))
    # The chat page gets an answer at once: it shows "Loading the model" and sends again.
    r = s.post("/app/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503 and "loading" in r.text
    replies = []
    asked = [threading.Thread(target=lambda c=call: replies.append(c().status_code)) for call in (
        s.chat, lambda: s.post("/api/chat", json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": False}))]
    for t in asked:
        t.start()
    time.sleep(1.5)
    assert not replies
    gate.unlink()
    for t in asked:
        t.join(60)
    assert replies == [200, 200]
