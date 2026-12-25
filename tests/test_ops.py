"""Watchdog (engine + supervisor), tray logic, engine updater, installer/scripts checks."""
import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import FAKE_ENGINE, IS_WIN, ROOT, SERVER, free_port, wait_http

FAST = {"LLM_WATCHDOG_INTERVAL": "0.5", "LLM_WATCHDOG_MISSES": "2", "LLM_WATCHDOG_BACKOFF": "0.3"}


def pid_alive(pid: int) -> bool:
    if IS_WIN:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_for(fn, timeout=30, step=0.2):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    raise TimeoutError


# ---------------------------------------------------------------- engine watchdog

def crash(server) -> int:
    """Ends the engine's process as a crash does, and returns its number."""
    pid = server.get("/health").json()["engine_pid"]
    os.kill(pid, signal.SIGTERM)
    wait_for(lambda: server.get("/health").json()["status"] == "loading", step=0.05)
    return pid


@pytest.mark.parametrize("slow_exit", ["", "1"], ids=["quick exit", "slow exit"])
def test_chats_wait_while_a_crashed_engine_restarts(make_server, slow_exit):
    """The reply an engine crash cuts off is HTTP 500 with the error, on Ollama's /api/chat (as Ollama itself
    answers) as on /v1/chat/completions. New chats and one that was in the queue wait for the next engine,
    also in the moment when the engine no longer listens but its process hasn't ended yet."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", 1,
                    env={"LLM_WATCHDOG_BACKOFF": "1", "FAKE_SLOW_EXIT": slow_exit})

    def ollama(text):
        return s.post("/api/chat", json={"stream": False, "messages": [{"role": "user", "content": text}]})
    for running, other in ((ollama, s.chat), (s.chat, ollama)):
        before = len(s.engine_requests())
        with ThreadPoolExecutor() as pool:
            cut_off = pool.submit(running, "stall before headers")
            wait_for(lambda: len(s.engine_requests()) > before)
            queued = pool.submit(other, "in the queue")
            wait_for(lambda: s.get("/health").json()["waiting"])
            crash(s)
            new = pool.submit(running, "after the crash")
            # The chat page isn't kept waiting: it shows that the model is loading and sends again.
            page = s.post("/app/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
            assert page.status_code == 503 and "loading" in page.text
            assert cut_off.result().status_code == 500 and cut_off.result().json()["error"]
            assert [queued.result().status_code, new.result().status_code] == [200, 200]
    assert s.get("/health").json()["watchdog"]["restarts"] == 2


def test_a_change_does_not_wait_for_a_crashed_engines_restart(make_server, tmp_path):
    for name in ("a.gguf", "b.gguf"):
        (tmp_path / name).write_bytes(b"GGUF")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", tmp_path / "a.gguf", env={"LLM_WATCHDOG_BACKOFF": "600"})
    for path, body in (("/api/settings", {"parallel": 1}), ("/api/models/activate", {"path": "b.gguf"})):
        pid = crash(s)
        assert s.post(path, json=body).status_code == 200
        assert wait_http(s.url + "/health")["engine_pid"] != pid
    assert s.get("/health").json()["model"] == "b.gguf"


def test_engine_crash_is_restarted_and_crash_loop_gives_up(make_server, tmp_path):
    crash = tmp_path / "crash"
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={**FAST, "FAKE_CRASH_FILE": str(crash)})
    pid = s.get("/health").json()["engine_pid"]
    os.kill(pid, signal.SIGTERM)
    h = wait_for(lambda: (lambda j: j if j["status"] == "ok" and j["engine_pid"] != pid else None)(s.get("/health").json()))
    assert h["watchdog"]["restarts"] == 1 and "exited unexpectedly" in h["watchdog"]["last"]["reason"]
    assert "Hello" in s.chat("still there?").json()["choices"][0]["message"]["content"]
    crash.write_text("x")                               # every restart now fails
    os.kill(h["engine_pid"], signal.SIGTERM)
    h = wait_for(lambda: (lambda j: j if j["watchdog"]["gave_up"] else None)(s.get("/health").json()))
    assert h["status"] == "error" and "watchdog stopped after 5 restarts" in h["error"]
    crash.unlink()
    assert s.post("/api/settings", json={"parallel": 1}).status_code == 200   # deliberate change = fresh start
    assert not wait_http(s.url + "/health")["watchdog"]["gave_up"]


@pytest.mark.slow
@pytest.mark.skipif(IS_WIN, reason="freezing a process (SIGSTOP) is POSIX-only")
def test_frozen_engine_is_replaced(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env=FAST)
    pid = s.get("/health").json()["engine_pid"]
    os.kill(pid, signal.SIGSTOP)
    h = wait_for(lambda: (lambda j: j if j["status"] == "ok" and j["engine_pid"] != pid else None)(s.get("/health").json()),
                 timeout=60, step=1)
    assert h["watchdog"]["last"]["reason"] == "the engine stopped responding"
    assert not pid_alive(pid)


def test_engine_that_stops_writing_is_replaced(make_server):
    """Its web part still answers /health, so only the chats show it."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--first-token-timeout", 3, env=FAST)
    pid = s.get("/health").json()["engine_pid"]
    with ThreadPoolExecutor() as pool:
        cut_off = pool.submit(s.chat, "stop writing")
        h = wait_for(lambda: (lambda j: j if j["status"] == "ok" and j["engine_pid"] != pid else None)(s.get("/health").json()))
        assert h["watchdog"]["restarts"] == 1 and h["watchdog"]["last"]["reason"] == "the engine stopped writing"
        assert cut_off.result().status_code == 504
    assert not pid_alive(pid) and "Hello" in s.chat("again").text
    assert (s.dir / "logs" / "llama-server.log.1").exists()     # what the first engine said


def test_slow_engine_is_not_replaced(make_server):
    """A long prompt: no text in time, but the engine works on it."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--first-token-timeout", 3, env=FAST)
    pid = s.get("/health").json()["engine_pid"]
    assert "timed out" in s.chat("stall before token").text
    time.sleep(2)
    h = s.get("/health").json()
    assert h["engine_pid"] == pid and not h["watchdog"]["restarts"]


def test_stuck_engine_check(monkeypatch):
    import httpx
    from types import SimpleNamespace as Obj
    from llmserver import backends
    clock, answer = [100.0], [None]

    def get(url, timeout):
        if answer[0] is None:
            raise httpx.ReadTimeout("no answer")
        return Obj(status_code=answer[0][0], json=lambda: answer[0][1])

    monkeypatch.setattr(backends.time, "monotonic", lambda: clock[0])
    engine = backends.LlamaServerBackend.__new__(backends.LlamaServerBackend)
    vars(engine).update(base="", client=Obj(get=get), first_token_timeout=60)

    def looks(*replies):
        """What stuck() says at each check, ten seconds apart."""
        said = []
        for answer[0] in replies:
            clock[0] += 10
            said.append(engine.stuck())
        return said

    reading = lambda n: (200, [{"is_processing": False}, {"is_processing": True, "n_prompt_tokens_processed": n}])
    idle = (200, [{"is_processing": False}])
    assert looks(*[None] * 9) == [False] * 9                    # no chat waits
    engine.asked = 100.0
    assert looks(*[reading(0)] * 7) == [False] * 6 + [True]     # the same for a minute
    assert looks(reading(2048), *[reading(4096)] * 6) == [False] * 7
    assert looks(*[None] * 7) == [False] * 6 + [True]
    engine.asked = 101.0                                        # text arrived
    assert looks(*[reading(4096)] * 6) == [False] * 6
    assert looks(idle) == [False] and engine.asked              # the next chat may be on its way
    assert looks(idle) == [False] and engine.asked is None
    engine.asked = 102.0
    assert looks(*[(501, {"error": "no /slots"})] * 9) == [False] * 9


def test_engine_logs_of_the_last_starts_are_kept(tmp_path):
    from llmserver.backends import keep_logs
    log = tmp_path / "llama-server.log"
    for n in range(6):
        keep_logs(str(log))
        log.write_text(str(n))
    assert [p.read_text() for p in sorted(tmp_path.iterdir())] == ["5", "4", "3", "2"]


def fake_engines_running(model: str) -> int:
    """Fake engines started with this model name (unique per test, so tests running
    side by side with pytest -n don't count each other's engines)."""
    if IS_WIN:
        cmd = ["powershell", "-NoProfile", "-Command",
               "$engines = @(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" -ErrorAction Stop | "
               "Where-Object { $_.CommandLine -like '*fake_llama_server.py*' -and $_.CommandLine -like '* -m *' "
               f"-and $_.CommandLine -like '*{model}*' }}); "
               # A venv launcher and its child represent one engine.
               "@($engines | Where-Object { $_.ProcessId -notin $engines.ParentProcessId }).Count"]
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        return int(out or 0)
    out = subprocess.run(["ps", "-ww", "-eo", "args"], capture_output=True, text=True).stdout
    return sum(1 for l in out.splitlines() if "fake_llama_server.py" in l and " -m " in l and model in l)


def test_no_engines_left_after_shutdown(make_server):
    model = f"shutdown-{os.getpid()}-{time.time_ns()}.gguf"
    s = make_server("--llama-server", FAKE_ENGINE, "--model", model, env=FAST)
    pid = s.get("/health").json()["engine_pid"]
    assert fake_engines_running(model) == 1              # the count sees this test's engine
    os.kill(pid, signal.SIGTERM)                        # make the watchdog start a replacement...
    time.sleep(0.6)
    s.stop()                                            # ...and shut down while it's starting
    time.sleep(1.5)
    assert fake_engines_running(model) == 0


# ---------------------------------------------------------------- supervisor (outer watchdog)

@pytest.fixture
def install_dir(tmp_path):
    d = tmp_path / "install"
    (d / "app").mkdir(parents=True)
    shutil.copy(SERVER, d / "app")
    shutil.copy(ROOT / "VERSION", d / "app")
    shutil.copytree(ROOT / "static", d / "app" / "static")
    shutil.copytree(ROOT / "llmserver", d / "app" / "llmserver",   # the application package, as installed
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "windows" / "supervise.py", d / "app")
    port = free_port()
    (d / "config.json").write_text(json.dumps({"port": port, "model": "echo", "ctx": 8192, "parallel": 2}))
    return d, port


def run_supervisor(d, **env):
    return subprocess.Popen([sys.executable, str(d / "app" / "supervise.py")],
                            env={**os.environ, "LLM_WATCHDOG_BACKOFF": "0.3", **env},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def state(d):
    return json.loads((d / "logs" / "watchdog-state.json").read_text())


def test_supervisor_restarts_and_gives_up(install_dir):
    d, port = install_dir
    sup = run_supervisor(d)
    try:
        wait_http(f"http://127.0.0.1:{port}/health")
        second = run_supervisor(d)
        assert second.wait(10) == 0                     # only one supervisor at a time
        assert "already running" in (d / "logs" / "watchdog.log").read_text()
        os.kill(state(d)["server_pid"], signal.SIGTERM if IS_WIN else signal.SIGKILL)
        wait_for(lambda: state(d)["server_restarts"] == 1)
        wait_http(f"http://127.0.0.1:{port}/health")
        cfg = json.loads((d / "config.json").read_text())
        cfg["ctx"] = "oops"                             # server now dies at once on every start
        (d / "config.json").write_text(json.dumps(cfg))
        os.kill(state(d)["server_pid"], signal.SIGTERM if IS_WIN else signal.SIGKILL)
        assert sup.wait(30) == 0                        # exit 0: Task Scheduler won't loop it
        st = state(d)
        assert st["gave_up"] and st["server_restarts"] == 5  # 1 + 4 more, then it gives up
    finally:
        sup.kill()


@pytest.mark.skipif(IS_WIN, reason="a polite SIGTERM stop is POSIX-only (stop.ps1 kills the supervisor first on Windows)")
def test_supervisor_exits_on_normal_stop(install_dir):
    d, port = install_dir
    sup = run_supervisor(d)
    try:
        wait_http(f"http://127.0.0.1:{port}/health")
        os.kill(state(d)["server_pid"], signal.SIGTERM)
        assert sup.wait(15) == 0
        assert "stopped normally" in (d / "logs" / "watchdog.log").read_text()
    finally:
        sup.kill()


@pytest.fixture
def supervise(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "windows"))
    import supervise as module
    monkeypatch.setattr(module, "LOGS", str(tmp_path))
    monkeypatch.setattr(module, "CHECK_EVERY", 0)
    monkeypatch.setattr(module, "CHECK_MISSES", 2)
    return module


def test_supervisor_notices_a_server_that_stops_answering(supervise, monkeypatch, tmp_path):
    class Running:
        def wait(self, timeout):
            raise subprocess.TimeoutExpired("server", timeout)

    stopped = []
    monkeypatch.setattr(supervise, "stop_server", stopped.append)

    def watch(*replies):
        """Which of these checks got the server stopped."""
        left = list(replies)
        monkeypatch.setattr(supervise, "answers", lambda cfg: left.pop(0))
        server = Running()
        try:
            assert supervise.wait_or_stop(server, {}) == supervise.HUNG and stopped.pop() is server
        except IndexError:
            return None
        return len(replies) - len(left)

    assert watch(True, False, True, False, False, True) == 5    # two misses in a row
    assert watch(False, False, False, False) is None            # still starting: it never answered yet
    (tmp_path / "handover.json").write_text("{}")               # an update holds the port
    assert watch(True, False, False, False) is None
    os.utime(tmp_path / "handover.json", (0, 0))                # left by one that was cut off
    assert watch(True, False, False) == 3


def test_supervisor_counts_any_answer(supervise):
    class Page(SimpleHTTPRequestHandler):
        def do_GET(self):
            self.send_error(503)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    assert supervise.answers({"port": port, "host": "0.0.0.0"})
    httpd.shutdown()
    httpd.server_close()
    assert not supervise.answers({"port": port})


@pytest.mark.slow
@pytest.mark.skipif(IS_WIN, reason="freezing a process (SIGSTOP) is POSIX-only")
def test_supervisor_replaces_a_frozen_server(install_dir):
    d, port = install_dir
    sup = run_supervisor(d, LLM_SERVER_CHECK_INTERVAL="0.5", LLM_SERVER_CHECK_MISSES="2")
    try:
        wait_http(f"http://127.0.0.1:{port}/health")
        time.sleep(1.5)                                 # the supervisor has had an answer too
        pid = state(d)["server_pid"]
        os.kill(pid, signal.SIGSTOP)
        wait_for(lambda: state(d)["server_pid"] != pid, timeout=60, step=0.5)
        wait_http(f"http://127.0.0.1:{port}/health")
        assert state(d)["last"]["reason"] == "the server stopped answering" and not pid_alive(pid)
    finally:
        sup.terminate()
        sup.wait(30)


# ---------------------------------------------------------------- tray logic

@pytest.fixture
def tray(monkeypatch, tmp_path):
    sys.path.insert(0, str(ROOT / "windows"))
    sys.argv = ["tray"]
    import tray as t
    importlib.reload(t)
    monkeypatch.setattr(t, "INSTALL_DIR", str(tmp_path / "inst"))
    monkeypatch.setattr(t, "LOGS", str(tmp_path / "inst" / "logs"))
    return t


def test_tray_goes_on_without_its_log(tray, monkeypatch):
    """A full disk is when its messages matter most."""
    def full(*a, **kw):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("builtins.open", full)
    tray.log("server did not start")


def test_tray_watchdog_notifications(tray):
    prev = {}
    H = lambda r=0, g=False: {"status": "ok", "watchdog": {"restarts": r, "gave_up": g, "last": {"reason": "the engine exited unexpectedly (code 3)"}}}
    S = lambda st=1, n=0, g=False: {"started": st, "server_restarts": n, "gave_up": g, "last": {"reason": "the server exited unexpectedly (code 1)"}}
    assert tray.watchdog_news(prev, H(2), S(1, 1)) == []                 # first look: baseline only
    assert tray.watchdog_news(prev, H(2), S(1, 1)) == []
    assert "engine exited" in tray.watchdog_news(prev, H(3), S(1, 1))[0]
    assert "server exited" in tray.watchdog_news(prev, None, S(1, 2))[0]
    assert tray.watchdog_news(prev, H(0), S(1, 2)) == []                 # new server, counter reset
    assert len(tray.watchdog_news(prev, H(1, True), S(1, 2))) == 2       # restart + gave up
    assert tray.watchdog_news(prev, H(1, True), S(1, 2)) == []           # no repeats
    assert any("gave up" in m for m in tray.watchdog_news(prev, None, S(1, 3, True)))
    assert tray.watchdog_news(prev, H(0), S(2, 0)) == []                 # restarted by hand


def test_tray_engine_update_and_rollback(tray, monkeypatch, tmp_path):
    site = tmp_path / "site"
    site.mkdir()

    def z(name, files):
        with zipfile.ZipFile(site / name, "w") as f:
            for n, data in files.items():
                f.writestr(n, data)
    z("llama-b9999-bin-win-cuda-13.4-x64.zip", {"llama-server.exe": "NEW13"})
    z("cudart-llama-bin-win-cuda-13.4-x64.zip", {"cudart64_13.dll": "rt"})
    z("llama-b9999-bin-win-cuda-12.4-x64.zip", {"llama-server.exe": "NEW12"})
    z("cudart-llama-bin-win-cuda-12.4-x64.zip", {"cudart64_12.dll": "rt"})
    port = free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), partial(SimpleHTTPRequestHandler, directory=str(site)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/"
    names = [p.name for p in site.iterdir()] + ["llama-b9999-bin-win-cpu-x64.zip"]
    (site / "releases.json").write_text(json.dumps([{"tag_name": "b9999", "draft": False, "assets": [
        {"name": n, "browser_download_url": base + n,
         **({"digest": "sha256:" + hashlib.sha256((site / n).read_bytes()).hexdigest()} if (site / n).exists() else {})}
        for n in names]}]))
    inst = Path(tray.INSTALL_DIR)
    (inst / "engine" / "bin").mkdir(parents=True)
    (inst / "engine" / "bin" / "llama-server.exe").write_text("OLD")
    (inst / "engine" / "VERSION.txt").write_text("b9000 cuda-12.4")
    (inst / "config.json").write_text(json.dumps({"llama_server": str(inst / "engine" / "bin" / "llama-server.exe"),
                                                  "password_hash": "keep-me"}))
    monkeypatch.setattr(tray, "GITHUB_API", base + "releases.json")
    monkeypatch.setattr(tray, "driver_major", lambda: 590)
    monkeypatch.setattr(tray, "stop_server", lambda wait=False: None)
    monkeypatch.setattr(tray, "start_server", lambda wait=False: None)
    monkeypatch.setattr(tray.time, "sleep", lambda s: None)
    rels = json.loads((site / "releases.json").read_text())
    assert tray.pick_release(rels, 13)["label"] == "b9999 cuda-13.4"
    assert tray.pick_release(rels, 12)["label"] == "b9999 cuda-12.4"
    monkeypatch.setattr(tray, "health", lambda: {"status": "ok"})
    msg = tray.install_update(tray.check_update())
    assert msg.startswith("Engine updated")
    cfg = json.loads((inst / "config.json").read_text())
    assert Path(cfg["llama_server"]).read_text() == "NEW13" and tray.check_update() is None
    (inst / "engine" / "VERSION.txt").write_text("b9500 cuda-13.4")
    monkeypatch.setattr(tray, "health", lambda: {"status": "error"})
    msg = tray.install_update(tray.check_update())
    assert "previous version was restored" in msg and tray.installed_engine() == "b9500 cuda-13.4"
    assert json.loads((inst / "config.json").read_text())["password_hash"] == "keep-me"
    # a settings file that can't be read is never replaced by one holding only the engine path
    good = (inst / "config.json").read_text()
    (inst / "config.json").write_text(good[:20])
    msg = tray.install_update(tray.check_update())
    assert msg.startswith("Update failed: the settings file") and tray.installed_engine() == "b9500 cuda-13.4"
    assert (inst / "config.json").read_text() == good[:20] and not (inst / "engine.new").exists()
    # a download that isn't the file GitHub lists is refused before anything changes
    (inst / "config.json").write_text(good)
    with pytest.raises(ValueError, match="checksum"):
        tray.install_update(dict(tray.check_update(), cudart_digest="sha256:" + "0" * 64))
    assert tray.installed_engine() == "b9500 cuda-13.4"
    # an engine for the same CUDA version keeps NVIDIA's files instead of downloading them again
    lib = next((inst / "engine").rglob("llama-server.exe")).parent
    for n in ("cudart64_13.dll", "cublas64_13.dll", "cublasLt64_13.dll"):
        (lib / n).write_text("installed")
    fetched, download = [], tray._download
    monkeypatch.setattr(tray, "_download", lambda url, *a: (fetched.append(url), download(url, *a)))
    monkeypatch.setattr(tray, "health", lambda: {"status": "ok"})
    assert tray.install_update(tray.check_update()).startswith("Engine updated")
    assert len(fetched) == 1 and (inst / "engine" / "cublasLt64_13.dll").read_text() == "installed"
    (inst / "engine" / "VERSION.txt").write_text("b9500 cuda-13.4")
    good = (inst / "config.json").read_text()
    # a file that stays locked during the swap: the old engine goes back and the server starts again
    rename, started = tray._rename, []

    def locked(src, dst, tries=10):
        if src.endswith("engine.new"):
            raise PermissionError("locked")
        rename(src, dst, tries)

    monkeypatch.setattr(tray, "_rename", locked)
    monkeypatch.setattr(tray, "start_server", lambda wait=False: started.append(1))
    msg = tray.install_update(tray.check_update())
    assert "previous engine is still used" in msg and started
    assert tray.installed_engine() == "b9500 cuda-13.4" and (inst / "config.json").read_text() == good
    httpd.shutdown()


# ---------------------------------------------------------------- installer + PowerShell scripts

def test_build_installer_embeds_current_files(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "windows" / "build.py")], check=True, capture_output=True)
    raw = (ROOT / "dist" / "install.ps1").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") and max(raw) < 128     # CRLF + ASCII for PowerShell 5.1
    payload = re.search(rb'\$PAYLOAD = @"\r\n(.*?)\r\n"@', raw, re.S).group(1)
    z = zipfile.ZipFile(io.BytesIO(base64.b64decode(re.sub(rb"\s", b"", payload))))
    names = set(z.namelist())
    for need in ("app/llm_server.py", "app/static/index.html", "app/static/login.html", "app/tray.py",
                 "app/static/app.css", "app/static/app-core.js", "app/static/app-main.js",
                 "app/supervise.py", "run.ps1", "stop.ps1", "uninstall.ps1", "enable-boot.ps1",
                 "enable-phone.ps1", "enable-lan.ps1", "set-password.ps1", "app/static/vendor/marked.min.js"):
        assert need in names, need
    assert z.read("app/llm_server.py") == SERVER.read_bytes()
    for name in ("app/VERSION", "app/DATA_FORMAT", "rollback.py", "app/requirements.txt", "app/constraints.txt"):
        assert name in z.namelist()
    subprocess.run([sys.executable, str(ROOT / "windows" / "build.py")], check=True, capture_output=True,
                   env={**os.environ, "TZ": "Asia/Tokyo"})
    assert (ROOT / "dist" / "install.ps1").read_bytes() == raw           # the same files give the same installer
    for f in sorted((ROOT / "llmserver").glob("*.py")):              # the whole application package
        assert z.read(f"app/llmserver/{f.name}") == f.read_bytes(), f.name


def test_powershell_static_checks():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "check_ps.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
def test_installer_stops_at_unreadable_settings(tmp_path):
    """Going on would write a new config.json without the password and the app keys."""
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="utf-8")
    function = re.search(r"^function Read-EarlierConfig.*?^}", source, re.S | re.M).group()
    assert source.count("= Read-EarlierConfig") == 4     # every read of an earlier config.json
    script, cfg = tmp_path / "read.ps1", tmp_path / "config.json"
    script.write_text(function + f"\n(Read-EarlierConfig '{cfg}').password_hash\n")
    exe = shutil.which("powershell") or shutil.which("pwsh")
    run = lambda: subprocess.run([exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                 capture_output=True, text=True)
    cfg.write_text('{"password_hash": "keep-me"}')
    assert run().stdout.strip() == "keep-me"
    for broken in ('{"password_hash": "keep-me",', ""):
        cfg.write_text(broken)
        r = run()
        assert r.returncode and "typo" in r.stderr


@pytest.mark.parametrize("name,function,value", [("enable-lan.ps1", "Set-ConfigHost", "0.0.0.0"),
                                                 ("enable-boot.ps1", "Set-BootFlag", "1")])
def test_scripts_replace_settings_in_one_step(tmp_path, name, function, value):
    source = (ROOT / "windows" / name).read_text(encoding="utf-8")
    body = re.search(r"function " + function + r".*?[$]code = (.*?)\n    &", source, re.S).group(1)
    code = "".join(re.findall(r'"([^"]*)"', body))
    cfg = tmp_path / "config.json"
    cfg.write_text('{"password_hash": "keep-me"}')
    subprocess.run([sys.executable, "-c", code, str(cfg), value], check=True)
    got = json.loads(cfg.read_text())
    assert got.pop("password_hash") == "keep-me" and list(got.values()) in ([value], [True])
    assert "os.replace" in code and [f.name for f in tmp_path.iterdir()] == ["config.json"]


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
def test_powershell_parser_accepts_scripts(tmp_path):
    """On Windows: the real PowerShell parser checks every script for syntax errors."""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    files = sorted((ROOT / "windows").glob("*.ps1")) + [ROOT / "dist" / "install.ps1"]
    checker = tmp_path / "parse.ps1"
    checker.write_text(
        "$bad = 0\r\nforeach ($f in $args) {\r\n  $e = $null\r\n"
        "  [void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$null, [ref]$e)\r\n"
        "  foreach ($x in $e) { Write-Output \"$f line $($x.Extent.StartLineNumber): $($x.Message)\"; $bad++ }\r\n"
        "}\r\nexit $bad\r\n")
    r = subprocess.run([exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(checker), *map(str, files)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def installer_functions() -> str:
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    return source[source.index("function Info("):source.index("# A GitHub release's assets")]


def run_powershell(script: Path, code: str):
    script.write_text('$ErrorActionPreference = "Stop"\n' + installer_functions() + code, encoding="utf-8-sig")
    return subprocess.run([shutil.which("powershell") or "pwsh", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=180)


def installer_step(start: str, end: str) -> str:
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    return source[source.index("    # --- " + start):source.index("    # --- " + end)]


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
@pytest.mark.parametrize("mine,shared,gets,uses", [
    ([], [], "3.12.8", "Python312"),
    (["3.13"], [], "3.12.8", "Python312"),
    (["3.12"], [], "3.13.17", "Python313"),     # a second 3.12 would replace mine
    (["3.13"], ["3.12"], "", "Python312"),
    (["3.12", "3.13"], [], "", ""),
])
def test_server_mode_skips_python_of_one_user(tmp_path, mine, shared, gets, uses):
    """The services can't run a Python in a user's folder. `mine`: installed for one user, `shared`: for all."""
    def table(versions, folder):
        return "; ".join(rf"'-{v}' = 'C:\{folder}\Python{v.replace('.', '')}\python.exe'" for v in versions)
    mine_table = table(mine, r"users\Admin\AppData\Local\Programs\Python")
    r = run_powershell(tmp_path / "python.ps1", rf"""
$ServerMode = $true
$env:SystemDrive = "C:"; $env:ProgramFiles = $env:LOCALAPPDATA = $env:TEMP = "{tmp_path}"
$mine = @{{ {mine_table} }}
$shared = @{{ {table(shared, "Program Files")} }}
function py {{
    $global:LASTEXITCODE = 0      # like the real one, it prefers the user's own copy
    if ($mine[$args[0]]) {{ $mine[$args[0]] }} elseif ($shared[$args[0]]) {{ $shared[$args[0]] }} else {{ $global:LASTEXITCODE = 103 }}
}}
function Get-Command($Name) {{ if ($Name -eq "py") {{ $Name }} }}
function Test-Path($Path) {{
    if ($Path -like "HKCU:*") {{ return $mine.ContainsKey("-" + ($Path -split "\\")[-1]) }}
    Microsoft.PowerShell.Management\Test-Path $Path
}}
function Step($text) {{ }}
function Get-File($Url, $OutFile) {{ Write-Host "GET $Url"; Set-Content $OutFile "x" }}
function Get-AuthenticodeSignature {{ @{{ Status = "Valid"; SignerCertificate = @{{ Subject = "Python Software Foundation" }} }} }}
function Start-Process($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {{
    if ($ArgumentList -match "InstallAllUsers=1" -and $FilePath -match "python-(3\.\d+)") {{
        $shared["-" + $Matches[1]] = "C:\Program Files\Python$($Matches[1] -replace '\.')\python.exe"
    }}
    @{{ ExitCode = 0 }}
}}
try {{
{installer_step("2a. Python", "2b. ")}
    "USES $python"
}} catch {{ "STOPS $_" }}
""")
    lines = r.stdout.splitlines()
    assert [x for x in lines if x.startswith("GET")] == (
        [f"GET https://www.python.org/ftp/python/{gets}/python-{gets}-amd64.exe"] if gets else []), r.stdout + r.stderr
    last = rf"USES C:\Program Files\{uses}\python.exe" if uses else "STOPS The service needs Python for all users"
    assert lines[-1].startswith(last), r.stdout + r.stderr


ONE_USER = r"C:\Users\Admin\AppData\Local\Programs\Python\Python313"


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
@pytest.mark.parametrize("home,server,status,renewed", [
    (ONE_USER, True, "Stopped", True),
    (ONE_USER, True, "Running", False),     # the service was given access to it
    (ONE_USER, False, "", False),           # on a PC the server runs as this user
    (r"C:\Program Files\Python312", True, "Stopped", False),
    ("", True, "", True),                   # a first install
])
def test_server_mode_replaces_an_environment_made_from_one_users_python(tmp_path, home, server, status, renewed):
    venv = tmp_path / "venv"
    if home:
        (venv / "Scripts").mkdir(parents=True)
        (venv / "Scripts" / "python.exe").write_text("x")
        (venv / "pyvenv.cfg").write_text(f"home = {home}\ninclude-system-site-packages = false\nversion = 3.13.1\n")
    step = installer_step("2c. Python packages", "2d. ")
    r = run_powershell(tmp_path / "venv.ps1", rf"""
$ServerMode = ${str(server).lower()}; $env:SystemDrive = "C:"
$python = "python.exe"; $stage = "{tmp_path}"; $venv = "{venv}"; $venvPy = Join-Path $venv "Scripts\python.exe"
function Step($text) {{ }}
function Get-Service {{ if ("{status}") {{ @{{ Status = "{status}" }} }} }}
function Invoke-Native($Exe, $ArgList) {{ "RUN $ArgList" }}
{step[:step.index("    # Compiled now")]}
""")
    runs = [x for x in r.stdout.splitlines() if x.startswith("RUN")]
    assert (runs[0] == f"RUN -m venv --clear {venv}" and runs[1].endswith("install") if renewed
            else len(runs) == 1 and runs[0].endswith("get")), r.stdout + r.stderr


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
@pytest.mark.parametrize("password, serve, says", [
    ("", 0, "Done! To chat from your phone"),               # the admin password is asked first
    ("already set", 0, "Done! To chat from your phone"),
    ("already set", 1, "Not finished: 'tailscale serve' failed"),
    ("not chosen", 0, "Not finished: The password was not set."),
])
def test_phone_access_reports_what_happened(tmp_path, password, serve, says):
    """What a program prints is not its exit code, and Tailscale prints a link the user has to open."""
    shutil.copy(ROOT / "windows" / "enable-phone.ps1", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"port": 8123, "password_hash": "x" * (password == "already set")}))
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "llm_server.py").write_text(f"print('Setting the password for admin'); raise SystemExit({int(password == 'not chosen')})")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "venv")], check=True)
    status = {"BackendState": "Running", "Self": {"DNSName": "pc.tail1.ts.net."}, "User": {"1": {"LoginName": "me"}}}
    fake = tmp_path / "bin" / "fake.py"
    fake.parent.mkdir()
    fake.write_text(f"""import sys
if sys.argv[1] == "status": print({json.dumps(status)!r})
if sys.argv[1:] == ["serve", "--bg", "8123"]: print("To enable HTTPS, visit: https://login.tailscale.com/f/x"); sys.exit({serve})
""")
    if IS_WIN:
        (fake.parent / "tailscale.cmd").write_text(f'@"{sys.executable}" "{fake}" %*\n')
    else:
        (fake.parent / "tailscale").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
        (fake.parent / "tailscale").chmod(0o755)
        (tmp_path / "venv" / "Scripts").mkdir()
        (tmp_path / "venv" / "Scripts" / "python.exe").symlink_to(tmp_path / "venv" / "bin" / "python")
    r = subprocess.run([shutil.which("powershell") or "pwsh", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(tmp_path / "enable-phone.ps1"), "-Quiet"], capture_output=True, text=True, timeout=180,
                       env={**os.environ, "PATH": str(fake.parent) + os.pathsep + os.environ["PATH"]})
    assert says in r.stdout and ("Not finished" in r.stdout) == ("Not finished" in says), r.stdout + r.stderr
    assert ("Setting the password for admin" in r.stdout) == (password != "already set")
    assert ("https://login.tailscale.com/f/x" in r.stdout) == (password != "not chosen")


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
@pytest.mark.parametrize("given, device, wanted", [
    ("@{}", "cpu", {"backup_dir": "B", "backup_keep": 30, "proxy_port": 9001, "ctx": 4096, "parallel": 1}),
    ("@{}", "gpu", {"backup_dir": "B", "backup_keep": 30, "proxy_port": 9001, "ctx": 16384, "parallel": 2}),   # it has a GPU now
    ("@{ ProxyPort = 9002; BackupKeep = 7; Ctx = 2048 }", "gpu", {"backup_dir": "B", "backup_keep": 7, "proxy_port": 9002, "ctx": 2048, "parallel": 2}),
    ("@{ BackupDir = 1 }", "cpu", {"backup_dir": "other", "backup_keep": 30, "proxy_port": 9001, "ctx": 4096, "parallel": 1}),
])
def test_windows_update_keeps_the_servers_choices(tmp_path, given, device, wanted):
    """Only what is given with the update changes: backups must not move back to the data disk by themselves."""
    data, backups, other = tmp_path / "data", tmp_path / "backups", tmp_path / "other"
    data.mkdir()
    cfg = data / "config.json"
    cfg.write_text(json.dumps({"server_mode": True, "domain": "chat.example.com", "port": 8000, "proxy_port": 9001, "ctx": 4096,
                               "parallel": 1, "device": "cpu", "backup_dir": str(backups), "backup_keep": 30, "password_hash": "x"}))
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    start = source[source.index("    $earlier = $null"):source.index("    if ($ServerMode) {\n        Write-Host")]
    r = run_powershell(tmp_path / "settings.ps1", rf"""
$Given = {given}
$ServerMode = $true; $Domain = ""; $AcmeEmail = ""; $ListenAll = $false; $ApiKey = ""; $Password = ""; $NoVision = $true
$Port = 8000; $ProxyPort = 8001; $Ctx = 0; $Parallel = 0; $BackupDir = ""; $BackupKeep = 14
if ($Given.ProxyPort) {{ $ProxyPort = $Given.ProxyPort }}
if ($Given.BackupKeep) {{ $BackupKeep = $Given.BackupKeep }}
if ($Given.Ctx) {{ $Ctx = $Given.Ctx }}
if ($Given.BackupDir) {{ $BackupDir = "{other}" }}
$InstallDir = "{tmp_path}"; $DataDir = "{data}"; $cfgPath = "{cfg}"; $device = "{device}"; $keepOld = $true
$rec = @{{ ctx = 16384; parallel = 2 }}; $llamaServer = "llama-server"; $modelPath = "m.gguf"; $mmprojPath = $embedPath = $draftPath = ""
function Step($text) {{ }}
{re.search(r"^function Read-EarlierConfig.*?^}", source, re.S | re.M).group()}
function Install {{
{start}
{installer_step("5. Config", "6. Start")}
    "CADDY to $ProxyPort for $Domain"
}}
Install
""")
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(cfg.read_text(encoding="utf-8-sig"))
    folder = {"B": str(backups), "other": str(other)}[wanted.pop("backup_dir")]
    assert got.pop("backup_dir") == folder and {k: got[k] for k in wanted} == wanted, r.stdout
    assert got["device"] == device and got["password_hash"] == "x"
    assert f"CADDY to {wanted['proxy_port']} for chat.example.com" in r.stdout


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell not installed")
def test_installer_survives_github_refusing_its_api(tmp_path):
    """GitHub answers 403 after too many API requests from one address."""
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    parts = [re.search(rf"^function {name}\(.*?^}}", source, re.S | re.M).group() for name in ("Get-LatestTag", "Get-ServerParts")]
    inst = tmp_path / "inst"
    (inst / "caddy").mkdir(parents=True)
    (inst / "caddy" / "caddy.exe").write_text("x")
    (inst / "caddy" / "VERSION.txt").write_text("v2.0.0\n")
    script = tmp_path / "t.ps1"
    script.write_text('''$ErrorActionPreference = "Stop"
function Get-Release { throw "403" }
function Get-WinSW { }
function Get-File { throw "unexpected download" }
function Step($t) { }
function Info($t) { "INFO $t" }
function Warn($t) { "WARN $t" }
$InstallDir = "''' + str(inst) + '''"
''' + "\n".join(parts).replace("https://github.com/$Repo", "http://127.0.0.1:9/$Repo") + '''
Get-ServerParts "stage"
Remove-Item "$InstallDir\\caddy\\VERSION.txt"
try { Get-ServerParts "stage" } catch { "STOPPED $($_.Exception.Message)" }
''')
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=120)
    assert "keeping v2.0.0" in r.stdout and "STOPPED Could not reach GitHub" in r.stdout, r.stdout + r.stderr


def in_order(text: str, *steps):
    at = [text.index(x) for x in steps]
    assert at == sorted(at), [x for _, x in sorted(zip(at, steps))]


def test_installers_do_the_slow_work_before_they_stop_the_server():
    text = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    in_order(text[text.index("function Install-LLMServer {"):], "Read-EarlierConfig $earlierCfg", "Expand-Archive -Path $zip",
             "$python = Find-Python", '"get")', '"--try-staged"', "Select-Engine", "Get-Engine $pick", "Get-File $u $dest", "Get-File $EmbedUrl",
             "Get-ServerParts $stage", '"--backup-running"', '"hold" $logsDir', '"--wait-idle"', "Stop-Running $stage -KeepEngines:($held -and -not (Test-Path $newEngine))", '"--backup-stopped"',
             '"--install-staged"', '(Join-Path $InstallDir "app\\packages.py"), "install")',
             "Switch-Engine $newEngine", "Set-Content $cfgPath", "Start-Supervisor", '"--wait-healthy"',
             "Undo-Update", '"--finish-staged"', '"release" $logsDir', "Creating shortcuts")
    text = (ROOT / "linux" / "install.template.sh").read_text(encoding="utf-8")
    in_order(text[text.index("main() {"):], 'payload | tar', 'packages.py" get', "--try-staged", "engine-pick", 'get_file "$main_url"',
             'get_file "$u" "$dest"', 'get_file "$EMBED_URL"', "|| get_caddy", "--backup-running", 'hold "$HELD"', "--wait-idle", "    stop_running\n", "--backup-stopped",
             "--install-staged", 'packages.py" install || die "the Python packages could not be installed."\n    APP=',
             'mv "$engine_dir.new"', "install_server_parts;", "--wait-healthy", "UNDO=0", "--finish-staged")


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell not installed")
def test_installer_replaces_the_engine_in_one_step(tmp_path):
    """A bad download or a failed swap must leave the installed engine as it was."""
    files, inst, temp = tmp_path / "files", tmp_path / "inst", tmp_path / "temp"
    for d in (files, inst / "engine", temp):
        d.mkdir(parents=True)
    (inst / "engine" / "llama-server.exe").write_text("old")
    (inst / "engine" / "VERSION.txt").write_text("b1 cuda-13.5")
    sha = {}
    for name, member in (("main.zip", "llama-server.exe"), ("cudart.zip", "cublas.dll")):
        with zipfile.ZipFile(files / name, "w") as z:
            z.writestr(member, "new")
        sha[name] = hashlib.sha256((files / name).read_bytes()).hexdigest()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(files)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"
    try:
        r = run_powershell(tmp_path / "engine.ps1", f"""
$InstallDir = "{inst}"; $env:TEMP = "{temp}"; $new = "{inst}\\engine.install"
function Show($what) {{ "$what=$(Get-Content "$InstallDir\\engine\\llama-server.exe") $(Test-EngineInstalled 'b2 cuda-13.5')" }}
$pick = [pscustomobject]@{{ label = "b2 cuda-13.5"; main = "{url}/main.zip"; cudart = "{url}/cudart.zip"
                            main_sha256 = "{'0' * 64}"; cudart_sha256 = "{sha['cudart.zip']}" }}
try {{ Get-Engine $pick $new; "not refused" }} catch {{ "refused" }}
Show "bad-download"
try {{ Switch-Engine "$InstallDir\\missing"; "not refused" }} catch {{ "refused" }}
Show "failed-swap"
$pick.main_sha256 = "{sha['main.zip']}"
Get-Engine $pick $new
Show "downloaded"
Switch-Engine $new
Show "swapped"
""")
    finally:
        httpd.shutdown()
    lines = [l for l in r.stdout.splitlines() if "=" in l or "refused" in l]
    assert r.returncode == 0 and lines == ["refused", "bad-download=old False", "refused", "failed-swap=old False",
                                           "downloaded=old False", "swapped=new True"], r.stdout + r.stderr
    assert (inst / "engine" / "cublas.dll").exists()
    assert (inst / "engine.replaced" / "llama-server.exe").read_text() == "old"   # until the update proves itself


def load_packages(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("packages_tool", ROOT / "tools" / "packages.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name, file in (("REQUIREMENTS", "requirements.txt"), ("CONSTRAINTS", "constraints.txt"),
                       ("STAMP", "stamp.txt"), ("WHEELS", "wheels")):
        monkeypatch.setattr(mod, name, tmp_path / file)
    return mod


def test_packages_are_skipped_only_when_nothing_changed(tmp_path, monkeypatch, capsys):
    mod, calls = load_packages(tmp_path, monkeypatch), []
    monkeypatch.setattr(mod, "pip", lambda *a: calls.append(a[0]))
    have = 'fastapi>=0.110  # web\n\nmcp>=1.30,<2\nno-such-tray>=1; sys_platform == "win32"\n'
    if IS_WIN:
        have = have.replace("no-such-tray", "pillow")
    mod.REQUIREMENTS.write_text(have)
    mod.CONSTRAINTS.write_text("fastapi==1\n")
    mod.install()
    assert calls == ["install"] and mod.current()
    mod.install()
    mod.get()
    assert calls == ["install"] and "up to date" in capsys.readouterr().out
    mod.CONSTRAINTS.write_text("fastapi==2\n")
    assert not mod.current()                                             # the same list with a newer version
    mod.install()
    assert mod.current()
    mod.REQUIREMENTS.write_text(have + "httpx>=0.27\n")
    assert not mod.current()                                             # another list
    mod.REQUIREMENTS.write_text("no-such-package-here>=1\n")
    mod.STAMP.write_text("no-such-package-here>=1\nfastapi==2\n")
    assert not mod.current()                                             # a package is gone


@pytest.mark.slow
def test_packages_download_first_and_install_offline(tmp_path):
    """With the real pip: "get" changes nothing, "install" needs no network, a failed "get" says so."""
    def wheel(version):
        info = f"tinypkg-{version}.dist-info"
        with zipfile.ZipFile(index / f"tinypkg-{version}-py3-none-any.whl", "w") as z:
            z.writestr("tinypkg.py", f"v = '{version}'")
            z.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: tinypkg\nVersion: {version}\n")
            z.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            z.writestr(f"{info}/RECORD", "")

    app, index, venv = tmp_path / "app", tmp_path / "index", tmp_path / "venv"
    app.mkdir()
    index.mkdir()
    shutil.copy(ROOT / "tools" / "packages.py", app)
    (app / "requirements.txt").write_text("tinypkg>=1\n")
    pin = lambda version: (app / "constraints.txt").write_text(f"tinypkg=={version}\n")
    pin("1.0")
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    py = venv / ("Scripts/python.exe" if IS_WIN else "bin/python")
    env = {**os.environ, "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": index.as_uri()}
    run = lambda what: subprocess.run([str(py), "-I", str(app / "packages.py"), what], env=env, capture_output=True, text=True)
    version = lambda: subprocess.run([str(py), "-c", "import tinypkg; print(tinypkg.v)"], capture_output=True, text=True).stdout.strip()
    stamp = venv / "llmserver-packages.txt"

    assert run("get").returncode != 0 and not stamp.exists()             # nothing to download from
    wheel("1.0")
    r = run("install")                                                   # a first install, without "get"
    assert r.returncode == 0 and version() == "1.0", r.stdout + r.stderr
    wheel("2.0")
    wheel("3.0")                                                         # newer than what was tested: never installed
    assert run("get").returncode == 0 and "up to date" in run("install").stdout and version() == "1.0"
    pin("2.0")
    r = run("get")
    assert r.returncode == 0 and version() == "1.0", r.stdout + r.stderr
    for file in index.iterdir():
        file.unlink()
    r = run("install")
    assert r.returncode == 0 and version() == "2.0", r.stdout + r.stderr
    assert "up to date" in run("install").stdout
    r = run("restore")                                                   # a failed update: back to 1.0, still offline
    assert r.returncode == 0 and version() == "1.0" and not stamp.exists(), r.stdout + r.stderr
    wheel("2.0")
    assert run("get").returncode == 0 and run("install").returncode == 0 and version() == "2.0"
    assert "up to date" in run("install").stdout


def test_both_installers_use_the_one_package_list():
    for template in (ROOT / "windows" / "install.template.ps1", ROOT / "linux" / "install.template.sh"):
        text = template.read_text(encoding="utf-8")
        assert "fastapi" not in text and "packages.py" in text, template.name


@pytest.mark.parametrize("system", ["win32", "linux"])
@pytest.mark.parametrize("python", ["3.10", "3.11", "3.12", "3.13", "3.14"])
def test_every_package_has_one_exact_version(system, python):
    """If this fails after a change to requirements.txt: python tools/lock.py"""
    from packaging.requirements import Requirement
    where = {"sys_platform": system, "python_version": python, "python_full_version": python + ".9",
             "implementation_name": "cpython", "platform_python_implementation": "CPython"}

    def read(name):
        lines = (line.split("#")[0].strip() for line in (ROOT / name).read_text(encoding="utf-8").splitlines())
        found = [Requirement(line) for line in lines if line]
        return [r for r in found if not r.marker or r.marker.evaluate(where)]

    exact = {}
    for r in read("constraints.txt"):
        assert r.name not in exact and [s.operator for s in r.specifier] == ["=="], r
        exact[r.name] = next(iter(r.specifier)).version
    for r in read("requirements.txt") + read("requirements-dev.txt"):
        assert r.specifier.contains(exact[r.name.lower()]), r


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell not installed")
def test_installer_reuses_cuda_files_of_the_same_version(tmp_path):
    inst = tmp_path / "inst"
    (inst / "engine").mkdir(parents=True)
    for name in ("llama-server.exe", "ggml-cuda.dll", "cudart64_13.dll", "cublas64_13.dll", "cublasLt64_13.dll"):
        (inst / "engine" / name).write_text("installed")
    (inst / "engine" / "VERSION.txt").write_text("b1 cuda-13.5")
    (tmp_path / "temp").mkdir()
    with zipfile.ZipFile(tmp_path / "main.zip", "w") as z:
        z.writestr("llama-server.exe", "new")
    r = run_powershell(tmp_path / "cuda.ps1", f"""
$InstallDir = "{inst}"; $env:TEMP = "{tmp_path / 'temp'}"
function Get-File($Url, $Out) {{ Write-Host "GET $Url"; Copy-Item "{tmp_path / 'main.zip'}" $Out }}
$pick = [pscustomobject]@{{ label = "b2 cuda-13.5"; main = "main"; cudart = "cudart"; main_sha256 = ""; cudart_sha256 = "" }}
Get-Engine $pick "$InstallDir\\new"
$pick.label = "b2 cuda-12.4"; "OTHER $(@(Find-CudaFiles $pick.label).Count)"
Remove-Item "$InstallDir\\engine\\cublas64_13.dll"; "MISSING $(@(Find-CudaFiles 'b2 cuda-13.5').Count)"
""")
    lines = [l.strip() for l in r.stdout.splitlines() if re.match(r"GET|OTHER|MISSING", l.strip())]
    assert r.returncode == 0 and lines == ["GET main", "OTHER 0", "MISSING 0"], r.stdout + r.stderr
    assert (inst / "new" / "cublasLt64_13.dll").read_text() == "installed"
    assert (inst / "new" / "llama-server.exe").read_text() == "new"


@pytest.mark.skipif(not IS_WIN, reason="the desktop stop path is Windows-only")
def test_stop_script_is_quick_when_python_runs_as_two_processes(tmp_path):
    """A venv's python.exe is a launcher with the real Python as its child. Asking them one after the
    other waited 20 seconds for the launcher, which never answers."""
    inst = tmp_path / "inst"
    (inst / "app").mkdir(parents=True)
    (inst / "logs").mkdir()
    shutil.copy(ROOT / "windows" / "stop.ps1", inst)
    server = inst / "app" / "llm_server.py"
    server.write_text("""
import os, subprocess, sys, time
if len(sys.argv) == 1:
    sys.exit(subprocess.call([sys.executable, __file__, "real"]))
marker = os.path.join(os.path.dirname(__file__), "..", "logs", f"stop-{os.getpid()}.request")
while not os.path.exists(marker):
    time.sleep(0.05)
""")
    p = subprocess.Popen([sys.executable, str(server)])
    time.sleep(1.5)
    began = time.monotonic()
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(inst / "stop.ps1")],
                   check=True, capture_output=True, timeout=60)
    assert time.monotonic() - began < 15 and p.wait(5) == 0      # ended by itself, not killed
    assert not list((inst / "logs").iterdir())


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell not installed")
def test_stop_script_accepts_a_process_that_already_exited(tmp_path):
    """The installer runs stop.ps1 with fatal errors: "Not found" for a finished process ended the update."""
    source = (ROOT / "windows" / "stop.ps1").read_text(encoding="ascii")
    function = re.search(r"^function Stop-Found.*?^}", source, re.S | re.M).group()
    assert source.count("Terminate") == 1  # every kill goes through it
    script = tmp_path / "stop.ps1"
    script.write_text(function + """
$ErrorActionPreference = "Stop"
function Start-Sleeper {
    $script:p = Start-Process ping.exe -ArgumentList "-n 60 127.0.0.1" -WindowStyle Hidden -PassThru
    Get-CimInstance Win32_Process -Filter "ProcessId=$($script:p.Id)"
}
$c = Start-Sleeper; Stop-Found $c
if (-not $p.WaitForExit(10000)) { "still running"; $p.Kill() }
$c = Start-Sleeper; $p.Kill(); $p.WaitForExit(); Stop-Found $c
"done"
""")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip() == "done", r.stdout + r.stderr


@pytest.mark.skipif(not shutil.which("powershell"), reason="Windows PowerShell not installed")
@pytest.mark.parametrize("shared,answer", [(True, "n"), (True, "y"), (False, "n"), (False, "y")])
def test_windows_uninstall_deletes_only_its_own_files(tmp_path, shared, answer):
    """-DataDir and -BackupDir may be folders that hold the user's other files. Runs only the part of
    the script that asks and deletes: the rest touches this PC's real services and shortcuts."""
    inst, data, backups = tmp_path / "inst", tmp_path / "data", tmp_path / "nas"
    for d in (inst / "app", data / "models", data / "logs", data / "files", data / "tools", data / "knowledge" / "files", backups):
        d.mkdir(parents=True)
    for f in ("config.json", "accounts.db", "accounts.db-journal", "models/m.gguf", "tools/mine.py", "logs/stats.db"):
        (data / f).write_text("x")
    (backups / "llm-backup-20260101-030000.zip").write_text("x")
    if shared:
        (data / "thesis.docx").write_text("mine")
        (data / "files" / "photo.jpg").write_text("mine")
        (backups / "photos.zip").write_text("mine")
    text = (ROOT / "windows" / "uninstall.ps1").read_text(encoding="ascii")
    part = text[text.index("$keepModels = $true"):text.index('Write-Host "LLM Server uninstalled."')]
    script = tmp_path / "part.ps1"
    script.write_text(f"""function Read-Host($prompt) {{ "{answer}" }}
$Dir = "{inst}"; $Data = "{data}"
$cfg = [pscustomobject]@{{ backup_dir = "{backups}" }}
""" + part, encoding="utf-8-sig")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=120)
    assert not r.stderr.strip() and not inst.exists(), r.stdout + r.stderr
    names = sorted(p.name for p in data.iterdir()) if data.exists() else []
    kept = ["accounts.db", "accounts.db-journal", "config.json", "knowledge", "models", "tools"] if answer == "n" else []
    if shared:
        assert names == sorted(set(kept) | {"files", "logs", "thesis.docx", "tools"})
        assert (data / "files" / "photo.jpg").exists() and "left for you" in r.stdout
    else:
        assert names == kept
    zips = (["llm-backup-20260101-030000.zip"] if answer == "n" else []) + (["photos.zip"] if shared else [])
    assert (sorted(p.name for p in backups.iterdir()) if backups.exists() else []) == zips
