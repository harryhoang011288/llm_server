"""Fast unit tests for small helpers in llm_server.py (no server processes, no network).

These pin down behaviour that the end-to-end tests only reach indirectly, so refactors of
the helpers can be checked in a second instead of a full server run.
"""
import importlib.util
import io
import sys
import time

import pytest

from conftest import SERVER, make_pdf


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("llm_server_units", SERVER)
    m = importlib.util.module_from_spec(spec)
    argv, sys.argv = sys.argv, ["x"]
    try:
        spec.loader.exec_module(m)
    finally:
        sys.argv = argv
    return m


# ---------------------------------------------------------------- think splitting

def split_all(mod, pieces):
    s, think, answer = mod.ThinkSplitter(), "", ""
    for p in pieces:
        t, a = s.feed(p)
        think, answer = think + t, answer + a
    t, a = s.flush()
    return think + t, answer + a


@pytest.mark.parametrize("pieces", [
    ["<think>plan</think>Answer"],
    ["<thi", "nk>pl", "an</th", "ink>Ans", "wer"],
    list("<think>plan</think>Answer"),
])
def test_think_splitter_any_chunking(mod, pieces):
    assert split_all(mod, pieces) == ("plan", "Answer")


def test_think_splitter_plain_and_unclosed(mod):
    assert split_all(mod, ["Just ", "text < 5"]) == ("", "Just text < 5")
    assert split_all(mod, ["<think>still thinking"]) == ("still thinking", "")
    assert split_all(mod, ["a<think>x</think>b<think>y</think>c"]) == ("xy", "abc")


# ---------------------------------------------------------------- message shapes

def test_text_only_flattens_parts(mod):
    msgs = [{"role": "user", "content": [{"type": "text", "text": "a"},
                                         {"type": "image_url", "image_url": {"url": "data:x"}},
                                         {"type": "text", "text": "b"}]},
            {"role": "assistant", "content": "plain", "extra": 1}]
    assert mod.text_only(msgs) == [{"role": "user", "content": "a\nb"},
                                   {"role": "assistant", "content": "plain", "extra": 1}]


def test_ollama_messages_images(mod):
    out = mod.ollama_messages([
        {"role": "user", "content": "what is this", "images": ["QUJD", "data:image/png;base64,REVG"]},
        {"content": None},
    ])
    assert out[0]["content"][0] == {"type": "text", "text": "what is this"}
    assert out[0]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"
    assert out[0]["content"][2]["image_url"]["url"] == "data:image/png;base64,REVG"
    assert out[1] == {"role": "user", "content": ""}


# ---------------------------------------------------------------- file extraction

def test_extract_text_encodings(mod):
    assert mod.extract_text("a.txt", "héllo".encode("utf-8-sig")) == "héllo"
    assert mod.extract_text("a.txt", "héllo".encode("utf-16")) == "héllo"
    assert mod.extract_text("a.txt", "héllo".encode("cp1252")) == "héllo"
    assert mod.extract_text("noext", b"just text") == "just text"


def test_extract_text_refuses(mod):
    for name, data, words in [("a.exe", b"MZ", "aren't supported"),
                              ("blob", b"\x00\x01\x02", "doesn't look like a text file"),
                              ("a.pdf", b"not a pdf", "Could not read PDF"),
                              ("a.docx", b"nope", "Could not read Word"),
                              ("a.xlsx", b"nope", "Could not read Excel")]:
        with pytest.raises(mod.FileError, match=words):
            mod.extract_text(name, data)
    with pytest.raises(mod.FileError, match="30 MB"):
        mod.extract_text("big.txt", b"x" * (mod.MAX_FILE_BYTES + 1))


def test_extract_text_office_and_pdf(mod, tmp_path):
    import docx
    import openpyxl

    d = docx.Document()
    d.add_paragraph("Intro line")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "k", "v"
    buf = io.BytesIO()
    d.save(buf)
    assert mod.extract_text("a.docx", buf.getvalue()) == "Intro line\n\nk | v"

    wb = openpyxl.Workbook()
    wb.active.title = "Costs"
    wb.active.append(["item", 3])
    wb.active.append([None, None])
    buf = io.BytesIO()
    wb.save(buf)
    assert mod.extract_text("a.xlsx", buf.getvalue()) == "## Sheet: Costs\nitem\t3"

    empty = openpyxl.Workbook()
    buf = io.BytesIO()
    empty.save(buf)
    with pytest.raises(mod.FileError, match="empty"):
        mod.extract_text("e.xlsx", buf.getvalue())

    make_pdf(tmp_path / "r.pdf", ["First page.", "Second page."])
    text = mod.extract_text("r.pdf", (tmp_path / "r.pdf").read_bytes())
    assert text.startswith("[Page 1]\n") and "[Page 2]\nSecond page." in text


def zip_with(base: bytes, name: str, size: int) -> bytes:
    """base (an Office file) plus one extra part of size zero bytes, written in pieces (stays small)."""
    import zipfile
    buf = io.BytesIO(base)
    with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z, z.open(name, "w", force_zip64=True) as f:
        piece = b"\0" * (1 << 20)
        for _ in range(size >> 20):
            f.write(piece)
    return buf.getvalue()


def test_extract_text_refuses_zip_bombs(mod):
    import docx
    import openpyxl

    buf = io.BytesIO()
    docx.Document().save(buf)
    bomb = zip_with(buf.getvalue(), "word/media/pad.bin", mod.MAX_UNZIPPED_BYTES + (1 << 20))
    assert len(bomb) < 2 * 1024 * 1024  # small upload...
    with pytest.raises(mod.FileError, match="unpacks to more than 200 MB"):  # ...refused before unpacking
        mod.extract_text("bomb.docx", bomb)
    with pytest.raises(mod.FileError, match="unpacks"):  # one huge part parsed whole
        mod.extract_text("big.docx", zip_with(buf.getvalue(), "word/extra.xml", mod.MAX_XML_PART_BYTES + (1 << 20)))

    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    wb.active.append(["a", 1])
    wb.save(buf)
    with pytest.raises(mod.FileError, match="unpacks"):
        mod.extract_text("bomb.xlsx", zip_with(buf.getvalue(), "xl/pad.bin", mod.MAX_UNZIPPED_BYTES + (1 << 20)))
    # a big streamed sheet is fine
    ok = zip_with(buf.getvalue(), "xl/worksheets/pad.xml", mod.MAX_XML_PART_BYTES + (1 << 20))
    assert mod.extract_text("ok.xlsx", ok).startswith("## Sheet:")


def test_chunk_text_keeps_pages_and_size(mod):
    text = "[Page 1]\n" + "\n\n".join(f"Sentence number {i} is here." for i in range(80)) + "\n[Page 2]\nShort tail paragraph."
    chunks = mod.chunk_text(text, size=300, overlap=50)
    assert {p for p, _ in chunks} == {1, 2}
    assert all(len(t) <= 300 for _, t in chunks)
    assert chunks[-1] == (2, "Short tail paragraph.")


# ---------------------------------------------------------------- web search parsing

def test_search_ddg_parses_results(mod, monkeypatch):
    import httpx

    page = ('<div class="result results_links"><a class="result__a" href="//duckduckgo.com/l/?uddg='
            'https%3A%2F%2Fexample.com%2Fa&amp;rut=1">Example &amp; Co</a>'
            '<a class="result__snippet" href="x">Some <b>snippet</b></a></div>'
            '<div class="result results_links"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a></div>'
            '<div class="result results_links"><a class="result__a" href="https://second.org/">Second</a></div>')

    class Resp:
        text, status_code = page, 200

        def raise_for_status(self):
            pass

    monkeypatch.setattr(httpx, "post", lambda *a, **k: Resp())
    assert mod.search_ddg("q") == [
        {"title": "Example & Co", "url": "https://example.com/a", "snippet": "Some snippet"},
        {"title": "Second", "url": "https://second.org/", "snippet": ""},
    ]
    assert len(mod.search_ddg("q", n=1)) == 1



# ---------------------------------------------------------------- web search queries

@pytest.mark.parametrize("raw, want", [
    ("  llama.cpp   latest release ", "llama.cpp latest release"),
    ("Can you search the web for Hanoi weather tomorrow?", "Hanoi weather tomorrow"),
    ("please look up RTX 5090 price", "RTX 5090 price"),
    ('"exact phrase here"', "exact phrase here"),
    ('"a" or "b"', '"a" or "b"'),                      # quotes inside a query are kept
    ("what is the capital of Peru?", "what is the capital of Peru"),
    ("search", "search"),                              # a bare word isn't filler
    ("Google CEO", "Google CEO"), ("search engine market share", "search engine market share"),
    ("can you google the weather in Paris", "the weather in Paris"), ("please search llama.cpp", "llama.cpp"),
    ("search online for cheap flights", "cheap flights"), ("find me a hotel in Hue", "a hotel in Hue"),
    ("x " * 200, ("x " * 75).strip()),                 # long: cut at a word
])
def test_clean_query(mod, raw, want):
    assert mod.clean_query(raw) == want


def test_plan_queries_dates_recent_questions(mod):
    import datetime as dt
    now = dt.datetime(2026, 12, 20, 9, 0)
    plan = mod.plan_queries({"queries": ["Vietnam news", "llama.cpp latest release 2026", "Python 3.13 changes"]}, now)
    assert plan == [{"q": "Vietnam news December 2026", "plain": "Vietnam news"},
                    {"q": "llama.cpp latest release 2026", "plain": "llama.cpp latest release 2026"}]  # has a year; max 2
    assert mod.plan_queries({"queries": "tin tức hôm nay"}, now)[0]["q"] == "tin tức hôm nay tháng 12 2026"
    assert [p["q"] for p in mod.plan_queries({"query": "Peru capital", "queries": ["peru capital", " "]}, now)] == \
        ["Peru capital"]                                 # old `query` argument, repeats and blanks dropped
    assert mod.plan_queries({"queries": [{"x": 1}, None]}, now) == []
    assert mod.plan_queries({}, now) == []
    assert mod.plan_queries({"queries": ["latest news"]})[0]["q"] == "latest news"   # no clock, no date



def test_plan_queries_fixes_old_years_in_recent_questions(mod):
    import datetime as dt
    now = dt.datetime(2026, 12, 20)
    plan = mod.plan_queries({"queries": ["SpaceX Starship recent test flights December 2024"]}, now)
    assert plan == [{"q": "SpaceX Starship recent test flights December 2026",
                     "plain": "SpaceX Starship recent test flights December 2026"}]
    assert mod.plan_queries({"queries": ["latest news 2024 election"]}, now, "Any latest news on the 2024 election?")[0][
        "q"] == "latest news 2024 election"            # the user wrote that year
    assert mod.plan_queries({"queries": ["Hanoi population 2024"]}, now)[0]["q"] == "Hanoi population 2024"   # not recent
    jan = dt.datetime(2027, 1, 2)
    assert mod.plan_queries({"queries": ["news December 2026"]}, jan)[0]["q"] == "news December 2026"  # last year in January
    assert mod.plan_queries({"queries": ["news 2025"]}, jan)[0]["q"] == "news 2027"


def test_duckduckgo_bot_check_is_retried(mod, monkeypatch):
    import httpx
    ws = sys.modules["llmserver.websearch"]
    ok = '<div class="result results_links"><a class="result__a" href="https://ok.test/">OK</a></div>'
    pages = ['<div class="modal anomaly-modal">Select all squares containing a duck</div>', ok]

    class Resp:
        def __init__(self, text):
            self.text, self.status_code = text, 202 if "anomaly" in text else 200

        def raise_for_status(self):
            pass
    monkeypatch.setattr(httpx, "post", lambda *a, **k: Resp(pages.pop(0)))
    monkeypatch.setattr(ws, "DDG_RETRY_PAUSE", 0)
    monkeypatch.setitem(ws.shared.SETTINGS, "brave_api_key", "")
    assert [r["url"] for r in ws.search_one("q")] == ["https://ok.test/"]
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("handshake timed out")
        return Resp(ok)
    monkeypatch.setattr(httpx, "post", flaky)
    assert ws.search_one("q")[0]["url"] == "https://ok.test/" and len(calls) == 2   # connection retried once
    monkeypatch.setattr(httpx, "post", lambda *a, **k: Resp(pages.pop(0)))
    pages[:] = [pages_bot := '<div class="anomaly-modal"></div>', pages_bot]
    with pytest.raises(ws.SearchBlocked):               # blocked twice: an error, not "no results"
        ws.search_one("q")

def test_web_search_merges_two_queries(mod, monkeypatch):
    calls = []

    def one(q):
        calls.append(q)
        if q == "a":
            return [{"title": f"A{i}", "url": f"https://a.test/{i}", "snippet": ""} for i in range(4)]
        if q == "b dated":
            return []                                   # nothing with the date: tried again without it
        if q == "b":
            return [{"title": "B0", "url": "https://a.test/0", "snippet": ""}] + \
                   [{"title": f"B{i}", "url": f"https://b.test/{i}", "snippet": ""} for i in range(1, 5)]
        raise RuntimeError("down")
    ws = sys.modules["llmserver.websearch"]
    monkeypatch.setattr(ws, "search_one", one)
    monkeypatch.setattr(ws, "fetch_page_text", lambda url: "page " + url)
    found = ws.web_search([{"q": "a", "plain": "a"}, {"q": "b dated", "plain": "b"}])
    assert [r["title"] for r in found] == ["A0", "A1", "B1", "A2", "B2", "A3"]   # interleaved, no repeats, max 6
    assert [r.get("text", "") for r in found][:4] == ["page https://a.test/0", "page https://a.test/1",
                                                      "page https://b.test/1", ""]   # top 3 pages read
    assert sorted(calls) == ["a", "b", "b dated"]
    assert [r["title"] for r in ws.web_search([{"q": "a", "plain": "a"}, {"q": "x", "plain": "x"}])][:2] == \
        ["A0", "A1"]                                    # one search failed: the other's results
    with pytest.raises(RuntimeError):
        ws.web_search([{"q": "x", "plain": "x"}])      # every search failed: the caller reports it
    assert ws.web_search("a")[0]["title"] == "A0"      # a plain string still works


@pytest.mark.parametrize("pages, want", [
    (["full", "full", "full", "full"], [0, 1, 2]),
    (["", "short", "full", "full", "full"], [2, 3, 4]),         # refused or nearly empty: the next results stand in
    (["", "short", "full", ""], [1, 2]),                        # little text is better than none
    (["full later", "full", "full", "full"], [0, 1, 2]),        # a better result gets a moment more
    (["full never", "full", "full", "", "full"], [1, 2, 4]),    # but a stuck site isn't waited for
    (["full", "full never"], [0]),
    ([], []),
])
def test_read_pages_picks_the_best_that_arrive(mod, monkeypatch, pages, want):
    import threading
    import time
    ws, stuck = sys.modules["llmserver.websearch"], threading.Event()

    def fetch(url):
        kind, _, when = pages[int(url)].partition(" ")
        stuck.wait({"later": 0.2, "never": 30}.get(when, 0))
        return {"full": "x" * ws.FULL_PAGE, "short": "x"}.get(kind, "")
    monkeypatch.setattr(ws, "fetch_page_text", fetch)
    monkeypatch.setattr(ws, "PAGES_WAIT", 2)
    start = time.monotonic()
    try:
        found = ws.read_pages([str(i) for i in range(len(pages))])
    finally:
        stuck.set()
    assert list(found) == want and all(found.values())
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("lengths,want", [
    ([9000, 9000, 9000, 9000], [1500, 1500, 1500]),
    ([9000, 0, 9000], [2250, 2250]),             # fewer pages open: more text of each
    ([0, 9000, 0], [4500]),
    ([9000, 300, 9000], [2100, 300, 2100]),      # what a short page doesn't need goes to the others
    ([1000, 900, 800], [1000, 900, 800]),
])
def test_read_pages_share_the_text(mod, monkeypatch, lengths, want):
    ws = sys.modules["llmserver.websearch"]
    monkeypatch.setattr(ws, "fetch_page_text", lambda url: "x" * lengths[int(url)])
    assert [len(t) for t in ws.read_pages([str(i) for i in range(len(lengths))]).values()] == want


def test_read_pages_never_cut_a_number_in_half(mod, monkeypatch):
    ws = sys.modules["llmserver.websearch"]
    monkeypatch.setattr(ws, "fetch_page_text", lambda url: "x" * int(url) + " 1,299,000" * 900)
    for n in range(10):                          # each time the cut falls on another digit
        assert set(ws.read_pages([str(n)])[0].split()) - {"x" * n} == {"1,299,000"}


# ---------------------------------------------------------------- host and origin checks

@pytest.mark.parametrize("value,expected", [
    ("localhost:8000", ("localhost", 8000)),
    ("LOCALHOST.", ("localhost", None)),
    ("[::1]:8000", ("::1", 8000)),
    ("[::1]", ("::1", None)),
    ("127.0.0.1:abc", ("127.0.0.1", -1)),
    ("", ("", None)),
])
def test_split_host_port(mod, value, expected):
    assert mod.split_host_port(value) == expected


def test_is_loopback_name(mod):
    assert all(mod.is_loopback_name(h) for h in ("localhost", "127.0.0.1", "127.8.9.10", "::1"))
    assert not any(mod.is_loopback_name(h) for h in ("example.com", "192.168.1.5", "localhost.evil.com", ""))


def make_request(headers=None, client="127.0.0.1", method="GET", port=8000, scheme="http"):
    from starlette.requests import Request
    return Request({"type": "http", "method": method, "scheme": scheme, "path": "/", "query_string": b"",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
                    "client": (client, 50000), "server": ("127.0.0.1", port)})


@pytest.mark.parametrize("headers,method,reason", [
    ({"host": "127.0.0.1:8000"}, "POST", None),
    ({"host": "localhost:8000", "origin": "http://localhost:8000"}, "POST", None),
    ({"host": "evil.com:8000"}, "GET", "host"),
    ({"host": "localhost:8000", "origin": "null"}, "POST", "origin"),
    ({"host": "localhost:8000", "origin": "http://localhost:9999"}, "POST", "origin"),
    ({"host": "localhost:8000", "origin": "https://localhost:8000"}, "POST", "origin"),
    ({"host": "localhost:8000", "sec-fetch-site": "cross-site"}, "POST", "site"),
    ({"host": "localhost:8000", "sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate"}, "GET", None),
    ({"host": "localhost:8000", "sec-fetch-site": "same-site", "sec-fetch-mode": "cors"}, "GET", "site"),
])
def test_cross_site_reason(mod, headers, method, reason):
    assert mod.Auth.cross_site_reason(make_request(headers, method=method)) == reason


def test_from_this_pc_and_client_ip(mod, monkeypatch):
    monkeypatch.setattr(mod.Auth, "proxy_port", None)
    local = make_request({"host": "localhost:8000"})
    assert mod.Auth.from_this_pc(local) and mod.Auth.is_local(local)
    fwd = make_request({"host": "localhost:8000", "x-forwarded-for": "100.1.2.3, 10.0.0.1"})
    assert not mod.Auth.from_this_pc(fwd)
    assert mod.Auth.client_ip(fwd) == "100.1.2.3"  # first entry, from a program on this PC
    lan = make_request({"x-forwarded-for": "1.2.3.4"}, client="192.168.1.9")
    assert mod.Auth.client_ip(lan) == "192.168.1.9"  # never believed from another device

    monkeypatch.setattr(mod.Auth, "proxy_port", 8001)
    via_proxy = make_request({"host": "localhost:8001", "x-forwarded-for": "6.6.6.6, 5.5.5.5"}, port=8001)
    assert mod.Auth.proxied(via_proxy) and not mod.Auth.from_this_pc(via_proxy)
    assert mod.Auth.client_ip(via_proxy) == "5.5.5.5"  # last entry, set by the proxy itself
    assert mod.Auth.is_https(via_proxy)
    direct = make_request({"host": "localhost:8000", "x-forwarded-for": "9.9.9.9"})
    assert mod.Auth.client_ip(direct) == "127.0.0.1"  # server mode: headers on the normal port ignored


# ---------------------------------------------------------------- sessions and passwords

def test_session_tokens(mod, tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    accounts = mod.Accounts(str(tmp_path / "accounts.db"), str(cfg))
    auth = mod.Auth(str(cfg), None, None, accounts)
    admin = accounts.admin()
    tok = auth.make_token(admin)
    assert auth.token_user(tok)["id"] == admin["id"]
    assert auth.token_user(tok[:-1] + ("0" if tok[-1] != "0" else "1")) is None  # bad signature
    assert auth.token_user("garbage") is None and auth.token_user(None) is None
    uid, ver, _, _ = tok.split(".")
    expired = f"{uid}.{ver}.1"
    assert auth.token_user(f"{expired}.{auth._sig(expired)}") is None
    assert mod.Auth(str(cfg), None, None, accounts).token_user(tok)  # secret kept in config.json


def test_password_hashing(mod):
    h = mod.hash_password("correct horse battery")
    assert mod.verify_password("correct horse battery", h)
    assert not mod.verify_password("wrong", h)
    assert mod.hash_password("same") != mod.hash_password("same")  # salted


def test_load_backend_needs_the_engine(mod):
    from types import SimpleNamespace
    assert mod.load_backend(SimpleNamespace(model="echo", llama_server=None)).name == "echo"
    with pytest.raises(ValueError, match="--llama-server"):
        mod.load_backend(SimpleNamespace(model="model.gguf", llama_server=None))


# ---------------------------------------------------------------- settings file writes

@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")
def test_settings_retry_sharing_violation(tmp_path, monkeypatch):
    from llmserver import accounts
    from unittest.mock import Mock
    path = str(tmp_path / "config.json")
    accounts.write_json(path, {"keep": 1})
    reader = Mock(side_effect=[PermissionError(), PermissionError(), open(path)])
    monkeypatch.setattr(accounts, "open", reader, raising=False)
    assert accounts.read_json(path) == {"keep": 1}
    reader.side_effect = PermissionError()
    with pytest.raises(PermissionError):
        accounts.read_json(path)
    with pytest.raises(PermissionError):
        accounts.update_json(path, lambda cfg: cfg.clear())
    assert reader.call_count == 19


def test_settings_file_is_never_seen_half_written(mod, tmp_path):
    import threading
    path = str(tmp_path / "config.json")
    cfg = {"session_secret": "ab" * 32, "api_keys": [{"id": str(i), "hash": "x" * 64} for i in range(30)]}
    mod.write_json(path, cfg)
    stop, bad = threading.Event(), []

    def writer():
        while not stop.is_set():
            mod.write_json(path, cfg)
    t = threading.Thread(target=writer)
    t.start()
    try:
        for _ in range(3000):
            if mod.read_json(path) != cfg:
                bad.append(1)
    finally:
        stop.set()
        t.join()
    assert not bad
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]  # no temporary files left


def test_settings_changes_at_the_same_time_all_land(mod, tmp_path):
    import threading
    path = str(tmp_path / "config.json")
    mod.write_json(path, {"keep": 1})
    ts = [threading.Thread(target=mod.update_json, args=(path, lambda c, i=i: c.setdefault("keys", []).append(i)))
          for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    cfg = mod.read_json(path)
    assert cfg["keep"] == 1 and sorted(cfg["keys"]) == list(range(20))


def test_unreadable_settings_file_is_never_overwritten(mod, tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"model": "m.gguf", "api_ke')  # damaged by hand
    with pytest.raises(ValueError):
        mod.update_json(str(path), lambda c: c.update(x=1))
    assert path.read_text() == '{"model": "m.gguf", "api_ke'


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_settings_file_stays_private(mod, tmp_path):
    import os
    path = tmp_path / "config.json"
    path.write_text("{}")
    os.chmod(path, 0o600)
    mod.write_json(str(path), {"session_secret": "x"})
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_stats_upgrades_legacy_requests_index(tmp_path, mod):
    import sqlite3

    path = str(tmp_path / "stats.db")
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE requests (ts REAL, day TEXT, client TEXT, model TEXT, endpoint TEXT,
                  prompt_tokens INTEGER, completion_tokens INTEGER, ms INTEGER, tps REAL, ok INTEGER)""")
    db.close()
    stats = mod.Stats(path)
    try:
        cols = stats.db.execute("PRAGMA index_info(idx_day_user)").fetchall()
        assert [col[2] for col in cols] == ["day", "user_id"]
        stats.record("client", "model", "chat", 10, 20, user_id="a")
        stats.record("client", "model", "chat", 5, 5, user_id="b")
        assert stats.today("a") == {"messages": 1, "tokens": 30, "extras": 0}
    finally:
        stats.db.close()


def test_top_indices_matches_stable_sort():
    import numpy as np
    from llmserver.knowledge import _top_indices

    rng = np.random.default_rng(2026)
    for size in (0, 1, 19, 20, 21, 10000):
        for scores in (rng.normal(size=size), rng.integers(-4, 4, size=size), np.ones(size)):
            np.testing.assert_array_equal(_top_indices(scores), np.argsort(-scores, kind="stable")[:20])


@pytest.mark.parametrize("expr,value", [
    ("gcd(12,180)", "12"), ("lcm(4,150)", "300"), ("hypot(300,400)", "500"), ("max(100,200,300)", "300"),
    ("max(1,200, 3,400)", "3400"), ("max(1,000, 5)", "1000"), ("max(2,050,3)", "2050"), ("min((1,500+1), 9,000)", "1501"),
    ("1,234,567 + 1", "1234568"), ("sqrt(1,000,000)", "1000"), ("round(1,234.567)", "1235"), ("log(1000, 10)", "3"),
])
def test_calculator_commas(expr, value):
    """A comma can separate thousands or arguments; the wrong guess gives a wrong number without an error."""
    from llmserver.builtin_tools import calculate
    assert calculate(expr) == value


@pytest.mark.parametrize("expr", ["log(1,500)", "max(1,000,2,500)", "min(1,200,3,400)", "max(5,100,20)", "max(1,200*2,3,400*2)"])
def test_calculator_refuses_unclear_commas(expr):
    """max(1,200,3,400) can mean 1200 and 3400 or four numbers: an error makes the model write it again."""
    from llmserver.builtin_tools import calculate
    with pytest.raises(ValueError, match="space after the comma"):
        calculate(expr)


def test_calculator_percentages():
    """200 + 15% is 230 on a phone and 200.15 in Excel: refused, like an unclear comma. The rest is clear."""
    from llmserver.builtin_tools import calculate
    for expr, value in [("15% * 80", "12"), ("200 + 15% * 80", "212"), ("100 * (1 + 8%)", "108"), ("1 - 12.5%", "0.875"),
                        ("20% + 5%", "0.25"), ("100% - 15% - 5%", "0.8"), ("10 % 3", "1"), ("500 * 8% / 12", "3.33333333333")]:
        assert calculate(expr) == value
    for expr, hint in [("1250000 + 10%", r"write \(...\) \* \(1 \+ 0.1\) for 10% more"),
                       ("(200 + 100) - 5%", r"\(1 - 0.05\) for 5% less")]:
        with pytest.raises(ValueError, match=hint):
            calculate(expr)


def test_chunks_keep_every_word():
    from llmserver.knowledge import chunk_text
    assert chunk_text("Door PIN: 4821") == [(None, "Door PIN: 4821")]
    assert chunk_text("4821") == [(None, "4821")]
    assert chunk_text("[Page 1]\nAnnex B\n\n[Page 2]\n17")[0] == (1, "Annex B") and chunk_text(" \n ") == []
    for n in range(150, 700):
        words = [f"w{i}" for i in range(n)]
        chunks = [t for _, t in chunk_text(" ".join(words))]
        assert " ".join(chunks).split() == words and max(map(len, chunks)) <= 900


@pytest.mark.parametrize("data,text", [
    ('<meta charset="windows-1252"><p>Caf\u00e9 \u2013 5 \u20ac'.encode("cp1252"), "Caf\u00e9 \u2013 5 \u20ac"),
    ('<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">\u6771\u4eac'.encode("cp932"), "\u6771\u4eac"),
    ('<meta charset="utf-8"><p>Caf\u00e9'.encode("cp1252"), "Caf\u00e9"),
    ('<meta charset="no-such">Caf\u00e9'.encode("cp1252"), "Caf\u00e9"),
    ("<p>Xin ch\u00e0o \u20ac".encode(), "Xin ch\u00e0o \u20ac"),
])
def test_page_encodings(data, text):
    from llmserver.websearch import page_encoding
    assert text in data.decode(page_encoding(data), "replace")
    assert page_encoding("ch\u00e0o \u20ac".encode()[:-1], cut=True) == "utf-8"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs a settable time zone")
def test_usage_days_when_the_clocks_change(tmp_path, monkeypatch):
    import calendar
    from llmserver import stats as stats_module
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    stats = stats_module.Stats(str(tmp_path / "stats.db"))
    try:
        for utc, since in [((2026, 3, 29, 22, 30, 0), "2026-03-29"),     # 00:30 on the 30th; the 29th had 23 hours
                           ((2026, 10, 25, 22, 30, 0), "2026-10-24")]:   # 23:30 on the 25th, which had 25
            now = calendar.timegm(utc)
            monkeypatch.setattr(stats_module.time, "time", lambda: now)
            assert stats.summary(2)["since"] == since
    finally:
        stats.db.close()
        monkeypatch.undo()
        time.tzset()
