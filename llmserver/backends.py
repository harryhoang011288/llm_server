"""Engines: the Backend interface, the echo backend for tests, the llama.cpp
llama-server backend, and ModelHolder (background load + engine watchdog)."""

import asyncio
import atexit
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from typing import Iterator, List, Optional

from .paths import HERE
from .settings import KV_CACHE_TYPES
from .models import cpu_thread_limit, system_memory
from . import draft as drafting
from . import tuning
from .monitoring import gpu_sample, WindowsResources


class Backend:
    """A backend turns a chat (list of messages) into streamed text."""

    name = "base"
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

# KV cache types the server passes to llama-server (-ctk/-ctv). q8_0 is the default: about half
# the memory of f16 for practically the same answers; q4_0 saves more but costs some quality.


_JOB = None  # Windows: the job object every engine is put in (see _tie_to_this_process)


def _windows_job(memory_limit=None):
    """A Windows job object that kills every process in it when its last handle closes. Only this
    process holds the handle, so when the server ends in any way (even killed from Task Manager or
    taskkill /F), Windows closes it and stops the engines with it. On POSIX, supervise.py does the
    same by killing the server's process group."""
    global _JOB
    if _JOB is None or memory_limit:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount",
                        "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED_LIMITS(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC_LIMITS), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        job = k32.CreateJobObjectW(None, None)  # no security attributes: the handle isn't inherited
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        info = EXTENDED_LIMITS()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        if memory_limit:
            info.BasicLimitInformation.LimitFlags |= 0x200  # JOB_OBJECT_LIMIT_JOB_MEMORY
            info.JobMemoryLimit = memory_limit
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # 9 = extended limits
            error = ctypes.get_last_error()
            k32.CloseHandle(job)
            raise ctypes.WinError(error)
        if memory_limit:
            return k32, job
        _JOB = (k32, job)
    return _JOB


def _tie_to_this_process(proc: subprocess.Popen):
    """Windows: the engine ends when this server process ends, however it ends. Never fatal."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k32, job = _windows_job()
        if not k32.AssignProcessToJobObject(job, int(proc._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception as e:  # the engine still runs; only a hard kill of the server could leave it behind
        print("Note: couldn't tie the engine to the server process:", e)


def use_job(handle):
    """Windows: the job of engines taken over from another server (takeover.py). New engines go in it too."""
    global _JOB
    k32, own = _windows_job()
    k32.CloseHandle(own)
    _JOB = (k32, handle)


def stop_all_engines():
    for e in list(_ENGINES):
        e.leave()


class IncompleteGeneration(RuntimeError):
    """The engine closed its event stream without a terminal signal."""


class EngineError(RuntimeError):
    """The engine refused the request. `status` is the engine's HTTP status (4xx = the request's fault)."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"engine error {status}: {detail}")
        self.status = status


class ContextOverflow(EngineError):
    """The prompt is longer than the model's context. The engine did nothing."""

    def __init__(self, status, tokens, ctx):
        RuntimeError.__init__(self, f"This is too long for the model: {tokens:,} tokens, and it can read {ctx:,} at once. "
                                    "Remove a file, shorten the text or start a new chat.")
        self.status, self.tokens, self.ctx = status, tokens, ctx


def refusal(status, body):
    """The error for an answer of the engine that isn't a reply."""
    try:
        error = json.loads(body)["error"]
        if error.get("type") == "exceed_context_size_error":
            return ContextOverflow(status, error["n_prompt_tokens"], error["n_ctx"])
        body = str(error["message"])
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return EngineError(status, body[:300])


class EmbeddingInputError(RuntimeError):
    """The engine rejected the input and a combined batch may need splitting."""


async def lines_of(response):
    """The lines of an event stream. httpx's aiter_lines also ends a line at U+2028, U+2029 and U+0085, which a
    JSON text may contain as they are."""
    rest = ""
    async for text in response.aiter_text():
        *lines, rest = (rest + text).split("\n")
        for line in lines:
            yield line
    if rest:
        yield rest


class CompletionStream(Backend):
    """Streaming transport for a private llama.cpp child or a configured peer."""
    headers = None

    def paused(self):
        """True while a silent reply is not a failure: the engine has paused one until there is room for it."""
        return False

    async def _events(self, body):
        """Only model output counts as progress, never SSE comments or empty deltas."""
        import httpx

        # This connection belongs to one inference. Cancelling the pending
        # read closes it without disturbing health checks or other requests.
        async with httpx.AsyncClient(timeout=None, trust_env=False, verify=self._ssl_context) as client:
            async with client.stream("POST", self.base + "/v1/chat/completions", json=body, headers=self.headers) as response:
                if response.status_code != 200:
                    raise refusal(response.status_code, (await response.aread()).decode(errors="replace"))
                metadata = {}
                finished = False
                async for line in lines_of(response):
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    event = json.loads(data)
                    if "error" in event:
                        fault = event["error"]
                        raise RuntimeError(str(fault.get("message") or fault) if isinstance(fault, dict) else str(fault))
                    choice = (event.get("choices") or [{}])[0]
                    if choice.get("finish_reason"):
                        finished = True
                    delta = choice.get("delta") or {}
                    for key in ("usage", "timings"):
                        if event.get(key):
                            metadata[key] = event[key]
                    if (delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls")
                            or choice.get("finish_reason")):
                        yield event
                if not finished:
                    # Fail before stream() can publish any buffered tool calls.
                    raise IncompleteGeneration("Engine stream ended before completion")
                if metadata:
                    yield metadata

    def _chunks(self, body, cancel):
        """Drive cancellable reads on the synchronous backend worker's own loop."""
        loop = asyncio.new_event_loop()
        events = self._events(body)
        first = True

        async def read(seconds):
            pending = asyncio.create_task(anext(events))
            began = look = time.monotonic()
            end = began + seconds
            try:
                while not cancel.is_set():
                    done, _ = await asyncio.wait([pending], timeout=0.1)
                    if done:
                        return pending.result()
                    now = time.monotonic()
                    if now - look >= min(5, seconds / 4) and now - began < LONGEST_PAUSE:
                        look = now
                        if self.paused():
                            end = now + seconds
                    if now >= end:
                        raise asyncio.TimeoutError
            finally:
                if not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

        try:
            while not cancel.is_set():
                seconds = self.first_token_timeout if first else self.idle_timeout
                try:
                    event = loop.run_until_complete(read(seconds))
                except StopAsyncIteration:
                    return
                except asyncio.TimeoutError as exc:
                    phase = "first token" if first else "next token"
                    raise TimeoutError(f"Engine timed out waiting for {phase} ({seconds:g}s)") from exc
                if event is None or cancel.is_set():
                    return
                first = False
                yield event
        finally:
            try:
                loop.run_until_complete(events.aclose())
                loop.run_until_complete(loop.shutdown_asyncgens())  # those of httpx, which a reply cut short leaves open
            finally:
                loop.close()

    def stream(self, messages, cancel, max_tokens=512, temperature=0.7, top_p=0.9,
               template_kwargs=None, tools=None, tool_choice=None, parallel_tool_calls=None,
               top_k=None, min_p=None, repeat_penalty=None, stop=None, seed=None, response_format=None):
        if not self.vision:
            messages = text_only(messages)
        body = {"messages": messages, "stream": True, "max_tokens": max_tokens,
                "cache_prompt": self.cache_prompt,
                "temperature": temperature, "top_p": top_p,
                "stream_options": {"include_usage": True}}
        if isinstance(stop, str):
            stop = [stop]
        for key, value in (("top_k", top_k), ("min_p", min_p), ("repeat_penalty", repeat_penalty),
                           ("stop", stop or None), ("seed", seed), ("response_format", response_format)):
            if value is not None:
                body[key] = value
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
        for j in self._chunks(body, cancel):
            if j.get("usage"):
                stats["usage"] = j["usage"]
            timings = j.get("timings") or {}
            if "prompt_ms" in timings or "predicted_ms" in timings:
                stats["_engine_ms"] = (timings.get("prompt_ms"), timings.get("predicted_ms"))
            tps = timings.get("predicted_per_second")
            if tps:
                stats["tokens_per_second"] = round(tps, 1)
            if timings.get("draft_n"):  # the whole reply's numbers come with its last chunk
                stats["draft"] = (timings["draft_n"], timings.get("draft_n_accepted"))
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
        counts = stats.pop("draft", None)
        if self.draft_window and not cancel.is_set():
            self.draft_window.record(counts)
        if calls:
            yield {"tool_calls": [calls[i] for i in sorted(calls)]}
        if stats:
            yield stats  # usage + speed, sent to the client at the end


def only_gpu(number):
    """The environment for an engine that may use only one GPU. None: this server's own."""
    return {**os.environ, "CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": number} if number else None


class LlamaServerBackend(CompletionStream):
    """Runs the official llama.cpp server (llama-server) privately and streams from it.

    Reasoning that llama-server returns separately (reasoning_content) is wrapped
    in <think>...</think> so clients and the web page see one consistent format.
    """

    wish = None     # what it was started for (takeover.py)
    handed = False  # an update passes it on to the next server
    asked = None    # time.monotonic() when a chat asked for text, or got the last piece; None: no chat waits
    look, moved = None, 0.0  # what stuck() saw last, and since when
    pauses = False  # when the shared context is full, a reply waits for the others to end (PAUSES_SINCE)

    @classmethod
    def running(cls, state, proc, draft_depth):
        """An engine that another server started (takeover.py)."""
        import httpx
        self = cls.__new__(cls)
        vars(self).update(state)
        self.proc, self.draft_window = proc, None if draft_depth is None else tuning.DraftWindow(draft_depth)
        self._ssl_context = httpx.create_ssl_context(trust_env=False)
        self.client = httpx.Client(timeout=120, trust_env=False, verify=self._ssl_context)
        _ENGINES.add(self)
        atexit.register(self.leave)
        return self

    def __init__(self, exe: str, model: str, n_ctx: int, gpu_layers: int,
                 extra_args: str = "", log_dir: Optional[str] = None,
                 mmproj: Optional[str] = None, chat: bool = True,
                 log_name: str = "llama-server.log", parallel: int = 1, threads: int = 0,
                 cache_ram_mb: Optional[int] = None, first_token_timeout=None, idle_timeout=None,
                 kv_cache: str = "f16", draft: Optional[str] = None,
                 draft_depth: int = drafting.DRAFT_N_MAX, gpu: Optional[str] = None):
        import httpx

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
        self.first_token_timeout = first_token_timeout or (600 if self.device == "cpu" else 180)
        self.idle_timeout = idle_timeout or (120 if self.device == "cpu" else 60)
        if self.device == "cpu" and not threads:
            threads = cpu_thread_limit()
        if threads and threads > 0:
            cmd += ["-t", str(threads)]
        self.cache_prompt = chat and cache_ram_mb != 0
        if cache_ram_mb is not None:  # llama-server keeps old prompts in RAM, up to 8 GB by default
            cmd += ["--cache-ram", str(int(cache_ram_mb))]
        self.kv_cache = kv_cache if kv_cache in KV_CACHE_TYPES else "f16"
        if self.kv_cache != "f16":
            # The KV cache (the conversation's memory) at 8 bits takes about half the memory of
            # f16. A quantized V cache needs flash attention: llama.cpp's default (-fa auto) turns
            # it on wherever the device supports it, and on its own for a quantized V cache.
            cmd += ["-ctk", self.kv_cache, "-ctv", self.kv_cache]
        if chat:
            cmd.append("--jinja")
            # Slots for replies at the same time. With more than one, the context is a
            # shared pool (unified KV cache), so a single conversation can still use all of it.
            cmd += ["-np", str(self.parallel)] + (["--kv-unified"] if self.parallel > 1 else [])
        if mmproj and chat:  # vision projector: lets the model read images
            cmd += ["--mmproj", mmproj]
        if draft and chat:  # a small model guesses ahead, the main model checks (draft.py)
            cmd += drafting.draft_args(draft, self.kv_cache, gpu=self.device == "gpu", depth=draft_depth)
        self.draft = {"use": bool(draft and chat), "model": os.path.basename(draft) if draft else None, "reason": ""}
        self.draft_window = tuning.DraftWindow(draft_depth) if chat and (draft or not draft_depth) else None
        cmd += shlex.split(extra_args, posix=(os.name != "nt"))

        log_dir = log_dir or os.path.join(HERE, "..", "logs")
        os.makedirs(log_dir, exist_ok=True)
        self.log_path = os.path.join(log_dir, log_name)
        keep_logs(self.log_path)
        self._log = open(self.log_path, "w", encoding="utf-8", errors="replace")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        print("Starting engine:", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=self._log, stderr=subprocess.STDOUT,
                                     creationflags=flags, env=only_gpu(gpu))
        _tie_to_this_process(self.proc)
        _ENGINES.add(self)  # tracked even while still loading, so shutdown can stop it
        atexit.register(self.leave)
        # Reuse the trust store, not sockets or event loops. Rebuilding it in
        # each streaming worker adds latency even for plain loopback HTTP.
        self._ssl_context = httpx.create_ssl_context(trust_env=False)
        self.client = httpx.Client(timeout=120, trust_env=False, verify=self._ssl_context)

        # Wait for the model to load (llama-server answers 503 while loading).
        deadline = time.time() + 900
        while True:
            if self.proc.poll() is not None:
                tail = self._log_tail()
                self.close()
                raise RuntimeError("llama-server exited while loading:\n" + tail)
            try:
                if self.client.get(self.base + "/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                self.close()
                raise RuntimeError("llama-server did not become ready in 15 minutes")
            time.sleep(1)
        if chat and self.parallel > 1 and "--no-kv-unified-preempt" not in cmd:
            self.pauses = self._build() >= PAUSES_SINCE

    def _build(self) -> int:
        """The engine's version, 0 if it doesn't say."""
        try:
            info = self.client.get(self.base + "/props", timeout=10).json().get("build_info")
            return int(re.match(r"b(\d+)", info)[1])
        except Exception:
            return 0

    def paused(self):
        """A paused reply gave its tokens back and will be read again."""
        if not self.pauses:
            return False
        try:
            slots = self.client.get(self.base + "/slots", timeout=5).json()
            return any(slot["is_processing"] and slot.get("n_prompt_tokens") == 0 for slot in slots)
        except Exception:
            return False

    def count_tokens(self, text):
        r = self.client.post(self.base + "/tokenize", json={"content": text}, timeout=10)
        r.raise_for_status()
        return len(r.json()["tokens"])

    def embed(self, texts: List[str]) -> List[List[float]]:
        r = self.client.post(self.base + "/v1/embeddings", json={"input": texts}, timeout=120)
        if r.status_code != 200:
            error = EmbeddingInputError if r.status_code in (400, 413, 422) else RuntimeError
            raise error(f"embedding engine error {r.status_code}: {r.text[:300]}")
        # Never route vectors to callers using ambiguous or incomplete indices.
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        if [d["index"] for d in data] != list(range(len(texts))):
            raise RuntimeError("Embedding engine returned invalid indices")
        return [d["embedding"] for d in data]

    def _chunks(self, body, cancel):
        if self.asked is None:
            self.asked = time.monotonic()
        for event in super()._chunks(body, cancel):
            self.asked = time.monotonic()
            yield event

    def stuck(self) -> bool:
        """For the watchdog, at every check: True if a chat waits for text and the engine has made no progress at
        all for as long as a chat waits for its first token (3 minutes on a GPU, 10 on a CPU). One step can take
        minutes on a slow CPU, but if it takes longer than that, no chat gets an answer any more.

        /health can't tell: the engine's web part answers it by itself. /slots says how many tokens each chat has
        read and written. While a step runs it repeats its last answer, so an engine that hangs in one always
        says the same. One that hangs between two steps doesn't answer."""
        if self.asked is None:
            return False
        import httpx
        try:
            r = self.client.get(self.base + "/slots", timeout=10)
            slots = r.json() if r.status_code == 200 else []
            busy = any(slot.get("is_processing") for slot in slots)
        except httpx.TimeoutException:
            slots, busy = None, True
        except Exception:
            return False  # it has ended or was replaced: the watchdog's other checks see that
        look, now = (self.asked, slots), time.monotonic()
        if look != self.look:
            self.look, self.moved = look, now
        elif not busy:
            self.asked = None  # all chats are done
        return busy and now - self.moved >= self.first_token_timeout

    def _log_tail(self) -> str:
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-25:])
        except OSError:
            return "(no log)"

    def leave(self):
        """This server ends."""
        if not self.handed:
            self.close()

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
        if getattr(self, "_log", None):
            self._log.close()  # the engine's output file (a new one per engine start)


# This llama.cpp build and later ones pause the newest reply when the shared context is full. It goes on once another
# reply has ended. Older ones ended all replies with an error.
PAUSES_SINCE = 13528
LONGEST_PAUSE = 900  # seconds
WATCHDOG_INTERVAL = float(os.environ.get("LLM_WATCHDOG_INTERVAL", 10))   # seconds between checks
WATCHDOG_MISSES = int(os.environ.get("LLM_WATCHDOG_MISSES", 6))          # failed checks = hung
WATCHDOG_BACKOFF = [float(x) for x in os.environ.get("LLM_WATCHDOG_BACKOFF", "5,15,30,60,120").split(",")]
WATCHDOG_MAX, WATCHDOG_WINDOW = 5, 600  # at most 5 restarts in 10 minutes, then give up
LOADING_WAIT = 120  # seconds a request waits for a model that is still loading


def keep_logs(path):
    """Moves the log of the last start aside (.1 is the newest): after a crash the next engine starts by itself,
    and what the old one said would be lost."""
    for n in range(3, 0, -1):
        try:
            os.replace(f"{path}.{n - 1}" if n > 1 else path, f"{path}.{n}")
        except OSError:
            pass  # there is none yet, or another program has it open (Windows)


def crashed(engine) -> bool:
    """True if the engine's process is gone: an engine in use is never ended on purpose."""
    proc = getattr(engine, "proc", None)
    return proc is not None and proc.poll() is not None


def ends(engine, holder, cancel=None, seconds=10) -> bool:
    """After a lost connection: waits for the end of the engine's process. In a crash its connections close first,
    and a GPU can take a moment to let go of it. False: it goes on running, so this was no crash."""
    end = time.monotonic() + seconds
    while holder.backend is engine and not crashed(engine):
        if time.monotonic() >= end or cancel and cancel.is_set():
            return False
        time.sleep(0.05)
    return True


def next_check(closing, holder, interval) -> bool:
    """A watchdog's pause between two checks. A crash ends it at once. False: the server closes."""
    end = time.monotonic() + interval
    while not closing.wait(min(0.5, interval)):
        if crashed(holder.backend) or time.monotonic() >= end:
            return True
    return False


class ModelHolder(Backend):
    """Loads a backend in the background so the web server can start right away, and
    (with the llama.cpp engine) watches it: if the engine exits, stops answering or
    fails to load, it is restarted, at most 5 times in 10 minutes."""

    def __init__(self, args, ready: Optional[Backend] = None):
        self.args = args
        self.backend: Optional[Backend] = ready  # still loaded from before an update (takeover.py)
        self.error: Optional[str] = None
        self.others = []  # engines that are closed with this one (overflow.py)
        self.watch = {"restarts": 0, "last": None, "gave_up": False}
        self._closing = threading.Event()
        self.configuring = False
        self.settings_error = None
        self._recent = []  # times of recent automatic restarts
        if not ready:
            threading.Thread(target=self._load, daemon=True).start()
        if getattr(args, "llama_server", None):
            threading.Thread(target=self._watchdog, daemon=True).start()

    def _watchdog(self):
        misses = 0
        while next_check(self._closing, self, WATCHDOG_INTERVAL):
            if self.watch["gave_up"] or self.starting:
                misses = 0
                continue
            problem = None
            b = self.backend
            if self.status == "error":
                problem = "the model failed to load"
            elif isinstance(b, LlamaServerBackend):
                if crashed(b):
                    problem = f"the engine exited unexpectedly (code {b.proc.returncode})"
                else:
                    try:
                        b.client.get(b.base + "/health", timeout=10)
                        misses = 0  # any answer (even "busy") means it's alive
                    except Exception:
                        misses += 1
                        if misses >= WATCHDOG_MISSES:
                            problem = "the engine stopped responding"
                    if not problem and b.stuck():
                        problem = "the engine stopped writing"
            if problem and self.backend is b:  # else another model was chosen during the check
                misses = 0
                self._auto_restart(problem)

    def _auto_restart(self, reason: str):
        now = time.time()
        self._recent = [t for t in self._recent if now - t < WATCHDOG_WINDOW]
        detail = self.error or ""
        if len(self._recent) >= WATCHDOG_MAX:
            self.watch["gave_up"] = True
            if self.backend and hasattr(self.backend, "close"):
                self.backend.close()  # a later manual switch may still start a fresh engine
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
        previous = self.backend
        if not self._closing.wait(delay) and not self.configuring and self.backend is previous and self._recent:
            self._respawn()

    def reconfigure(self, candidate, commit, sched):
        """Publish new settings only after loading succeeds. On failure reload the original args."""
        self.configuring = True
        if sched.active or sched.waiting or self.starting:
            self.configuring = False
            return False
        self.watch["gave_up"], self._recent = False, []
        self.settings_error = None
        old, self.backend, self.error = self.backend, None, None

        def apply():
            replacement = None
            try:
                if old and hasattr(old, "close"):
                    old.close()
                if self._closing.is_set():
                    return
                replacement = load_backend(candidate)
                if self._closing.is_set():
                    if hasattr(replacement, "close"):
                        replacement.close()
                    return
                commit()
                vars(self.args).update(vars(candidate))
                self.backend = replacement
                if self._closing.is_set():
                    self.close()
            except Exception as exc:
                if replacement and hasattr(replacement, "close"):
                    replacement.close()
                self.settings_error = "Settings rejected. Restoring previous settings. " + str(exc)[:300]
                print(self.settings_error)
                self._load()
            finally:
                self.configuring = False

        try:
            threading.Thread(target=apply, daemon=True).start()
        except RuntimeError:
            self.backend = old
            self.configuring = False
            raise
        return True

    def _respawn(self):
        old, self.backend, self.error = self.backend, None, None  # status becomes "loading" at once
        if old and hasattr(old, "close"):
            old.close()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            if self._closing.is_set():
                return
            self.backend = load_backend(self.args)
            if self._closing.is_set():
                self.close()
                return
            print(f"Model ready: {self.backend.name}")
        except Exception as e:
            self.error = str(e)
            print("Model failed to load:", e)

    @property
    def status(self) -> str:
        b = self.backend
        if b and not crashed(b):
            return "ok"
        return "error" if self.error else "loading"  # a crashed engine is started again

    @property
    def starting(self) -> bool:
        """An engine is being started, so a change must wait. After a crash the status is "loading" too, but
        until the watchdog starts the next engine another model or other settings can be chosen."""
        return not self.backend and not self.error

    @property
    def vision(self) -> bool:
        return bool(self.backend and self.backend.vision)

    @property
    def ctx(self):
        return self.backend.ctx if self.backend else None

    @property
    def pauses(self):
        return getattr(self.backend, "pauses", False)

    @property
    def name(self) -> str:
        if self.backend:
            return self.backend.name
        return os.path.basename(self.args.model)

    @property
    def draft(self) -> dict:
        """The draft model: in use or not and why, plus how many guessed words the model kept."""
        b = self.backend
        if isinstance(b, LlamaServerBackend):
            d = dict(b.draft, drafted=0, accepted=0)
            if b.draft_window:
                d.update(b.draft_window.snapshot())
                if not getattr(self.args, "adaptive_draft", False):
                    d["next_depth"] = d["depth"]
        else:
            d = dict(draft_plan(self.args), drafted=0, accepted=0)
            if d["use"]:
                d["use"] = False
                d["reason"] = "Starts with the model." if self.status == "loading" else "The main engine is unavailable."
        d["enabled"] = getattr(self.args, "draft", True)
        return d

    def close(self):
        self._closing.set()
        for other in self.others:
            other.close()
        if self.backend and hasattr(self.backend, "close"):
            getattr(self.backend, "leave", self.backend.close)()

    def switch(self, model: str, mmproj: Optional[str]):
        """Unloads the current model and loads another one in the background."""
        self.watch["gave_up"], self._recent = False, []  # a deliberate change gets a fresh start
        self.settings_error = None
        self.args.draft_depth = drafting.DRAFT_N_MAX
        self.args.model, self.args.mmproj = model, mmproj
        self._respawn()

    def stream(self, messages, cancel, **opts):
        """If the engine crashes while a chat is in the queue or between two rounds, the chat waits for the next one."""
        import httpx
        end = time.monotonic() + LOADING_WAIT
        while True:
            b = self.backend
            if b and not crashed(b):
                try:
                    yield from b.stream(messages, cancel, **opts)
                    return
                except httpx.ConnectError:  # it no longer listens, so it never got this chat
                    if not ends(b, self, cancel):
                        raise
                except (httpx.NetworkError, httpx.RemoteProtocolError, IncompleteGeneration):
                    # Cut off. It isn't sent again, since it could be what crashed the engine. It keeps its place until
                    # the crash shows: the next chat could still find the engine listening, and be cut off as well.
                    ends(b, self, cancel, 2)
                    raise
            elif self.status == "error" or time.monotonic() >= end or cancel.is_set() or self._closing.is_set():
                raise RuntimeError(self.error or "Model is still loading")
            else:
                time.sleep(0.1)


OWN_BATCH = re.compile(r"(?<!\S)(?:-b|-ub|--batch-size|--ubatch-size)\b")  # in llama_args


def prompt_cache_mb(device: str, ram_gb: Optional[float]) -> int:
    """RAM for llama-server's prompt cache (reused conversation prefixes). Its default, 8 GB, can
    use up a CPU-only machine's memory next to the model: there it gets an eighth of RAM (at most
    2 GB); with a GPU a quarter of RAM (at most the default 8 GB)."""
    if not ram_gb:
        return 1024 if device == "cpu" else 4096
    if device == "cpu":
        return max(256, min(2048, int(ram_gb * 1024 / 8)))
    return max(512, min(8192, int(ram_gb * 1024 / 4)))


def draft_plan(args) -> dict:
    """draft.plan() for these settings (no draft for the echo model)."""
    if not getattr(args, "llama_server", None):
        return {"use": False, "model": None, "reason": "Only with the llama.cpp engine."}
    return drafting.plan(args.model, getattr(args, "draft_model", None),
                         "cpu" if args.gpu_layers == 0 else "gpu", getattr(args, "draft", True))


def load_backend(args) -> Backend:
    if args.model == "echo":
        return EchoBackend()
    if args.llama_server:
        from . import takeover
        wish = takeover.wish("chat", args)
        print(f"Loading {args.model} with llama-server (GPU layers: {args.gpu_layers}) ...")
        cache_mb = getattr(args, "prompt_cache_mb", None)
        if cache_mb is None:
            cache_mb = prompt_cache_mb("cpu" if args.gpu_layers == 0 else "gpu", system_memory())
        kv = getattr(args, "kv_cache", "f16") or "f16"
        plan = draft_plan(args)
        depth = getattr(args, "draft_depth", drafting.DRAFT_N_MAX) if getattr(args, "adaptive_draft", False) else drafting.DRAFT_N_MAX
        if not plan["use"]:
            depth = drafting.DRAFT_N_MAX
        elif depth == 0:
            plan = dict(plan, use=False, reason="Paused after low acceptance. Will retry after 32 plain replies and cooldown.")
        auto_ctx = bool(getattr(args, "auto_ctx", False) and args.gpu_layers != 0 and args.ctx > 0)
        if auto_ctx and getattr(args, "prompt_cache_mb", None) is None:
            host = WindowsResources().read()
            if host:
                free = max(0, host["total_mib"] - host["used_mib"])
                cache_mb = min(cache_mb, free // 4)
        auto_batch = (getattr(args, "auto_batch", False) and args.gpu_layers != 0 and args.ctx > 0
                      and not getattr(args, "batch_size", None))
        sample = gpu_sample() if auto_ctx or auto_batch else None
        ctx = tuning.fit_context(args.ctx, sample) if auto_ctx else args.ctx
        reduced_batch = False

        def start(kv_cache, draft=None):
            extra = args.llama_args
            batch = getattr(args, "batch_size", None)
            micro = getattr(args, "ubatch_size", None)
            if auto_batch:
                batch, micro = tuning.gpu_batches(getattr(args, "parallel", 1), sample, reduced_batch)
            if not batch and not OWN_BATCH.search(args.llama_args or ""):
                batch, micro = tuning.reading_steps(getattr(args, "parallel", 1), args.gpu_layers == 0, args.mmproj)
            if batch:
                # Recompute after automatic context reductions and settings reloads.
                batch = min(batch, ctx)
                micro = min(micro, batch)
                extra = f"{extra} --batch-size {batch} --ubatch-size {micro}".strip()
            b = LlamaServerBackend(args.llama_server, args.model, ctx,
                                   args.gpu_layers, extra, args.log_dir,
                                   args.mmproj, parallel=getattr(args, "parallel", 1),
                                   threads=getattr(args, "threads", 0),
                                   first_token_timeout=getattr(args, "first_token_timeout", None),
                                   idle_timeout=getattr(args, "idle_timeout", None),
                                   cache_ram_mb=cache_mb, kv_cache=kv_cache, draft=draft, draft_depth=depth,
                                   log_name=getattr(args, "log_name", "llama-server.log"),
                                   gpu=(getattr(args, "gpus", None) or "").split(",")[0].strip())
            b.draft = dict(plan) if not draft else dict(plan, use=True)  # with its reason or note
            b.requested_kv_cache = getattr(args, "requested_kv_cache", kv)
            b.batch_size = batch
            b.ubatch_size = micro if batch else None
            b.wish = wish
            return b
        if not plan["use"] and plan["model"] and plan["reason"]:
            print("Draft model not used:", plan["reason"])
        if plan["use"]:
            try:
                return start(kv, args.draft_model)
            except RuntimeError as e:  # e.g. an older engine without these options, or no memory left for it
                last = [ln for ln in str(e).splitlines() if ln.strip()]
                print("The engine didn't start with the draft model; starting it without:", last[-1] if last else e)
                plan = {"use": False, "model": plan["model"],
                        "reason": "The engine didn't start with it, so it runs without one: "
                                  + (last[-1][:200] if last else "see llama-server.log")}
        # Keep the user's maximum intact. Only retry explicit allocation failures, never
        # shrink a CPU context, and never retry indefinitely when the weights cannot fit.
        reductions = 0
        requested_kv = kv
        tried_compact = False
        while True:
            try:
                backend = start(kv)
            except RuntimeError as e:
                if any(reason in str(e).lower() for reason in ("out of memory", "failed to allocate", "cannot allocate memory")):
                    if auto_batch and not reduced_batch:
                        reduced_batch = True
                        print("GPU allocation failed. Retrying with smaller prompt batches.")
                        continue
                    if auto_ctx and kv == "q8_0" and not tried_compact:
                        tried_compact = True
                        kv = "q4_0"
                        print("GPU allocation failed. Retrying at the same context with q4_0 KV.")
                        continue
                    if auto_ctx and reductions < 2 and ctx > 4096:
                        ctx = max(4096, ctx // 2)
                        reductions += 1
                        print(f"GPU memory allocation failed. Retrying with {ctx} tokens.")
                        continue
                    raise RuntimeError("Insufficient memory. Reduce context size or use a smaller model. " + str(e)) from e
                if kv == "f16" or "exited while loading" not in str(e):
                    raise
                print(f"The engine didn't start with a {kv} KV cache; starting it with f16 instead")
                kv = "f16"
                continue
            if kv != requested_kv:
                args.requested_kv_cache = getattr(args, "requested_kv_cache", requested_kv)
                args.kv_cache = kv
                backend.requested_kv_cache = args.requested_kv_cache
            return backend
    raise ValueError(f"--model {args.model}: models run on the llama.cpp engine; pass "
                     "--llama-server path/to/llama-server (or --model echo for testing)")
