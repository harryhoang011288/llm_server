#!/usr/bin/env python3
"""
llm_server.py - a small self-hosted LLM server.

Engines (picked from --model / --llama-server):
  * llama-server       --llama-server ./engine/llama-server.exe --model ./models/model.gguf
                       (runs the official llama.cpp server as the engine; used by the
                        Windows and Linux installers; --device cpu runs it without a GPU)
  * Echo (testing)     --model echo   (no model, repeats your message)

Features: chat web app at /, OpenAI- and Ollama-compatible APIs, web search and knowledge
base tools, accounts with per-member limits, API keys, request queue with parallel replies,
model manager, usage stats, backups. See README.md and CLAUDE.md.

Run:
  python llm_server.py serve --model echo
  python llm_server.py chat  --model ./models/model.gguf
"""

import argparse
import asyncio
import atexit
import json
import os
import sys
import re
import shlex
import socket
import sqlite3
import subprocess
import threading
import time
import uuid
from typing import Iterator, List, Optional, Union

HERE = os.path.dirname(os.path.abspath(__file__))


# =============================================================== backends

class Backend:
    """A backend turns a chat (list of messages) into streamed text."""

    name = "base"
    parallel_ok = False     # may run several replies at the same time
    vision = False          # accepts images in messages
    ctx: Optional[int] = None  # context length, if known

    def stream(self, messages: List[dict], cancel: threading.Event,
               max_tokens: int = 512, temperature: float = 0.7,
               top_p: float = 0.9, template_kwargs: Optional[dict] = None) -> Iterator[str]:
        raise NotImplementedError


def text_only(messages: List[dict]) -> List[dict]:
    """Turns OpenAI-style content lists (text + images) into plain text."""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            c = "\n".join(p.get("text", "") for p in c if p.get("type") == "text")
        out.append({**m, "content": c})
    return out


class EchoBackend(Backend):
    """Fake model for testing the server and UI without a GPU."""

    name = "echo"
    parallel_ok = True
    vision = True
    ctx = 8192

    def stream(self, messages, cancel, max_tokens=512, template_kwargs=None, tools=None, **_):
        names = [t["function"]["name"] for t in tools or []]
        if "search_documents" in names and messages[-1]["role"] == "user" and "docs" in str(messages[-1]["content"]).lower():
            q = text_only(messages[-1:])[0]["content"].lower().replace("docs", "").strip(" ?")
            yield {"tool_calls": [{"id": "call_d", "type": "function",
                                   "function": {"name": "search_documents", "arguments": json.dumps({"query": q})}}]}
            return
        if "web_search" in names and messages[-1]["role"] == "user" and "search" in str(messages[-1]["content"]).lower():
            q = text_only(messages[-1:])[0]["content"].lower().replace("search", "").strip()
            yield {"tool_calls": [{"id": "call_1", "type": "function",
                                   "function": {"name": "web_search", "arguments": json.dumps({"query": q})}}]}
            return
        if messages and messages[-1]["role"] == "tool":
            for w in ("According to the search results [1], here is the answer.").split(" "):
                time.sleep(0.03)
                yield w + " "
            yield {"finish_reason": "stop"}
            return
        raw = messages[-1]["content"] if messages else ""
        n_img = sum(1 for p in raw if p.get("type") == "image_url") if isinstance(raw, list) else 0
        last = text_only(messages[-1:])[0]["content"] if messages else ""
        if n_img:
            last += f" (plus {n_img} image{'s' if n_img > 1 else ''})"
        if messages and messages[-1]["role"] == "assistant":  # continuing a cut-off reply
            last = "... and that is the rest of the echo."
        t0, n, finish = time.time(), 0, "stop"
        # Pretend reasoning (when thinking is on) to test the reasoning panel.
        if (template_kwargs or {}).get("enable_thinking"):
            yield "<think>"
            for w in "The user wants an echo. I will repeat their message.".split(" "):
                time.sleep(0.02)
                yield w + " "
            yield "</think>"
        words = f"You said: {last}".split(" ")
        if messages and messages[-1]["role"] == "assistant":
            words = last.split(" ")
        if len(words) > max_tokens:
            finish = "length"
        for i, w in enumerate(words[:max_tokens]):
            if cancel.is_set():
                return
            time.sleep(0.05)
            n += 1
            yield w if i == 0 else " " + w
        prompt = sum(len(str(m["content"]).split()) for m in text_only(messages))
        yield {"usage": {"prompt_tokens": prompt, "completion_tokens": n,
                         "total_tokens": prompt + n}, "finish_reason": finish,
               "tokens_per_second": round(n / max(time.time() - t0, 1e-6), 1)}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_ENGINES = set()  # every llama-server process we started and haven't stopped yet


def stop_all_engines():
    for e in list(_ENGINES):
        e.close()


class LlamaServerBackend(Backend):
    """Runs the official llama.cpp server (llama-server) privately and streams from it.

    Reasoning that llama-server returns separately (reasoning_content) is wrapped
    in <think>...</think> so clients and the web page see one consistent format.
    """

    def __init__(self, exe: str, model: str, n_ctx: int, gpu_layers: int,
                 extra_args: str = "", log_dir: Optional[str] = None,
                 mmproj: Optional[str] = None, chat: bool = True,
                 log_name: str = "llama-server.log", parallel: int = 1, threads: int = 0,
                 cache_ram_mb: Optional[int] = None):
        import httpx

        self.parallel_ok = True
        self.parallel = max(1, int(parallel or 1))
        self.name = os.path.basename(model)
        self.ctx = n_ctx
        self.vision = bool(mmproj)
        port = _free_port()
        self.base = f"http://127.0.0.1:{port}"
        launcher = [sys.executable, exe] if exe.lower().endswith(".py") else [exe]  # .py = test fake
        cmd = launcher + ["-m", model, "-c", str(n_ctx),
               "-ngl", str(999 if gpu_layers < 0 else gpu_layers),
               "--host", "127.0.0.1", "--port", str(port)]
        self.device = "cpu" if gpu_layers == 0 else "gpu"
        if threads and threads > 0:  # 0 = llama.cpp's own choice (the physical cores)
            cmd += ["-t", str(threads)]
        if cache_ram_mb is not None:  # llama-server keeps old prompts in RAM, up to 8 GB by default
            cmd += ["--cache-ram", str(int(cache_ram_mb))]
        if chat:
            cmd.append("--jinja")
            # Slots for replies at the same time. With more than one, the context is a
            # shared pool (unified KV cache), so a single conversation can still use all of it.
            cmd += ["-np", str(self.parallel)] + (["--kv-unified"] if self.parallel > 1 else [])
        if mmproj and chat:  # vision projector: lets the model read images
            cmd += ["--mmproj", mmproj]
        cmd += shlex.split(extra_args, posix=(os.name != "nt"))

        log_dir = log_dir or os.path.join(HERE, "..", "logs")
        os.makedirs(log_dir, exist_ok=True)
        self.log_path = os.path.join(log_dir, log_name)
        log = open(self.log_path, "w", encoding="utf-8", errors="replace")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        print("Starting engine:", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=flags)
        _ENGINES.add(self)  # tracked even while still loading, so shutdown can stop it
        atexit.register(self.close)
        self.client = httpx.Client(timeout=httpx.Timeout(None, connect=10))

        # Wait for the model to load (llama-server answers 503 while loading).
        deadline = time.time() + 900
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError("llama-server exited while loading:\n" + self._log_tail())
            try:
                if self.client.get(self.base + "/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                self.close()
                raise RuntimeError("llama-server did not become ready in 15 minutes")
            time.sleep(1)

    def embed(self, texts: List[str]) -> List[List[float]]:
        r = self.client.post(self.base + "/v1/embeddings", json={"input": texts}, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"embedding engine error {r.status_code}: {r.text[:300]}")
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        return [d["embedding"] for d in data]

    def _log_tail(self, n=25) -> str:
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-n:])
        except OSError:
            return "(no log)"

    def close(self):
        _ENGINES.discard(self)
        if getattr(self, "proc", None) and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()  # e.g. a frozen engine
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass

    def stream(self, messages, cancel, max_tokens=512, temperature=0.7, top_p=0.9,
               template_kwargs=None, tools=None, tool_choice=None, parallel_tool_calls=None):
        if not self.vision:
            messages = text_only(messages)
        body = {"messages": messages, "stream": True, "max_tokens": max_tokens,
                "temperature": temperature, "top_p": top_p,
                "stream_options": {"include_usage": True}}
        stats, calls = {}, {}
        if template_kwargs:  # e.g. {"enable_thinking": false} for Qwen3.5
            body["chat_template_kwargs"] = template_kwargs
        if tools:
            body["tools"] = tools
            if tool_choice is not None:
                body["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                body["parallel_tool_calls"] = parallel_tool_calls
        in_think = False
        # Leaving this block closes the connection, which stops llama-server generating.
        with self.client.stream("POST", self.base + "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                raise RuntimeError(f"engine error {r.status_code}: {r.read().decode()[:300]}")
            for line in r.iter_lines():
                if cancel.is_set():
                    return
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                j = json.loads(data)
                if "error" in j:
                    raise RuntimeError(str(j["error"]))
                if j.get("usage"):
                    stats["usage"] = j["usage"]
                tps = (j.get("timings") or {}).get("predicted_per_second")
                if tps:
                    stats["tokens_per_second"] = round(tps, 1)
                choices = j.get("choices") or []
                if not choices:
                    continue
                if choices[0].get("finish_reason"):
                    stats["finish_reason"] = choices[0]["finish_reason"]  # "length" = hit max tokens
                delta = choices[0].get("delta") or {}
                for tc in delta.get("tool_calls") or []:  # streamed in fragments
                    c = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                    c["id"] = tc.get("id") or c["id"]
                    fn = tc.get("function") or {}
                    c["function"]["name"] += fn.get("name") or ""
                    c["function"]["arguments"] += fn.get("arguments") or ""
                reasoning, content = delta.get("reasoning_content"), delta.get("content")
                if reasoning:
                    if not in_think:
                        in_think = True
                        yield "<think>"
                    yield reasoning
                if content:
                    if in_think:
                        in_think = False
                        yield "</think>"
                    yield content
        if in_think:
            yield "</think>"
        if calls:
            yield {"tool_calls": [calls[i] for i in sorted(calls)]}
        if stats:
            yield stats  # usage + speed, sent to the client at the end


WATCHDOG_INTERVAL = float(os.environ.get("LLM_WATCHDOG_INTERVAL", 10))   # seconds between checks
WATCHDOG_MISSES = int(os.environ.get("LLM_WATCHDOG_MISSES", 6))          # failed checks = hung
WATCHDOG_BACKOFF = [float(x) for x in os.environ.get("LLM_WATCHDOG_BACKOFF", "5,15,30,60,120").split(",")]
WATCHDOG_MAX, WATCHDOG_WINDOW = 5, 600  # at most 5 restarts in 10 minutes, then give up


class ModelHolder(Backend):
    """Loads a backend in the background so the web server can start right away, and
    (with the llama.cpp engine) watches it: if the engine exits, stops answering or
    fails to load, it is restarted, at most 5 times in 10 minutes."""

    def __init__(self, args):
        self.args = args
        self.backend: Optional[Backend] = None
        self.error: Optional[str] = None
        self.watch = {"restarts": 0, "last": None, "gave_up": False}
        self._recent = []  # times of recent automatic restarts
        threading.Thread(target=self._load, daemon=True).start()
        if getattr(args, "llama_server", None):
            threading.Thread(target=self._watchdog, daemon=True).start()

    def _watchdog(self):
        misses = 0
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            if self.watch["gave_up"] or self.status == "loading":
                misses = 0
                continue
            problem = None
            b = self.backend
            if self.status == "error":
                problem = "the model failed to load"
            elif isinstance(b, LlamaServerBackend):
                if b.proc.poll() is not None:
                    problem = f"the engine exited unexpectedly (code {b.proc.returncode})"
                else:
                    try:
                        b.client.get(b.base + "/health", timeout=10)
                        misses = 0  # any answer (even "busy") means it's alive
                    except Exception:
                        misses += 1
                        if misses >= WATCHDOG_MISSES:
                            problem = "the engine stopped responding"
            if problem:
                misses = 0
                self._auto_restart(problem)

    def _auto_restart(self, reason: str):
        now = time.time()
        self._recent = [t for t in self._recent if now - t < WATCHDOG_WINDOW]
        detail = self.error or ""
        if len(self._recent) >= WATCHDOG_MAX:
            self.watch["gave_up"] = True
            self.close()
            self.backend = None
            self.error = (f"The engine keeps failing ({reason}). The watchdog stopped after "
                          f"{WATCHDOG_MAX} restarts in 10 minutes. Check "
                          f"{os.path.join('logs', 'llama-server.log')}, then restart the server "
                          "(tray menu on a PC, Restart-Service LLMServer or systemctl restart llm-server on a server).")
            print("Watchdog: giving up:", reason)
            return
        delay = WATCHDOG_BACKOFF[min(len(self._recent), len(WATCHDOG_BACKOFF) - 1)]
        self._recent.append(now)
        self.watch["restarts"] += 1
        self.watch["last"] = {"time": now, "reason": reason, "detail": detail[:300]}
        print(f"Watchdog: {reason}; restarting the engine in {delay:.0f} s")
        time.sleep(delay)
        self._respawn()

    def _respawn(self):
        old, self.backend, self.error = self.backend, None, None  # status becomes "loading" at once
        if old and hasattr(old, "close"):
            old.close()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            self.backend = load_backend(self.args)
            print(f"Model ready: {self.backend.name}")
        except Exception as e:
            self.error = str(e)
            print("Model failed to load:", e)

    @property
    def status(self) -> str:
        return "ok" if self.backend else ("error" if self.error else "loading")

    @property
    def vision(self) -> bool:
        return bool(self.backend and self.backend.vision)

    @property
    def ctx(self):
        return self.backend.ctx if self.backend else None

    @property
    def parallel_ok(self) -> bool:
        return bool(self.backend and self.backend.parallel_ok)

    @property
    def name(self) -> str:
        if self.backend:
            return self.backend.name
        return os.path.basename(self.args.model)

    def close(self):
        if self.backend and hasattr(self.backend, "close"):
            self.backend.close()

    def switch(self, model: str, mmproj: Optional[str]):
        """Unloads the current model and loads another one in the background."""
        self.watch["gave_up"], self._recent = False, []  # a deliberate change gets a fresh start
        self.args.model, self.args.mmproj = model, mmproj
        self._respawn()

    def stream(self, messages, cancel, **opts):
        if not self.backend:
            raise RuntimeError(self.error or "Model is still loading")
        return self.backend.stream(messages, cancel, **opts)


def prompt_cache_mb(device: str, ram_gb: Optional[float]) -> int:
    """RAM for llama-server's prompt cache (reused conversation prefixes). Its default, 8 GB, can
    use up a CPU-only machine's memory next to the model: there it gets an eighth of RAM (at most
    2 GB); with a GPU a quarter of RAM (at most the default 8 GB)."""
    if not ram_gb:
        return 1024 if device == "cpu" else 4096
    if device == "cpu":
        return max(256, min(2048, int(ram_gb * 1024 / 8)))
    return max(512, min(8192, int(ram_gb * 1024 / 4)))


def load_backend(args) -> Backend:
    if args.model == "echo":
        return EchoBackend()
    if args.llama_server:
        print(f"Loading {args.model} with llama-server (GPU layers: {args.gpu_layers}) ...")
        return LlamaServerBackend(args.llama_server, args.model, args.ctx,
                                  args.gpu_layers, args.llama_args, args.log_dir,
                                  args.mmproj, parallel=getattr(args, "parallel", 1),
                                  threads=getattr(args, "threads", 0),
                                  cache_ram_mb=prompt_cache_mb("cpu" if args.gpu_layers == 0 else "gpu",
                                                               system_memory()))
    raise ValueError(f"--model {args.model}: models run on the llama.cpp engine; pass "
                     "--llama-server path/to/llama-server (or --model echo for testing)")


# =============================================================== web search

BRAVE_ENDPOINT = os.environ.get("BRAVE_ENDPOINT", "https://api.search.brave.com/res/v1/web/search")
DDG_ENDPOINT = os.environ.get("DDG_ENDPOINT", "https://html.duckduckgo.com/html/")
SETTINGS = {"brave_api_key": os.environ.get("BRAVE_API_KEY", "")}  # filled from the settings file

WEB_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web. Use it when the question needs current or specific facts you may "
            "not know or that may have changed: news, prices, versions, releases, events, people, "
            "opening hours, sports results. Don't use it for general knowledge, math, coding, "
            "writing or chit-chat."),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string",
                                     "description": "A short search query, as typed into a search engine"}},
            "required": ["query"],
        },
    },
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) llm-server/1.0"}


def html_to_text(html: str) -> str:
    import html as htmllib
    html = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer|form)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", html)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", html))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def search_brave(query: str, key: str, n: int = 5) -> List[dict]:
    import httpx
    r = httpx.get(BRAVE_ENDPOINT, params={"q": query, "count": n},
                  headers={"Accept": "application/json", "X-Subscription-Token": key}, timeout=10)
    r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "snippet": html_to_text(x.get("description", ""))}
            for x in (r.json().get("web") or {}).get("results", [])[:n]]


def search_ddg(query: str, n: int = 5) -> List[dict]:
    import httpx
    from urllib.parse import parse_qs, unquote, urlparse
    r = httpx.post(DDG_ENDPOINT, data={"q": query}, headers=UA, timeout=10, follow_redirects=True)
    r.raise_for_status()
    out = []
    blocks = re.split(r'class="result results_links', r.text)[1:]
    for b in blocks:
        m = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not m:
            continue
        href = m.group(1).replace("&amp;", "&")
        if "uddg=" in href:  # DuckDuckGo redirect link
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/y.js" in href:  # ad
            continue
        s = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', b, re.S)
        out.append({"title": html_to_text(m.group(2)), "url": href,
                    "snippet": html_to_text(s.group(1)) if s else ""})
        if len(out) >= n:
            break
    return out


class BlockedAddress(Exception):
    """A page address that web search must not fetch (this PC, the home network, ...)."""


def public_ip(ip: str) -> bool:
    """True only for addresses on the public internet. Refuses loopback, private (LAN),
    link-local, CGNAT/Tailscale (100.64.0.0/10), multicast, reserved and unspecified
    addresses, also when wrapped in IPv6 (IPv4-mapped, NAT64, 6to4, Teredo)."""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if a.version == 6:
        inner = []
        if a.ipv4_mapped:
            inner.append(a.ipv4_mapped)
        if a in ipaddress.ip_network("64:ff9b::/96") or a in ipaddress.ip_network("64:ff9b:1::/48"):
            inner.append(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF))
        if a.sixtofour:
            inner.append(a.sixtofour)
        if a.teredo:
            inner.extend(a.teredo)
        if inner:
            return all(public_ip(str(x)) for x in inner)
    if (a.is_loopback or a.is_private or a.is_link_local or a.is_multicast or a.is_reserved
            or a.is_unspecified or (a.version == 6 and a.is_site_local)):
        return False
    if a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return a.is_global


def _fetch_exceptions() -> set:
    """Test-only: 'ip:port' pairs that may be fetched although not public (LLM_FETCH_ALLOW_PRIVATE,
    comma-separated). Unset in normal use, so every non-public address is refused."""
    return {x.strip().lower() for x in os.environ.get("LLM_FETCH_ALLOW_PRIVATE", "").split(",") if x.strip()}


def resolve_public(host: str, port: int) -> str:
    """Resolves host and returns one address to connect to. Raises BlockedAddress if any of
    its addresses isn't public, so a name can't mix a public and a private answer."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise BlockedAddress(f"can't resolve {host}: {e}")
    ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not ips:
        raise BlockedAddress(f"no address for {host}")
    allowed = _fetch_exceptions()
    for ip in ips:
        key = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
        if not public_ip(ip) and key.lower() not in allowed:
            raise BlockedAddress(f"{host} is not a public address ({ip})")
    return ips[0]


def safe_get(url: str, headers: Optional[dict] = None, timeout: float = 6, max_redirects: int = 5,
             max_bytes: int = 5_000_000):
    """GET for addresses found on the web (search results, links read by a tool). Only public
    addresses are fetched: the name is resolved and checked, then the connection goes to that
    checked address (with the original Host header and TLS name), so DNS can't switch to a
    private address between the check and the connection. Redirects are followed by hand and
    checked the same way. Connects directly (no system proxy): a proxy would connect to the
    address itself. Reads at most max_bytes of the body (the rest is dropped); the response's
    final address is in .url_final."""
    import httpx
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for _ in range(max_redirects + 1):
            u = httpx.URL(url)
            if u.scheme not in ("http", "https") or not u.host:
                raise BlockedAddress(f"not a web address: {url[:100]}")
            port = u.port or (443 if u.scheme == "https" else 80)
            ip = resolve_public(u.host, port)
            h = dict(headers or {})
            h["Host"] = u.netloc.decode("ascii")
            ext = {"sni_hostname": u.host} if u.scheme == "https" else {}
            req = client.build_request("GET", u.copy_with(host=ip), headers=h, extensions=ext)
            r = client.send(req, stream=True)
            try:
                if r.is_redirect and r.headers.get("location"):
                    url = str(u.join(r.headers["location"]))
                    continue
                body = bytearray()
                for part in r.iter_bytes():
                    body += part
                    if len(body) >= max_bytes:
                        del body[max_bytes:]
                        break
            finally:
                r.close()
            # A plain response with the (already decoded) body, so .text/.content work as usual.
            hdrs = [(k, v) for k, v in r.headers.multi_items()
                    if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
            out = httpx.Response(r.status_code, headers=hdrs, content=bytes(body), request=r.request)
            out.url_final = str(u)
            out.truncated = len(body) >= max_bytes
            return out
    raise BlockedAddress("too many redirects")


def fetch_page_text(url: str, limit: int = 1500) -> str:
    try:
        r = safe_get(url, headers=UA, timeout=6)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
            return ""
        return html_to_text(r.text[:400_000])[:limit]
    except Exception:
        return ""


def web_search(query: str) -> List[dict]:
    """Searches (Brave if a key is set, else DuckDuckGo) and reads the top pages."""
    from concurrent.futures import ThreadPoolExecutor
    results, key = [], SETTINGS.get("brave_api_key")
    if key:
        try:
            results = search_brave(query, key)
        except Exception as e:
            print("Brave search failed, using DuckDuckGo:", e)
    if not results:
        results = search_ddg(query)
    with ThreadPoolExecutor(3) as pool:
        texts = list(pool.map(fetch_page_text, [r["url"] for r in results[:3]]))
    for r, t in zip(results, texts):
        r["text"] = t
    return results


# =============================================================== knowledge base

KB = None  # the server's KnowledgeBase, set at startup


def chunk_text(text: str, size: int = 900, overlap: int = 150):
    """Splits text into overlapping passages, keeping PDF page numbers: [(page, text)]."""
    parts = re.split(r"\[Page (\d+)\]\n", text)
    segments = [(None, parts[0])] + [(int(parts[i]), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    out = []
    for page, seg in segments:
        cur = ""
        for para in re.split(r"\n\s*\n", seg):
            para = para.strip()
            if not para:
                continue
            while len(para) > size:  # very long paragraph: cut at a sentence or space
                cut = max(para.rfind(". ", 0, size), para.rfind(" ", 0, size))
                cut = cut + 1 if cut > size // 2 else size
                piece, para = para[:cut].strip(), para[cut:].strip()
                if cur:
                    out.append((page, cur))
                    cur = ""
                out.append((page, piece))
            if cur and len(cur) + len(para) + 2 > size:
                out.append((page, cur))
                tail = cur[-overlap:]
                cur = tail[tail.find(" ") + 1:] + "\n\n" + para if " " in tail else para
            else:
                cur = (cur + "\n\n" + para) if cur else para
        if cur.strip():
            out.append((page, cur.strip()))
    return [(p, t) for p, t in out if len(t) >= 20]


class KnowledgeBase:
    """Documents uploaded by the owner, split into passages and searched by meaning
    (embeddings, if an embedding model runs) and by keywords (SQLite full-text search)."""

    def __init__(self, folder: str, embedder: Optional["EmbedHolder"]):
        import queue
        self.dir = os.path.abspath(folder)
        self.files = os.path.join(self.dir, "files")
        os.makedirs(self.files, exist_ok=True)
        self.embedder = embedder
        self.db = sqlite3.connect(os.path.join(self.dir, "knowledge.db"), check_same_thread=False)
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS collections (name TEXT PRIMARY KEY, created REAL);
                CREATE TABLE IF NOT EXISTS docs (id TEXT PRIMARY KEY, collection TEXT, name TEXT,
                    path TEXT, size INTEGER, added REAL, status TEXT, error TEXT,
                    chunks INTEGER DEFAULT 0, embed_model TEXT);
                CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT,
                    collection TEXT, page INTEGER, text TEXT, emb BLOB);
                CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks',
                    content_rowid='id', tokenize='unicode61 remove_diacritics 2');
                CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END;
                CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
            """)
            self.db.commit()
        self.queue = queue.Queue()
        self.progress = {}  # doc id -> [done, total]
        self._vectors = {}  # collection -> (chunk ids, matrix) cache
        with self.lock:
            pending = [r[0] for r in self.db.execute(
                "SELECT id FROM docs WHERE status IN ('queued', 'indexing')")]
        for did in pending:
            self.queue.put(did)
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._upgrade_embeddings, daemon=True).start()

    # ---- embeddings
    def _embed_ready(self, wait: float = 0) -> bool:
        """True when the embedding model can be used (optionally waits while it loads)."""
        end = time.time() + wait
        while self.embedder and self.embedder.status == "loading" and time.time() < end:
            time.sleep(1)
        return bool(self.embedder and self.embedder.status == "ok")

    def _prefix(self, kind: str) -> str:  # nomic models are trained with these
        name = (self.embedder.name if self.embedder else "").lower()
        return {"doc": "search_document: ", "query": "search_query: "}[kind] if "nomic" in name else ""

    def _upgrade_embeddings(self):
        """Re-indexes documents made without (or with a different) embedding model."""
        if not self._embed_ready(wait=900):
            return
        with self.lock:
            stale = [r[0] for r in self.db.execute(
                "SELECT id FROM docs WHERE status = 'ready' AND IFNULL(embed_model, '') != ?",
                (self.embedder.name,))]
            for did in stale:
                self.db.execute("UPDATE docs SET status = 'queued' WHERE id = ?", (did,))
            self.db.commit()
        for did in stale:
            self.queue.put(did)

    # ---- collections and documents
    @staticmethod
    def clean_name(name: str) -> str:
        name = re.sub(r"[^\w .\-]+", "", str(name or "")).strip(" .")[:40]
        if not name:
            raise ValueError("Use letters, digits, spaces, dots or dashes in the name")
        return name

    def collections(self) -> List[dict]:
        with self.lock:
            rows = self.db.execute("""
                SELECT c.name, COUNT(d.id), IFNULL(SUM(d.chunks), 0), IFNULL(SUM(d.size), 0)
                FROM collections c LEFT JOIN docs d ON d.collection = c.name
                GROUP BY c.name ORDER BY c.name COLLATE NOCASE""").fetchall()
        return [{"name": r[0], "docs": r[1], "chunks": r[2], "size": r[3]} for r in rows]

    def create_collection(self, name: str) -> str:
        name = self.clean_name(name)
        with self.lock:
            if self.db.execute("SELECT 1 FROM collections WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                raise ValueError("A collection with that name already exists")
            self.db.execute("INSERT INTO collections VALUES (?, ?)", (name, time.time()))
            self.db.commit()
        os.makedirs(os.path.join(self.files, name), exist_ok=True)
        return name

    def delete_collection(self, name: str):
        with self.lock:
            for (did,) in self.db.execute("SELECT id FROM docs WHERE collection = ?", (name,)).fetchall():
                self.delete_doc(did)
            self.db.execute("DELETE FROM collections WHERE name = ?", (name,))
            self.db.commit()
        import shutil
        shutil.rmtree(os.path.join(self.files, name), ignore_errors=True)
        self._vectors.pop(name, None)

    def docs(self, collection: Optional[str] = None) -> List[dict]:
        sql = "SELECT id, collection, name, size, added, status, error, chunks, embed_model FROM docs"
        args = ()
        if collection:
            sql, args = sql + " WHERE collection = ?", (collection,)
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY name COLLATE NOCASE", args).fetchall()
        keys = ["id", "collection", "name", "size", "added", "status", "error", "chunks", "embed_model"]
        out = [dict(zip(keys, r)) for r in rows]
        for d in out:
            if d["id"] in self.progress:
                d["progress"] = self.progress[d["id"]]
            d["search"] = "meaning + keywords" if d["embed_model"] else "keywords only"
        return out

    def add_file(self, collection: str, filename: str, data: bytes) -> str:
        filename = os.path.basename(filename or "file").strip() or "file"
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in TEXT_EXTS | {"pdf", "docx", "xlsx", "xlsm"}:
            raise ValueError(f"{filename}: .{ext or '?'} files aren't supported "
                             "(use PDF, Word .docx, Excel .xlsx, or text/Markdown/CSV/code files)")
        if len(data) > 50 * 1024 * 1024:
            raise ValueError(f"{filename} is larger than 50 MB")
        with self.lock:
            if not self.db.execute("SELECT 1 FROM collections WHERE name = ?", (collection,)).fetchone():
                raise ValueError("Unknown collection")
            old = self.db.execute("SELECT id FROM docs WHERE collection = ? AND name = ?",
                                  (collection, filename)).fetchone()
        if old:  # same name again: replace it
            self.delete_doc(old[0])
        folder = os.path.join(self.files, collection)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, filename)
        with open(path, "wb") as f:
            f.write(data)
        did = uuid.uuid4().hex[:12]
        with self.lock:
            self.db.execute("INSERT INTO docs (id, collection, name, path, size, added, status) "
                            "VALUES (?, ?, ?, ?, ?, ?, 'queued')",
                            (did, collection, filename, path, len(data), time.time()))
            self.db.commit()
        self.queue.put(did)
        return did

    def _locate(self, path: str, collection: str, name: str) -> str:
        """The stored file path, or where it is now if the data folder moved (or was restored)."""
        if path and os.path.isfile(path):
            return path
        return os.path.join(self.files, collection, name)

    def delete_doc(self, did: str):
        with self.lock:
            row = self.db.execute("SELECT path, collection, name FROM docs WHERE id = ?", (did,)).fetchone()
            if not row:
                raise ValueError("Document not found")
            self.db.execute("DELETE FROM chunks WHERE doc_id = ?", (did,))
            self.db.execute("DELETE FROM docs WHERE id = ?", (did,))
            self.db.commit()
        self.progress.pop(did, None)
        self._vectors.pop(row[1], None)
        try:
            os.remove(self._locate(row[0], row[1], row[2]))
        except OSError:
            pass

    def reindex(self, did: str):
        with self.lock:
            if not self.db.execute("UPDATE docs SET status = 'queued', error = NULL WHERE id = ?",
                                   (did,)).rowcount:
                raise ValueError("Document not found")
            self.db.commit()
        self.queue.put(did)

    def doc_file(self, did: str):
        with self.lock:
            row = self.db.execute("SELECT path, name, collection FROM docs WHERE id = ?", (did,)).fetchone()
        if not row:
            raise ValueError("Document not found")
        path = self._locate(*row[:1], row[2], row[1])
        if not os.path.isfile(path):
            raise ValueError("Document not found")
        return path, row[1]

    # ---- indexing (one document at a time, in the background)
    def _worker(self):
        import numpy as np
        while True:
            did = self.queue.get()
            with self.lock:
                row = self.db.execute("SELECT path, name, collection FROM docs WHERE id = ?", (did,)).fetchone()
            if not row:
                continue
            path, name, coll = row
            path = self._locate(path, coll, name)
            try:
                with self.lock:
                    self.db.execute("UPDATE docs SET status = 'indexing', error = NULL WHERE id = ?", (did,))
                    self.db.commit()
                with open(path, "rb") as f:
                    text = extract_text(name, f.read())
                pieces = chunk_text(text)
                if not pieces:
                    raise FileError("No text found in this file")
                self.progress[did] = [0, len(pieces)]
                use_emb = self._embed_ready(wait=600)
                embs = []
                for i in range(0, len(pieces), 16):
                    batch = pieces[i:i + 16]
                    if use_emb:
                        vecs = self.embedder.embed([self._prefix("doc") + t[:2000] for _, t in batch])
                        embs += [np.asarray(v, dtype=np.float32).tobytes() for v in vecs]
                    else:
                        embs += [None] * len(batch)
                    self.progress[did] = [min(i + 16, len(pieces)), len(pieces)]
                with self.lock:
                    if not self.db.execute("SELECT 1 FROM docs WHERE id = ?", (did,)).fetchone():
                        continue  # deleted while indexing
                    self.db.execute("DELETE FROM chunks WHERE doc_id = ?", (did,))
                    self.db.executemany(
                        "INSERT INTO chunks (doc_id, collection, page, text, emb) VALUES (?, ?, ?, ?, ?)",
                        [(did, coll, p, t, e) for (p, t), e in zip(pieces, embs)])
                    self.db.execute("UPDATE docs SET status = 'ready', chunks = ?, embed_model = ? WHERE id = ?",
                                    (len(pieces), self.embedder.name if use_emb else None, did))
                    self.db.commit()
                self._vectors.pop(coll, None)
            except Exception as e:
                with self.lock:
                    self.db.execute("UPDATE docs SET status = 'error', error = ? WHERE id = ?", (str(e)[:300], did))
                    self.db.commit()
            finally:
                self.progress.pop(did, None)

    # ---- search
    def _matrix(self, coll: str):
        import numpy as np
        if coll not in self._vectors:
            with self.lock:
                rows = self.db.execute("SELECT id, emb FROM chunks WHERE collection = ? AND emb IS NOT NULL",
                                       (coll,)).fetchall()
            if rows:
                mat = np.vstack([np.frombuffer(e, dtype=np.float32) for _, e in rows])
                mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9
                self._vectors[coll] = ([r[0] for r in rows], mat)
            else:
                self._vectors[coll] = ([], None)
        return self._vectors[coll]

    def search(self, query: str, collections: Optional[List[str]] = None, k: int = 5) -> List[dict]:
        import numpy as np
        names = [c["name"] for c in self.collections()]
        colls = [c for c in (collections or names) if c in names]
        if not query.strip() or not colls:
            return []
        ranks = {}  # chunk id -> fused score (reciprocal rank fusion)
        if self._embed_ready():
            try:
                q = np.asarray(self.embedder.embed([self._prefix("query") + query])[0], dtype=np.float32)
                q /= np.linalg.norm(q) + 1e-9
                scored = []
                for c in colls:
                    ids, mat = self._matrix(c)
                    if mat is not None and mat.shape[1] == q.shape[0]:
                        sims = mat @ q
                        top = np.argsort(-sims)[:20]
                        scored += [(float(sims[i]), ids[i]) for i in top]
                for rank, (_, cid) in enumerate(sorted(scored, reverse=True)[:20]):
                    ranks[cid] = ranks.get(cid, 0) + 1 / (60 + rank)
            except Exception as e:
                print("vector search failed:", e)
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1][:12]
        if words:
            fts = " OR ".join(f'"{w}"' for w in words)
            marks = ",".join("?" * len(colls))
            with self.lock:
                rows = self.db.execute(
                    f"SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
                    f"WHERE chunks_fts MATCH ? AND c.collection IN ({marks}) ORDER BY bm25(chunks_fts) LIMIT 20",
                    (fts, *colls)).fetchall()
            for rank, (cid,) in enumerate(rows):
                ranks[cid] = ranks.get(cid, 0) + 1 / (60 + rank)
        best = sorted(ranks, key=ranks.get, reverse=True)[:k]
        if not best:
            return []
        with self.lock:
            rows = self.db.execute(
                f"SELECT c.id, c.doc_id, d.name, c.collection, c.page, c.text FROM chunks c "
                f"JOIN docs d ON d.id = c.doc_id WHERE c.id IN ({','.join('?' * len(best))})", best).fetchall()
        by_id = {r[0]: r for r in rows}
        return [{"doc_id": by_id[c][1], "name": by_id[c][2], "collection": by_id[c][3],
                 "page": by_id[c][4], "text": by_id[c][5], "score": round(ranks[c], 4)}
                for c in best if c in by_id]


def docs_tool(collections: List[str]) -> dict:
    return {"type": "function", "function": {
        "name": "search_documents",
        "description": ("Search the user's own documents (knowledge base). Use it whenever the question "
                        "might be answered by their files: policies, manuals, notes, contracts, reports, "
                        "anything about their work or organization. Available collections: "
                        + ", ".join(collections) + "."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for, in a few words"},
            "collection": {"type": "string", "enum": collections,
                           "description": "Optional: search only this collection"}},
            "required": ["query"]}}}


# =============================================================== tools (plugins + starter tools)
#
# Server tools run here, in this process: web_search, search_documents and the "plugin" tools
# below (three built in, more from Python files in the data folder's tools\ folder). Client tools
# are the OpenAI `tools` an app sends: the model's calls to them go back to the app.

TOOL_ROUNDS = 3          # rounds of server tool calls per reply; the round after that must answer
TOOL_TIMEOUT = 15        # seconds per call (a plugin may set TIMEOUT, up to TOOL_TIMEOUT_MAX)
TOOL_TIMEOUT_MAX = 120
TOOL_OUTPUT = 6000       # characters of one result the model sees (plugin MAX_OUTPUT, up to TOOL_OUTPUT_MAX)
TOOL_OUTPUT_MAX = 20000
RESERVED_TOOLS = ("web_search", "search_documents")
TOOL_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
TOOLS = None             # the server's ToolRegistry, set at startup


class Tool:
    """One server-side tool: an OpenAI function definition plus the Python function that runs it."""

    def __init__(self, name: str, description: str, parameters: Optional[dict], run, source: str = "built-in",
                 timeout: float = TOOL_TIMEOUT, max_output: int = TOOL_OUTPUT, requires: Optional[str] = None,
                 default_on: bool = True):
        if not isinstance(name, str) or not TOOL_NAME_RE.fullmatch(name):
            raise ValueError(f"bad tool name {name!r}: use letters, digits, _ or -, starting with a letter")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"tool {name} needs a DESCRIPTION")
        parameters = parameters if parameters is not None else {"type": "object", "properties": {}}
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ValueError(f"tool {name}: PARAMETERS must be a JSON schema with \"type\": \"object\"")
        if not callable(run):
            raise ValueError(f"tool {name} needs a run(args, ctx) function")
        if requires not in (None, "web"):
            raise ValueError(f"tool {name}: REQUIRES may only be \"web\"")
        self.name, self.description, self.parameters, self.func = name, description.strip(), parameters, run
        self.source, self.requires, self.default_on = source, requires, bool(default_on)
        self.timeout = max(1.0, min(float(timeout or TOOL_TIMEOUT), TOOL_TIMEOUT_MAX))
        self.max_output = max(200, min(int(max_output or TOOL_OUTPUT), TOOL_OUTPUT_MAX))

    def spec(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


def zone(name: str):
    """A time zone by its IANA name (Asia/Ho_Chi_Minh, Europe/London, UTC)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(str(name).strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown time zone {name!r}; use a name like Europe/London or Asia/Tokyo")


class ToolContext:
    """The second argument of a tool's run(args, ctx): who is asking, and a few safe helpers."""

    def __init__(self, user: Optional[dict] = None, timezone: Optional[str] = None, user_text: str = "",
                 files: Optional[List[dict]] = None):
        self.user = (user or {}).get("username", "")   # who is chatting
        self.role = (user or {}).get("role", "")
        self._user_id = (user or {}).get("id")
        self.files = [AttachedFile(f) for f in (files or [])]   # originals attached in this chat
        self.made: List[dict] = []                      # files this request's tools saved
        self._made_lock = threading.Lock()
        self.timezone = None                            # their time zone (from their browser), if known
        if timezone:
            try:
                zone(timezone)
                self.timezone = str(timezone).strip()
            except ValueError:
                pass
        self.user_text = user_text or ""                # everything the user wrote in this chat

    def now(self, tz: Optional[str] = None):
        """The current time, aware: in tz, else the user's time zone, else the server's."""
        import datetime as dt
        name = tz or self.timezone
        return dt.datetime.now(zone(name)) if name else dt.datetime.now().astimezone()

    @staticmethod
    def fetch(url: str, timeout: float = 10, max_bytes: int = 3_000_000):
        """GET a public web address (never this machine or the local network); an httpx.Response."""
        return safe_get(url, headers=UA, timeout=timeout, max_bytes=max_bytes)

    def save_file(self, name: str, data: bytes, mime: str = "application/octet-stream") -> dict:
        """Keeps a file for the user to download (shown as a download button under the reply).
        Returns {id, name, size, url}. Files expire (FileStore.keep_days)."""
        if FILES is None or self._user_id is None:
            raise RuntimeError("file downloads aren't available on this server")
        meta = FILES.save(self._user_id, name, data, mime, kind="made")
        info = FileStore.public(meta)
        with self._made_lock:
            self.made.append(info)
        return info

    def take_made(self) -> List[dict]:
        with self._made_lock:
            out, self.made = self.made, []
        return out


class AttachedFile:
    """A file the user attached in this chat, as tools see it: .name, .size, .mime, .read()."""

    def __init__(self, meta: dict):
        self.id, self.name, self.size, self.mime = meta["id"], meta["name"], meta["size"], meta.get("mime", "")
        self._path = meta["path"]

    def read(self) -> bytes:
        with open(self._path, "rb") as f:
            return f.read()

    def __repr__(self):
        return f"<AttachedFile {self.name} {self.size} bytes>"


# ---------------------------------------------------------- files for tools (in and out)

FILES = None  # the server's FileStore, set at startup


class FileStore:
    """Per-user files for tools: originals of attachments (kind "upload", so tools such as
    analyze_table can read them) and files tools made (kind "made", downloaded by the user).
    Layout: <root>/<sha256(user id)[:16]>/<id>.bin + <id>.json. Files are deleted after
    keep_days; each user keeps at most quota_mb (oldest files go first)."""

    MAX_NAME = 120

    def __init__(self, root: str, keep_days: float = 7, quota_mb: float = 200):
        self.root = root
        self.keep = max(0.01, float(keep_days)) * 86400
        self.quota = max(1, float(quota_mb)) * 1024 * 1024
        self.lock = threading.Lock()
        os.makedirs(root, exist_ok=True)
        self.purge()

    def _dir(self, user_id) -> str:
        import hashlib
        return os.path.join(self.root, hashlib.sha256(str(user_id).encode()).hexdigest()[:16])

    @staticmethod
    def clean_name(name: str) -> str:
        name = os.path.basename(str(name or "").replace("\\", "/")).strip()
        name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(" .")
        if len(name) > FileStore.MAX_NAME:
            stem, dot, ext = name.rpartition(".")
            name = (stem[:FileStore.MAX_NAME - len(ext) - 1] + "." + ext) if dot and len(ext) <= 8 \
                else name[:FileStore.MAX_NAME]
        return name or "file"

    @staticmethod
    def public(meta: dict) -> dict:
        return {"id": meta["id"], "name": meta["name"], "size": meta["size"], "kind": meta.get("kind"),
                "created": meta.get("created"), "url": f"/api/files/{meta['id']}"}

    def _metas(self, folder: str) -> List[dict]:
        out = []
        try:
            names = os.listdir(folder)
        except OSError:
            return out
        for n in names:
            if n.endswith(".json"):
                try:
                    m = read_json(os.path.join(folder, n))
                    if m.get("id"):
                        m["path"] = os.path.join(folder, m["id"] + ".bin")
                        out.append(m)
                except Exception:
                    pass
        return sorted(out, key=lambda m: m.get("created", 0))

    def _remove(self, meta: dict):
        for p in (meta["path"], meta["path"][:-4] + ".json"):
            try:
                os.remove(p)
            except OSError:
                pass

    def purge(self):
        """Deletes expired files (all users)."""
        cutoff = time.time() - self.keep
        with self.lock:
            try:
                folders = [os.path.join(self.root, d) for d in os.listdir(self.root)]
            except OSError:
                return
            for d in folders:
                if not os.path.isdir(d):
                    continue
                for m in self._metas(d):
                    if m.get("created", 0) < cutoff or not os.path.exists(m["path"]):
                        self._remove(m)
                # a .bin without its .json (a crash between the two writes)
                for n in os.listdir(d):
                    if n.endswith(".bin") and not os.path.exists(os.path.join(d, n[:-4] + ".json")):
                        try:
                            if os.path.getmtime(os.path.join(d, n)) < time.time() - 3600:
                                os.remove(os.path.join(d, n))
                        except OSError:
                            pass

    def save(self, user_id, name: str, data: bytes, mime: str = "application/octet-stream",
             kind: str = "made") -> dict:
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("a file must be bytes")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("files can be at most 30 MB")
        if len(data) > self.quota:
            raise ValueError("the file is larger than this account's file space")
        folder = self._dir(user_id)
        fid = secrets_token()
        meta = {"id": fid, "name": self.clean_name(name), "size": len(data), "kind": kind,
                "mime": str(mime or "application/octet-stream")[:100], "created": time.time()}
        with self.lock:
            os.makedirs(folder, exist_ok=True)
            mine = [m for m in self._metas(folder) if m.get("created", 0) >= time.time() - self.keep]
            used = sum(m.get("size", 0) for m in mine)
            while mine and used + len(data) > self.quota:  # oldest go first
                old = mine.pop(0)
                used -= old.get("size", 0)
                self._remove(old)
            with open(os.path.join(folder, fid + ".bin"), "wb") as f:
                f.write(data)
            write_json(os.path.join(folder, fid + ".json"), meta)
        meta["path"] = os.path.join(folder, fid + ".bin")
        return meta

    def get(self, user_id, fid: str) -> Optional[dict]:
        """A file's meta (with its path) if it belongs to this user and hasn't expired."""
        if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", fid):
            return None
        folder = self._dir(user_id)
        jp = os.path.join(folder, fid + ".json")
        try:
            m = read_json(jp)
        except Exception:
            return None
        if not m or m.get("id") != fid or m.get("created", 0) < time.time() - self.keep:
            return None
        m["path"] = os.path.join(folder, fid + ".bin")
        return m if os.path.exists(m["path"]) else None

    def list(self, user_id) -> List[dict]:
        cutoff = time.time() - self.keep
        return [m for m in self._metas(self._dir(user_id)) if m.get("created", 0) >= cutoff]

    def delete(self, user_id, fid: str) -> bool:
        m = self.get(user_id, fid)
        if not m:
            return False
        with self.lock:
            self._remove(m)
        return True


def secrets_token() -> str:
    import secrets
    return secrets.token_urlsafe(16)


# ---------------------------------------------------------- starter tools

_CALC_FUNCS = {
    "sqrt": "sqrt", "exp": "exp", "log": "log", "ln": "log", "log10": "log10", "log2": "log2",
    "sin": "sin", "cos": "cos", "tan": "tan", "asin": "asin", "acos": "acos", "atan": "atan",
    "atan2": "atan2", "sinh": "sinh", "cosh": "cosh", "tanh": "tanh", "degrees": "degrees",
    "radians": "radians", "floor": "floor", "ceil": "ceil", "factorial": "factorial", "gcd": "gcd",
    "lcm": "lcm", "hypot": "hypot",
}
_CALC_CONSTS = {"pi": "pi", "e": "e", "tau": "tau"}


def calculate(expr: str):
    """Evaluates arithmetic safely (no eval): numbers, + - * / // % ** (or ^), parentheses and a
    few math functions. Refuses anything else, and numbers that would get huge."""
    import ast
    import math
    import operator as op
    text = str(expr or "").strip()
    if not text:
        raise ValueError("empty expression")
    if len(text) > 500:
        raise ValueError("expression too long (max 500 characters)")
    text = text.replace("^", "**").replace("\u00d7", "*").replace("\u00f7", "/").replace("\u2212", "-")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)  # 1,234,567 -> 1234567
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(a-z])", r"(\1/100)", text)  # 15% -> (15/100)
    tree = ast.parse(text, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 300:
        raise ValueError("expression too complex")
    bins = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
            ast.FloorDiv: op.floordiv, ast.Mod: op.mod, ast.Pow: op.pow}

    def check(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("only numbers are allowed")
        if isinstance(v, int) and v.bit_length() > 3300:  # about 1000 digits
            raise ValueError("the result is too large")
        return v

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return check(n.value)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
            v = ev(n.operand)
            return v if isinstance(n.op, ast.UAdd) else -v
        if isinstance(n, ast.BinOp) and type(n.op) in bins:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow):
                if abs(b) > 10000 or (abs(a) > 1 and abs(b) * math.log10(abs(a)) > 1000):
                    raise ValueError("the result is too large")
            return check(bins[type(n.op)](a, b))
        if isinstance(n, ast.Name) and n.id in _CALC_CONSTS:
            return getattr(math, _CALC_CONSTS[n.id])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            name = n.func.id
            args = [ev(a) for a in n.args]
            if name in ("abs", "min", "max", "round") and args:
                return check({"abs": abs, "min": min, "max": max, "round": round}[name](*args))
            if name in _CALC_FUNCS:
                if name == "factorial" and (len(args) != 1 or args[0] > 400):
                    raise ValueError("factorial needs one whole number up to 400")
                if name == "factorial" and float(args[0]).is_integer():
                    args = [int(args[0])]
                return check(getattr(math, _CALC_FUNCS[name])(*args))
            raise ValueError(f"unknown function {name}")
        raise ValueError("only numbers, + - * / // % ** ^, parentheses and math functions are allowed")

    try:
        v = ev(tree)
    except ZeroDivisionError:
        raise ValueError("division by zero")
    except OverflowError:
        raise ValueError("the result is too large")
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return format(v, ".12g")
    return str(v)


def _tool_calculator(args, ctx):
    expr = str(args.get("expression", "")).strip()
    return f"{expr} = {calculate(expr)}"


def _tool_datetime(args, ctx):
    tz = str(args.get("timezone") or "").strip() or None
    now = ctx.now(tz)
    name = tz or ctx.timezone or (now.tzname() or "server time")
    off = now.strftime("%z")
    off = f"UTC{off[:3]}:{off[3:]}" if off else "UTC"
    return (f"{now.strftime('%A')}, {now.day} {now.strftime('%B %Y')}, {now.strftime('%H:%M')} "
            f"({name}, {off}). ISO 8601: {now.isoformat(timespec='seconds')}")


READ_URL_ANY = False  # config read_url_any_link: let read_url open any public link, not only pasted ones


def hosts_in(text: str) -> set:
    """Host names mentioned in a text (links and bare domains like example.com)."""
    out = {m.group(1).strip("[]").lower() for m in re.finditer(r"(?i)\bhttps?://(\[[0-9a-f:.]+\]|[^/\s:?#\[\]\"'<>]+)", text or "")}
    for m in re.finditer(r"(?i)\b(?:https?://)?((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62})\b",
                         text or ""):
        out.add(m.group(1).lower())
    return out


def _same_site(host: str, mentioned: set) -> bool:
    h = host.lower().rstrip(".")
    h = h[4:] if h.startswith("www.") else h
    for m in mentioned:
        m = m[4:] if m.startswith("www.") else m
        if h == m or h.endswith("." + m):
            return True
    return False


def _tool_read_url(args, ctx):
    import httpx
    url = str(args.get("url", "")).strip().strip("<>\"'")
    if not url:
        raise ValueError("no url given")
    if not re.match(r"(?i)https?://", url):
        url = "https://" + url
    host = httpx.URL(url).host
    if not READ_URL_ANY and not _same_site(host, hosts_in(ctx.user_text)):
        return ("Not opened: this tool only reads links (or sites) the user wrote in the chat, and "
                f"{host} isn't one of them. Ask the user to paste the link if they want it read.")
    r = ctx.fetch(url, timeout=12, max_bytes=3_000_000)
    final = getattr(r, "url_final", url)
    if r.status_code != 200:
        return f"Couldn't read {final}: the site answered HTTP {r.status_code}."
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    path = httpx.URL(final).path.lower()
    title = ""
    if "html" in ctype or (not ctype and r.text.lstrip()[:1] == "<"):
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", r.text[:200_000])
        title = html_to_text(m.group(1))[:200] if m else ""
        text = html_to_text(r.text[:1_500_000])
    elif ctype == "application/pdf" or path.endswith(".pdf"):
        text = extract_text("page.pdf", r.content)
    elif ctype.startswith("text/") or ctype in ("application/json", "application/xml") or ctype.endswith(("+json", "+xml")):
        text = r.text
    else:
        return f"Couldn't read {final}: it is a {ctype or 'binary'} file, not a page or document."
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    head = f"URL: {final}\n" + (f"Title: {title}\n" if title else "")
    if getattr(r, "truncated", False):
        head += "(Only the first part of this page was downloaded.)\n"
    return head + "\n" + (text or "(The page has no readable text.)")


def builtin_tools() -> List[Tool]:
    return [
        Tool("calculator",
             "Evaluate a math expression exactly. Use it for any arithmetic instead of calculating in your head: "
             "sums, percentages, unit conversions, compound interest. Supports + - * / // % ** ( ), "
             "sqrt, log (natural), log10, sin/cos/tan (radians), pi, e, round, min, max, factorial.",
             {"type": "object", "properties": {"expression": {
                 "type": "string", "description": "The expression, e.g. (1250 * 0.07) / 12 or sqrt(2) * 3"}},
              "required": ["expression"]},
             _tool_calculator, timeout=5),
        Tool("get_datetime",
             "Get the current date and time. Use it when the user asks what time or day it is, here or in "
             "another place, or for anything that depends on the current time.",
             {"type": "object", "properties": {"timezone": {
                 "type": "string", "description": "Optional IANA time zone such as Europe/London or "
                 "Asia/Tokyo. Leave it out for the user's own time."}}},
             _tool_datetime, timeout=5),
        Tool("read_url",
             "Read a web page or online document (HTML, text, PDF) at a link the user gave, and get its text. "
             "Use it when the user pastes a link and asks about it, wants it summarized or checked.",
             {"type": "object", "properties": {"url": {
                 "type": "string", "description": "The full link, starting with http:// or https://"}},
              "required": ["url"]},
             _tool_read_url, timeout=20, max_output=6000, requires="web"),
    ]


# ---------------------------------------------------------- plugin folder

TOOLS_README = """Tools for llm_server: put one Python file per tool in this folder, then press Reload
in Manage tools (or restart the server). Only the admin should be able to write here: a tool
runs inside the server with its rights.

Example (dice.py):

    NAME = "roll_dice"
    DESCRIPTION = "Roll dice. Use it when the user asks for a random dice roll."
    PARAMETERS = {"type": "object",
                  "properties": {"sides": {"type": "integer", "description": "Sides per die"},
                                 "count": {"type": "integer", "description": "How many dice"}},
                  "required": ["sides"]}
    TIMEOUT = 5            # optional, seconds (default 15, max 120)
    MAX_OUTPUT = 2000      # optional, characters the model sees (default 6000)
    # REQUIRES = "web"     # optional: only for people allowed to use web search
    # ENABLED = False      # optional: start switched off until the admin turns it on

    def run(args, ctx):
        import random
        n = max(1, min(int(args.get("count", 1)), 20))
        return [random.randint(1, int(args["sides"])) for _ in range(n)]

run(args, ctx) gets the model's arguments (a dict) and returns text, or a list/dict (sent as JSON).
ctx.user and ctx.role say who is chatting, ctx.timezone their time zone, ctx.now() the time,
ctx.fetch(url) reads a public web address (never this machine or the local network).
Raise an exception to report an error to the model. Several tools in one file: TOOLS = [dict(name=...,
description=..., parameters=..., run=...), ...]. Files starting with _ are skipped.
"""


def load_plugin(path: str) -> List[Tool]:
    """Imports one plugin file and returns its tools (raises on any problem)."""
    import importlib.util
    stem = os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location("llm_tool_" + re.sub(r"\W", "_", stem), path)
    mod = importlib.util.module_from_spec(spec)
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in the data folder
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    src = os.path.basename(path)
    if hasattr(mod, "TOOLS"):
        items = list(mod.TOOLS)
    elif hasattr(mod, "NAME"):
        items = [{"name": mod.NAME, "description": getattr(mod, "DESCRIPTION", ""),
                  "parameters": getattr(mod, "PARAMETERS", None), "run": getattr(mod, "run", None),
                  "timeout": getattr(mod, "TIMEOUT", TOOL_TIMEOUT), "max_output": getattr(mod, "MAX_OUTPUT", TOOL_OUTPUT),
                  "requires": getattr(mod, "REQUIRES", None), "enabled": getattr(mod, "ENABLED", True)}]
    else:
        raise ValueError("no NAME (or TOOLS list) in this file")
    out = []
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("each entry of TOOLS must be a dict")
        out.append(Tool(it.get("name"), it.get("description", ""), it.get("parameters"), it.get("run"), src,
                        it.get("timeout", TOOL_TIMEOUT), it.get("max_output", TOOL_OUTPUT), it.get("requires"),
                        it.get("enabled", True)))
    return out


class ToolRegistry:
    """The server's tools: built-in ones plus plugin files, each switched on or off by the admin
    (config.json tool_settings). Members get the ones their limits allow (limits.tools)."""

    def __init__(self, folder: Optional[str], config_path: Optional[str]):
        self.folder, self.config_path = folder, config_path
        self.lock = threading.Lock()
        self.tools: dict = {}
        self.problems: List[dict] = []
        self._settings = (read_json(config_path).get("tool_settings") or {}) if config_path else {}
        self.load()

    def load(self) -> dict:
        tools, problems = {t.name: t for t in builtin_tools()}, []
        bundled = os.path.join(HERE, "office_tools")   # tools that ship with the app
        if os.path.isdir(bundled):
            for fn in sorted(os.listdir(bundled)):
                if not fn.endswith(".py") or fn.startswith(("_", ".")):
                    continue
                try:
                    for t in load_plugin(os.path.join(bundled, fn)):
                        t.source = "built-in"
                        tools.setdefault(t.name, t)
                except BaseException as e:
                    problems.append({"file": "office_tools/" + fn, "error": f"{type(e).__name__}: {e}"[:500]})
        if self.folder:
            try:
                os.makedirs(self.folder, exist_ok=True)
                readme = os.path.join(self.folder, "README.txt")
                if not os.path.exists(readme):
                    with open(readme, "w", encoding="utf-8") as f:
                        f.write(TOOLS_README)
                names = sorted(os.listdir(self.folder))
            except OSError as e:
                names = []
                problems.append({"file": self.folder, "error": f"can't read the tools folder: {e}"})
            for fn in names:
                if not fn.endswith(".py") or fn.startswith(("_", ".")):
                    continue
                try:
                    found = load_plugin(os.path.join(self.folder, fn))
                except BaseException as e:  # a broken plugin must never stop the server
                    problems.append({"file": fn, "error": f"{type(e).__name__}: {e}"[:500]})
                    continue
                for t in found:
                    if t.name in RESERVED_TOOLS or t.name in tools:
                        problems.append({"file": fn, "error": f"the name {t.name} is already taken"})
                        continue
                    tools[t.name] = t
        with self.lock:
            self.tools, self.problems = tools, problems
        if problems:
            print("Tool problems:", "; ".join(f"{p['file']}: {p['error']}" for p in problems))
        return {"tools": len(tools), "problems": problems}

    def enabled(self, t: Tool) -> bool:
        return bool((self._settings.get(t.name) or {}).get("enabled", t.default_on))

    def set_enabled(self, name: str, on: bool):
        if name not in self.tools:
            raise KeyError(name)
        with self.lock:
            self._settings[name] = {**(self._settings.get(name) or {}), "enabled": bool(on)}
            if self.config_path:
                cfg = read_json(self.config_path)
                cfg["tool_settings"] = self._settings
                write_json(self.config_path, cfg)

    def listing(self) -> List[dict]:
        return [{"name": t.name, "description": t.description, "source": t.source, "enabled": self.enabled(t),
                 "requires": t.requires, "parameters": t.parameters, "timeout": t.timeout}
                for t in self.tools.values()]

    def for_user(self, user: dict) -> List[Tool]:
        """Enabled tools this account may use."""
        out = []
        lim = user.get("limits") or {} if user.get("role") != "admin" else {}
        for t in self.tools.values():
            if not self.enabled(t):
                continue
            if lim:
                if lim.get("tools") is not None and t.name not in lim["tools"]:
                    continue
                if t.requires == "web" and not lim.get("web"):
                    continue
            out.append(t)
        return out

    @staticmethod
    def run(tool: Tool, args: dict, ctx: ToolContext) -> str:
        """Runs a tool in its own thread with a time limit; returns its result as text (cut to
        max_output). A call that times out keeps running in the background (Python can't stop
        a thread); the model gets an error at once."""
        box = {}

        def target():
            try:
                box["out"] = tool.func(args, ctx)
            except BaseException as e:
                box["err"] = e

        th = threading.Thread(target=target, daemon=True, name=f"tool-{tool.name}")
        th.start()
        th.join(tool.timeout)
        if th.is_alive():
            raise TimeoutError(f"no answer within {tool.timeout:g} s")
        if "err" in box:
            raise box["err"]
        out = box.get("out")
        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
        if len(text) > tool.max_output:
            text = text[:tool.max_output] + "\n... (cut: the result was longer)"
        return text


def _arg_summary(name: str, args: dict) -> str:
    """A short line for the UI: what a tool call was about."""
    for k in ("query", "expression", "url", "timezone"):
        if args.get(k):
            return str(args[k])[:160]
    if args.get("title") or args.get("file_name"):  # make_file: its name, not its whole content
        return str(args.get("file_name") or args["title"])[:160] + (f" ({args['format']})" if args.get("format") else "")
    vals = [str(v) for v in args.values() if isinstance(v, (str, int, float)) and len(str(v)) <= 80]
    return ", ".join(vals)[:160]


def _add_usage(total: dict, st: dict):
    u = (st or {}).get("usage") or {}
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if isinstance(u.get(k), int):
            total[k] = total.get(k, 0) + u[k]


def stream_with_tools(backend: Backend, messages: List[dict], cancel: threading.Event,
                      web: bool = False, kb_collections: Optional[List[str]] = None,
                      server_tools: Optional[List[Tool]] = None, client_tools: Optional[List[dict]] = None,
                      tool_choice=None, parallel_tool_calls: Optional[bool] = None,
                      tool_ctx: Optional[ToolContext] = None, **opts):
    """Runs the tool loop, then streams the answer.

    Server tools (web_search, search_documents, plugin tools) run here, up to TOOL_ROUNDS
    rounds; besides text this yields {"search": {...}} so clients can show what was searched or
    used and cite sources. Client tools (an app's OpenAI `tools`) are offered too: when the model
    calls one, this yields {"tool_calls": [...]} (only the client calls of that round) and ends
    with finish_reason "tool_calls"; the app runs them and sends the results in a new request.
    A client tool with the same name as a server tool replaces it."""
    ctx = tool_ctx or ToolContext()
    client_tools = [t for t in (client_tools or []) if isinstance(t, dict)
                    and isinstance(t.get("function"), dict) and t["function"].get("name")]
    if tool_choice == "none":
        client_tools = []
    names = {t["function"]["name"] for t in client_tools}
    if client_tools and (tool_choice == "required" or isinstance(tool_choice, dict)):
        # The app wants one of its own tools called now: offer only those.
        web, kb_collections, server_tools = False, None, []
        if isinstance(tool_choice, dict):  # one named tool (llama-server takes only "required")
            want = (tool_choice.get("function") or {}).get("name")
            client_tools = [t for t in client_tools if t["function"]["name"] == want] or client_tools
            tool_choice = "required"
    plugins = {t.name: t for t in (server_tools or []) if t.name not in names}
    web = web and "web_search" not in names
    kb_collections = kb_collections if kb_collections and "search_documents" not in names else None
    own = ([WEB_TOOL] if web else []) + ([docs_tool(kb_collections)] if kb_collections else []) + \
        [t.spec() for t in plugins.values()]

    msgs = [dict(m) for m in messages]
    if own:  # only when the server offers tools: a pure pass-through leaves the messages alone
        now = ctx.now()
        lines = [f"Today is {now.strftime('%A, %B')} {now.day}, {now.year}."]
        if web:
            lines.append("You can call web_search when a question needs current or specific facts from the internet.")
        if kb_collections:
            lines.append("You can call search_documents to look things up in the user's own documents "
                         f"(collections: {', '.join(kb_collections)}). Prefer it for questions about their "
                         "files, work or organization.")
        if web or kb_collections:
            lines.append("When you use results, cite them inline like [1] or [2] using the numbers given. "
                         "If the results don't contain the answer, say so.")
        if plugins:
            lines.append("Call a tool when it gives a more reliable answer than you could on your own; "
                         "otherwise just answer.")
        note = " ".join(lines)
        if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
            msgs[0]["content"] += "\n\n" + note
        else:
            msgs.insert(0, {"role": "system", "content": note})

    # With thinking on, llama-server's "required" made Qwen3.5 4B loop until max_tokens (repeating
    # an emoji), so it's only sent with thinking off; the instruction below asks for the call either way.
    thinking = bool((opts.get("template_kwargs") or {}).get("enable_thinking"))
    if tool_choice == "required" and (client_tools or own):
        # llama-server (b13528) doesn't strictly force a call with every model's template (Qwen3.5
        # often answers in text first), so say it too.
        offered = [t["function"]["name"] for t in client_tools + own]
        say = (f"Reply by calling the {offered[0]} tool now" if len(offered) == 1 else
               f"Reply by calling one of these tools now: {', '.join(offered)}") + ", without writing an answer first."
        if msgs and msgs[0].get("role") == "system" and isinstance(msgs[0].get("content"), str):
            msgs[0] = {**msgs[0], "content": msgs[0]["content"] + "\n\n" + say}
        else:
            msgs.insert(0, {"role": "system", "content": say})

    n, total, stats, web_failed = 0, {}, {}, False
    for rnd in range(TOOL_ROUNDS + 1):
        offer = [] if rnd == TOOL_ROUNDS else [s for s in own if not (web_failed and s is WEB_TOOL)]
        offer += client_tools
        kw = {}
        if offer:
            kw["tools"] = offer
            if rnd == 0 and tool_choice is not None and not (tool_choice == "required" and thinking):
                kw["tool_choice"] = tool_choice
            if parallel_tool_calls is not None:
                kw["parallel_tool_calls"] = bool(parallel_tool_calls)
        calls, stats = None, {}
        for piece in backend.stream(msgs, cancel, **kw, **opts):
            if isinstance(piece, dict):
                if piece.get("tool_calls"):
                    calls = piece["tool_calls"]
                else:
                    stats = piece
                continue
            yield piece
        _add_usage(total, stats)
        if not calls or cancel.is_set():
            break
        mine = [c for c in calls if c["function"].get("name") in names]
        if mine:  # the app's own tools: hand the calls back
            for c in mine:
                c["id"] = c.get("id") or f"call_{uuid.uuid4().hex[:12]}"
            yield {"tool_calls": mine}
            stats = {**stats, "finish_reason": "tool_calls"}
            break
        if rnd == TOOL_ROUNDS:  # no more server rounds
            break
        msgs.append({"role": "assistant", "content": "", "tool_calls": calls})
        for c in calls:
            name = c["function"].get("name", "")
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
                bad_args = not isinstance(args, dict)
            except ValueError:
                args, bad_args = {}, True
            args = args if isinstance(args, dict) else {}
            query = str(args.get("query", "")).strip()
            kind = "docs" if name == "search_documents" else "web" if name == "web_search" else "tool"
            ev = {"query": query, "kind": kind} if kind != "tool" else \
                {"query": _arg_summary(name, args), "kind": "tool", "tool": name}
            known = (name == "web_search" and web) or (name == "search_documents" and kb_collections) or name in plugins
            if known:
                yield {"search": {**ev, "status": "searching"}}
            try:
                if not known:
                    raise LookupError(f"there is no tool named {name!r}")
                if bad_args:
                    raise ValueError("the arguments weren't a valid JSON object")
                if kind == "docs":
                    colls = kb_collections or []
                    if args.get("collection") in colls:
                        colls = [args["collection"]]
                    found = KB.search(query, colls) if (KB and query and colls) else []
                    results, parts = [], []
                    for r in found:
                        n += 1
                        page = f", page {r['page']}" if r["page"] else ""
                        parts.append(f"[{n}] {r['name']} ({r['collection']}{page})\n{r['text']}")
                        results.append({"n": n, "title": r["name"] + (f" · p. {r['page']}" if r["page"] else ""),
                                        "url": f"/api/kb/file/{r['doc_id']}" + (f"#page={r['page']}" if r["page"] else ""),
                                        "collection": r["collection"]})
                    content = "\n\n".join(parts) or "Nothing relevant was found in the documents."
                elif kind == "web":
                    found = web_search(query) if query else []
                    results, parts = [], []
                    for r in found:
                        n += 1
                        body = r["snippet"] + ("\n" + r["text"] if r.get("text") else "")
                        parts.append(f"[{n}] {r['title']}\nURL: {r['url']}\n{body}")
                        results.append({"n": n, "title": r["title"], "url": r["url"]})
                    content = "\n\n".join(parts) or "No results found."
                else:
                    content = ToolRegistry.run(plugins[name], args, ctx)
                    results = []
                made = ctx.take_made() if hasattr(ctx, "take_made") else []
                yield {"search": {**ev, "status": "done", "results": results, **({"files": made} if made else {})}}
            except Exception as e:
                if kind == "tool":
                    content = (f"The {name} tool failed: {e}. Don't call it again with the same input; "
                               "answer without it and tell the user if that matters.")
                else:
                    # Small models tend to fill a failed search with made-up "current" facts; say plainly what to do.
                    content = (f"Search failed: {e}. The search isn't working right now, so don't search again. "
                               "Tell the user you couldn't search, and don't present guesses as current facts.")
                    if kind == "web":
                        web_failed = True
                if known:
                    yield {"search": {**ev, "status": "error", "error": str(e)[:300]}}
            msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": content})
    if stats or total:
        if total:
            stats = {**stats, "usage": {**(stats.get("usage") or {}), **total}}
        yield stats


stream_with_search = stream_with_tools  # older name


# =============================================================== request queue

_END = object()


class QueueFull(Exception):
    pass


class Scheduler:
    """Lets requests take turns on the model, with a cap on how many may wait."""

    def __init__(self, backend: Backend, max_queue: int, parallel: int = 1):
        self.backend = backend
        self.max_queue = max_queue
        self.waiting = 0
        self.active = 0
        self.served = 0
        self.parallel = max(1, parallel)
        self._turn = asyncio.Semaphore(self.parallel)  # how many replies run on the GPU at once

    def resize(self, parallel: int):
        """Changes how many replies run at once (only while idle)."""
        self.parallel = max(1, parallel)
        self._turn = asyncio.Semaphore(self.parallel)

    def check_capacity(self):
        if self.waiting >= self.max_queue:
            raise QueueFull()

    async def stream(self, messages: List[dict], **opts):
        """Async generator of text pieces; waits for its turn first."""
        self.check_capacity()
        self.waiting += 1
        try:
            await self._turn.acquire()
        finally:
            self.waiting -= 1
        self.active += 1
        try:
            async for piece in self._run_in_thread(messages, opts):
                yield piece
        finally:
            self.active -= 1
            self.served += 1
            self._turn.release()

    async def _run_in_thread(self, messages, opts):
        """Runs the blocking backend in a thread and relays its output."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        cancel = threading.Event()

        tool_opts = {k: opts.pop(k, None) for k in ("web", "kb_collections", "server_tools", "client_tools",
                                                    "tool_choice", "parallel_tool_calls", "tool_ctx")}
        uses_tools = any(tool_opts[k] for k in ("web", "kb_collections", "server_tools", "client_tools"))

        def worker():
            try:
                gen = (stream_with_tools(self.backend, messages, cancel, **tool_opts, **opts) if uses_tools
                       else self.backend.stream(messages, cancel, **opts))
                for piece in gen:
                    loop.call_soon_threadsafe(q.put_nowait, piece)
            except Exception as e:  # pass errors to the request
                loop.call_soon_threadsafe(q.put_nowait, e)
            finally:
                loop.call_soon_threadsafe(q.put_nowait, _END)

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        try:
            while True:
                item = await q.get()
                if item is _END:
                    break
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            cancel.set()  # client left or finished: stop generating
            await asyncio.to_thread(t.join)


# =============================================================== file extraction

TEXT_EXTS = {
    "txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "xml", "html", "htm", "yaml",
    "yml", "log", "ini", "toml", "cfg", "conf", "py", "js", "ts", "jsx", "tsx", "java",
    "c", "cpp", "cc", "h", "hpp", "cs", "go", "rs", "rb", "php", "sh", "ps1", "bat",
    "sql", "css", "scss", "kt", "swift", "r", "m", "lua", "pl", "tex", "rst", "srt",
}
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_FILE_CHARS = 1_000_000


class FileError(Exception):
    pass


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("cp1252", errors="replace")


def extract_text(filename: str, data: bytes) -> str:
    """Turns an uploaded document into plain text for the model to read."""
    import io
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if len(data) > MAX_FILE_BYTES:
        raise FileError("File is larger than 30 MB")

    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise FileError("PDF support needs: pip install pypdf")
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(p.extract_text() or "").strip() for p in reader.pages]
        except Exception as e:
            raise FileError(f"Could not read PDF: {e}")
        if not any(pages):
            raise FileError("This PDF has no text layer (it may be a scan); it can't be read as text")
        return "\n\n".join(f"[Page {i + 1}]\n{t}" for i, t in enumerate(pages) if t)

    if ext == "docx":
        try:
            import docx
        except ImportError:
            raise FileError("Word support needs: pip install python-docx")
        try:
            d = docx.Document(io.BytesIO(data))
        except Exception as e:
            raise FileError(f"Could not read Word file: {e}")
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            rows = [" | ".join(c.text.strip() for c in r.cells) for r in t.rows]
            parts.append("\n".join(rows))
        return "\n\n".join(parts)

    if ext in ("xlsx", "xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise FileError("Excel support needs: pip install openpyxl")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:
            raise FileError(f"Could not read Excel file: {e}")
        out = []
        for ws in wb.worksheets:
            rows = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 5000:
                    rows.append("... (more rows not included)")
                    break
                if any(v is not None for v in row):
                    rows.append("\t".join("" if v is None else str(v) for v in row))
            if rows:
                out.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
        wb.close()
        if not out:
            raise FileError("The workbook is empty")
        return "\n\n".join(out)

    if ext in ("doc", "xls", "ppt", "pptx", "zip", "exe", "dll", "png", "jpg", "jpeg", "gif"):
        raise FileError(f".{ext} files aren't supported; try PDF, Word (.docx), Excel (.xlsx) or text")
    if ext in TEXT_EXTS or b"\x00" not in data[:4096]:
        return _decode_text(data)
    raise FileError("This doesn't look like a text file")


# =============================================================== model manager

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
_SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)


def gpu_memory():
    """(used_gb, total_gb) of the first NVIDIA GPU, or None."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=flags).stdout
        used, total = [float(x) for x in out.strip().splitlines()[0].split(",")]
        return round(used / 1024, 1), round(total / 1024, 1)
    except Exception:
        return None


def system_memory() -> Optional[float]:
    """Total RAM in GB (Linux and Windows), or None."""
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEMORYSTATUSEX()
            m.dwLength = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return round(m.ullTotalPhys / 1024**3, 1)
            return None
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024**2, 1)
    except Exception:
        pass
    return None


def physical_cores() -> int:
    """CPU cores without hyper-threading twins (what llama.cpp uses by default), at least 1."""
    try:
        if os.name != "nt":
            seen = set()
            core = phys = None
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("physical id"):
                        phys = line.split(":")[1].strip()
                    elif line.startswith("core id"):
                        core = line.split(":")[1].strip()
                    elif not line.strip() and core is not None:
                        seen.add((phys, core))
                        core = phys = None
            if core is not None:
                seen.add((phys, core))
            if seen:
                return len(seen)
    except OSError:
        pass
    n = os.cpu_count() or 2
    return max(1, n // 2 if n > 2 else n)


def detect_hardware() -> dict:
    """What the installers use to pick defaults: NVIDIA GPU memory if there is one, else the CPU."""
    gpu = gpu_memory()
    return {"device": "gpu" if gpu else "cpu", "vram_mb": int(gpu[1] * 1024) if gpu else 0,
            "ram_mb": int((system_memory() or 0) * 1024), "cores": physical_cores(),
            "logical_cpus": os.cpu_count() or 1}


def fit_label(size_bytes: int, vram_gb: Optional[float], vision: bool = False, device: str = "gpu") -> str:
    """Rough guess whether a model file fits in GPU memory (or, without a GPU, in RAM) with some context."""
    if not vram_gb:
        return "unknown"
    need = size_bytes / 1024**3 + 1.2 + (0.9 if vision else 0)
    if device == "cpu":  # RAM: leave room for the system, the server and the embedding model
        budget = vram_gb - 2.5
        if need <= budget * 0.85:
            return "fits"
        return "tight" if need <= budget else "too big"
    if need <= vram_gb:
        return "fits"
    if need <= vram_gb + 2.5:
        return "tight"  # works with some layers on the CPU, slower
    return "too big"


# Starting points chosen from the GPU's memory (used by the installer; its own options win).
# Cloud GPUs are usually 16 GB (T4, V100) or 24 GB (L4, A10G, A10); a home RTX 3070 has 8 GB.
# Qwen3.5 mixes full attention with linear attention, so its KV cache is small for the context.
HF_RESOLVE = "https://huggingface.co/{repo}/resolve/main/{file}"
VRAM_PRESETS = [  # (minimum VRAM in GB, preset); the first that fits wins
    (36, {"label": "40 GB or more", "repo": "unsloth/Qwen3.5-35B-A3B-GGUF",
          "file": "Qwen3.5-35B-A3B-Q4_K_M.gguf", "ctx": 65536, "parallel": 4}),
    (22, {"label": "24 GB", "repo": "unsloth/Qwen3.5-27B-GGUF",
          "file": "Qwen3.5-27B-Q4_K_M.gguf", "ctx": 32768, "parallel": 4}),
    (15, {"label": "16 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
          "file": "Qwen3.5-9B-Q8_0.gguf", "ctx": 32768, "parallel": 4}),
    (11, {"label": "12 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
          "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 32768, "parallel": 2}),
    (0, {"label": "8 GB", "repo": "unsloth/Qwen3.5-9B-GGUF",
         "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
]


# Without an NVIDIA GPU the engine runs on the CPU: speed (tokens per second) is roughly memory
# bandwidth / model size, so small models are the sensible default. Picked from RAM and cores.
CPU_PRESETS = [  # (minimum RAM in GB, minimum physical cores, preset); the first that fits wins
    (24, 12, {"label": "CPU, 24 GB+ RAM, 12+ cores", "repo": "unsloth/Qwen3.5-9B-GGUF",
              "file": "Qwen3.5-9B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
    (12, 4, {"label": "CPU, 12 GB+ RAM", "repo": "unsloth/Qwen3.5-4B-GGUF",
             "file": "Qwen3.5-4B-Q4_K_M.gguf", "ctx": 16384, "parallel": 2}),
    (6, 1, {"label": "CPU, 6 GB+ RAM", "repo": "unsloth/Qwen3.5-4B-GGUF",
            "file": "Qwen3.5-4B-Q4_K_M.gguf", "ctx": 8192, "parallel": 1}),
    (0, 1, {"label": "CPU, small RAM", "repo": "unsloth/Qwen3.5-2B-GGUF",
            "file": "Qwen3.5-2B-Q4_K_M.gguf", "ctx": 8192, "parallel": 1}),
]
CPU_FALLBACK = ("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf")


def recommend_cpu_settings(ram_mb: int, cores: int) -> dict:
    """Model, context and replies-at-once for a machine without an NVIDIA GPU."""
    gb = max(0, int(ram_mb)) / 1024
    preset = next(p for floor, c, p in CPU_PRESETS if gb >= floor - 0.5 and max(1, int(cores)) >= c)
    repo = preset["repo"]
    return {"device": "cpu", "ram_gb": round(gb, 1), "cores": int(cores), "label": preset["label"],
            "ctx": preset["ctx"], "parallel": preset["parallel"], "gpu_layers": 0,
            "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]),
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in ("mmproj-BF16.gguf", "mmproj-F16.gguf")],
            "fallback_url": HF_RESOLVE.format(repo=CPU_FALLBACK[0], file=CPU_FALLBACK[1])}


def recommend_settings(vram_mb: int) -> dict:
    """Model, context and replies-at-once for a GPU with this much memory (in MB)."""
    gb = max(0, int(vram_mb)) / 1024
    preset = next(p for floor, p in VRAM_PRESETS if gb >= floor - 0.5)  # 16 GB cards report ~15.9
    repo = preset["repo"]
    return {"device": "gpu", "vram_gb": round(gb, 1), "label": preset["label"], "ctx": preset["ctx"],
            "parallel": preset["parallel"], "model_url": HF_RESOLVE.format(repo=repo, file=preset["file"]),
            "vision_urls": [HF_RESOLVE.format(repo=repo, file=f) for f in ("mmproj-BF16.gguf", "mmproj-F16.gguf")],
            "fallback_url": HF_RESOLVE.format(repo="unsloth/Qwen3.5-9B-GGUF", file="Qwen3.5-9B-Q4_K_M.gguf")}


# Official llama.cpp release builds (github.com/ggml-org/llama.cpp/releases). Not every bNNNN tag
# has a release with files, so the installers pick from the release list (or use the latest release).
ENGINE_DL = "https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}"


def engine_asset_names(tag: str, system: str, device: str, cuda: str = "", arch: str = "x64") -> dict:
    """File names of one engine build: {"main": ..., "cudart": ... or None}."""
    if system == "windows":
        if device == "cpu":
            return {"main": f"llama-{tag}-bin-win-cpu-{arch}.zip", "cudart": None}
        return {"main": f"llama-{tag}-bin-win-cuda-{cuda}-{arch}.zip", "cudart": f"cudart-llama-bin-win-cuda-{cuda}-{arch}.zip"}
    if device == "cpu":
        return {"main": f"llama-{tag}-bin-ubuntu-{arch}.tar.gz", "cudart": None}
    return {"main": f"llama-{tag}-bin-ubuntu-cuda-{cuda}-{arch}.tar.gz",
            "cudart": f"cudart-llama-{tag}-bin-ubuntu-cuda-{cuda}-{arch}.tar.gz"}


def cuda_major_for_driver(driver_major: int) -> int:
    """CUDA 13 builds need an R580+ driver; older drivers get the CUDA 12 build."""
    return 13 if driver_major >= 580 else 12


def pick_engine(releases: list, system: str, device: str, driver_major: int = 0, arch: str = "x64") -> Optional[dict]:
    """Newest release with the right build: {"tag", "label", "main", "cudart"} (URLs), or None.
    system: windows | linux; device: gpu | cpu. GPU builds: the newest CUDA version with the
    driver's major (13 or 12), else the newest 12.x; each needs its CUDA runtime file too."""
    plat = "win" if system == "windows" else "ubuntu"
    ext = r"\.zip" if system == "windows" else r"\.tar\.gz"
    vkey = lambda v: tuple(int(x) for x in v.split("."))
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        assets = {a.get("name", ""): a.get("browser_download_url", "") for a in rel.get("assets", [])}
        tag = rel.get("tag_name", "")
        if device == "cpu":
            name = engine_asset_names(tag, system, "cpu", arch=arch)["main"]
            if name in assets:
                return {"tag": tag, "label": f"{tag} cpu", "main": assets[name], "cudart": None}
            continue
        found = []
        for name in assets:
            m = re.match(rf"^llama-(b\d+)-bin-{plat}-cuda-(?:cu)?(\d+(?:\.\d+)+)-{arch}{ext}$", name)
            if not m:
                continue
            ver = m.group(2)
            cud = next((n for n in assets if re.match(
                rf"^cudart-.*{plat}-cuda-(?:cu)?{re.escape(ver)}-{arch}{ext}$", n)), None)
            if cud:
                found.append({"tag": tag, "ver": ver, "main": assets[name], "cudart": assets[cud]})
        for major in (cuda_major_for_driver(driver_major), 12):
            same = sorted((f for f in found if f["ver"].split(".")[0] == str(major)),
                          key=lambda f: vkey(f["ver"]), reverse=True)
            if same:
                f = same[0]
                return {"tag": tag, "label": f"{tag} cuda-{f['ver']}", "main": f["main"], "cudart": f["cudart"]}
    return None


# Used when the GitHub API can't be reached (e.g. rate limits): known CUDA versions per platform.
ENGINE_CUDA_VERSIONS = {"windows": {13: "13.5", 12: "12.4"}, "linux": {13: "13.5", 12: "12.8"}}


def engine_for_tag(tag: str, system: str, device: str, driver_major: int = 0, arch: str = "x64") -> dict:
    """The same result as pick_engine for a release tag given by hand (no API needed)."""
    if device == "cpu":
        n = engine_asset_names(tag, system, "cpu", arch=arch)
        label = f"{tag} cpu"
    else:
        cuda = ENGINE_CUDA_VERSIONS[system][cuda_major_for_driver(driver_major)]
        n = engine_asset_names(tag, system, "gpu", cuda, arch)
        label = f"{tag} cuda-{cuda}"
    return {"tag": tag, "label": label, "main": ENGINE_DL.format(tag=tag, name=n["main"]),
            "cudart": ENGINE_DL.format(tag=tag, name=n["cudart"]) if n["cudart"] else None}


class ModelManager:
    """Lists, downloads, switches and deletes GGUF models in one folder."""

    def __init__(self, holder: "ModelHolder", models_dir: str, config_path: Optional[str]):
        self.holder = holder
        self.dir = os.path.abspath(models_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.config_path = config_path
        self.downloads = {}
        self._vram = None

    # ---- helpers
    @property
    def device(self) -> str:
        args = getattr(self.holder, "args", None)
        return "cpu" if getattr(args, "gpu_layers", -1) == 0 else "gpu"

    @property
    def vram_total(self):
        """GPU memory in GB, or RAM when the engine runs on the CPU (what models must fit in)."""
        if self._vram is None:
            if self.device == "cpu":
                self._vram = system_memory() or 0
            else:
                m = gpu_memory()
                self._vram = m[1] if m else 0
        return self._vram or None

    def safe_path(self, path: str) -> str:
        full = os.path.abspath(os.path.join(self.dir, path))
        if os.path.commonpath([full, self.dir]) != self.dir:
            raise ValueError("Path is outside the models folder")
        return full

    @staticmethod
    def find_mmproj(folder: str) -> Optional[str]:
        try:
            names = sorted(n for n in os.listdir(folder)
                           if n.lower().startswith("mmproj") and n.lower().endswith(".gguf"))
        except OSError:
            return None
        return os.path.join(folder, names[0]) if names else None

    @property
    def can_switch(self) -> bool:
        return self.holder.args.model != "echo"

    # ---- local models
    def local_models(self) -> List[dict]:
        active = os.path.abspath(self.holder.args.model) if self.can_switch else None
        out = []
        for root, dirs, files in os.walk(self.dir):
            dirs[:] = [d for d in dirs if d.lower() != "embeddings"]  # not chat models
            if os.path.relpath(root, self.dir).count(os.sep) >= 1:
                dirs[:] = []  # at most one folder level deep
            for n in files:
                low = n.lower()
                if not low.endswith(".gguf") or low.startswith("mmproj"):
                    continue
                if _SPLIT.search(n) and not re.search(r"-00001-of-\d{5}\.gguf$", n, re.I):
                    continue
                full = os.path.join(root, n)
                out.append({
                    "path": os.path.relpath(full, self.dir).replace(os.sep, "/"),
                    "name": n,
                    "folder": os.path.relpath(root, self.dir).replace(os.sep, "/"),
                    "size": os.path.getsize(full),
                    "active": full == active,
                    "vision": bool(self.find_mmproj(root)),
                })
        return sorted(out, key=lambda m: (not m["active"], m["name"].lower()))

    def save_config(self):
        if not self.config_path:
            return
        try:
            with open(self.config_path, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
        cfg["model"] = os.path.abspath(self.holder.args.model)
        cfg["mmproj"] = self.holder.args.mmproj or ""
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)

    def activate(self, path: str):
        if not self.can_switch:
            raise ValueError("Switching isn't available in echo mode")
        full = self.safe_path(path)
        if not os.path.isfile(full):
            raise ValueError("Model file not found")
        if self.holder.status == "loading":
            raise ValueError("A model is still loading; try again when it's ready")
        mm = self.find_mmproj(os.path.dirname(full)) if self.holder.args.llama_server else None
        self.holder.switch(full, mm)
        self.save_config()

    def delete(self, path: str):
        full = self.safe_path(path)
        if self.can_switch and full == os.path.abspath(self.holder.args.model):
            raise ValueError("Can't delete the model in use; switch to another one first")
        if not os.path.isfile(full):
            raise ValueError("Model file not found")
        os.remove(full)
        folder = os.path.dirname(full)
        if folder != self.dir:  # clean up a download folder left with only vision files
            rest = [n for n in os.listdir(folder) if n.lower().endswith(".gguf")
                    and not n.lower().startswith("mmproj")]
            if not rest:
                for n in os.listdir(folder):
                    os.remove(os.path.join(folder, n))
                os.rmdir(folder)

    # ---- downloads
    def start_download(self, repo: str, file: str) -> str:
        if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo) or ".." in file or not file.lower().endswith(".gguf"):
            raise ValueError("Invalid repo or file name")
        folder = self.safe_path(repo.replace("/", "__"))
        dest = os.path.join(folder, os.path.basename(file))
        for d in self.downloads.values():
            if d["dest"] == dest and d["status"] in ("queued", "downloading"):
                return d["id"]
        did = uuid.uuid4().hex[:8]
        self.downloads[did] = {"id": did, "repo": repo, "file": file, "dest": dest,
                               "name": os.path.basename(file), "status": "queued",
                               "done": 0, "total": 0, "speed": 0, "error": None,
                               "cancel": threading.Event()}
        threading.Thread(target=self._download, args=(did,), daemon=True).start()
        return did

    def _download(self, did: str):
        import httpx
        d = self.downloads[did]
        url = f"{HF_ENDPOINT}/{d['repo']}/resolve/main/{d['file']}"
        part = d["dest"] + ".part"
        os.makedirs(os.path.dirname(d["dest"]), exist_ok=True)
        headers = {"User-Agent": "llm-server"}
        if os.environ.get("HF_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['HF_TOKEN']}"
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            d["status"] = "downloading"
            with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                              timeout=httpx.Timeout(60, connect=20)) as r:
                if r.status_code == 416:  # already complete
                    pass
                elif r.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {r.status_code}")
                else:
                    if r.status_code == 200:
                        have = 0  # server ignored the range: start over
                    d["total"] = have + int(r.headers.get("content-length", 0))
                    d["done"] = have
                    t_last, b_last = time.time(), have
                    with open(part, "ab" if have else "wb") as f:
                        for chunk in r.iter_bytes(1024 * 1024):
                            if d["cancel"].is_set():
                                d["status"] = "cancelled"
                                return
                            f.write(chunk)
                            d["done"] += len(chunk)
                            now = time.time()
                            if now - t_last >= 1:
                                d["speed"] = (d["done"] - b_last) / (now - t_last)
                                t_last, b_last = now, d["done"]
            with open(part, "rb") as f:
                if f.read(4) != b"GGUF":
                    raise RuntimeError("Downloaded file is not a valid GGUF model")
            os.replace(part, d["dest"])
            d["status"], d["done"] = "done", d["total"] or os.path.getsize(d["dest"])
        except Exception as e:
            d["status"], d["error"] = "error", str(e)

    def cancel(self, did: str):
        d = self.downloads.get(did)
        if d:
            d["cancel"].set()
            part = d["dest"] + ".part"
            if d["status"] in ("queued", "downloading", "error"):
                d["status"] = "cancelled"
                threading.Timer(1.5, lambda: os.path.exists(part) and os.remove(part)).start()

    def download_list(self) -> List[dict]:
        return [{k: v for k, v in d.items() if k != "cancel"} for d in self.downloads.values()
                if d["status"] != "cancelled"]

    # ---- Hugging Face
    async def hf_get(self, path: str, params=None):
        import httpx
        headers = {"User-Agent": "llm-server"}
        if os.environ.get("HF_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['HF_TOKEN']}"
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(HF_ENDPOINT + path, params=params, headers=headers)
            r.raise_for_status()
            return r.json()

    async def hf_search(self, q: str) -> List[dict]:
        data = await self.hf_get("/api/models", {"search": q, "filter": "gguf", "sort": "downloads",
                                                 "direction": "-1", "limit": "25"})
        return [{"id": m.get("id") or m.get("modelId"), "downloads": m.get("downloads", 0),
                 "likes": m.get("likes", 0)} for m in data]

    async def hf_files(self, repo: str) -> dict:
        if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", repo):
            raise ValueError("Invalid repo name")
        items = await self.hf_get(f"/api/models/{repo}/tree/main", {"recursive": "true"})
        vram = self.vram_total
        files, mmproj = [], []
        for it in items:
            p = it.get("path", "")
            if it.get("type") != "file" or not p.lower().endswith(".gguf"):
                continue
            size = (it.get("lfs") or {}).get("size") or it.get("size") or 0
            if os.path.basename(p).lower().startswith("mmproj"):
                mmproj.append({"path": p, "size": size})
            elif not _SPLIT.search(p):
                files.append({"path": p, "size": size})
        for f in files:
            f["fit"] = fit_label(f["size"], vram, device=self.device)
        files.sort(key=lambda f: f["size"])
        mmproj.sort(key=lambda f: (0 if re.search(r"f16", f["path"], re.I) else 1, f["size"]))
        cpu = self.device == "cpu"
        return {"repo": repo, "files": files, "mmproj": mmproj[:1], "device": self.device,
                "vram_gb": None if cpu else vram, "ram_gb": vram if cpu else None}


# =============================================================== sign-in (remote access)

import hashlib
import hmac
import secrets

SESSION_DAYS = 30
MIN_PASSWORD = 12            # characters, for every new password
LOCKOUT_FAILURES, LOCKOUT_SECONDS = 10, 900   # wrong passwords per address -> locked this long


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 240_000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt).split("$")[2], digest)


def read_json(path: Optional[str]) -> dict:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_json(path: str, data: dict):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


DEFAULT_LIMITS = {"messages_per_day": 100, "tokens_per_day": 200000, "web": True, "docs": True,
                  "collections": None, "uploads": True, "thinking": True, "tools": None}
# Requests that count as a message. "tool result" (an app sending back its tools' results) doesn't:
# it continues the same question. Its tokens still count.
MESSAGE_ENDPOINTS = ("chat", "web search chat", "documents chat", "tools chat", "ollama chat", "ollama generate")


class Accounts:
    """User accounts (one admin + members) and each user's saved chats, in SQLite."""

    def __init__(self, path: str, config_path: Optional[str] = None):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.config_path = config_path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE,
                    role TEXT, pw_hash TEXT, created REAL, disabled INTEGER DEFAULT 0,
                    limits TEXT, token_version INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS chats (id TEXT, user_id TEXT, title TEXT, updated REAL,
                    data TEXT, PRIMARY KEY (user_id, id));
                CREATE INDEX IF NOT EXISTS idx_chats_user ON chats(user_id, updated);
                CREATE TABLE IF NOT EXISTS login_failures (ip TEXT, t REAL);
                CREATE INDEX IF NOT EXISTS idx_login_failures ON login_failures(ip, t);
            """)
            cols = [r[1] for r in self.db.execute("PRAGMA table_info(users)")]
            if "must_change" not in cols:  # added for public servers (short old passwords)
                self.db.execute("ALTER TABLE users ADD COLUMN must_change INTEGER DEFAULT 0")
            if not self.db.execute("SELECT 1 FROM users").fetchone():
                # First start: the admin account takes over the existing password, if any.
                old = read_json(config_path).get("password_hash") if config_path else None
                self.db.execute("INSERT INTO users (id, username, role, pw_hash, created, limits) "
                                "VALUES (?, 'admin', 'admin', ?, ?, '{}')", (uuid.uuid4().hex[:10], old, time.time()))
            self.db.commit()

    # ---- users
    COLS = ["id", "username", "role", "pw_hash", "created", "disabled", "limits", "token_version", "must_change"]

    def _row(self, r) -> Optional[dict]:
        if not r:
            return None
        u = dict(zip(self.COLS, r))
        u["limits"] = {**DEFAULT_LIMITS, **json.loads(u["limits"] or "{}")} if u["role"] != "admin" else {}
        u["disabled"] = bool(u["disabled"])
        u["must_change"] = bool(u["must_change"])
        return u

    def get(self, uid: Optional[str]) -> Optional[dict]:
        with self.lock:
            return self._row(self.db.execute(f"SELECT {','.join(self.COLS)} FROM users WHERE id = ?", (uid,)).fetchone())

    def by_name(self, name: str) -> Optional[dict]:
        with self.lock:
            return self._row(self.db.execute(f"SELECT {','.join(self.COLS)} FROM users WHERE username = ?",
                                             (name.strip(),)).fetchone())

    def admin(self) -> dict:
        with self.lock:
            return self._row(self.db.execute(f"SELECT {','.join(self.COLS)} FROM users WHERE role = 'admin' "
                                             "ORDER BY created LIMIT 1").fetchone())

    def all(self) -> List[dict]:
        with self.lock:
            return [self._row(r) for r in self.db.execute(
                f"SELECT {','.join(self.COLS)} FROM users ORDER BY role, username COLLATE NOCASE").fetchall()]

    @staticmethod
    def public(u: dict) -> dict:
        return {k: u[k] for k in ("id", "username", "role", "created", "disabled", "limits")} | \
               {"has_password": bool(u.get("pw_hash")), "must_change": bool(u.get("must_change"))}

    @staticmethod
    def check_username(name: str) -> str:
        name = str(name or "").strip()
        if not re.fullmatch(r"[\w.\-@]{2,32}", name):
            raise ValueError("Usernames are 2-32 letters, digits, dots, dashes, @ or _")
        return name

    @staticmethod
    def clean_limits(lim: dict) -> dict:
        out = {}
        for k in ("messages_per_day", "tokens_per_day"):
            v = lim.get(k, DEFAULT_LIMITS[k])
            out[k] = None if v in (None, "", 0) else max(1, int(v))
        for k in ("web", "docs", "uploads", "thinking"):
            out[k] = bool(lim.get(k, DEFAULT_LIMITS[k]))
        c = lim.get("collections")
        out["collections"] = [str(x) for x in c] if isinstance(c, list) else None
        t = lim.get("tools")  # server tools this person may use: None = all the admin has switched on
        out["tools"] = [str(x) for x in t] if isinstance(t, list) else None
        return out

    def create(self, username: str, password: str, role: str = "member", limits: Optional[dict] = None) -> dict:
        username = self.check_username(username)
        if len(password or "") < MIN_PASSWORD:
            raise ValueError(f"Passwords need at least {MIN_PASSWORD} characters")
        if role not in ("admin", "member"):
            raise ValueError("Role must be admin or member")
        if self.by_name(username):
            raise ValueError("That username is taken")
        uid = uuid.uuid4().hex[:10]
        with self.lock:
            self.db.execute("INSERT INTO users (id, username, role, pw_hash, created, limits) VALUES (?, ?, ?, ?, ?, ?)",
                            (uid, username, role, hash_password(password), time.time(),
                             json.dumps(self.clean_limits(limits or {}))))
            self.db.commit()
        return self.get(uid)

    def update(self, uid: str, **f) -> dict:
        u = self.get(uid)
        if not u:
            raise ValueError("User not found")
        sets, args = [], []
        if "username" in f:
            name = self.check_username(f["username"])
            other = self.by_name(name)
            if other and other["id"] != uid:
                raise ValueError("That username is taken")
            sets.append("username = ?"); args.append(name)
        if "limits" in f:
            sets.append("limits = ?"); args.append(json.dumps(self.clean_limits(f["limits"] or {})))
        if "role" in f or "disabled" in f:
            role = f.get("role", u["role"])
            disabled = bool(f.get("disabled", u["disabled"]))
            if u["role"] == "admin" and (role != "admin" or disabled):
                admins = [x for x in self.all() if x["role"] == "admin" and not x["disabled"]]
                if len(admins) <= 1:
                    raise ValueError("You can't remove or disable the last admin")
            if role not in ("admin", "member"):
                raise ValueError("Role must be admin or member")
            sets += ["role = ?", "disabled = ?"]; args += [role, int(disabled)]
            if disabled:
                sets.append("token_version = token_version + 1")  # signs them out
        if sets:
            with self.lock:
                self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*args, uid))
                self.db.commit()
        return self.get(uid)

    def set_password(self, uid: str, password: Optional[str]):
        if password is not None and len(password) < MIN_PASSWORD:
            raise ValueError(f"Passwords need at least {MIN_PASSWORD} characters")
        h = hash_password(password) if password else None
        with self.lock:
            self.db.execute("UPDATE users SET pw_hash = ?, must_change = 0, token_version = token_version + 1 "
                            "WHERE id = ?", (h, uid))
            self.db.commit()
        u = self.get(uid)
        if u and u["id"] == self.admin()["id"] and self.config_path:
            cfg = read_json(self.config_path)  # setup scripts look here to see if a password exists
            if h:
                cfg["password_hash"] = h
            else:
                cfg.pop("password_hash", None)
            write_json(self.config_path, cfg)

    def delete(self, uid: str):
        u = self.get(uid)
        if not u:
            raise ValueError("User not found")
        if u["role"] == "admin" and len([x for x in self.all() if x["role"] == "admin"]) <= 1:
            raise ValueError("You can't delete the last admin")
        with self.lock:
            self.db.execute("DELETE FROM chats WHERE user_id = ?", (uid,))
            self.db.execute("DELETE FROM users WHERE id = ?", (uid,))
            self.db.commit()

    def require_change(self, uid: str):
        """This user must choose a new password before doing anything else."""
        with self.lock:
            self.db.execute("UPDATE users SET must_change = 1 WHERE id = ?", (uid,))
            self.db.commit()

    # ---- wrong-password counts per address (kept in the database, so a restart doesn't reset them)
    def add_failure(self, ip: str):
        with self.lock:
            now = time.time()
            self.db.execute("INSERT INTO login_failures (ip, t) VALUES (?, ?)", (ip, now))
            self.db.execute("DELETE FROM login_failures WHERE t < ?", (now - 86400,))
            self.db.commit()

    def failures_since(self, ip: str, since: float) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM login_failures WHERE ip = ? AND t >= ?",
                                   (ip, since)).fetchone()[0]

    def clear_failures(self, ip: str):
        with self.lock:
            self.db.execute("DELETE FROM login_failures WHERE ip = ?", (ip,))
            self.db.commit()

    # ---- chats (each user only ever sees their own)
    def list_chats(self, uid: str, q: Optional[str] = None) -> List[dict]:
        sql, args = "SELECT id, title, updated, data FROM chats WHERE user_id = ?", [uid]
        if q:
            sql += " AND (title LIKE ? OR data LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY updated DESC LIMIT 500", args).fetchall()
        out = []
        for cid, title, updated, data in rows:
            try:
                aid = json.loads(data).get("assistantId")
            except ValueError:
                aid = None
            out.append({"id": cid, "title": title, "updated": updated, "assistantId": aid})
        return out

    def chat_count(self, uid: str) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM chats WHERE user_id = ?", (uid,)).fetchone()[0]

    def get_chat(self, uid: str, cid: str) -> Optional[dict]:
        with self.lock:
            r = self.db.execute("SELECT data FROM chats WHERE user_id = ? AND id = ?", (uid, cid)).fetchone()
        return json.loads(r[0]) if r else None

    def put_chat(self, uid: str, cid: str, chat: dict):
        data = json.dumps(chat)
        if len(data) > 40 * 1024 * 1024:
            raise ValueError("This chat is too large to save (over 40 MB)")
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO chats (id, user_id, title, updated, data) VALUES (?, ?, ?, ?, ?)",
                            (cid, uid, str(chat.get("title", ""))[:200], float(chat.get("updated") or time.time()), data))
            self.db.commit()

    def delete_chat(self, uid: str, cid: str):
        with self.lock:
            self.db.execute("DELETE FROM chats WHERE user_id = ? AND id = ?", (uid, cid))
            self.db.commit()


def split_host_port(value: str):
    """'localhost:8000' -> ('localhost', 8000); '[::1]:8000' -> ('::1', 8000); port None if absent."""
    value = (value or "").strip().lower()
    host, port = value, None
    if value.startswith("["):
        end = value.find("]")
        host, rest = (value[1:end], value[end + 1:]) if end > 0 else (value, "")
        if rest.startswith(":"):
            port = rest[1:]
    elif value.count(":") == 1:
        host, port = value.split(":")
    try:
        port = int(port) if port else None
    except ValueError:
        port = -1  # malformed: never matches an origin
    return host.rstrip("."), port


def is_loopback_name(host: str) -> bool:
    """localhost, or a loopback IP literal (127.0.0.0/8, ::1)."""
    import ipaddress
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Auth:
    """Who is calling, and may they?

    * This PC itself is the admin, without signing in.
    * Other devices sign in with a username and password (a session cookie),
      or call the API with a key; each key belongs to a user.
    * Until some account has a password or a key exists, only this PC is allowed.
    """

    proxy_port: Optional[int] = None  # requests arriving on this port came through the HTTPS proxy (Caddy)

    def __init__(self, config_path: Optional[str], api_key: Optional[str], password: Optional[str],
                 accounts: Optional[Accounts] = None):
        self.config_path = config_path
        self.api_key = api_key
        self.accounts = accounts or Accounts(os.path.join(HERE, "..", "data", "accounts.db"), config_path)
        if password:  # --password / LLM_PASSWORD sets the admin's password
            self.accounts.set_password(self.accounts.admin()["id"], password)
        self._mtime = None
        self.secret = secrets.token_bytes(32)
        self._reload()

    def _reload(self):
        if not self.config_path:
            return
        try:
            mtime = os.path.getmtime(self.config_path)
        except OSError:
            return
        if mtime == self._mtime:
            return
        self._mtime = mtime
        cfg = read_json(self.config_path)
        if not cfg.get("session_secret"):  # keeps sessions valid across restarts
            cfg["session_secret"] = secrets.token_hex(32)
            write_json(self.config_path, cfg)
            self._mtime = os.path.getmtime(self.config_path)
        self.secret = bytes.fromhex(cfg["session_secret"])

    @property
    def has_password(self) -> bool:
        return any(u.get("pw_hash") for u in self.accounts.all())


    @property
    def public(self) -> bool:
        """Served on the internet through the HTTPS proxy (server mode)."""
        return bool(Auth.proxy_port)

    @staticmethod
    def proxied(request) -> bool:
        """Arrived on the proxy's own port. Decided by the socket the request came in on, never by
        headers, so a proxy that forgot or rewrote a header still can't make a request look local."""
        server = request.scope.get("server") or (None, None)
        return bool(Auth.proxy_port) and server[1] == Auth.proxy_port

    @staticmethod
    def client_ip(request) -> str:
        """The caller's address. Forwarding headers are believed only from the HTTPS proxy (its own
        port) or, on the normal port, from a program on this PC such as Tailscale Serve."""
        peer = request.client.host if request.client else "?"
        fwd = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
        if Auth.proxied(request):
            return fwd[-1] if fwd else peer  # the proxy sets this itself; the last entry is its own
        if fwd and peer in ("127.0.0.1", "::1") and not Auth.proxy_port:
            return fwd[0]
        return peer

    @staticmethod
    def is_https(request) -> bool:
        """Whether the browser reached us over HTTPS (so cookies can be Secure)."""
        return Auth.proxied(request) or request.url.scheme == "https" or "x-forwarded-for" in request.headers

    @staticmethod
    def from_this_pc(request) -> bool:
        """Came in over loopback, and not forwarded by a proxy such as Tailscale Serve or Caddy."""
        if Auth.proxied(request):
            return False  # internet traffic through Caddy: never this PC, whatever the headers say
        host = request.client.host if request.client else ""
        forwarded = any(h in request.headers for h in
                        ("x-forwarded-for", "forwarded", "tailscale-user-login", "x-real-ip"))
        return host in ("127.0.0.1", "::1", "localhost") and not forwarded

    @staticmethod
    def cross_site_reason(request) -> Optional[str]:
        """Why a request from this PC must not get the PC's admin trust, or None.

        Any web page open in a browser on this PC can send requests to 127.0.0.1, so the
        loopback address alone doesn't prove the request is the owner's. Admin trust is only
        given when nothing shows the request was made by another website:
        * Host must be a loopback name (localhost, 127.x.x.x, ::1). A page on another
          domain that re-points its DNS at 127.0.0.1 (DNS rebinding) still sends its own name.
        * Origin, when sent (browsers send it on cross-origin fetches and on every POST),
          must be this server's own origin. "null" (sandboxed frames, files) never is.
        * Sec-Fetch-Site cross-site/same-site is refused, except for a plain GET/HEAD page
          navigation (a link or bookmark), which can't read or change anything on its own.
        Apps that aren't browsers (curl, Python, Ollama/OpenAI clients) send none of these
        headers except Host, so they keep working. Browser apps on other sites use a key.
        """
        h = request.headers
        host, port = split_host_port(h.get("host", ""))
        if not is_loopback_name(host):
            return "host"
        origin = h.get("origin")
        if origin is not None:
            from urllib.parse import urlsplit
            try:
                o = urlsplit(origin.strip())
                o_port = o.port or {"http": 80, "https": 443}.get(o.scheme)
            except ValueError:
                return "origin"
            own_scheme = request.url.scheme
            own_port = port or {"http": 80, "https": 443}.get(own_scheme)
            if (o.scheme != own_scheme or (o.hostname or "").lower().rstrip(".") != host
                    or o_port != own_port):
                return "origin"
        site = h.get("sec-fetch-site", "").lower()
        if site in ("cross-site", "same-site"):
            navigation = request.method in ("GET", "HEAD") and h.get("sec-fetch-mode", "").lower() == "navigate"
            if not navigation:
                return "site"
        return None

    @staticmethod
    def is_local(request) -> bool:
        """This PC itself (the admin): loopback, not forwarded, and not sent by another website."""
        return Auth.from_this_pc(request) and Auth.cross_site_reason(request) is None

    def _sig(self, msg: str) -> str:
        return hmac.new(self.secret, msg.encode(), hashlib.sha256).hexdigest()

    def make_token(self, user: Optional[dict] = None) -> str:
        user = user or self.accounts.admin()
        msg = f"{user['id']}.{user['token_version']}.{int(time.time()) + SESSION_DAYS * 86400}"
        return f"{msg}.{self._sig(msg)}"

    def token_user(self, token: Optional[str]) -> Optional[dict]:
        try:
            uid, ver, exp, sig = (token or "").split(".")
        except ValueError:
            return None
        if not hmac.compare_digest(sig, self._sig(f"{uid}.{ver}.{exp}")) or int(exp) < time.time():
            return None
        u = self.accounts.get(uid)
        if not u or u["disabled"] or str(u["token_version"]) != ver:
            return None
        return u


    @property
    def keys(self) -> List[dict]:
        return read_json(self.config_path).get("api_keys", []) if self.config_path else []

    def find_key(self, key: str) -> Optional[dict]:
        digest = hashlib.sha256(key.encode()).hexdigest()
        return next((k for k in self.keys if hmac.compare_digest(k.get("hash", ""), digest)), None)

    @staticmethod
    def request_key(request) -> Optional[str]:
        a = request.headers.get("authorization", "")
        if a.lower().startswith("bearer "):
            return a[7:].strip()
        return request.headers.get("x-api-key")

    def _key_user(self, key: str):
        """(user, client name) for an API key, or (None, None)."""
        if self.api_key and hmac.compare_digest(key, self.api_key):
            return self.accounts.admin(), "API key"
        k = self.find_key(key)
        if k:
            u = self.accounts.get(k.get("user")) or self.accounts.admin()
            return (None, None) if u["disabled"] else (u, k["name"])
        return None, None

    def allowed(self, request) -> bool:
        """Checks access; notes the user and app in request.state (for limits and stats)."""
        self._reload()
        st = request.state
        st.user, st.client, st.via = None, "web chat", "open"
        key = self.request_key(request)
        if self.is_local(request):
            u, name = self._key_user(key) if key else (None, None)
            st.user, st.client, st.via = u or self.accounts.admin(), name or "this PC", "local"
            return True
        if key:
            u, name = self._key_user(key)
            if u:
                st.user, st.client, st.via = u, name, "key"
                return True
        u = self.token_user(request.cookies.get("llm_session"))
        if u:
            st.user, st.client, st.via = u, "web chat", "session"
            return True
        return False

    # ---- brute-force protection (counts are stored in accounts.db and survive restarts)
    def locked(self, ip: str) -> bool:
        return self.accounts.failures_since(ip, time.time() - LOCKOUT_SECONDS) >= LOCKOUT_FAILURES

    def failed(self, ip: str):
        self.accounts.add_failure(ip)

    def cleared(self, ip: str):
        self.accounts.clear_failures(ip)


def tailscale_exe() -> Optional[str]:
    import shutil
    if os.environ.get("LLM_TAILSCALE"):  # override (tests use a fake)
        return os.environ["LLM_TAILSCALE"]
    exe = shutil.which("tailscale")
    if not exe and os.name == "nt":
        p = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        exe = p if os.path.exists(p) else None
    return exe


def remote_info(port: int) -> dict:
    """Is this server shared over Tailscale Serve, and at which address?"""
    exe = tailscale_exe()
    if not exe:
        return {"installed": False, "enabled": False, "url": None}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    launcher = [sys.executable, exe] if exe.lower().endswith(".py") else [exe]

    def run(*a):
        r = subprocess.run([*launcher, *a], capture_output=True, text=True, timeout=8, creationflags=flags)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
    try:
        serve = run("serve", "status", "--json")
        status = run("status", "--json")
    except Exception:
        return {"installed": True, "enabled": False, "url": None}
    url = None
    for hostport, web in (serve.get("Web") or {}).items():
        for handler in (web.get("Handlers") or {}).values():
            proxy = str(handler.get("Proxy", ""))
            if re.search(rf"(127\.0\.0\.1|localhost):{port}/?$", proxy):
                host, _, p = hostport.rpartition(":")
                url = f"https://{host}" + ("" if p == "443" else f":{p}")
    if not url and (status.get("Self") or {}).get("DNSName"):
        pass  # Tailscale is installed but this server isn't shared
    return {"installed": True, "enabled": bool(url), "url": url,
            "logged_in": status.get("BackendState") == "Running"}


# =============================================================== backups

class Backups:
    """Copies of the data that can't be downloaded again: settings, accounts and chats, usage
    stats and the knowledge base (models are left out). Each backup is one zip file. SQLite files
    are copied with SQLite's own backup API, so a backup taken while the server runs is consistent.
    Runs once a day at `hour` (local time) and keeps the newest `keep` backups."""

    PREFIX = "llm-backup-"

    def __init__(self, dest: str, config_path: Optional[str], stats_path: Optional[str],
                 kb_dir: Optional[str], keep: int = 14, hour: int = 3, log_dir: Optional[str] = None):
        self.dest = os.path.abspath(dest)
        self.config_path = config_path
        self.stats_path = stats_path
        self.kb_dir = kb_dir
        self.keep = max(1, int(keep))
        self.hour = int(hour) % 24
        self.log_dir = log_dir
        self.lock = threading.Lock()
        self.last = None  # {"time", "ok", "file" or "error"}

    def _log(self, msg: str):
        if not self.log_dir:
            return
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            with open(os.path.join(self.log_dir, "backup.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except OSError:
            pass

    @staticmethod
    def _copy_sqlite(src: str, dst: str):
        a = sqlite3.connect(src, timeout=30)
        b = sqlite3.connect(dst)
        try:
            with b:
                a.backup(b)
        finally:
            b.close()
            a.close()

    def sources(self) -> List[tuple]:
        """(path, name inside the zip, is_sqlite) for everything that exists."""
        out = []
        if self.config_path:
            base = os.path.dirname(os.path.abspath(self.config_path))
            out.append((self.config_path, "config.json", False))
            out.append((os.path.join(base, "accounts.db"), "accounts.db", True))
            for root, _, names in os.walk(os.path.join(base, "tools")):  # tool plugins
                for n in names:
                    if n.endswith((".py", ".txt", ".json")):
                        full = os.path.join(root, n)
                        out.append((full, "tools/" + os.path.relpath(full, os.path.join(base, "tools")).replace(os.sep, "/"), False))
        if self.stats_path:
            out.append((self.stats_path, "stats.db", True))
        if self.kb_dir:
            out.append((os.path.join(self.kb_dir, "knowledge.db"), "knowledge/knowledge.db", True))
            files = os.path.join(self.kb_dir, "files")
            for root, _, names in os.walk(files):
                for n in names:
                    full = os.path.join(root, n)
                    rel = os.path.relpath(full, self.kb_dir).replace(os.sep, "/")
                    out.append((full, "knowledge/" + rel, False))
        return [x for x in out if os.path.isfile(x[0])]

    def run(self) -> dict:
        """Makes one backup now; returns {"ok", "file", "size"} or raises."""
        import tempfile
        import zipfile
        with self.lock:
            os.makedirs(self.dest, exist_ok=True)
            name = self.PREFIX + time.strftime("%Y%m%d-%H%M%S") + ".zip"
            final = os.path.join(self.dest, name)
            n = 1
            while os.path.exists(final):  # two in the same second
                final = os.path.join(self.dest, f"{name[:-4]}-{n}.zip"); n += 1
            part = final + ".part"
            try:
                with tempfile.TemporaryDirectory() as tmp, \
                        zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                    for i, (src, arc, is_db) in enumerate(self.sources()):
                        if is_db:
                            copy = os.path.join(tmp, f"{i}.db")
                            self._copy_sqlite(src, copy)
                            z.write(copy, arc)
                        else:
                            z.write(src, arc)
                    z.writestr("BACKUP.txt", "LLM Server backup made " + time.strftime("%Y-%m-%d %H:%M:%S") +
                               ".\nTo restore: stop the server, then copy config.json and accounts.db into the "
                               "data folder,\nstats.db into its logs folder and the knowledge folder over the "
                               "data folder's knowledge folder.\n")
                os.replace(part, final)
            except Exception as e:
                try:
                    os.remove(part)
                except OSError:
                    pass
                self.last = {"time": time.time(), "ok": False, "error": str(e)}
                self._log(f"backup failed: {e!r}")
                raise
            removed = self.prune()
            size = os.path.getsize(final)
            self.last = {"time": time.time(), "ok": True, "file": os.path.basename(final), "size": size}
            self._log(f"backup written: {final} ({size // 1024} KB)" + (f"; removed {removed} old" if removed else ""))
            return dict(self.last)

    def list(self) -> List[dict]:
        try:
            names = [n for n in os.listdir(self.dest) if n.startswith(self.PREFIX) and n.endswith(".zip")]
        except OSError:
            return []
        out = []
        for n in names:
            full = os.path.join(self.dest, n)
            try:
                out.append({"file": n, "size": os.path.getsize(full), "time": os.path.getmtime(full)})
            except OSError:
                pass
        return sorted(out, key=lambda b: (b["time"], b["file"]), reverse=True)  # newest first

    def prune(self) -> int:
        old = self.list()[self.keep:]
        for b in old:
            try:
                os.remove(os.path.join(self.dest, b["file"]))
            except OSError:
                pass
        return len(old)

    def seconds_until_next(self, now: Optional[float] = None) -> float:
        now = time.time() if now is None else now
        t = time.localtime(now)
        target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, self.hour, 0, 0, 0, 0, -1))
        if target <= now:
            target = time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, self.hour, 0, 0, 0, 0, -1))
        return target - now

    def start_schedule(self):
        def loop():
            # Catch up at start if the newest backup is more than a day old (the server was off).
            newest = self.list()[:1]
            if not newest or time.time() - newest[0]["time"] > 26 * 3600:
                time.sleep(120)  # let the server settle first
                try:
                    self.run()
                except Exception:
                    pass
            while True:
                time.sleep(max(60, self.seconds_until_next()))
                try:
                    self.run()
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True, name="backups").start()


# =============================================================== usage stats


class Stats:
    """Requests, tokens and speed, kept in a small SQLite file."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("""CREATE TABLE IF NOT EXISTS requests (
                ts REAL, day TEXT, client TEXT, model TEXT, endpoint TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER, ms INTEGER,
                tps REAL, ok INTEGER)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_day ON requests(day)")
            try:  # added with user accounts
                self.db.execute("ALTER TABLE requests ADD COLUMN user_id TEXT")
            except sqlite3.OperationalError:
                pass
            self.db.commit()

    def record(self, client, model, endpoint, prompt=0, completion=0, ms=0, tps=None, ok=True, user_id=None):
        try:
            with self.lock:
                self.db.execute("INSERT INTO requests (ts, day, client, model, endpoint, prompt_tokens, "
                                "completion_tokens, ms, tps, ok, user_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (time.time(), time.strftime("%Y-%m-%d"), client or "unknown",
                                 model or "", endpoint, int(prompt or 0), int(completion or 0),
                                 int(ms or 0), tps, 1 if ok else 0, user_id))
                self.db.commit()
        except sqlite3.Error as e:
            print("stats error:", e)

    def today(self, user_id: str) -> dict:
        """Messages and tokens a user has used today (for daily limits)."""
        marks = ",".join("?" * len(MESSAGE_ENDPOINTS))
        with self.lock:
            m, t = self.db.execute(
                f"SELECT SUM(CASE WHEN endpoint IN ({marks}) THEN 1 ELSE 0 END), "
                "SUM(prompt_tokens + completion_tokens) FROM requests WHERE day = ? AND user_id = ?",
                (*MESSAGE_ENDPOINTS, time.strftime("%Y-%m-%d"), user_id)).fetchone()
        return {"messages": m or 0, "tokens": t or 0}

    def summary(self, days: int = 30, user_id: Optional[str] = None) -> dict:
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - (days - 1) * 86400))
        where = "day >= ?" + (" AND user_id = ?" if user_id else "")
        params = (since, user_id) if user_id else (since,)
        q = lambda sql: [dict(zip([c[0] for c in cur.description], row))
                         for cur in [self.db.execute(sql.replace("day >= ?", where), params)] for row in cur.fetchall()]
        agg = ("COUNT(*) AS requests, SUM(prompt_tokens) AS prompt_tokens, "
               "SUM(completion_tokens) AS completion_tokens, ROUND(AVG(tps), 1) AS avg_tps, "
               "SUM(1 - ok) AS errors, MAX(ts) AS last")
        with self.lock:
            return {
                "days": days, "since": since,
                "total": q(f"SELECT {agg} FROM requests WHERE day >= ?")[0],
                "by_day": q(f"SELECT day, {agg} FROM requests WHERE day >= ? GROUP BY day ORDER BY day"),
                "by_model": q(f"SELECT model, {agg} FROM requests WHERE day >= ? GROUP BY model ORDER BY requests DESC"),
                "by_client": q(f"SELECT client, {agg} FROM requests WHERE day >= ? GROUP BY client ORDER BY requests DESC"),
                "by_endpoint": q(f"SELECT endpoint, {agg} FROM requests WHERE day >= ? GROUP BY endpoint ORDER BY requests DESC"),
                "by_user": q(f"SELECT user_id, {agg} FROM requests WHERE day >= ? GROUP BY user_id ORDER BY requests DESC"),
            }

    def last_used(self) -> dict:
        with self.lock:
            return dict(self.db.execute("SELECT client, MAX(ts) FROM requests GROUP BY client").fetchall())


# =============================================================== embeddings

class EmbedHolder:
    """A second, small llama-server that turns text into vectors (for RAG apps)."""

    def __init__(self, args):
        self.model = args.embed_model
        self.backend = None
        self.error = None
        self.restarts = 0
        if self.model == "echo":           # fake vectors, for testing without a GPU
            self.backend = "echo"
        elif self.model and args.llama_server:
            threading.Thread(target=self._load, args=(args,), daemon=True).start()
            threading.Thread(target=self._watchdog, args=(args,), daemon=True).start()

    def _watchdog(self, args):
        recent = []
        while True:
            time.sleep(WATCHDOG_INTERVAL)
            b = self.backend
            if isinstance(b, LlamaServerBackend) and b.proc.poll() is not None:
                now = time.time()
                recent = [t for t in recent if now - t < WATCHDOG_WINDOW]
                if len(recent) >= WATCHDOG_MAX:
                    self.backend, self.error = None, "The embedding engine keeps crashing; see logs"
                    return
                recent.append(now)
                self.restarts += 1
                print("Watchdog: the embedding engine exited; restarting it")
                self.backend = None
                self._load(args)

    def _load(self, args):
        try:
            self.backend = LlamaServerBackend(
                args.llama_server, self.model, 2048, args.gpu_layers,
                "--embeddings -b 2048 -ub 2048", args.log_dir, chat=False,
                log_name="llama-server-embeddings.log", threads=getattr(args, "threads", 0),
                cache_ram_mb=0)  # no prompt reuse for embeddings
            print("Embedding model ready:", os.path.basename(self.model))
        except Exception as e:
            self.error = str(e)
            print("Embedding model failed to load:", e)

    @property
    def status(self) -> str:
        if not self.model:
            return "off"
        return "ok" if self.backend else ("error" if self.error else "loading")

    @property
    def name(self) -> str:
        return "echo-embed" if self.model == "echo" else os.path.basename(self.model or "")

    def embed(self, texts: List[str]) -> List[List[float]]:
        if self.backend == "echo":
            out = []
            for t in texts:
                h = hashlib.sha256(t.encode()).digest()
                v = [(b - 127.5) / 127.5 for b in h[:16]]
                n = sum(x * x for x in v) ** 0.5 or 1
                out.append([x / n for x in v])
            return out
        if not self.backend:
            raise RuntimeError(self.error or ("Embedding model is still loading" if self.model
                                              else "No embedding model is set up"))
        return self.backend.embed(texts)

    def close(self):
        if self.backend not in (None, "echo"):
            self.backend.close()


# =============================================================== Ollama format helpers

def ollama_time() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000000Z"


def ollama_messages(messages: List[dict]) -> List[dict]:
    """Ollama sends images as a list of base64 strings next to the text, tool call arguments as
    objects and tool results without call ids (only the tool's name, if anything)."""
    out, pending = [], []  # (id, name) of the last assistant message's tool calls, not yet answered
    for m in messages:
        if not isinstance(m, dict):
            continue
        imgs = m.get("images") or []
        role = m.get("role", "user")
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for i, c in enumerate(m["tool_calls"]):
                fn = (c or {}).get("function") or {}
                a = fn.get("arguments")
                calls.append({"id": c.get("id") or f"call_{len(out)}_{i}", "type": "function",
                              "function": {"name": str(fn.get("name", "")),
                                           "arguments": a if isinstance(a, str) else json.dumps(a or {})}})
            pending = [(c["id"], c["function"]["name"]) for c in calls]
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
            continue
        if role == "tool":
            name = m.get("tool_name") or m.get("name")
            i = next((k for k, (_, n) in enumerate(pending) if not name or n == name), None)
            cid = pending.pop(i)[0] if i is not None else str(m.get("tool_call_id") or "")
            out.append({"role": "tool", "tool_call_id": cid, "content": str(m.get("content") or "")})
            continue
        if imgs:
            parts = [{"type": "text", "text": m.get("content") or ""}]
            for b64 in imgs:
                url = b64 if str(b64).startswith("data:") else f"data:image/jpeg;base64,{b64}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            out.append({"role": m.get("role", "user"), "content": parts})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def ollama_tool_calls(calls: List[dict]) -> List[dict]:
    """OpenAI-style tool calls -> Ollama's (arguments as an object)."""
    out = []
    for c in calls:
        fn = c.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        out.append({"function": {"name": fn.get("name", ""), "arguments": args if isinstance(args, dict) else {}}})
    return out


class ThinkSplitter:
    """Separates streamed '<think>...</think>' reasoning from the answer text."""

    def __init__(self):
        self.in_think, self.buf = False, ""

    def feed(self, piece: str):
        """Returns (thinking_text, answer_text) for this piece."""
        self.buf += piece
        think, answer = "", ""
        while self.buf:
            tag = "</think>" if self.in_think else "<think>"
            i = self.buf.find(tag)
            if i == -1:
                keep = len(tag) - 1  # a tag may be split across pieces
                safe = self.buf[:-keep] if len(self.buf) > keep else ""
                if not safe and "<" not in self.buf:
                    safe = self.buf
                if self.in_think:
                    think += safe
                else:
                    answer += safe
                self.buf = self.buf[len(safe):]
                break
            if self.in_think:
                think += self.buf[:i]
            else:
                answer += self.buf[:i]
            self.buf = self.buf[i + len(tag):]
            self.in_think = not self.in_think
        return think, answer

    def flush(self):
        rest, self.buf = self.buf, ""
        return (rest, "") if self.in_think else ("", rest)


def lan_ip() -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no traffic is sent
            ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


# =============================================================== API server

def build_app(backend: Backend, api_key: Optional[str], max_queue: int,
              default_max_tokens: int, manager: Optional[ModelManager] = None,
              parallel: int = 1,
              auth: Optional[Auth] = None, port: int = 8000,
              stats: Optional[Stats] = None, embedder: Optional[EmbedHolder] = None,
              host: str = "127.0.0.1", cors: bool = True, public_url: Optional[str] = None,
              backups: Optional["Backups"] = None):
    from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
    from fastapi.responses import (FileResponse, JSONResponse, RedirectResponse,
                                   StreamingResponse)
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel

    class Message(BaseModel):
        model_config = {"extra": "allow"}  # e.g. tool_calls, tool_call_id
        role: str
        content: Optional[Union[str, List[dict]]] = None  # text, or parts with images

    class ChatRequest(BaseModel):
        messages: List[Message]
        model: Optional[str] = None
        max_tokens: Optional[int] = None
        temperature: float = 0.7
        top_p: float = 0.9
        stream: bool = False
        chat_template_kwargs: Optional[dict] = None  # e.g. {"enable_thinking": true}
        web_search: bool = False  # let the model search the web (our extension)
        knowledge_base: Union[bool, List[str]] = False  # True = all collections, or a list of names
        tools: Optional[List[dict]] = None  # the app's own tools (OpenAI format): calls go back to the app
        tool_choice: Optional[Union[str, dict]] = None  # auto | none | required | {"type": "function", ...}
        parallel_tool_calls: Optional[bool] = None
        max_completion_tokens: Optional[int] = None  # newer OpenAI name for max_tokens
        server_tools: Union[bool, List[str]] = False  # our extension: True = all the user may use, or names
        timezone: Optional[str] = None  # our extension: the user's IANA time zone (for get_datetime)
        file_ids: Optional[List[str]] = None  # our extension: files kept by /v1/files/extract (keep=true)
                                              # that server tools may read (e.g. analyze_table)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        yield
        if hasattr(backend, "close"):  # stop the llama-server engines with us
            backend.close()
        if embedder:
            embedder.close()
        stop_all_engines()  # including one that was still starting up

    app = FastAPI(title="llm_server", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
    state = {"sched": Scheduler(backend, max_queue, parallel)}  # needs Python 3.10+

    auth = auth or Auth(None, api_key, None)


    ADMIN_PATHS = ("/api/models", "/api/downloads", "/api/hf/", "/api/settings", "/api/remote",
                   "/api/connect", "/api/keys", "/api/users", "/api/backups", "/api/tools/")
    # What a user who must choose a new password can still reach.
    CHANGE_PATHS = ("/api/me", "/api/me/password", "/health")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path in ("/login", "/logout") or path.startswith("/static/"):
            return await call_next(request)
        if auth.allowed(request):
            u = request.state.user
            if request.state.via == "session" and u.get("must_change") and path not in CHANGE_PATHS:
                if request.method == "GET" and path == "/":
                    return RedirectResponse("/login?change=1")
                return JSONResponse(status_code=403, content={
                    "detail": f"Choose a new password of at least {MIN_PASSWORD} characters first",
                    "password_change_required": True}, headers={"X-Password-Change": "1"})
            admin_area = path.startswith(ADMIN_PATHS) or (path.startswith("/api/kb") and request.method not in ("GET", "HEAD"))
            if admin_area and (u["role"] != "admin" or request.state.via == "key"):
                return JSONResponse(status_code=403, content={"detail": "Only the admin can do this"})
            return await call_next(request)
        if request.method == "GET" and path == "/":
            return RedirectResponse("/login")
        if Auth.from_this_pc(request) and Auth.cross_site_reason(request):
            return JSONResponse(status_code=403, content={"detail":
                                "Requests from other websites don't get this PC's admin access. "
                                "Open the server at http://127.0.0.1 or http://localhost, or send an API key."})
        has_any = auth.has_password or auth.api_key or auth.keys
        return JSONResponse(status_code=401, content={"detail": "Sign in or send an API key" if has_any else
                            "Only this PC can use the server until you set a password or create an API key"})

    # Lets web apps on other sites call the API with a key (cookies are never sent). Such
    # requests never get this PC's admin trust: Auth.cross_site_reason() refuses them.
    if cors:
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                           allow_headers=["*"], allow_credentials=False)

    usage_db = stats or Stats(os.path.join(HERE, "..", "logs", "stats.db"))

    def client_of(request) -> str:
        return getattr(request.state, "client", "unknown")

    def user_of(request) -> dict:
        return getattr(request.state, "user", None) or auth.accounts.admin()

    def rec(request, model, endpoint, *a, **k):
        usage_db.record(client_of(request), model, endpoint, *a, user_id=user_of(request)["id"], **k)

    def enforce(request, counts_message: bool = True):
        """Daily limits for members (the admin has none). Returns (user, limits)."""
        u = user_of(request)
        if u["role"] == "admin":
            return u, {}
        lim, used = u["limits"], usage_db.today(u["id"])
        if counts_message and lim.get("messages_per_day") and used["messages"] >= lim["messages_per_day"]:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{lim['messages_per_day']} messages. It resets at midnight.")
        if lim.get("tokens_per_day") and used["tokens"] >= lim["tokens_per_day"]:
            raise HTTPException(status_code=429, detail=f"You've reached today's limit of "
                                f"{lim['tokens_per_day']:,} tokens. It resets at midnight.")
        return u, lim

    def allowed_collections(request) -> List[str]:
        names = [c["name"] for c in KB.collections()] if KB else []
        u = user_of(request)
        if u["role"] == "admin":
            return names
        lim = u["limits"]
        if not lim.get("docs"):
            return []
        return names if lim.get("collections") is None else [c for c in names if c in lim["collections"]]

    def server_tools_for(request, wanted) -> List[Tool]:
        """The server tools a request asked for (True = all) that its user may use."""
        if not wanted or not TOOLS:
            return []
        mine = TOOLS.for_user(user_of(request))
        return mine if wanted is True else [t for t in mine if t.name in wanted]

    def attached_files(user, ids) -> List[dict]:
        """The kept files a request names (only this user's, at most 20)."""
        if not ids or not FILES:
            return []
        out = []
        for fid in list(dict.fromkeys(i for i in ids if isinstance(i, str)))[-20:]:
            m = FILES.get(user["id"], fid)
            if m and m.get("kind") == "upload":
                out.append(m)
        return out

    def user_text(messages) -> str:
        return "\n".join(str(m.get("content") or "") for m in text_only(
            [m for m in messages if m.get("role") == "user"]))

    def clean_client_tools(tools) -> Optional[List[dict]]:
        if not tools:
            return None
        if not isinstance(tools, list) or len(tools) > 128:
            raise HTTPException(status_code=400, detail="tools must be a list of at most 128 tools")
        out = []
        for t in tools:
            fn = t.get("function") if isinstance(t, dict) else None
            if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
                raise HTTPException(status_code=400, detail="each tool needs {\"type\": \"function\", "
                                    "\"function\": {\"name\": ..., \"parameters\": {...}}}")
            out.append({"type": "function", "function": fn})
        return out

    def has_images(messages) -> bool:
        return any(isinstance(m, dict) and (m.get("images") or (isinstance(m.get("content"), list) and
                   any(p.get("type") == "image_url" for p in m["content"]))) for m in messages)

    # ---------------------------------------------------------- shared by the chat endpoints
    def check_member(request, counts_message: bool, messages) -> tuple:
        """Daily limits, and whether this member may send images. Returns (user, limits)."""
        user, lim = enforce(request, counts_message=counts_message)
        if lim and not lim["uploads"] and has_images(messages):
            raise HTTPException(status_code=403, detail="Your account can't send images")
        return user, lim

    def require_model():
        status = getattr(backend, "status", "ok")
        if status != "ok":
            raise HTTPException(status_code=503, detail=(
                "Model is still loading, try again shortly" if status == "loading"
                else f"Model failed to load: {backend.error}"))

    def reserve_queue() -> Scheduler:
        """The scheduler, if it can take one more request (else 503)."""
        sched: Scheduler = state["sched"]
        try:
            sched.check_capacity()
        except QueueFull:
            raise HTTPException(status_code=503, detail="Server busy, try again shortly")
        return sched

    def usage_recorder(request, endpoint: str, msgs: List[dict]):
        """record(stats, reply_chars, ok) logs one reply; token counts are estimated
        (4 characters per token) when the engine didn't report them."""
        t0 = time.time()

        def record(st: dict, text_len: int, ok: bool = True):
            u = st.get("usage") or {}
            rec(request, backend.name, endpoint,
                u.get("prompt_tokens") or sum(len(str(m.get("content"))) for m in msgs) // 4,
                u.get("completion_tokens") or text_len // 4,
                int((time.time() - t0) * 1000), st.get("tokens_per_second"), ok)
        return record

    # ---------------------------------------------------------- me, chats, users
    @app.get("/api/me")
    def me(request: Request):
        u = user_of(request)
        return {"user": Accounts.public(u), "local": Auth.is_local(request),
                "via": getattr(request.state, "via", ""), "usage_today": usage_db.today(u["id"]),
                "min_password": MIN_PASSWORD}

    @app.post("/api/me/password")
    def change_my_password(body: dict, request: Request):
        u = user_of(request)
        if request.state.via == "key":
            raise HTTPException(status_code=403, detail="Not with an API key")
        if not Auth.is_local(request) and u.get("pw_hash") and \
                not verify_password(str(body.get("current", "")), u["pw_hash"]):
            raise HTTPException(status_code=400, detail="Your current password is wrong")
        try:
            auth.accounts.set_password(u["id"], str(body.get("new", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        resp = JSONResponse({"ok": True})
        if request.state.via == "session":  # stay signed in on this device
            secure = Auth.is_https(request)
            resp.set_cookie("llm_session", auth.make_token(auth.accounts.get(u["id"])),
                            max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure)
        return resp

    @app.get("/api/chats")
    def list_chats(request: Request, q: Optional[str] = None):
        return {"chats": auth.accounts.list_chats(user_of(request)["id"], q)}

    @app.get("/api/chats/{cid}")
    def get_chat(cid: str, request: Request):
        c = auth.accounts.get_chat(user_of(request)["id"], cid)
        if c is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        return c

    @app.put("/api/chats/{cid}")
    async def put_chat(cid: str, request: Request):
        try:
            chat = json.loads(await request.body())
            if not isinstance(chat, dict):
                raise ValueError("expected an object")
            chat["id"] = cid
            await asyncio.to_thread(auth.accounts.put_chat, user_of(request)["id"], cid, chat)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.delete("/api/chats/{cid}")
    def delete_chat(cid: str, request: Request):
        auth.accounts.delete_chat(user_of(request)["id"], cid)
        return {"ok": True}

    @app.get("/api/users")
    def list_users():
        out = []
        for u in auth.accounts.all():
            x = Accounts.public(u)
            x["usage_today"] = usage_db.today(u["id"])
            x["chats"] = auth.accounts.chat_count(u["id"])
            out.append(x)
        return {"users": out, "default_limits": DEFAULT_LIMITS,
                "collections": [c["name"] for c in KB.collections()] if KB else [],
                "tools": [t["name"] for t in TOOLS.listing()] if TOOLS else []}

    @app.post("/api/users")
    def create_user(body: dict):
        try:
            u = auth.accounts.create(body.get("username", ""), body.get("password", ""),
                                     body.get("role", "member"), body.get("limits"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return Accounts.public(u)

    @app.patch("/api/users/{uid}")
    def update_user(uid: str, body: dict):
        try:
            fields = {k: body[k] for k in ("username", "limits", "role", "disabled") if k in body}
            auth.accounts.update(uid, **fields)
            if body.get("password"):
                auth.accounts.set_password(uid, body["password"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return Accounts.public(auth.accounts.get(uid))

    @app.delete("/api/users/{uid}")
    def delete_user(uid: str, request: Request):
        if uid == user_of(request)["id"]:
            raise HTTPException(status_code=400, detail="You can't delete your own account")
        try:
            auth.accounts.delete(uid)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    # ---------------------------------------------------------- API keys
    def owner_only(request):
        if getattr(request.state, "via", "") == "key":
            raise HTTPException(status_code=403, detail="API keys can't manage keys; use the web page")

    @app.get("/api/keys")
    def list_keys(request: Request):
        owner_only(request)
        used = usage_db.last_used()
        names = {x["id"]: x["username"] for x in auth.accounts.all()}
        admin = auth.accounts.admin()
        return {"keys": [{"id": k["id"], "name": k["name"], "prefix": k.get("prefix", ""),
                          "created": k.get("created"), "last_used": used.get(k["name"]),
                          "user": names.get(k.get("user"), admin["username"])}
                         for k in auth.keys],
                "users": [{"id": x["id"], "username": x["username"]} for x in auth.accounts.all()]}

    @app.post("/api/keys")
    def create_key(body: dict, request: Request):
        owner_only(request)
        if not auth.config_path:
            raise HTTPException(status_code=400, detail="Start the server with --config to store keys")
        name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:40]
        if not name:
            raise HTTPException(status_code=400, detail="Give the key a name, e.g. the app's name")
        cfg = read_json(auth.config_path)
        keys = cfg.get("api_keys", [])
        if any(k["name"].lower() == name.lower() for k in keys):
            raise HTTPException(status_code=400, detail="A key with that name already exists")
        owner = auth.accounts.get(body.get("user")) or auth.accounts.admin()
        key = "sk-local-" + secrets.token_urlsafe(24)
        keys.append({"id": uuid.uuid4().hex[:8], "name": name, "prefix": key[:13] + "…", "user": owner["id"],
                     "hash": hashlib.sha256(key.encode()).hexdigest(), "created": time.time()})
        cfg["api_keys"] = keys
        write_json(auth.config_path, cfg)
        return {"key": key, "name": name}

    @app.delete("/api/keys/{kid}")
    def delete_key(kid: str, request: Request):
        owner_only(request)
        cfg = read_json(auth.config_path)
        cfg["api_keys"] = [k for k in cfg.get("api_keys", []) if k["id"] != kid]
        write_json(auth.config_path, cfg)
        return {"ok": True}

    # ---------------------------------------------------------- knowledge base
    def kb():
        if not KB:
            raise HTTPException(status_code=404, detail="The knowledge base is not enabled")
        return KB

    @app.get("/api/kb")
    def kb_overview(request: Request, collection: Optional[str] = None):
        k = kb()
        allowed = allowed_collections(request)
        if collection and collection not in allowed:
            raise HTTPException(status_code=403, detail="You don't have access to that collection")
        docs = [d for d in k.docs(collection) if d["collection"] in allowed]
        return {"collections": [c for c in k.collections() if c["name"] in allowed], "docs": docs,
                "can_edit": user_of(request)["role"] == "admin" and request.state.via != "key",
                "embeddings": embedder.status if embedder else "off"}

    @app.post("/api/kb/collections")
    def kb_create(body: dict, request: Request):
        owner_only(request)
        try:
            return {"name": kb().create_collection(body.get("name", ""))}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.delete("/api/kb/collections/{name}")
    def kb_delete_collection(name: str, request: Request):
        owner_only(request)
        kb().delete_collection(name)
        return {"ok": True}

    @app.post("/api/kb/upload")
    async def kb_upload(request: Request, collection: str = Form(...), files: List[UploadFile] = File(...)):
        owner_only(request)
        added, errors = [], []
        for f in files:
            try:
                data = await f.read()
                added.append(await asyncio.to_thread(kb().add_file, collection, f.filename, data))
            except ValueError as e:
                errors.append(f"{f.filename}: {e}")
        return {"added": added, "errors": errors}

    @app.delete("/api/kb/docs/{did}")
    def kb_delete_doc(did: str, request: Request):
        owner_only(request)
        try:
            kb().delete_doc(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.post("/api/kb/docs/{did}/reindex")
    def kb_reindex(did: str, request: Request):
        owner_only(request)
        try:
            kb().reindex(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.get("/api/kb/file/{did}")
    def kb_file(did: str, request: Request):
        try:
            path, name = kb().doc_file(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        coll = next((d["collection"] for d in kb().docs() if d["id"] == did), None)
        if coll not in allowed_collections(request):
            raise HTTPException(status_code=403, detail="You don't have access to this document")
        return FileResponse(path, filename=name, content_disposition_type="inline")

    @app.post("/v1/kb/search")
    async def kb_search(body: dict, request: Request):
        """For apps: the passages that best match a query, with their sources."""
        q = str(body.get("query", "")).strip()
        if not q:
            raise HTTPException(status_code=400, detail="'query' is required")
        allowed = allowed_collections(request)
        colls = body.get("collections")
        colls = [c for c in colls if c in allowed] if isinstance(colls, list) else allowed
        if not colls:
            return {"query": q, "results": []}
        enforce(request, counts_message=False)
        k = max(1, min(int(body.get("k", 5) or 5), 20))
        t0 = time.time()
        res = await asyncio.to_thread(kb().search, q, colls, k)
        rec(request, "knowledge base", "kb search", len(q) // 4 + 1, 0,
                        int((time.time() - t0) * 1000))
        return {"query": q, "results": res}

    # ---------------------------------------------------------- tools (server side)
    @app.get("/api/tools")
    def tools_list(request: Request):
        """Everyone: the tools they may use (for the Tools menu). The admin (not with a key):
        every tool with its on/off state, plus problems loading the tools folder."""
        if not TOOLS:
            return {"tools": [], "can_edit": False}
        u = user_of(request)
        mine = {t.name for t in TOOLS.for_user(u)}
        if u["role"] == "admin" and request.state.via != "key":
            return {"tools": [dict(t, available=t["name"] in mine) for t in TOOLS.listing()],
                    "problems": TOOLS.problems, "folder": TOOLS.folder, "can_edit": True}
        return {"tools": [{"name": t["name"], "description": t["description"], "source": t["source"]}
                          for t in TOOLS.listing() if t["name"] in mine], "can_edit": False}

    @app.post("/api/tools/reload")
    def tools_reload():
        if not TOOLS:
            raise HTTPException(status_code=404, detail="Tools are off")
        TOOLS.load()
        return {"ok": True, "tools": TOOLS.listing(), "problems": TOOLS.problems}

    @app.patch("/api/tools/{name}")
    def tools_set(name: str, body: dict):
        try:
            TOOLS.set_enabled(name, bool(body.get("enabled")))
        except (KeyError, AttributeError):
            raise HTTPException(status_code=404, detail="No such tool")
        return {"ok": True, "tools": TOOLS.listing()}

    @app.get("/api/connect")
    async def connect_info(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        lan = lan_ip() if host in ("0.0.0.0", "::") else None
        return {"local_url": f"http://127.0.0.1:{port}",
                "lan_url": f"http://{lan}:{port}" if lan else None,
                "tailscale_url": info.get("url"),
                "public_url": public_url,
                "model": backend.name, "embeddings": embedder.status if embedder else "off",
                "embed_model": embedder.name if embedder else None,
                "this_device_local": Auth.is_local(request)}

    # ---------------------------------------------------------- backups (admin)
    @app.get("/api/backups")
    def list_backups():
        if not backups:
            return {"enabled": False, "backups": []}
        return {"enabled": True, "folder": backups.dest, "keep": backups.keep, "hour": backups.hour,
                "last": backups.last, "backups": backups.list()}

    @app.post("/api/backups")
    async def backup_now():
        if not backups:
            raise HTTPException(status_code=400, detail="Backups are off (no backup folder is set)")
        try:
            return await asyncio.to_thread(backups.run)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Backup failed: {e}")

    @app.get("/api/stats")
    def get_stats(request: Request, days: int = 30):
        u = user_of(request)
        mine = u["role"] != "admin"
        out = usage_db.summary(max(1, min(days, 365)), u["id"] if mine else None)
        names = {x["id"]: x["username"] for x in auth.accounts.all()}
        for r in out["by_user"]:
            r["user"] = names.get(r.pop("user_id"), "(before accounts)")
        out["mine"] = mine
        if mine:
            out["limits"] = u["limits"]
            out["usage_today"] = usage_db.today(u["id"])
        return out

    # ---------------------------------------------------------- embeddings
    async def do_embed(texts: List[str], request, endpoint: str):
        if not embedder:
            raise HTTPException(status_code=501, detail="Embeddings are not enabled")
        enforce(request, counts_message=False)
        t0 = time.time()
        try:
            vecs = await asyncio.to_thread(embedder.embed, texts)
        except RuntimeError as e:
            rec(request, embedder.name, endpoint, ok=False)
            raise HTTPException(status_code=503, detail=str(e))
        toks = sum(len(t) // 4 + 1 for t in texts)
        rec(request, embedder.name, endpoint, toks, 0, int((time.time() - t0) * 1000))
        return vecs, toks

    @app.post("/v1/embeddings")
    async def embeddings(body: dict, request: Request):
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else [str(x) for x in (inp or [])]
        if not texts:
            raise HTTPException(status_code=400, detail="'input' is required")
        vecs, toks = await do_embed(texts, request, "embeddings")
        return {"object": "list", "model": embedder.name,
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": toks, "total_tokens": toks}}

    # ---------------------------------------------------------- Ollama-compatible API
    def ollama_model_entry():
        size = 0
        try:
            size = os.path.getsize(getattr(getattr(backend, "args", None), "model", "") or "")
        except OSError:
            pass
        quant = re.search(r"(I?Q\d[\w]*|F16|BF16|F32)", backend.name, re.I)
        return {"name": backend.name, "model": backend.name, "modified_at": ollama_time(),
                "size": size, "digest": hashlib.sha256(backend.name.encode()).hexdigest(),
                "details": {"format": "gguf", "family": "", "families": None,
                            "parameter_size": "", "quantization_level": quant.group(1).upper() if quant else ""}}

    @app.get("/api/version")
    def ollama_version():
        return {"version": "0.9.0"}

    @app.get("/api/tags")
    def ollama_tags():
        return {"models": [ollama_model_entry()]}

    @app.get("/api/ps")
    def ollama_ps():
        return {"models": [dict(ollama_model_entry(), expires_at="2099-01-01T00:00:00Z", size_vram=0)]}

    async def json_body(request) -> dict:
        """Ollama clients often send JSON without a Content-Type header."""
        raw = await request.body()
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail="Body must be JSON")
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object")
        return data

    @app.post("/api/show")
    def ollama_show():
        e = ollama_model_entry()
        caps = ["completion", "tools"] + (["vision"] if getattr(backend, "vision", False) else [])
        return {"modelfile": "", "parameters": "", "template": "", "details": e["details"],
                "model_info": {"general.architecture": "llama", "llama.context_length": backend.ctx or 0},
                "capabilities": caps, "modified_at": e["modified_at"]}

    async def ollama_run(msgs, body, request, endpoint, make_chunk, make_final):
        require_model()
        follow_up = bool(msgs) and msgs[-1].get("role") == "tool"
        if follow_up:
            endpoint = "tool result"
        _, lim = check_member(request, not follow_up, body.get("messages") or [body])
        if lim and not lim["thinking"]:
            body["think"] = False
        o = body.get("options") or {}
        max_t = o.get("num_predict")
        opts = dict(max_tokens=max_t if isinstance(max_t, int) and max_t > 0 else default_max_tokens,
                    temperature=o.get("temperature", 0.7), top_p=o.get("top_p", 0.9),
                    template_kwargs={"enable_thinking": bool(body.get("think"))} if "think" in body else None)
        if body.get("tools"):  # the app's own tools (/api/chat)
            opts["client_tools"] = clean_client_tools(body["tools"])
        sched = reserve_queue()
        record = usage_recorder(request, endpoint, msgs)
        t0, split = time.time(), ThinkSplitter()
        stream = body.get("stream", True)
        holder = {"stats": {}, "think": "", "text": "", "ok": True}

        async def gen():
            try:
                async for piece in sched.stream(msgs, **opts):
                    if isinstance(piece, dict):
                        if "tool_calls" in piece:
                            holder["tool_calls"] = ollama_tool_calls(piece["tool_calls"])
                            if stream:
                                c = make_chunk("", "")
                                if isinstance(c.get("message"), dict):
                                    c["message"]["tool_calls"] = holder["tool_calls"]
                                yield json.dumps(c) + "\n"
                        elif "search" not in piece:
                            holder["stats"] = piece
                        continue
                    th, an = split.feed(piece)
                    holder["think"] += th
                    holder["text"] += an
                    if stream and (th or an):
                        yield json.dumps(make_chunk(th, an)) + "\n"
                th, an = split.flush()
                holder["think"] += th
                holder["text"] += an
                if stream and (th or an):
                    yield json.dumps(make_chunk(th, an)) + "\n"
            except Exception as e:
                holder["ok"] = False
                yield json.dumps({"error": str(e)}) + "\n"
                return
            finally:
                record(holder["stats"], len(holder["text"]), holder["ok"])
            st, ns = holder["stats"], int((time.time() - t0) * 1e9)
            u = st.get("usage") or {}
            final = {"done": True, "done_reason": "length" if st.get("finish_reason") == "length" else "stop",
                     "total_duration": ns, "load_duration": 0,
                     "prompt_eval_count": u.get("prompt_tokens", 0), "prompt_eval_duration": 0,
                     "eval_count": u.get("completion_tokens", 0), "eval_duration": ns}
            yield json.dumps(make_final(final, holder)) + "\n"

        if stream:
            return StreamingResponse(gen(), media_type="application/x-ndjson")
        last = None
        async for line in gen():
            last = line
        return JSONResponse(json.loads(last))

    @app.post("/api/chat")
    async def ollama_chat(request: Request):
        body = await json_body(request)
        msgs = ollama_messages(body.get("messages") or [])
        base = {"model": backend.name}

        def chunk(th, an):
            msg = {"role": "assistant", "content": an}
            if th:
                msg["thinking"] = th
            return dict(base, created_at=ollama_time(), message=msg, done=False)

        def final(f, h):
            msg = {"role": "assistant", "content": "" if body.get("stream", True) else h["text"]}
            if not body.get("stream", True) and h["think"]:
                msg["thinking"] = h["think"]
            if not body.get("stream", True) and h.get("tool_calls"):
                msg["tool_calls"] = h["tool_calls"]
            return dict(base, created_at=ollama_time(), message=msg, **f)
        return await ollama_run(msgs, body, request, "ollama chat", chunk, final)

    @app.post("/api/generate")
    async def ollama_generate(request: Request):
        body = await json_body(request)
        if not body.get("prompt") and not body.get("images"):
            return {"model": backend.name, "created_at": ollama_time(), "response": "", "done": True,
                    "done_reason": "load"}
        msgs = ([{"role": "system", "content": body["system"]}] if body.get("system") else []) + \
            ollama_messages([{"role": "user", "content": body.get("prompt", ""), "images": body.get("images")}])
        base = {"model": backend.name}

        def chunk(th, an):
            c = dict(base, created_at=ollama_time(), response=an, done=False)
            if th:
                c["thinking"] = th
            return c

        def final(f, h):
            r = dict(base, created_at=ollama_time(),
                     response="" if body.get("stream", True) else h["text"], **f)
            if not body.get("stream", True) and h["think"]:
                r["thinking"] = h["think"]
            return r
        return await ollama_run(msgs, body, request, "ollama generate", chunk, final)

    @app.post("/api/embed")
    async def ollama_embed(request: Request):
        body = await json_body(request)
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else [str(x) for x in (inp or [])]
        vecs, toks = await do_embed(texts, request, "ollama embed")
        return {"model": embedder.name, "embeddings": vecs, "prompt_eval_count": toks}

    @app.post("/api/embeddings")
    async def ollama_embeddings_legacy(request: Request):
        body = await json_body(request)
        vecs, _ = await do_embed([str(body.get("prompt", ""))], request, "ollama embed")
        return {"embedding": vecs[0]}

    NO_STORE = {"Cache-Control": "no-store"}  # so sign-in state is always checked

    @app.get("/login")
    def login_page():
        return FileResponse(os.path.join(HERE, "static", "login.html"), headers=NO_STORE)

    @app.post("/login")
    async def login(request: Request):
        ip = Auth.client_ip(request)
        if not auth.has_password:
            raise HTTPException(status_code=400, detail="No password is set on the server. "
                                "On the PC, use 'Set password' in the Start menu.")
        if auth.locked(ip):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait 15 minutes.")
        try:
            body = await request.json()
        except ValueError:
            body = {}
        name = str(body.get("username") or "").strip() or auth.accounts.admin()["username"]
        u = auth.accounts.by_name(name)
        password = str(body.get("password", ""))
        if not u or not u.get("pw_hash") or u["disabled"] or not verify_password(password, u["pw_hash"]):
            auth.failed(ip)
            await asyncio.sleep(1)  # slows down guessing
            raise HTTPException(status_code=401, detail="Wrong username or password")
        auth.cleared(ip)
        must_change = u.get("must_change", False)
        if auth.public and len(password) < MIN_PASSWORD and not must_change:
            # An older, shorter password still signs in on a public server, but its owner has
            # to choose a new one before using anything else.
            auth.accounts.require_change(u["id"])
            must_change = True
        resp = JSONResponse({"ok": True, "must_change": must_change, "min_password": MIN_PASSWORD})
        secure = Auth.is_https(request)
        resp.set_cookie("llm_session", auth.make_token(u), max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=secure)
        return resp

    @app.post("/logout")
    def logout(request: Request):
        resp = JSONResponse({"ok": True})
        # Must match the cookie's flags, or browsers ignore the deletion.
        secure = Auth.is_https(request)
        resp.delete_cookie("llm_session", httponly=True, samesite="lax", secure=secure)
        return resp

    @app.get("/api/settings")
    def get_settings():
        args = getattr(backend, "args", None)
        return {"brave_key_set": bool(SETTINGS.get("brave_api_key")),
                "search_provider": "brave" if SETTINGS.get("brave_api_key") else "duckduckgo",
                "parallel": state["sched"].parallel, "ctx": getattr(args, "ctx", None),
                "can_parallel": bool(args) and (getattr(args, "llama_server", None) or args.model == "echo"),
                "status": getattr(backend, "status", "ok")}

    @app.post("/api/settings")
    def set_settings(body: dict):
        if "parallel" in body or "ctx" in body:
            apply_performance(body)
        if "brave_api_key" in body:
            SETTINGS["brave_api_key"] = str(body["brave_api_key"] or "").strip()
            if auth.config_path:
                cfg = read_json(auth.config_path)
                cfg["brave_api_key"] = SETTINGS["brave_api_key"]
                write_json(auth.config_path, cfg)
        return get_settings()

    def apply_performance(body: dict):
        args = getattr(backend, "args", None)
        if not args or not (getattr(args, "llama_server", None) or args.model == "echo"):
            raise HTTPException(status_code=400, detail="Only available with the llama.cpp engine")
        n = int(body.get("parallel", state["sched"].parallel))
        ctx = int(body.get("ctx", args.ctx))
        if n not in (1, 2, 4):
            raise HTTPException(status_code=400, detail="Replies at once must be 1, 2 or 4")
        if not 2048 <= ctx <= 131072:
            raise HTTPException(status_code=400, detail="Context must be between 2K and 128K tokens")
        sched = state["sched"]
        if sched.active or sched.waiting:
            raise HTTPException(status_code=409, detail="Replies are being generated; try again when they're done")
        if backend.status == "loading":
            raise HTTPException(status_code=409, detail="The model is still loading; try again when it's ready")
        if n == sched.parallel and ctx == args.ctx and backend.status == "ok":
            return
        args.parallel, args.ctx = n, ctx
        sched.resize(n)
        backend.switch(args.model, args.mmproj)  # restarts the engine with the new settings
        if auth.config_path:
            cfg = read_json(auth.config_path)
            cfg["parallel"], cfg["ctx"] = n, ctx
            write_json(auth.config_path, cfg)

    @app.get("/api/remote")
    async def remote(request: Request):
        info = await asyncio.to_thread(remote_info, port)
        info["password_set"] = auth.has_password
        info["this_device_local"] = Auth.is_local(request)
        info["public_url"] = public_url
        return info

    @app.get("/")
    def index():
        return FileResponse(os.path.join(HERE, "static", "index.html"), headers=NO_STORE)

    @app.get("/health")
    def health(request: Request):
        s = state["sched"]
        status = getattr(backend, "status", "ok")
        return {"status": status, "error": getattr(backend, "error", None),
                "embeddings": embedder.status if embedder else "off",
                "engine_pid": getattr(getattr(getattr(backend, "backend", None), "proc", None), "pid", None),
                "watchdog": dict(getattr(backend, "watch", {}) or {},
                                 embed_restarts=getattr(embedder, "restarts", 0) if embedder else 0),
                "local": Auth.is_local(request), "password_set": auth.has_password,
                "parallel": state["sched"].parallel,
                "model": backend.name, "vision": backend.vision, "ctx": backend.ctx,
                "device": "cpu" if getattr(getattr(backend, "args", None), "gpu_layers", -1) == 0 else "gpu",
                "active": s.active,
                "waiting": s.waiting, "max_queue": s.max_queue, "served": s.served}

    # ---------------------------------------------------------- files
    @app.post("/v1/files/extract")
    async def extract(request: Request, file: UploadFile = File(...), keep: bool = Form(False)):
        """Returns the text of an uploaded document, for putting into a chat. With keep=true the
        original is also kept for a few days so server tools can read it (send its id in file_ids)."""
        user, lim = enforce(request, counts_message=False)
        if lim and not lim["uploads"]:
            raise HTTPException(status_code=403, detail="Your account can't upload files")
        data = await file.read()
        try:
            text = await asyncio.to_thread(extract_text, file.filename or "file", data)
        except FileError as e:
            raise HTTPException(status_code=400, detail=str(e))
        truncated = len(text) > MAX_FILE_CHARS
        text = text[:MAX_FILE_CHARS].strip()
        out = {"name": file.filename, "text": text, "chars": len(text),
               "tokens_estimate": len(text) // 4 + 1, "truncated": truncated}
        if keep and FILES:
            try:
                meta = await asyncio.to_thread(FILES.save, user["id"], file.filename or "file", data,
                                               file.content_type or "application/octet-stream", "upload")
                out["id"] = meta["id"]
            except (ValueError, OSError) as e:
                out["keep_error"] = str(e)
        return out

    def files_on():
        if not FILES:
            raise HTTPException(status_code=404, detail="File storage is off on this server")
        return FILES

    @app.get("/api/files")
    def my_files(request: Request):
        """Files this account has: attachments kept for tools and files tools made."""
        store = files_on()
        return {"files": [FileStore.public(m) for m in store.list(user_of(request)["id"])],
                "keep_days": round(store.keep / 86400, 2), "quota_mb": round(store.quota / 1048576)}

    @app.get("/api/files/{fid}")
    def get_file(fid: str, request: Request):
        """Downloads one of this account's files (never someone else's). Always as an attachment,
        so a file is never opened as a web page on this site."""
        m = files_on().get(user_of(request)["id"], fid)
        if not m:
            raise HTTPException(status_code=404, detail="No such file (files are kept for a few days)")
        safe_types = {"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                      "application/pdf", "text/csv", "text/calendar", "message/rfc822"}
        mime = m.get("mime") if m.get("mime") in safe_types else "application/octet-stream"
        return FileResponse(m["path"], media_type=mime, filename=m["name"],
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                                     "Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.delete("/api/files/{fid}")
    def delete_file(fid: str, request: Request):
        if not files_on().delete(user_of(request)["id"], fid):
            raise HTTPException(status_code=404, detail="No such file")
        return {"ok": True}

    # ---------------------------------------------------------- model manager
    def mgr():
        if not manager:
            raise HTTPException(status_code=404, detail="Model manager is not enabled")
        return manager

    def body_path(body: dict) -> str:
        p = body.get("path") if isinstance(body, dict) else None
        if not p:
            raise HTTPException(status_code=400, detail="Missing 'path'")
        return p

    @app.get("/api/models")
    def list_models():
        m = mgr()
        return {"models": m.local_models(), "downloads": m.download_list(),
                "vram_gb": None if m.device == "cpu" else m.vram_total, "device": m.device,
                "ram_gb": m.vram_total if m.device == "cpu" else None, "can_switch": m.can_switch,
                "status": getattr(backend, "status", "ok"), "folder": m.dir}

    @app.post("/api/models/activate")
    def activate(body: dict):
        if state["sched"].active or state["sched"].waiting:
            raise HTTPException(status_code=409, detail="A reply is being generated; try again when it's done")
        try:
            mgr().activate(body_path(body))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/models/delete")
    def delete_model(body: dict):
        try:
            mgr().delete(body_path(body))
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ok": True}

    @app.post("/api/downloads")
    def start_download(body: dict):
        m = mgr()
        try:
            ids = [m.start_download(body.get("repo", ""), body.get("file", ""))]
            if body.get("mmproj"):  # vision file goes into the same folder
                ids.append(m.start_download(body["repo"], body["mmproj"]))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"ids": ids}

    @app.post("/api/downloads/{did}/cancel")
    def cancel_download(did: str):
        mgr().cancel(did)
        return {"ok": True}

    @app.get("/api/hf/search")
    async def hf_search(q: str):
        try:
            return {"results": await mgr().hf_search(q)}
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Hugging Face search failed: {e}")

    @app.get("/api/hf/files")
    async def hf_files(repo: str):
        try:
            return await mgr().hf_files(repo)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Could not list files: {e}")

    @app.get("/v1/models")
    def models():
        return {"object": "list",
                "data": [{"id": backend.name, "object": "model", "owned_by": "local"}]}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest, request: Request):
        purpose = request.headers.get("x-purpose", "")
        follow_up = bool(req.messages) and req.messages[-1].role == "tool"  # an app's tool results
        user, lim = check_member(request, purpose != "summary" and not follow_up,
                                 [m.model_dump() for m in req.messages])
        if lim:  # what this member may use
            if not lim["web"]:
                req.web_search = False
            if not lim["thinking"]:
                req.chat_template_kwargs = {**(req.chat_template_kwargs or {}), "enable_thinking": False}
        require_model()
        sched = reserve_queue()

        msgs = [m.model_dump(exclude_none=True) for m in req.messages]
        kb_colls = None
        if req.knowledge_base and KB:
            names = allowed_collections(request)
            kb_colls = names if req.knowledge_base is True else [c for c in req.knowledge_base if c in names]
        srv_tools = server_tools_for(request, req.server_tools)
        client_tools = clean_client_tools(req.tools)
        opts = dict(template_kwargs=req.chat_template_kwargs, web=req.web_search, kb_collections=kb_colls or None,
                    max_tokens=req.max_tokens or req.max_completion_tokens or default_max_tokens,
                    temperature=req.temperature, top_p=req.top_p,
                    server_tools=srv_tools or None, client_tools=client_tools,
                    tool_choice=req.tool_choice, parallel_tool_calls=req.parallel_tool_calls,
                    tool_ctx=ToolContext(user, req.timezone, user_text(msgs), attached_files(user, req.file_ids)))
        cid = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())
        endpoint = ("summary" if purpose == "summary" else "tool result" if follow_up
                    else "documents chat" if req.knowledge_base
                    else "web search chat" if req.web_search else "tools chat" if srv_tools else "chat")

        def openai_calls(calls, stream=False):
            out = []
            for i, c in enumerate(calls):
                fn = c.get("function") or {}
                x = {"id": c.get("id") or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                     "function": {"name": fn.get("name", ""), "arguments": fn.get("arguments") or "{}"}}
                out.append({"index": i, **x} if stream else x)
            return out

        record = usage_recorder(request, endpoint, msgs)

        def frame(**fields) -> str:
            """One server-sent event in OpenAI's chunk format."""
            return "data: " + json.dumps({"id": cid, "object": "chat.completion.chunk", "created": created,
                                          "model": backend.name, **fields}) + "\n\n"

        def chunk(delta, finish=None) -> str:
            return frame(choices=[{"index": 0, "delta": delta, "finish_reason": finish}])

        if req.stream:
            async def events():
                stats, n_chars, ok = {}, 0, True
                try:
                    yield chunk({"role": "assistant"})
                    async for piece in sched.stream(msgs, **opts):
                        if isinstance(piece, dict):
                            if "search" in piece:  # tell the client what's being searched
                                yield frame(choices=[], search=piece["search"])
                            elif "tool_calls" in piece:  # calls to the app's own tools
                                yield chunk({"tool_calls": openai_calls(piece["tool_calls"], True)})
                            else:
                                stats = piece
                            continue
                        n_chars += len(piece)
                        yield chunk({"content": piece})
                    yield chunk({}, stats.get("finish_reason", "stop"))
                    if stats:  # OpenAI-style usage chunk (+ our speed figure)
                        yield frame(choices=[], usage=stats.get("usage"),
                                    tokens_per_second=stats.get("tokens_per_second"))
                except QueueFull:
                    ok = False
                    yield f"data: {json.dumps({'error': {'message': 'Server busy'}})}\n\n"
                except Exception as e:
                    ok = False
                    yield f"data: {json.dumps({'error': {'message': str(e)}})}\n\n"
                finally:
                    record(stats, n_chars, ok)
                yield "data: [DONE]\n\n"
            return StreamingResponse(events(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache",
                                              "X-Accel-Buffering": "no"})

        try:
            parts = [p async for p in sched.stream(msgs, **opts)]
            text = "".join(p for p in parts if isinstance(p, str))
            stats = next((p for p in reversed(parts) if isinstance(p, dict)
                          and "search" not in p and "tool_calls" not in p), {})
            calls = next((p["tool_calls"] for p in parts if isinstance(p, dict) and "tool_calls" in p), None)
        except QueueFull:
            raise HTTPException(status_code=503, detail="Server busy, try again shortly")
        except Exception as e:
            record({}, 0, False)
            return JSONResponse(status_code=500, content={"error": {"message": str(e)}})
        record(stats, len(text))
        message = {"role": "assistant", "content": text}
        made = [f for p in parts if isinstance(p, dict) and "search" in p for f in p["search"].get("files") or []]
        if calls:
            message = {"role": "assistant", "content": text if text.strip() else None,
                       "tool_calls": openai_calls(calls)}
        return {"id": cid, "object": "chat.completion", "created": created,
                "model": backend.name,
                "choices": [{"index": 0, "message": message,
                             "finish_reason": stats.get("finish_reason", "stop")}],
                "usage": stats.get("usage"),
                "tokens_per_second": stats.get("tokens_per_second"),
                **({"files": made} if made else {})}

    return app


# =============================================================== terminal chat

def chat_loop(backend: Backend, system: Optional[str], max_tokens: int):
    history = [{"role": "system", "content": system}] if system else []
    print("Type your message. Commands: /reset, /quit")
    while True:
        try:
            user = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user:
            continue
        if user == "/quit":
            break
        if user == "/reset":
            history = history[:1] if system else []
            print("(history cleared)")
            continue
        history.append({"role": "user", "content": user})
        print("AI: ", end="", flush=True)
        reply = ""
        for piece in backend.stream(history, threading.Event(), max_tokens=max_tokens):
            if isinstance(piece, dict):
                continue
            print(piece, end="", flush=True)
            reply += piece
        print()
        if "</think>" in reply:  # keep only the answer in the history
            reply = reply.split("</think>", 1)[1].strip()
        history.append({"role": "assistant", "content": reply})


# =============================================================== main

def accounts_path(config_path: Optional[str]) -> str:
    """accounts.db lives next to the settings file (or in ../data)."""
    base = os.path.dirname(os.path.abspath(config_path)) if config_path else os.path.join(HERE, "..", "data")
    return os.path.join(base, "accounts.db")


def set_password(config_path: Optional[str], remove: bool = False, username: Optional[str] = None):
    """Sets a user's sign-in password (the admin's by default)."""
    import getpass
    if not config_path:
        sys.exit("set-password needs --config <settings.json>")
    acc = Accounts(accounts_path(config_path), config_path)
    u = acc.by_name(username) if username else acc.admin()
    if not u:
        sys.exit(f"No user named {username}")
    if remove:
        acc.set_password(u["id"], None)
        print(f"Password removed for {u['username']}.")
        return
    pw = os.environ.get("LLM_NEW_PASSWORD")
    if pw is not None:
        if len(pw) < MIN_PASSWORD:
            sys.exit(f"Password must be at least {MIN_PASSWORD} characters")
    else:
        print(f"Setting the password for '{u['username']}' (use this name to sign in).")
        while True:
            pw = getpass.getpass(f"New password (at least {MIN_PASSWORD} characters): ")
            if len(pw) < MIN_PASSWORD:
                print("Too short, try again.")
                continue
            if getpass.getpass("Repeat it: ") != pw:
                print("They don't match, try again.")
                continue
            break
    acc.set_password(u["id"], pw)
    print(f"Password saved for '{u['username']}'. Devices signed in as {u['username']} must sign in again.")


def env(name, default):
    return os.environ.get(f"LLM_{name}", default)


def tools_dir(args) -> str:
    """The plugin folder: --tools-dir, else tools\\ in the data folder (next to config.json)."""
    if args.tools_dir:
        return args.tools_dir
    base = os.path.dirname(os.path.abspath(args.config)) if args.config else os.path.join(HERE, "..")
    return os.path.join(base, "tools")


def files_dir(args) -> str:
    """Files for tools (kept attachments, files tools made): files\\ in the data folder."""
    if os.environ.get("LLM_FILES_DIR"):
        return os.environ["LLM_FILES_DIR"]
    base = os.path.dirname(os.path.abspath(args.config)) if args.config else os.path.join(HERE, "..")
    return os.path.join(base, "files")


def main():
    p = argparse.ArgumentParser(description="Small self-hosted LLM server")
    p.add_argument("mode", choices=["serve", "chat", "set-password", "backup", "recommend", "hardware",
                                    "engine-pick"], nargs="?",
                   default="serve")
    p.add_argument("--model", default=env("MODEL", "echo"),
                   help="Path to a .gguf file (with --llama-server), or 'echo' for testing")
    p.add_argument("--ctx", type=int, default=int(env("CTX", 16384)),
                   help="Context length")
    p.add_argument("--gpu-layers", type=int, default=int(env("GPU_LAYERS", -1)),
                   help="Model layers to put on the GPU (-1 = all)")
    p.add_argument("--device", choices=["gpu", "cpu"], default=env("DEVICE", "gpu"),
                   help="cpu = no GPU: the engine runs on the processor (same as --gpu-layers 0)")
    p.add_argument("--threads", type=int, default=int(env("THREADS", 0)),
                   help="CPU threads for the engine (0 = llama.cpp's default: the physical cores)")
    p.add_argument("--host", default=env("HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(env("PORT", 8000)))
    p.add_argument("--api-key", default=env("API_KEY", None) or None)
    p.add_argument("--password", default=env("PASSWORD", None) or None,
                   help="Sign-in password for other devices (better: set-password with --config)")
    p.add_argument("--remove", action="store_true", help="With set-password: remove the password")
    p.add_argument("--user", default=None, help="With set-password: whose password (default: the admin)")
    p.add_argument("--parallel", type=int, default=int(env("PARALLEL", 2)), choices=[1, 2, 4],
                   help="Replies generated at the same time (llama-server engine; context becomes a shared pool)")
    p.add_argument("--max-queue", type=int, default=int(env("MAX_QUEUE", 16)),
                   help="Max requests waiting before new ones get HTTP 503")
    p.add_argument("--max-tokens", type=int, default=int(env("MAX_TOKENS", 1024)),
                   help="Default reply length limit")
    p.add_argument("--system", default=None, help="System prompt (chat mode)")
    p.add_argument("--llama-server", default=env("LLAMA_SERVER", None),
                   help="Path to llama-server(.exe): use the official llama.cpp server as engine")
    p.add_argument("--llama-args", default=env("LLAMA_ARGS", ""),
                   help="Extra arguments passed to llama-server")
    p.add_argument("--mmproj", default=env("MMPROJ", None),
                   help="Vision projector .gguf for llama-server (enables images)")
    p.add_argument("--models-dir", default=env("MODELS_DIR", None),
                   help="Folder the model manager uses (default: the model's folder)")
    p.add_argument("--config", default=env("CONFIG", None),
                   help="JSON settings file to update when you switch models")
    p.add_argument("--embed-model", default=env("EMBED_MODEL", None),
                   help="Embedding .gguf for /v1/embeddings (runs a second, small llama-server)")
    p.add_argument("--stats-db", default=env("STATS_DB", None),
                   help="SQLite file for usage stats (default: logs/stats.db)")
    p.add_argument("--kb-dir", default=env("KB_DIR", None),
                   help="Folder for the knowledge base (default: ../knowledge next to the app)")
    p.add_argument("--tools-dir", default=env("TOOLS_DIR", None),
                   help="Folder with tool plugins (*.py) (default: tools next to --config)")
    p.add_argument("--no-cors", action="store_true", help="Don't let browser apps on other sites call the API")
    p.add_argument("--log-dir", default=env("LOG_DIR", None),
                   help="Where llama-server.log is written")
    p.add_argument("--proxy-port", type=int, default=int(env("PROXY_PORT", 0)) or None,
                   help="Also listen on 127.0.0.1:<port> for an HTTPS reverse proxy (Caddy). Requests there "
                        "never get this PC's admin trust; their address comes from X-Forwarded-For")
    p.add_argument("--public-url", default=env("PUBLIC_URL", None),
                   help="The server's public https:// address (shown in Connect an app)")
    p.add_argument("--backup-dir", default=env("BACKUP_DIR", None),
                   help="Folder for daily backups (off when not set)")
    p.add_argument("--backup-keep", type=int, default=int(env("BACKUP_KEEP", 14)),
                   help="How many backups to keep")
    p.add_argument("--backup-hour", type=int, default=int(env("BACKUP_HOUR", 3)),
                   help="Hour of the day (local time) for the daily backup")
    p.add_argument("--vram-mb", type=int, default=0, help="With recommend: GPU memory in MB")
    p.add_argument("--ram-mb", type=int, default=0, help="With recommend --device cpu: RAM in MB")
    p.add_argument("--cores", type=int, default=0, help="With recommend --device cpu: physical CPU cores")
    p.add_argument("--releases", default=None,
                   help="With engine-pick: a file with GitHub's llama.cpp release list (JSON)")
    p.add_argument("--tag", default=None, help="With engine-pick: use this release tag (no release list needed)")
    p.add_argument("--os", dest="target_os", choices=["linux", "windows"],
                   default="windows" if os.name == "nt" else "linux",
                   help="With engine-pick: which operating system's build")
    p.add_argument("--driver-major", type=int, default=0, help="With engine-pick: NVIDIA driver major version")
    p.add_argument("--arch", default="x64", help="With engine-pick: x64 or arm64")
    args = p.parse_args()
    if args.device == "cpu":
        args.gpu_layers = 0

    if args.mode == "engine-pick":  # used by the Linux installer: which llama.cpp files to download
        if args.tag:
            pick = engine_for_tag(args.tag, args.target_os, args.device, args.driver_major, args.arch)
        else:
            with open(args.releases, encoding="utf-8") as f:
                pick = pick_engine(json.load(f), args.target_os, args.device, args.driver_major, args.arch)
        if not pick:
            sys.exit(f"No {args.target_os} {args.device} build in these llama.cpp releases")
        print(json.dumps(pick))
        return

    if args.mode == "hardware":  # used by the installers: GPU or CPU, memory, cores
        print(json.dumps(detect_hardware()))
        return

    if args.mode == "recommend":  # used by the installers: settings for this GPU (or CPU)
        if args.device == "cpu":
            hw = detect_hardware()
            print(json.dumps(recommend_cpu_settings(args.ram_mb or hw["ram_mb"], args.cores or hw["cores"])))
        else:
            print(json.dumps(recommend_settings(args.vram_mb)))
        return

    if args.mode == "set-password":
        set_password(args.config, args.remove, args.user)
        return

    def stats_path():
        return args.stats_db or os.path.join(args.log_dir or os.path.join(HERE, "..", "logs"), "stats.db")

    def make_backups():
        if not args.backup_dir:
            return None
        return Backups(args.backup_dir, args.config, stats_path(),
                       args.kb_dir or os.path.join(HERE, "..", "knowledge"),
                       args.backup_keep, args.backup_hour, args.log_dir)

    if args.mode == "backup":  # one backup now (also works while the server runs)
        if not args.config or not args.backup_dir:
            sys.exit("backup needs --config <settings.json> and --backup-dir <folder>")
        # The data folder is the one with config.json: its logs (stats.db) and knowledge base,
        # unless given (an install keeps them there; the app folder may be elsewhere).
        data = os.path.dirname(os.path.abspath(args.config))
        args.log_dir = args.log_dir or os.path.join(data, "logs")
        args.kb_dir = args.kb_dir or os.path.join(data, "knowledge")
        r = make_backups().run()
        print(f"Backup written: {os.path.join(args.backup_dir, r['file'])} ({r['size'] // 1024} KB)")
        return

    if args.mode == "chat":
        backend = load_backend(args)
        print(f"Model ready: {backend.name}")
        chat_loop(backend, args.system, args.max_tokens)
        return

    import uvicorn
    if args.proxy_port:
        if not is_loopback_name(split_host_port(args.host)[0]):
            # Behind the proxy, the server itself must only be reachable from this machine.
            sys.exit(f"--proxy-port needs --host 127.0.0.1 (not {args.host}): the proxy is the only way in")
        if args.proxy_port == args.port:
            sys.exit("--proxy-port must differ from --port")
        Auth.proxy_port = args.proxy_port
    backend = ModelHolder(args)  # loads in the background
    models_dir = args.models_dir or (os.path.dirname(os.path.abspath(args.model))
                                     if os.path.isfile(args.model) else os.path.join(HERE, "models"))
    manager = ModelManager(backend, models_dir, args.config)
    accounts = Accounts(accounts_path(args.config), args.config)
    auth = Auth(args.config, args.api_key, args.password, accounts)
    if read_json(args.config).get("brave_api_key"):
        SETTINGS["brave_api_key"] = read_json(args.config)["brave_api_key"]
    stats = Stats(stats_path())
    embedder = EmbedHolder(args) if args.embed_model else None
    global KB, TOOLS, READ_URL_ANY
    KB = KnowledgeBase(args.kb_dir or os.path.join(HERE, "..", "knowledge"), embedder)
    TOOLS = ToolRegistry(tools_dir(args), args.config)
    global FILES
    cfg = read_json(args.config) if args.config else {}
    try:
        FILES = FileStore(files_dir(args), cfg.get("files_keep_days", 7), cfg.get("files_quota_mb", 200))
    except OSError as e:
        print(f"File storage for tools is off: {e}")
    READ_URL_ANY = bool(read_json(args.config).get("read_url_any_link"))
    parallel = args.parallel if (args.llama_server or args.model == "echo") else 1
    backups = make_backups()
    if backups:
        backups.start_schedule()
    app = build_app(backend, args.api_key, args.max_queue, args.max_tokens, manager, parallel, auth, args.port,
                    stats, embedder, args.host, not args.no_cors, args.public_url, backups)
    print(f"Web chat:  http://{args.host}:{args.port}/")
    # Forwarding headers are handled by Auth (only believed from the proxy's port), not by uvicorn.
    config = uvicorn.Config(app, host=args.host, port=args.port, proxy_headers=False)
    if not args.proxy_port:
        uvicorn.Server(config).run()
        return
    print(f"For the HTTPS proxy: http://127.0.0.1:{args.proxy_port}/" +
          (f"  (public address {args.public_url})" if args.public_url else ""))
    uvicorn.Server(config).run(sockets=[listen_socket(args.host, args.port),
                                        listen_socket("127.0.0.1", args.proxy_port)])


def listen_socket(host: str, port: int):
    """A bound socket for uvicorn (used when it listens on two ports)."""
    import socket
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    if os.name != "nt":  # on Windows SO_REUSEADDR would let another program share the port
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host.strip("[]"), port))
    except OSError as e:
        sock.close()
        sys.exit(f"Can't listen on {host}:{port}: {e}")
    sock.set_inheritable(True)
    return sock


if __name__ == "__main__":
    main()
