"""Regressions for hostile pages, failed embedding loads, and interrupted backups and indexing."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def until(check, seconds=20):
    end = time.time() + seconds
    while not (value := check()) and time.time() < end:
        time.sleep(0.05)
    return value


@pytest.mark.parametrize("unit", ["<form>", "<", "<title>", "</form", "\n\xa0", "<a>", "<a role=", "role  "])
def test_hostile_page_is_read_quickly(unit):
    from llmserver.websearch import html_to_text
    page = (unit * 2_000_000)[:2_000_000]
    start = time.perf_counter()
    html_to_text(page, main=True)
    assert time.perf_counter() - start < 10      # minutes with one regex per tag


def test_page_text():
    from llmserver.websearch import html_to_text
    page = ("<head><title>x</title></head><HEADER>Top</HEADER><script>if (a < b) {}</script >"
            "<p>One &amp; two</p><ul><li>3</li></ul><form>never closed 1 < 2")
    assert html_to_text(page) == "Top One & two\n 3\n never closed 1 < 2"
    table = "<table>\n<tr>\n<th>Pos\n</th><th>Team</th></tr>\n<tr><td>1</td>\n<td><a>City</a><br>\n(C)</td><td>\n</td><td>89</td></tr></table>\nAfter"
    assert [line.strip() for line in html_to_text(table).splitlines()] == ["Pos | Team", "1 | City (C) | | 89", "After"]
    layout = "<table><tr><td><p>First.</p><p>" + "Long. " * 1000 + "</p><p>Last.</p></td></tr></table>"      # a whole page in one cell
    assert html_to_text(layout).startswith("First.\n") and "|" not in html_to_text(layout)


def test_text_from_the_main_part_on():
    from llmserver.websearch import html_to_text
    menu, body = "<div>Menu</div>" * 40, "<p>The answer is 42.</p>" * 20
    for mark in ("<main>", "<ARTICLE id=x>", '<div class="body" role="main">', "<div role=main>"):
        assert html_to_text(menu + mark + body, main=True).startswith("The answer is 42.")
        assert html_to_text(menu + mark + body).startswith("Menu")      # read_url and others get all of it
    long = body * 5
    for page in (menu + "<h1>Holidays</h1>" + long, menu + "<main>" + menu + "<h1 id=x>Holidays</h1>" + long + "<h1>2</h1>" + long):
        assert html_to_text(page, main=True).startswith("Holidays\n The answer is 42.")
    for page in ("<h1>Name of the site</h1>" + menu + "<main>" + long, menu + "<main>" + long + "<h1>About us</h1>" + body):
        assert html_to_text(page, main=True).startswith("The answer is 42.")
    for page in (menu + "<main>Loading...</main>",                      # nothing in it (yet)
                 "<script>x = '<main>'</script><!-- role=main -->" + menu + body, menu + "<p>role=main</p>" + body):
        assert html_to_text(page, main=True).startswith("Menu")


def test_certificates_are_loaded_once_and_checked(monkeypatch):
    import ssl
    from llmserver import websearch
    loads, real = [], ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: loads.append(1) or real(*a, **k))
    monkeypatch.setattr(websearch, "_certificates", None)
    for _ in range(3):
        assert websearch.fetch_page_text("ftp://example.org/") == ""    # refused before it connects
    assert len(loads) <= 1                                              # 0.4 s each on Windows
    assert websearch.certificates().verify_mode == ssl.CERT_REQUIRED and websearch.certificates().check_hostname


def test_host_names_in_long_text():
    from llmserver.builtin_tools import hosts_in
    start = time.perf_counter()
    assert hosts_in("a." * 100_000) == set()
    assert time.perf_counter() - start < 5
    assert hosts_in("see example.com, https://a.b.co/x and http://localhost:80") == {"example.com", "a.b.co", "localhost"}


def test_old_page_encoding_is_read(monkeypatch):
    from llmserver.websearch import safe_get

    class Old(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html" + ("; charset=utf-8" if self.path == "/named" else ""))
            self.end_headers()
            self.wfile.write("Caf\u00e9".encode("utf-8") if self.path == "/named"
                             else '<meta charset="windows-1252">Caf\u00e9 5 \u20ac'.encode("cp1252"))

        def log_message(self, *a):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Old)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    monkeypatch.setenv("LLM_FETCH_ALLOW_PRIVATE", f"127.0.0.1:{site.server_port}")
    try:
        base = f"http://127.0.0.1:{site.server_port}"
        assert safe_get(base + "/").text.endswith("Caf\u00e9 5 \u20ac")
        assert safe_get(base + "/named").text == "Caf\u00e9"
    finally:
        site.shutdown()


def test_slow_site_is_given_up(monkeypatch):
    from llmserver.websearch import safe_get

    class Drip(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"x")
                    time.sleep(0.1)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    monkeypatch.setenv("LLM_FETCH_ALLOW_PRIVATE", f"127.0.0.1:{site.server_port}")
    start = time.monotonic()
    try:
        with pytest.raises(httpx.ReadTimeout):
            safe_get(f"http://127.0.0.1:{site.server_port}/", timeout=0.5)
        assert time.monotonic() - start < 10
    finally:
        site.shutdown()
        site.server_close()


def test_embedding_engine_is_retried_after_a_failed_load(monkeypatch):
    from llmserver import embeddings
    tries, broken = [], []

    class Engine:
        def __init__(self, *a, **k):
            tries.append(1)
            if broken or len(tries) < 3:
                raise RuntimeError("out of memory")
            self.proc = SimpleNamespace(poll=lambda: None)

        def close(self):
            pass

    monkeypatch.setattr(embeddings, "LlamaServerBackend", Engine)
    monkeypatch.setattr(embeddings, "WATCHDOG_INTERVAL", 0.02)
    monkeypatch.setattr(embeddings, "WATCHDOG_BACKOFF", [0.02])
    holder = embeddings.EmbedHolder(SimpleNamespace(embed_model="e.gguf", llama_server="x", gpu_layers=0, log_dir=None))
    try:
        assert until(lambda: holder.status == "ok") and len(tries) == 3
        broken.append(1)
        holder.backend, holder.error = None, "gone"
        assert until(lambda: holder.gave_up) and holder.status == "error"
    finally:
        holder.close()


@pytest.fixture
def embed_holder(tmp_path, monkeypatch, request):
    """The embedding engine as the server runs it, with a short pause before a restart."""
    from llmserver import embeddings
    monkeypatch.setattr(embeddings, "WATCHDOG_BACKOFF", [0.1])
    monkeypatch.setenv(getattr(request, "param", "FAKE_SLOW_EXIT"), "1")
    holder = embeddings.EmbedHolder(SimpleNamespace(
        embed_model="e.gguf", llama_server=os.path.join(ROOT, "tests", "fakes", "fake_llama_server.py"), gpu_layers=0,
        log_dir=str(tmp_path)))
    assert until(lambda: holder.status == "ok")
    yield holder
    holder.close()


def test_a_crashed_embedding_engine_is_noticed_at_once(embed_holder):
    first = embed_holder.backend
    first.proc.kill()
    first.proc.wait(10)
    assert embed_holder.status == "loading"     # documents and apps wait for the next one instead of failing
    assert until(lambda: embed_holder.status == "ok", seconds=8)        # the watchdog looks every 10 seconds
    assert embed_holder.backend is not first and embed_holder.embed(["hi"]) == [[2.0, 0.5, -0.5]]


def test_texts_wait_for_the_next_embedding_engine(embed_holder):
    """Also one that comes when the engine no longer listens but its process hasn't ended yet. The text it was
    working on isn't sent again: that could be what crashed it."""
    first = embed_holder.backend

    def listens():
        try:
            return httpx.get(first.base + "/health", trust_env=False)
        except httpx.ConnectError:
            return False
        except httpx.TransportError:    # the crash cut off the answer
            return True

    with ThreadPoolExecutor() as pool:
        cut_off = pool.submit(embed_holder.embed, ["slow embedding input"])
        assert until(lambda: '"embed"' in first._log_tail())
        first.proc.terminate()
        assert until(lambda: not listens())
        assert embed_holder.embed(["hi"]) == [[2.0, 0.5, -0.5]]
        with pytest.raises(httpx.TransportError):
            cut_off.result()
    assert embed_holder.restarts == 1


@pytest.mark.parametrize("embed_holder", ["FAKE_OPEN_DOOR"], indirect=True)
def test_the_next_texts_do_not_reach_a_crashing_engine(embed_holder):
    """The text that a crash cuts off keeps its place in the line until the crash shows, even if the engine still listens."""
    first = embed_holder.backend
    with ThreadPoolExecutor() as pool:
        cut_off = pool.submit(embed_holder.embed, ["slow embedding input"])
        assert until(lambda: '"embed"' in first._log_tail())
        first.proc.terminate()
        with pytest.raises(httpx.TransportError):
            cut_off.result()
        assert embed_holder.embed(["hi"]) == [[2.0, 0.5, -0.5]]


def test_indexing_goes_on_after_a_database_error(tmp_path, monkeypatch):
    from llmserver.knowledge import KnowledgeBase
    kb = KnowledgeBase(str(tmp_path), None)
    kb.create_collection("Work")
    real, failed = kb._index, []

    def locked_once(did):
        if not failed:
            failed.append(did)
            raise sqlite3.OperationalError("database is locked")
        real(did)

    monkeypatch.setattr(kb, "_index", locked_once)
    kb.add_file("Work", "a.txt", b"The first document has enough text to index.")
    kb.add_file("Work", "b.txt", b"The second document has enough text to index.")
    assert until(lambda: {d["name"]: d["status"] for d in kb.docs()}["b.txt"] == "ready")
    kb.db.close()


def test_backup_survives_a_deleted_document_and_clears_cut_off_ones(tmp_path, monkeypatch):
    from llmserver.backups import Backups
    config = tmp_path / "config.json"
    config.write_text("{}")
    dest = tmp_path / "backups"
    dest.mkdir()
    old = dest / "llm-backup-20200101-030000.zip.part"
    old.write_bytes(b"x")
    b = Backups(str(dest), str(config), None, None)
    found = b.sources()
    monkeypatch.setattr(b, "sources", lambda: [*found, (str(tmp_path / "gone.txt"), "knowledge/files/gone.txt", False)])
    assert b.verify(b.run()["file"])
    assert not old.exists()


def test_failed_scheduled_backup_is_tried_again(tmp_path, monkeypatch):
    from llmserver import backups
    b = backups.Backups(str(tmp_path), None, None, None)
    results, waits = [OSError("disk full"), None], []

    def run(spare):
        assert spare > 0
        if error := results.pop(0):
            raise error

    monkeypatch.setattr(b, "run", run)
    monkeypatch.setattr(backups.time, "sleep", waits.append)
    b._run_scheduled()
    assert results == [] and waits == [3600]


def test_a_backup_that_cannot_start_is_reported(tmp_path, monkeypatch):
    """E.g. the drive with the backup folder is gone. The last good backup must not hide it."""
    from llmserver import backups, selfcheck
    config = tmp_path / "config.json"
    config.write_text("{}")
    b = backups.Backups(str(tmp_path / "drive" / "backups"), str(config), None, None, log_dir=str(tmp_path / "logs"))
    assert b.run()["ok"]
    os.rename(tmp_path / "drive", tmp_path / "unplugged")
    (tmp_path / "drive").write_text("")
    with pytest.raises(OSError):
        b.run()
    assert not b.last["ok"] and b.last["error"]
    assert "backup failed" in (tmp_path / "logs" / "backup.log").read_text()
    assert selfcheck.check_backups(b, False)["status"] == "fail"


def test_daily_backup_leaves_free_space(tmp_path, monkeypatch):
    from llmserver import backups
    (tmp_path / "config.json").write_text("{}")
    b = backups.Backups(str(tmp_path / "backups"), str(tmp_path / "config.json"), None, None)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(backups.shutil, "disk_usage", lambda path: usage._replace(free=backups.SPARE // 2))
    with pytest.raises(OSError, match="not enough free disk space"):
        b.run(spare=backups.SPARE)
    assert not b.last["ok"] and not os.listdir(b.dest)
    assert b.run()["ok"]    # asked for by hand, or by an update


def test_service_supervisor_reports_a_broken_config(tmp_path):
    (tmp_path / "config.json").write_text("{ broken")
    env = {**os.environ, "LLM_INSTALL_DIR": str(tmp_path), "LLM_DATA_DIR": str(tmp_path)}
    script = os.path.join(ROOT, "windows", "supervise.py")
    assert subprocess.run([sys.executable, script], env={**env, "LLM_SERVICE": "1"}, timeout=60).returncode == 1
    assert json.loads((tmp_path / "logs" / "watchdog-state.json").read_text())["gave_up"]


def test_page_blocks_images_from_other_sites(make_server):
    s = make_server()
    for path in ("/", "/login"):
        policy = s.get(path).headers["content-security-policy"]
        assert "img-src 'self' data: blob:;" in policy and "form-action 'self'" in policy
        assert ("script-src 'self'" in policy) == (path == "/")     # the page that shows replies


def test_knowledge_search_refuses_a_bad_count(make_server):
    s = make_server()
    assert s.post("/api/kb/collections", json={"name": "Work"}).status_code == 200
    assert s.post("/v1/kb/search", json={"query": "x", "k": "many"}).status_code == 400


def test_indexing_waits_for_a_free_document_worker(tmp_path):
    from llmserver.knowledge import KnowledgeBase
    from llmserver.workers import capacity
    kb = KnowledgeBase(str(tmp_path), None)
    kb.create_collection("Work")
    with capacity("document"), capacity("document"):       # two people's files are being read
        kb.add_file("Work", "a.txt", b"This document has enough text to index.")
        time.sleep(3)
        assert kb.docs()[0]["status"] == "indexing"
    assert until(lambda: kb.docs()[0]["status"] == "ready")
    kb.db.close()


def test_watchdog_survives_files_it_cannot_write(tmp_path, monkeypatch):
    """The tray reads the state file every few seconds; on Windows a rename over it then fails."""
    monkeypatch.syspath_prepend(os.path.join(ROOT, "windows"))
    import supervise
    monkeypatch.setattr(supervise, "LOGS", str(tmp_path / "logs"))
    supervise.log("first")
    supervise.write_state(server_restarts=1)
    real, tries = os.replace, []

    def busy(a, b):
        tries.append(a)
        if len(tries) < 3:
            raise PermissionError(13, "in use")
        real(a, b)
    monkeypatch.setattr(supervise.os, "replace", busy)
    supervise.write_state(server_restarts=2)
    saved = json.loads((tmp_path / "logs" / "watchdog-state.json").read_text())
    assert saved["server_restarts"] == 2 and len(tries) == 3

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(supervise.os, "replace", full)
    supervise.write_state(server_restarts=3)
    monkeypatch.setattr(supervise.os, "makedirs", full)
    supervise.log("disk full")


@pytest.mark.parametrize("name", ["Report 10:30.txt", "What now?.txt", "con.txt", "tài liệu " * 25 + ".txt"])
def test_documents_with_names_windows_cannot_store(tmp_path, name):
    from llmserver.knowledge import KnowledgeBase
    kb = KnowledgeBase(str(tmp_path), None)
    try:
        kb.create_collection("Work")
        did = kb.add_file("Work", "C:\\docs\\" + name, b"The vacation policy allows twenty days off.")
        end = time.time() + 30
        while kb.docs()[0]["status"] not in ("ready", "error") and time.time() < end:
            time.sleep(.05)
        doc = kb.docs()[0]
        assert (doc["name"], doc["status"]) == (name, "ready"), doc
        _, shown = kb.doc_file(did)
        assert shown == name
        # a real file with the content, which a backup can copy
        assert [p.read_bytes()[:12] for p in (tmp_path / "files").rglob("*") if p.is_file()] == [b"The vacation"]
        assert kb.search("vacation policy")[0]["name"] == name
    finally:
        kb.db.close()


def test_deleting_a_model_keeps_a_download_next_to_it(tmp_path):
    from llmserver.models import ModelManager
    folder = tmp_path / "repo"
    folder.mkdir()
    for n in ("old.gguf", "new.gguf.part", "mmproj-F16.gguf"):
        (folder / n).write_bytes(b"GGUF")
    m = ModelManager(SimpleNamespace(args=SimpleNamespace(model=str(tmp_path / "main.gguf"))), str(tmp_path), None)
    m.delete("repo/old.gguf")
    assert sorted(p.name for p in folder.iterdir()) == ["mmproj-F16.gguf", "new.gguf.part"]
    (folder / "new.gguf.part").rename(folder / "new.gguf")
    m.delete("repo/new.gguf")
    assert not folder.exists()


def test_two_test_servers_never_share_a_port(make_server, monkeypatch):
    """Tests that run side by side can get the same free port. The second server ended then, and its test went on
    with the first test's server: another model, another context size, other chats."""
    import conftest
    first, free = make_server("--model", "echo"), conftest.free_port
    ports = iter([first.port])
    monkeypatch.setattr(conftest, "free_port", lambda: next(ports, 0) or free())
    second = make_server("--model", "echo")
    assert second.port != first.port and second.proc.poll() is None


@pytest.mark.parametrize("change", [
    lambda a, uid: a.create("minh", "long-password-13"), lambda a, uid: a.update(uid, limits={"web": False}),
    lambda a, uid: a.set_password(uid, "long-password-14"), lambda a, uid: a.delete(uid),
    lambda a, uid: a.require_change(uid), lambda a, uid: a.start_attempt("10.0.0.9"),
    lambda a, uid: a.clear_failures("10.0.0.8"), lambda a, uid: a.delete_chat(uid, "c1")],
    ids="create update set_password delete require_change start_attempt clear_failures delete_chat".split())
def test_failed_accounts_write_does_not_keep_the_database_locked(tmp_path, change):
    """Another program (a backup's copy) reads the file for longer than the write waits. The write fails, and
    before, its transaction stayed open: no chat could be saved until some later write went through."""
    from llmserver.accounts import Accounts
    path = tmp_path / "accounts.db"
    accounts = Accounts(str(path))
    uid = accounts.create("lan", "long-password-12")["id"]
    accounts.put_chat(uid, "c1", {"title": "x", "messages": [{"role": "user", "text": "hello"}]})
    accounts.start_attempt("10.0.0.8")
    accounts.db.execute("PRAGMA busy_timeout=20")
    reader = sqlite3.connect(path)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM users").fetchone()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        change(accounts, uid)
    reader.close()
    assert not accounts.db.in_transaction
    with sqlite3.connect(path, timeout=0) as other:     # the run journal, the next backup
        other.execute("DELETE FROM login_failures")
    other.close()
    assert accounts.get(uid) and accounts.get_chat(uid, "c1")      # nothing of the change is left
    change(accounts, uid)


@pytest.mark.parametrize("writes", [0, 1, 50])
def test_chats_can_be_saved_while_the_backup_copies_them(tmp_path, monkeypatch, writes):
    from llmserver import backups
    path, copy, steps = tmp_path / "accounts.db", tmp_path / "copy.db", []
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE chats (data TEXT)")
        db.executemany("INSERT INTO chats VALUES (?)", [("x" * 3000,)] * 100)

    class Source(sqlite3.Connection):
        def backup(self, target, *, progress=None, **options):
            def step(*state):
                steps.append(state)
                if len(steps) <= writes:
                    with sqlite3.connect(path, timeout=1) as other:
                        other.execute("INSERT INTO chats VALUES ('new')")
                    other.close()
                if progress:
                    progress(*state)
            super().backup(target, progress=step, **options)
    connect = sqlite3.connect
    monkeypatch.setattr(backups.sqlite3, "connect", lambda f, **o: connect(f, factory=Source if f == str(path)
                                                                          else sqlite3.Connection, **o))
    backups.Backups._copy_sqlite(str(path), str(copy), pages=10)
    monkeypatch.undo()
    with sqlite3.connect(copy) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = db.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
    # Many saves in a row can't start the copy again forever: the last try makes it in one go.
    assert len(steps) > 5 if writes < 2 else 4 <= len(steps) < 20
    assert 100 + min(writes, 1) <= rows <= 100 + writes


def test_backup_with_a_file_older_than_zip_knows(tmp_path):
    """A plugin copied from a disk without a clock has the date 1970: it made every backup fail."""
    from llmserver.backups import Backups
    (tmp_path / "tools").mkdir()
    (tmp_path / "config.json").write_text("{}")
    plugin = tmp_path / "tools" / "mine.py"
    plugin.write_text("x = 1")
    os.utime(plugin, (0, 0))
    made = Backups(str(tmp_path / "backups"), str(tmp_path / "config.json"), None, None).run()
    import zipfile
    with zipfile.ZipFile(tmp_path / "backups" / made["file"]) as z:
        assert z.read("tools/mine.py") == b"x = 1"


def test_document_added_while_the_embedding_engine_was_away(tmp_path, monkeypatch):
    """It is found by keywords only, and gets its embeddings when the engine is back, not after a restart."""
    from llmserver import knowledge
    engine = SimpleNamespace(status="ok", name="fake", embed=lambda texts: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(knowledge, "time", SimpleNamespace(time=time.time, sleep=lambda s: time.sleep(min(s, .05))))
    kb = knowledge.KnowledgeBase(str(tmp_path), engine)
    kb.create_collection("Docs")

    def state(name):
        return next((d["search"] for d in kb.docs() if d["name"] == name and d["status"] == "ready"), None)
    kb.add_file("Docs", "a.txt", b"The first text about the office.")
    assert until(lambda: state("a.txt")) == "meaning + keywords"
    engine.status = "error"
    kb.add_file("Docs", "b.txt", b"The second text about the garden.")
    assert until(lambda: state("b.txt")) == "keywords only"
    engine.status = "ok"
    assert until(lambda: state("b.txt") == "meaning + keywords", 5)
    assert state("a.txt") == "meaning + keywords"


def test_member_changes_are_saved_all_or_none(make_server):
    s = make_server("--model", "echo")
    uid = s.post("/api/users", json={"username": "lan", "password": "long-password-12"}).json()["id"]
    r = s.client.patch(f"/api/users/{uid}", json={"limits": {"web": False}, "password": "short"})
    assert r.status_code == 400 and "at least" in r.json()["detail"]
    member = next(u for u in s.get("/api/users").json()["users"] if u["id"] == uid)
    assert member["limits"]["web"] is True
