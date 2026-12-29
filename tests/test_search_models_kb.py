"""Web search tool loop, model manager (Hugging Face), knowledge base."""
import importlib.util
import json
import os
import socket
import sys
import threading
import time
from urllib.parse import quote

import pytest

from conftest import FAKE_ENGINE, SERVER, FakeService, wait_http


def load_module():
    spec = importlib.util.spec_from_file_location("llm_server_mod", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- web search

@pytest.fixture
def searcher(make_server, fake_search):
    # The fake result pages are on 127.0.0.1, which page fetching refuses; let this one port through.
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                       env={"BRAVE_ENDPOINT": fake_search.url + "/brave", "DDG_ENDPOINT": fake_search.url + "/ddg",
                            "LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{fake_search.port}"})


def tool_texts(server):
    return [r["tool_text"] for r in server.engine_requests() if r.get("tool_text")]


def searches(events):
    return [e["search"] for e in events if "search" in e]


def test_web_search_duckduckgo_then_brave(searcher):
    s = searcher
    text, events = s.stream("any news on llama.cpp?", web_search=True)
    done = [x for x in searches(events) if x["status"] == "done"][0]
    import datetime as dt
    month = dt.datetime.now().astimezone().strftime("%B %Y")  # "latest" -> month and year added
    assert done["kind"] == "web" and done["query"] == f"llama.cpp latest release {month}"
    assert done["results"][0]["title"].startswith("DDG & result 1") and done["results"][0]["url"].endswith("/page1")
    # The plan holds the search draft. Only the final writer's text reaches the client.
    assert text.count("<think>") == 1 and "I should search." not in text
    assert text.endswith("The answer is here [1].")
    assert "release b9999" in tool_texts(s)[-1]        # the top pages were read
    assert s.post("/api/settings", json={"brave_api_key": "good-key"}).json()["search_provider"] == "brave"
    _, events = s.stream("any news?", web_search=True)
    assert [x for x in searches(events) if x["status"] == "done"][0]["results"][0]["title"].startswith("Brave result 1")
    s.post("/api/settings", json={"brave_api_key": "wrong"})
    _, events = s.stream("any news?", web_search=True)   # bad key -> DuckDuckGo fallback
    assert [x for x in searches(events) if x["status"] == "done"][0]["results"][0]["title"].startswith("DDG")



def test_web_search_runs_two_queries(searcher):
    """The model can send two queries: both are searched, results merged without repeats."""
    s = searcher
    _, events = s.stream('tool:web_search {"queries": ["Search for llama.cpp vulkan?", "two llama.cpp cuda"]}',
                         web_search=True)
    done = [x for x in searches(events) if x["status"] == "done"][0]
    assert done["query"] == "llama.cpp vulkan · two llama.cpp cuda"
    urls = [r["url"].rsplit("/", 1)[1] for r in done["results"]]
    assert urls == ["page1", "page4", "page2", "page5", "page3", "page6"]
    assert [r["n"] for r in done["results"]] == [1, 2, 3, 4, 5, 6]
    told = tool_texts(s)[-1]
    assert "[6] DDG & result 3: two llama.cpp cuda" in told and told.count("release b9999") >= 3   # 3 pages read, or more if they were quick


def test_web_search_reads_on_when_a_site_refuses(searcher, fake_search):
    """Results whose page can't be read are replaced by the next ones, and menus don't count as text.
    A long page gets the room that short ones leave."""
    s = searcher
    urls = [f"{fake_search.url}/{page}" for page in ("refused", "script", "page3", "late", "page5")]
    s.post("/api/settings", json={"brave_api_key": "urls|" + "|".join(urls)})
    _, events = s.stream("any news?", web_search=True)
    done = [x for x in searches(events) if x["status"] == "done"][0]
    assert [r["url"] for r in done["results"]] == urls          # all still listed as sources
    told = tool_texts(s)[-1]
    assert "Page /page3" in told and "Late article" in told and "Page /page5" in told
    assert "Last line of the article." in told                  # about 2200 characters further on
    assert not any(x in told for x in ("Access denied", "Menu entry", "JavaScript"))


@pytest.fixture
def private_site():
    """Another web server on this PC that web search must never read (stands for the admin
    pages, a router, a NAS ...). Not in LLM_FETCH_ALLOW_PRIVATE."""
    s = FakeService("fake_search.py")
    yield s
    s.stop()


def test_web_search_never_reads_private_addresses(searcher, fake_search, private_site):
    from urllib.parse import quote
    s = searcher
    urls = [private_site.url + "/page1",                                                # direct
            fake_search.url + "/redirect?to=" + quote(private_site.url + "/page2"),      # via a redirect
            fake_search.url + "/page3"]                                                  # allowed (test port)
    s.post("/api/settings", json={"brave_api_key": "urls|" + "|".join(urls)})
    _, events = s.stream("any news?", web_search=True)
    done = [x for x in searches(events) if x["status"] == "done"][0]
    assert [r["url"] for r in done["results"]] == urls          # still listed as sources
    told = tool_texts(s)[-1]
    assert "Page /page3" in told
    assert "Page /page1" not in told and "Page /page2" not in told


def test_page_fetching_checks_every_address(fake_search, private_site, monkeypatch):
    mod = load_module()
    page = fake_search.url + "/page1"
    monkeypatch.delenv("LLM_FETCH_ALLOW_PRIVATE", raising=False)
    assert mod.fetch_page_text(page) == ""                       # 127.0.0.1 is refused by default
    monkeypatch.setenv("LLM_FETCH_ALLOW_PRIVATE", f"127.0.0.1:{fake_search.port}")
    assert "b9999" in mod.fetch_page_text(page)
    hop = fake_search.url + "/redirect?to="
    assert "Page /page2" in mod.fetch_page_text(hop + fake_search.url + "/page2")   # allowed -> allowed
    assert mod.fetch_page_text(hop + private_site.url + "/page2") == ""            # allowed -> private
    assert mod.fetch_page_text(f"http://localhost:{private_site.port}/page1") == ""
    with pytest.raises(mod.BlockedAddress):
        mod.safe_get(hop + private_site.url + "/page2")
    for bad in ("file:///etc/passwd", "ftp://example.com/x", "http://[::1]:1/", "http://0.0.0.0:1/"):
        assert mod.fetch_page_text(bad) == ""
    # names: every answer must be public, and the connection goes to the checked address
    real = socket.getaddrinfo
    fake_dns = {"pages.test": ["127.0.0.1"], "internal.test": ["10.0.0.5"], "tailnet.test": ["100.101.1.2"],
                "rebind.test": ["93.184.216.34", "127.0.0.1"], "public.test": ["93.184.216.34"],
                "mapped.test": ["::ffff:192.168.1.1"]}

    def getaddrinfo(host, port, *a, **k):
        if host in fake_dns:
            return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     (ip, port)) for ip in fake_dns[host]]
        return real(host, port, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    for name in ("internal.test", "tailnet.test", "rebind.test", "mapped.test"):
        with pytest.raises(mod.BlockedAddress):
            mod.resolve_public(name, 80)
    assert mod.resolve_public("public.test", 443) == "93.184.216.34"
    text = mod.fetch_page_text(f"http://pages.test:{fake_search.port}/page1")
    assert "b9999" in text and f"Host pages.test:{fake_search.port}" in text   # pinned, name kept


def test_public_ip():
    mod = load_module()
    for ip in ("8.8.8.8", "93.184.216.34", "2606:4700::1111", "::ffff:8.8.8.8"):
        assert mod.public_ip(ip), ip
    for ip in ("127.0.0.1", "127.5.5.5", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
               "100.64.0.1", "100.100.100.100", "0.0.0.0", "224.0.0.1", "255.255.255.255", "240.0.0.1",
               "::1", "::", "fe80::1", "fd7a:115c:a1e0::1", "fc00::1", "::ffff:127.0.0.1",
               "64:ff9b::a00:1", "2002:c0a8:101::1", "2001:db8::1", "not an ip"):
        assert not mod.public_ip(ip), ip


def test_web_off_means_no_tools(searcher):
    s = searcher
    s.stream("any news?", web_search=False)
    assert s.engine_requests()[-1]["tools"] == []


def test_html_to_text_strips_noise():
    mod = load_module()
    t = mod.html_to_text("<html><head><style>x{}</style></head><body><nav>menu</nav><p>Hi &amp; bye</p>"
                         "<script>bad()</script></body></html>")
    assert t == "Hi & bye"


# ---------------------------------------------------------------- model manager

@pytest.fixture
def manager(make_server, fake_hf, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "Start-Q4.gguf").write_bytes(b"GGUF")
    (models / "mmproj-BF16.gguf").write_bytes(b"GGUF")
    return make_server("--llama-server", FAKE_ENGINE, "--model", models / "Start-Q4.gguf",
                       "--mmproj", models / "mmproj-BF16.gguf", "--models-dir", models,
                       env={"HF_ENDPOINT": fake_hf.url}), models


def test_one_download_per_file(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from llmserver.models import ModelManager
    manager = ModelManager(None, str(tmp_path), None)
    release, runs = threading.Event(), []
    monkeypatch.setattr(manager, "_download", lambda did: (runs.append(did), release.wait(10)))
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda _: manager.start_download("a/b", "m.gguf"), range(8)))
    assert len(ids) == 1 and runs == list(ids)
    manager.cancel(runs[0])
    with pytest.raises(ValueError, match="still stopping"):  # its thread may still be writing
        manager.start_download("a/b", "m.gguf")
    release.set()
    manager.downloads[runs[0]]["thread"].join()
    assert manager.start_download("a/b", "m.gguf") not in ids and len(manager.download_list()) == 1


def wait_downloads(s, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        d = s.get("/api/models").json()["downloads"]
        if d and all(x["status"] not in ("queued", "downloading") for x in d):
            return d
        time.sleep(0.2)
    raise TimeoutError(d)


def test_model_manager_flow(manager):
    s, models = manager
    local = s.get("/api/models").json()["models"]
    assert [(m["name"], m["active"], m["vision"]) for m in local] == [("Start-Q4.gguf", True, True)]
    assert s.get("/api/hf/search?q=tiny").json()["results"][0]["id"] == "tester/Tiny-GGUF"
    files = s.get("/api/hf/files?repo=tester/Tiny-GGUF").json()
    assert [f["path"] for f in files["files"]] == ["Tiny-Q4_K_M.gguf", "Tiny-Q8_0.gguf"]  # split file hidden
    assert files["mmproj"][0]["path"] == "mmproj-F16.gguf"
    s.post("/api/downloads", json={"repo": "tester/Tiny-GGUF", "file": "Tiny-Q4_K_M.gguf", "mmproj": "mmproj-F16.gguf"})
    q8 = s.post("/api/downloads", json={"repo": "tester/Tiny-GGUF", "file": "Tiny-Q8_0.gguf"}).json()["ids"][0]
    time.sleep(0.5)
    s.post(f"/api/downloads/{q8}/cancel")
    wait_downloads(s)
    folder = models / "tester__Tiny-GGUF"
    assert sorted(p.name for p in folder.iterdir() if ".part" not in p.name) == ["Tiny-Q4_K_M.gguf", "mmproj-F16.gguf"]
    # safety
    assert s.post("/api/models/delete", json={"path": "../config.json"}).status_code == 400
    assert s.post("/api/models/delete", json={"path": "Start-Q4.gguf"}).status_code == 400   # in use
    # switch: engine restarts with the new model + its vision file; config remembers it
    assert s.post("/api/models/activate", json={"path": "tester__Tiny-GGUF/Tiny-Q4_K_M.gguf"}).status_code == 200
    h = wait_http(s.url + "/health")
    assert h["model"] == "Tiny-Q4_K_M.gguf"
    cfg = json.loads(s.config.read_text())
    assert cfg["model"].endswith("Tiny-Q4_K_M.gguf") and cfg["mmproj"].endswith("mmproj-F16.gguf")
    assert s.post("/api/models/delete", json={"path": "Start-Q4.gguf"}).status_code == 200


def test_a_vision_file_counts_for_what_fits(tmp_path, monkeypatch):
    import asyncio
    from llmserver.models import ModelManager
    manager = ModelManager(None, str(tmp_path), None)
    monkeypatch.setattr(ModelManager, "vram_total", 8)
    gb = 1024 ** 3
    repo = [("mmproj-F16.gguf", 0.9), ("Q4.gguf", 5.5), ("Q5.gguf", 6.3), ("Q8.gguf", 9.5)]

    async def tree(path, params):
        return [dict(type="file", path=name, size=int(size * gb)) for name, size in repo]
    monkeypatch.setattr(manager, "hf_get", tree)
    files = asyncio.run(manager.hf_files("a/b"))["files"]
    assert [(f["fit"], f["fit_vision"]) for f in files] == [("fits", "fits"), ("fits", "tight"), ("too big", "too big")]
    del repo[0]
    files = asyncio.run(manager.hf_files("a/b"))["files"]
    assert [f["fit_vision"] for f in files] == [f["fit"] for f in files] == ["fits", "fits", "too big"]


def test_the_draft_model_in_use_cannot_be_deleted(tmp_path):
    from types import SimpleNamespace
    from llmserver.models import ModelManager

    for name in ("main.gguf", "draft.gguf", "other.gguf"):
        (tmp_path / name).write_bytes(b"GGUF")
    args = SimpleNamespace(model=str(tmp_path / "main.gguf"), draft_model=str(tmp_path / "draft.gguf"))
    m = ModelManager(SimpleNamespace(args=args), str(tmp_path), None)
    with pytest.raises(ValueError, match="draft model in use"):
        m.delete("draft.gguf")
    m.delete("other.gguf")
    args.draft_model = ""
    m.delete("draft.gguf")
    assert [p.name for p in tmp_path.glob("*.gguf")] == ["main.gguf"]


def test_download_restarts_when_the_file_changed(tmp_path, monkeypatch):
    """Continuing an old partial file with the new version's bytes gives a broken model."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace
    from llmserver import models

    new = b"GGUF" + b"n" * 996

    class Hub(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/a/b/"):  # like Hugging Face: names the version, then redirects
                self.send_response(302)
                self.send_header("X-Linked-Etag", '"new"')
                self.send_header("Location", "/cdn")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            if start >= len(new):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(new)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206 if start else 200)
            self.send_header("ETag", '"differs-per-server"')
            self.send_header("Content-Length", str(len(new) - start))
            self.end_headers()
            self.wfile.write(new[start:])

        def log_message(self, *a):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    monkeypatch.setattr(models, "HF_ENDPOINT", f"http://127.0.0.1:{site.server_port}")
    m = models.ModelManager(SimpleNamespace(args=SimpleNamespace(model="echo")), str(tmp_path), None)
    folder = tmp_path / "a__b"
    folder.mkdir()
    old = b"GGUF" + b"o" * 496
    try:
        for part, etag, want in [(old, '"old"', new), (old, '"new"', old + new[500:]), (old, None, old + new[500:]),
                                 (new, '"new"', new), (new + b"x", None, new)]:
            (folder / "m.gguf.part").write_bytes(part)
            if etag:
                (folder / "m.gguf.part.etag").write_text(etag)
            d = m.downloads[m.start_download("a/b", "m.gguf")]
            d["thread"].join(20)
            assert (d["status"], d["error"]) == ("done", None)
            assert (folder / "m.gguf").read_bytes() == want
            assert [p.name for p in folder.iterdir()] == ["m.gguf"]
    finally:
        site.shutdown()


def test_same_file_name_in_two_repo_folders():
    from llmserver.models import ModelManager
    name = ModelManager.local_name
    assert name("Q4/model.gguf") == "Q4-model.gguf" and name("Q8/model.gguf") == "Q8-model.gguf"
    assert name("Q4/model-q4.gguf") == "model-q4.gguf" and name("model.gguf") == "model.gguf"
    assert name("vision/mmproj-F16.gguf") == "mmproj-F16.gguf"
    for odd in ("C:/model.gguf", "/model.gguf", "a\\b/../model.gguf"):     # never outside the models folder
        assert os.path.basename(name(odd)) == name(odd)


def test_download_resumes(manager):
    s, models = manager
    folder = models / "tester__Tiny-GGUF"
    folder.mkdir()
    (folder / "Tiny-Q8_0.gguf.part").write_bytes(b"GGUF" + bytes(1_000_000 - 4))
    s.post("/api/downloads", json={"repo": "tester/Tiny-GGUF", "file": "Tiny-Q8_0.gguf"})
    end = time.time() + 15
    while not (d := s.get("/api/models").json()["downloads"][0])["done"] and time.time() < end:
        time.sleep(0.02)
    assert d["done"] >= 1_000_000                       # continued from the partial file
    wait_downloads(s)
    assert (folder / "Tiny-Q8_0.gguf").stat().st_size == 3_000_000


# ---------------------------------------------------------------- knowledge base

def wait_indexed(s, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        docs = s.get("/api/kb").json()["docs"]
        if docs and all(d["status"] in ("ready", "error") for d in docs):
            return docs
        time.sleep(0.2)
    raise TimeoutError(docs)


def upload(s, coll, *paths, client=None):
    files = [("files", (p.name, open(p, "rb"))) for p in paths]
    try:
        return (client or s.client).post("/api/kb/upload", data={"collection": coll}, files=files)
    finally:
        for _, (_, f) in files:
            f.close()


def test_knowledge_base(make_server, docs):
    s = make_server("--model", "echo")
    assert s.post("/api/kb/collections", json={"name": "Work"}).status_code == 200
    assert s.post("/api/kb/collections", json={"name": "work"}).status_code == 400
    s.post("/api/kb/collections", json={"name": "Recipes"})
    r = upload(s, "Work", docs["handbook.txt"], docs["plan.docx"], docs["report.pdf"], docs["app.exe"]).json()
    assert len(r["added"]) == 3 and "aren't supported" in r["errors"][0]
    upload(s, "Recipes", docs["recipe.md"])
    d = wait_indexed(s)
    assert all(x["status"] == "ready" and x["search"] == "keywords only" for x in d)
    hits = s.post("/v1/kb/search", json={"query": "how many vacation days?"}).json()["results"]
    assert hits[0]["name"] == "handbook.txt"
    pdf = s.post("/v1/kb/search", json={"query": "revenue Q3", "collections": ["Work"]}).json()["results"][0]
    assert pdf["name"] == "report.pdf" and pdf["page"] == 1
    assert s.post("/v1/kb/search", json={"query": "bananas", "collections": ["Work"]}).json()["results"] == []
    # the model's document search cites a file the user can open
    _, events = s.stream("docs vacation", knowledge_base=True)
    done = [e["search"] for e in events if "search" in e and e["search"]["status"] == "done"][0]
    assert done["kind"] == "docs" and s.get(done["results"][0]["url"].split("#")[0]).status_code == 200
    # replace + delete collection
    upload(s, "Recipes", docs["recipe.md"])
    s.client.delete("/api/kb/collections/Recipes")
    assert [c["name"] for c in s.get("/api/kb").json()["collections"]] == ["Work"]


def test_only_the_folder_of_a_real_collection_is_deleted(make_server, tmp_path):
    """The name could be a path: ".." deleted the whole knowledge folder, and on Windows any other folder."""
    s = make_server("--model", "echo")
    outside = tmp_path / "outside"
    outside.mkdir()
    s.post("/api/kb/collections", json={"name": "Work"}).raise_for_status()
    s.post("/api/kb/upload", data={"collection": "Work"}, files={"files": ("a.txt", b"hello")}).raise_for_status()
    for name in ("%2E", "%2E%2E", "%2E%2E%5C%2E%2E", quote(str(outside), safe=""), "x%00", "Unknown"):
        assert s.client.delete("/api/kb/collections/" + name).status_code < 500
    assert outside.is_dir() and (s.dir / "knowledge/files/Work/a.txt").read_bytes() == b"hello"
    s.client.delete("/api/kb/collections/Work").raise_for_status()
    assert not (s.dir / "knowledge/files/Work").exists()


def test_kb_files_never_open_as_pages_on_this_site(make_server, docs, tmp_path):
    """A source link opens the document on the server's own address: an .html document from the
    web must show as text there, or its scripts would run with the reader's sign-in."""
    s = make_server("--model", "echo")
    s.post("/api/kb/collections", json={"name": "Web"})
    page = tmp_path / "saved page.html"
    page.write_text("<script>fetch('/api/keys', {method: 'POST'})</script><p>Opening hours are 9 to 5.</p>")
    upload(s, "Web", page, docs["report.pdf"], docs["plan.docx"])
    files = {d["name"]: d["id"] for d in wait_indexed(s)}
    html = s.get(f"/api/kb/file/{files['saved page.html']}")
    assert html.headers["content-type"].startswith("text/plain") and html.headers["x-content-type-options"] == "nosniff"
    assert html.headers["content-disposition"].startswith("inline")
    pdf = s.get(f"/api/kb/file/{files['report.pdf']}")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.headers["content-disposition"].startswith("inline")
    word = s.get(f"/api/kb/file/{files['plan.docx']}")
    assert word.headers["content-disposition"].startswith("attachment")


def test_kb_upgrades_to_embeddings(make_server, docs, tmp_path):
    kb_dir = tmp_path / "shared-kb"
    a = make_server("--model", "echo", "--kb-dir", kb_dir, name="a")
    a.post("/api/kb/collections", json={"name": "Work"})
    upload(a, "Work", docs["handbook.txt"])
    assert wait_indexed(a)[0]["search"] == "keywords only"
    a.stop()
    b = make_server("--model", "echo", "--embed-model", "echo", "--kb-dir", kb_dir, name="b")
    end = time.time() + 20
    while time.time() < end and wait_indexed(b)[0]["search"] != "meaning + keywords":
        time.sleep(0.3)
    assert wait_indexed(b)[0]["search"] == "meaning + keywords"


def test_failed_web_search_isnt_retried(make_server):
    """When the search service can't be reached, the model is told so and gets no web tool next round."""
    from conftest import free_port
    dead = f"http://127.0.0.1:{free_port()}"
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"DDG_ENDPOINT": dead + "/ddg", "BRAVE_ENDPOINT": dead + "/brave"})
    _, events = s.stream("any news?", web_search=True)
    assert [e["status"] for e in searches(events)] == ["searching", "error"]
    first, last = s.tool_rounds()
    assert first["tools"] == ["web_search"] and last["tools"] == []
    assert "don't present guesses" in tool_texts(s)[-1]
