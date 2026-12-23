"""An update that doesn't change the model keeps it loaded: the new server takes the running engines over (Windows PC)."""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from conftest import FAKE_ENGINE, IS_WIN
from llmserver import backends, handover, takeover
from test_handover import hold, release

WINDOWS_ONLY = pytest.mark.skipif(not IS_WIN, reason="engines are only passed on in Windows PC mode")


@pytest.fixture
def live(make_server, tmp_path):
    """live(...) starts the server again and again with the same settings, folders and port, as updates do."""
    for name in ("m.gguf", "e.gguf"):
        (tmp_path / name).write_bytes(b"GGUF" + bytes(20))
    port = []

    def start(*more):
        s = make_server("--llama-server", FAKE_ENGINE, "--model", str(tmp_path / "m.gguf"),
                        "--embed-model", str(tmp_path / "e.gguf"), *more, name="live", port=port[0] if port else None)
        port[:] = [s.port]
        end = time.time() + 30
        while now(s)["embeddings"] != "ok":
            assert time.time() < end
            time.sleep(0.1)
        return s
    return start


def now(server):
    return server.get("/health").json()


def running(pid):
    return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout


def ends(pid):
    end = time.time() + 15
    while running(pid):
        assert time.time() < end, "the engine was left behind"
        time.sleep(0.2)


def engines(server):
    return json.loads((server.dir / "logs/handover.json").read_text())["engines"]


@WINDOWS_ONLY
def test_the_model_stays_loaded_during_updates(live):
    s = live()
    pid = now(s)["engine_pid"]
    for _ in range(2):      # an engine that was taken over can be passed on again
        assert hold(s)
        both = engines(s)
        assert len(both) == 2 and pid in both
        s.stop()
        assert running(pid)
        s = live()
        release(s)
        assert now(s)["engine_pid"] == pid and all(map(running, both))
        assert s.chat().status_code == 200
        assert s.post("/v1/embeddings", json={"input": "hi"}).status_code == 200
    s.proc.kill()           # they belong to the new server now: gone with it, however it ends
    for p in both:
        ends(p)


@WINDOWS_ONLY
@pytest.mark.parametrize("change", ["setting", "file"])
def test_a_changed_model_is_loaded_again(live, tmp_path, change):
    s = live()
    assert hold(s)
    both = engines(s)
    s.stop()
    if change == "file":
        (tmp_path / "m.gguf").write_bytes(b"GGUF" + bytes(30))
    s = live(*(["--ctx", "4096"] if change == "setting" else []))
    release(s)
    new = now(s)["engine_pid"]
    assert new not in both and s.chat().status_code == 200
    ends(both[0])
    assert running(both[1])     # the embedding model didn't change


@WINDOWS_ONLY
def test_no_engine_is_left_when_the_update_stops_half_way(live):
    s = live()
    installer = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert hold(s, installer.pid)
        both = engines(s)
        s.stop()
        assert all(map(running, both))
    finally:
        installer.communicate(b"\n")
    for pid in both:
        ends(pid)


@WINDOWS_ONLY
def test_the_old_server_keeps_its_engines_if_the_installer_is_closed(live):
    s = live()
    pid = now(s)["engine_pid"]
    assert hold(s)
    release(s)
    assert httpx.get(s.url + "/health", timeout=20).json()["engine_pid"] == pid and s.chat().status_code == 200
    s.stop()
    ends(pid)


@WINDOWS_ONLY
def test_an_engine_that_died_meanwhile_is_started_again(live):
    s = live()
    assert hold(s)
    both = engines(s)
    s.stop()
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(both[0])], capture_output=True)
    s = live()
    release(s)
    assert now(s)["engine_pid"] not in both and s.chat().status_code == 200


@WINDOWS_ONLY
def test_only_engines_windows_would_end_are_passed_on(monkeypatch):
    engine = backends.LlamaServerBackend.__new__(backends.LlamaServerBackend)
    engine.proc = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    engine.wish = {"model": "m"}
    engine.draft_window = None
    monkeypatch.setattr(backends, "_JOB", backends._windows_job())
    try:
        assert takeover.offer(os.getpid(), SimpleNamespace(backend=engine), None) == {}
        backends._tie_to_this_process(engine.proc)
        assert len(takeover.offer(os.getpid(), SimpleNamespace(backend=engine), None)["engines"]) == 1
    finally:
        engine.proc.communicate(b"\n")


def test_what_counts_as_the_same_engine(tmp_path, monkeypatch):
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    args = SimpleNamespace(model=str(model), llama_server="x", mmproj="", gpu_layers=-1, ctx=16384, kv_cache="q8_0",
                           parallel=2, llama_args="")
    engine = json.loads(json.dumps({"recipe": takeover.recipe(), "wish": takeover.wish("chat", args), "state":
                                    {"ctx": 16384, "kv_cache": "q8_0", "draft": {"use": False}}}))
    assert takeover.difference("chat", args, engine) == ""
    args.mmproj = None      # the same as none
    assert takeover.difference("chat", args, engine) == ""
    args.parallel = 1
    assert "parallel" in takeover.difference("chat", args, engine)
    args.parallel = 2
    engine["state"]["ctx"] = 8192
    assert "less than" in takeover.difference("chat", args, engine)
    engine["state"]["ctx"] = 16384
    os.utime(model, (1, 1))
    assert "model" in takeover.difference("chat", args, engine)
    monkeypatch.setattr(takeover, "recipe", lambda: "newer")
    assert "new version" in takeover.difference("chat", args, engine)


def test_nothing_to_take_over(tmp_path):
    assert takeover.take(SimpleNamespace(log_dir=str(tmp_path))) == {}
    handover.write(str(tmp_path), {"address": "nowhere", "key": "00", "held": True, "engines": [1]})    # left by a crash
    assert takeover.take(SimpleNamespace(log_dir=str(tmp_path))) == {}
