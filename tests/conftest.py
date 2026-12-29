"""
Shared test helpers. Tests start real llm_server.py processes on free ports, each with its own
temporary folder (config.json, accounts.db, logs, knowledge base), and talk to them over HTTP.
The llama.cpp engine, Hugging Face, Brave/DuckDuckGo and tailscale are replaced by the fakes in
tests/fakes/. No GPU, model or internet is needed.

Run:  python -m pytest            (everything; browser tests skip if Playwright isn't installed)
      python -m pytest -m "not browser and not slow"   (fast API tests only)
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKES = Path(__file__).resolve().parent / "fakes"
SERVER = ROOT / "llm_server.py"
FAKE_ENGINE = FAKES / "fake_llama_server.py"
IS_WIN = os.name == "nt"
INSTALLERS = {ROOT / "dist" / "install.ps1": "windows", ROOT / "dist" / "install.sh": "linux"}
REMOTE = {"X-Forwarded-For": "192.168.1.50"}  # looks like another device (e.g. via Tailscale)


def pytest_configure(config):
    """A fresh clone has no installers yet, and some tests read them."""
    if not hasattr(config, "workerinput"):
        for built, folder in INSTALLERS.items():
            if not built.exists():
                subprocess.run([sys.executable, str(ROOT / folder / "build.py")], check=True, capture_output=True)


def pytest_addoption(parser):
    parser.addoption("--part", metavar="1/2", help="only one part of the test files: GitHub runs the parts side by side")


def pytest_collection_modifyitems(config, items):
    """Every second file is in the same part, so that a new file needs no list."""
    if part := config.getoption("--part"):
        number, parts = map(int, part.split("/"))
        if not 1 <= number <= parts:
            raise pytest.UsageError(f"--part {part}: there is no such part")
        mine = set(sorted({item.path for item in items})[number - 1::parts])
        config.hook.pytest_deselected(items=[item for item in items if item.path not in mine])
        items[:] = [item for item in items if item.path in mine]


def saved_summary(client):
    """Save a chat with an older exchange eligible for memory compaction."""
    path = "/app/v1/conversations/memory"
    messages = [{"role": "user", "text": "Port: 7211"},
                {"role": "assistant", "answer": "start " + "x" * 20000 + " FINAL_TRACE", "reasoning": "PRIVATE_THINK"},
                {"role": "user", "text": "Recent question"}, {"role": "assistant", "answer": "Recent reply"},
                {"role": "user", "text": "Latest question"}]
    saved = client.put(path, json={"messages": messages}).raise_for_status().json()
    return path + "/summary", {"revision": saved["revision"]}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url: str, timeout: float = 30, ok_status=("ok",)) -> dict:
    end, last = time.time() + timeout, None
    while time.time() < end:
        try:
            r = httpx.get(url, timeout=2)
            if r.status_code == 200:
                j = r.json() if "json" in r.headers.get("content-type", "") else {}
                last = j
                if not ok_status or j.get("status") in ok_status:
                    return j
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise TimeoutError(f"{url} not ready (last: {last})")


class Server:
    """A running llm_server.py. Use .get/.post (local = admin) or .remote() (another device)."""

    def __init__(self, folder: Path, args=(), env=None, config=None, wait_status=("ok",), port=None):
        self.dir = folder
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config = self.dir / "config.json"
        self.log_path = self.dir / "server.log"
        # A test that runs at the same time can take the port first. This server then ends, and the other one answers.
        for _ in range(1 if port else 3):
            self.port = port or free_port()
            if self._start(args, env, config):
                break
            self.stop()
        else:
            raise RuntimeError("server didn't start:\n" + self.log()[-3000:])
        self.url = f"http://127.0.0.1:{self.port}"
        try:
            self.health = wait_http(self.url + "/health", ok_status=wait_status)
        except TimeoutError:
            self.stop()
            raise RuntimeError("server didn't start:\n" + self.log()[-3000:])
        self.client = httpx.Client(base_url=self.url, timeout=60)

    def _start(self, args, env, config) -> bool:
        """False when the server ended before it had its port."""
        self.config.write_text(json.dumps({"port": self.port, **(config or {})}))
        cmd = [sys.executable, str(SERVER), "serve", "--port", str(self.port), "--config", str(self.config),
               "--log-dir", str(self.dir / "logs"), "--kb-dir", str(self.dir / "knowledge"), *map(str, args)]
        e = {**os.environ, "FAKE_LOAD_SECONDS": "0.3", "LLM_MCP_WORKER_PORT": "0", **(env or {})}
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if IS_WIN else 0
        self._log = open(self.log_path, "w")
        self.proc = subprocess.Popen(cmd, stdout=self._log, stderr=subprocess.STDOUT, env=e, creationflags=flags)
        end = time.time() + 30
        while "Started server process" not in self.log() and time.time() < end:
            if self.proc.poll() is not None:
                return False
            time.sleep(0.05)
        return True

    # ---- HTTP helpers
    def get(self, path, **kw):
        return self.client.get(path, **kw)

    def post(self, path, **kw):
        return self.client.post(path, **kw)

    def remote(self, cookies=None, headers=None) -> httpx.Client:
        """A client that looks like another device (forwarded, so never 'this PC')."""
        return httpx.Client(base_url=self.url, timeout=60, headers={**REMOTE, **(headers or {})},
                            cookies=cookies)

    def login(self, username, password) -> httpx.Client:
        c = self.remote()
        r = c.post("/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        # The cookie is marked Secure (real remote access is HTTPS via Tailscale); httpx won't
        # send Secure cookies over http, so carry it over explicitly.
        token = r.cookies.get("llm_session") or c.cookies.get("llm_session")
        c.cookies.clear()
        c.cookies.set("llm_session", token)
        return c

    def chat(self, content="hi", client=None, **body):
        c = client or self.client
        return c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": content}], **body})

    def stream(self, content="hi", client=None, **body):
        """Streams a chat; returns (text, list of parsed SSE events)."""
        c = client or self.client
        events, text = [], ""
        with c.stream("POST", "/v1/chat/completions",
                      json={"messages": [{"role": "user", "content": content}], "stream": True, **body}) as r:
            assert r.status_code == 200, r.read()
            for line in r.iter_lines():
                if line.startswith("data: {"):
                    j = json.loads(line[6:])
                    events.append(j)
                    for ch in j.get("choices", []):
                        text += (ch.get("delta") or {}).get("content") or ""
        return text, events

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")

    def engine_log(self) -> str:
        p = self.dir / "logs" / "llama-server.log"
        return p.read_text(errors="replace") if p.exists() else ""

    def engine_requests(self) -> list:
        out = []
        for line in self.engine_log().splitlines():
            if line.startswith('{"event": "chat"'):
                out.append(json.loads(line))
        return out

    def tool_rounds(self) -> list:
        """Requests that offer tools or return their results, excluding plan and review calls."""
        return [r for r in self.engine_requests() if r["tools"] or r["role"] == "tool"]

    def stop(self):
        if self.proc.poll() is None:
            # A polite stop lets the server shut its engines down too.
            if IS_WIN:
                self.proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self.proc.terminate()
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        self._log.close()


@pytest.fixture
def make_server(tmp_path):
    """make_server(*args, env=..., config=..., name=...) -> Server (stopped after the test)."""
    servers = []

    def make(*args, env=None, config=None, name=None, wait_status=("ok",), port=None):
        s = Server(tmp_path / (name or f"srv{len(servers)}"), args, env, config, wait_status, port)
        servers.append(s)
        return s
    yield make
    for s in servers:
        s.stop()


def set_password(server: Server, password: str, user: str = None):
    """Sets a password with the real CLI (like the Start-menu 'Set password')."""
    cmd = [sys.executable, str(SERVER), "set-password", "--config", str(server.config)]
    if user:
        cmd += ["--user", user]
    subprocess.run(cmd, env={**os.environ, "LLM_NEW_PASSWORD": password}, check=True, capture_output=True)


class FakeService:
    def __init__(self, script: str):
        self.port = free_port()
        self.proc = subprocess.Popen([sys.executable, str(FAKES / script), str(self.port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url = f"http://127.0.0.1:{self.port}"
        end = time.time() + 10
        while time.time() < end:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(f"{script} didn't start")

    def stop(self):
        self.proc.kill()
        self.proc.wait(5)


@pytest.fixture(scope="session")
def fake_hf():
    s = FakeService("fake_hf.py")
    yield s
    s.stop()


@pytest.fixture(scope="session")
def fake_search():
    s = FakeService("fake_search.py")
    yield s
    s.stop()


# ---------------------------------------------------------------- sample documents

def write_gguf(path: Path, arch: str = "qwen35", vocab: int = 300, experts: int = 0, size: int = 0,
               tokenizer: str = "gpt2", width: int = 2560, made_for: int = 0) -> Path:
    """A header-only GGUF file (no tensors) with what draft.py reads; padded (sparse) to size bytes.
    `made_for`: a vision file for models of that width."""
    import struct

    def s(t: str) -> bytes:
        b = t.encode()
        return struct.pack("<Q", len(b)) + b
    kv = [(s("general.architecture"), 8, s(arch)), (s("general.name"), 8, s(path.stem)),
          (s(f"{arch}.embedding_length"), 4, struct.pack("<I", width))]
    if made_for:
        kv += [(s("general.type"), 8, s("mmproj")), (s("clip.vision.projection_dim"), 4, struct.pack("<I", made_for))]
    kv += [(s("tokenizer.ggml.model"), 8, s(tokenizer)), (s("tokenizer.ggml.pre"), 8, s("qwen35")),
           (s("tokenizer.ggml.eos_token_id"), 4, struct.pack("<I", vocab - 1)),
           (s("tokenizer.ggml.tokens"), 9, struct.pack("<IQ", 8, vocab) + b"".join(s(f"t{i}") for i in range(vocab))),
           (s(f"{arch}.block_count"), 4, struct.pack("<I", 2))]
    if experts:
        kv.append((s(f"{arch}.expert_count"), 4, struct.pack("<I", experts)))
    with open(path, "wb") as f:
        f.write(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv)))
        for k, t, v in kv:
            f.write(k + struct.pack("<I", t) + v)
        if size and f.tell() < size:
            f.truncate(size)
    return path


def make_pdf(path: Path, pages):
    """Writes a minimal valid PDF with one line of text per page (no extra libraries)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


@pytest.fixture(scope="session")
def docs(tmp_path_factory) -> dict:
    """Sample files: handbook.txt, recipe.md, plan.docx, budget.xlsx, report.pdf, app.exe."""
    import docx
    import openpyxl
    d = tmp_path_factory.mktemp("docs")
    (d / "handbook.txt").write_text(
        "Employee handbook\n\nVacation policy: every employee gets 25 days of paid vacation per year. "
        "Unused days can be carried over until March 31.\n\nRemote work: staff may work from home up to "
        "three days per week with manager approval.", encoding="utf-8")
    (d / "recipe.md").write_text("# Banana bread\n\nMash three ripe bananas, mix with 80 g melted butter, "
                                 "150 g sugar and one egg. Bake at 175 C for 60 minutes.", encoding="utf-8")
    doc = docx.Document()
    doc.add_heading("Quarterly plan", 1)
    doc.add_paragraph("Launch the beta in March.")
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "Owner", "Task", "Ana", "Docs"
    doc.save(d / "plan.docx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    for row in (["Item", "Cost"], ["GPU", 499], ["Power", 60]):
        ws.append(row)
    wb.save(d / "budget.xlsx")
    make_pdf(d / "report.pdf", ["Revenue grew 12 percent in Q3.", "Page two has the outlook for Q4."])
    (d / "app.exe").write_bytes(b"MZ\x00\x00binary")
    return {p.name: p for p in d.iterdir()}
