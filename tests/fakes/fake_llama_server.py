#!/usr/bin/env python3
"""
Fake llama.cpp server for tests (no GPU or model needed). Started by llm_server.py exactly
like the real llama-server (same arguments); the server runs .py "executables" with Python.

Behaviour:
  * GET /health: 503 for FAKE_LOAD_SECONDS (default 0.5) after start ("loading"), then 200.
  * POST /v1/chat/completions (always streams SSE):
      - reasoning_content first, then content, then a usage chunk with timings
      - if tools are offered and the last user message contains "news": streams a fragmented
        web_search tool call; if it contains "policy": a search_documents tool call
      - if tools are offered and the last user message contains "tool:NAME {json args}" (NAME
        offered): a call to NAME with those arguments; several such parts = parallel calls
      - if the last message is a tool result: an answer citing [1]
      - "repeat:TEXT" is answered with TEXT, one word per event
      - a picture is answered with FAKE_PAGE, if set (what stands on a scanned page)
      - text goes out as UTF-8, not escaped (like the real engine)
      - "stop writing": from then on no chat gets a word and /slots always says the same, but /health still
        answers, like an engine that hangs in the GPU driver
      - every request is logged as one JSON line to stdout (the server's engine log)
      - "pause:SECONDS": says "started", waits like a reply that the engine paused, since the shared context was full
        (/slots shows it), and goes on
  * GET /props: the version in FAKE_BUILD, like b13528-abc (none by default, as from an engine that never pauses)
  * POST /v1/embeddings: tiny deterministic vectors.
  * POST /tokenize: a token for each digit and for four other characters. A prompt with more tokens than -c gets the
    real engine's 400.
With FAKE_REJECT_KV set, exits at once with code 1 when asked for a quantized KV cache (-ctk).
If the file named by FAKE_CRASH_FILE exists at start, exits at once with code 3 (to test the
watchdog's crash-loop handling). With a draft model (-md), timings include draft_n / draft_n_accepted
(10 / 7); FAKE_REFUSE_DRAFT=1 makes it exit at start when given -md (like an engine without that option).
FAKE_SLOW_EXIT=1: when it is terminated, its connections close one second before its process ends, as those
of an engine that still has to free its GPU. FAKE_OPEN_DOOR=1: it goes on listening for half a second after its
connections have closed and then ends. In any crash the system closes both one after the other, in no fixed order.
Exits by itself after FAKE_MAX_LIFETIME seconds (default 600) so test crashes can't leave
orphans behind forever.
"""
import json
import os
import re
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if os.environ.get("FAKE_CRASH_FILE") and os.path.exists(os.environ["FAKE_CRASH_FILE"]):
    print("fake llama-server: crashing on purpose", flush=True)
    sys.exit(3)
ARGS = sys.argv[1:]
if "-c" in ARGS and os.environ.get("FAKE_OOM_CTX") == ARGS[ARGS.index("-c") + 1]:
    print("out of memory", flush=True)
    sys.exit(1)
if os.environ.get("FAKE_REJECT_KV") and "-ctk" in ARGS:  # like an engine build without quantized KV cache
    print("fake llama-server: quantized V cache requires flash_attn to be enabled", flush=True)
    sys.exit(1)
if "-md" in ARGS and os.environ.get("FAKE_REFUSE_DRAFT") == "1":
    print("error: invalid argument: --spec-type", flush=True)
    sys.exit(1)
DRAFT = {"draft_n": 10, "draft_n_accepted": 7} if "-md" in ARGS else {}
PORT = int(ARGS[ARGS.index("--port") + 1])
CTX = int(ARGS[ARGS.index("-c") + 1]) if "-c" in ARGS else 0
LOAD = float(os.environ.get("FAKE_LOAD_SECONDS", "0.5"))
HOLD_LOADING = os.environ.get("FAKE_LOADING_WHILE", "")  # still loading as long as this file exists
STUCK = threading.Event()
WORK = {"chats": 0, "steps": 0, "paused": 0}  # for /slots
T0 = time.time()
print("fake llama-server args:", json.dumps(ARGS), flush=True)


def log(kind, **kw):
    # One write per line, or two requests at the same time can join their lines.
    print(json.dumps({"event": kind, **kw}) + "\n", end="", flush=True)


def count(text):
    return len(re.findall(r"\d|\D{1,4}", text))


def call_problem(messages):
    """What llama-server says, with a 500, to tool calls it can't read."""
    for m in messages:
        calls = m.get("tool_calls") or []
        for c in calls if isinstance(calls, list) else [calls]:
            fn = c.get("function") if isinstance(c, dict) else None
            if not isinstance(c, dict) or "type" not in c:
                return f"Failed to parse messages: Missing tool call type: {json.dumps(c)}"
            if not isinstance(fn, dict) or "name" not in fn:
                return f"Failed to parse messages: Missing tool call name: {json.dumps(c)}"
            if isinstance(fn.get("arguments"), str):
                try:
                    json.loads(fn["arguments"] or "{}")
                except ValueError as e:
                    return f"Failed to parse tool call arguments as JSON: {e}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/slots":
            return self._json([{"id": 0, "is_processing": WORK["chats"] > 0, "n_prompt_tokens_processed": WORK["steps"],
                                "n_prompt_tokens": 0 if WORK["paused"] else 9}])
        if self.path == "/props" and os.environ.get("FAKE_BUILD"):
            return self._json({"build_info": os.environ["FAKE_BUILD"]})
        ready = time.time() - T0 > LOAD and not os.path.exists(HOLD_LOADING)
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"status": "ok" if ready else "loading model"}).encode())

    def _json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        WORK["chats"] += 1
        try:
            self._post()
        finally:
            WORK["chats"] -= 1

    def _post(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/embeddings":
            inp = body["input"] if isinstance(body["input"], list) else [body["input"]]
            log("embed", count=len(inp))
            if "slow embedding input" in inp:
                time.sleep(0.5)
            if "reject embedding input" in inp:
                self.send_error(400, "Invalid embedding input")
                return
            # Send indices out of order to check routing across coalesced requests.
            return self._json({"data": [{"index": i, "embedding": [float(len(inp[i])), 0.5, -0.5]}
                                        for i in reversed(range(len(inp)))]})
        if self.path == "/tokenize":
            return self._json({"tokens": list(range(count(body["content"])))})
        tokens = sum(count(m["content"]) for m in body["messages"] if isinstance(m.get("content"), str))
        if 0 < CTX < tokens:
            return self._json({"error": {
                "code": 400, "message": f"request ({tokens} tokens) exceeds the available context size ({CTX} tokens), "
                "try increasing it", "type": "exceed_context_size_error", "n_prompt_tokens": tokens, "n_ctx": CTX}}, 400)
        if problem := call_problem(body["messages"]):
            return self._json({"error": {"code": 500, "message": problem, "type": "server_error"}}, 500)
        last = body["messages"][-1]
        content = last.get("content")
        log("chat", cache_prompt=body.get("cache_prompt"), role=last["role"], content_type=type(content).__name__,
            sampling={k: body[k] for k in ("temperature", "top_k", "min_p", "repeat_penalty") if k in body},
            extras={k: body[k] for k in ("stop", "seed", "response_format") if k in body},
            parts=[p.get("type") for p in content] if isinstance(content, list) else None,
            tools=[t["function"]["name"] for t in body.get("tools") or []],
            tool_choice=body.get("tool_choice"), parallel_tool_calls=body.get("parallel_tool_calls"),
            roles=[m["role"] for m in body["messages"]],
            call_ids=[c.get("id") for m in body["messages"] for c in m.get("tool_calls") or []],
            call_args=[c["function"].get("arguments") for m in body["messages"] for c in m.get("tool_calls") or []],
            result_ids=[m.get("tool_call_id") for m in body["messages"] if m["role"] == "tool"],
            template_kwargs=body.get("chat_template_kwargs"),
            system=body["messages"][0].get("content") if body["messages"][0]["role"] == "system" else None,
            stream_options=body.get("stream_options"), max_tokens=body.get("max_tokens"),
            tool_text=content if last["role"] == "tool" else None)
        if content == "engine rejects this":  # like llama-server's 400 for a bad image or a too-long prompt
            b = json.dumps({"error": {"code": 400, "message": "Failed to load image", "type": "invalid_request_error"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if content == "stop writing":
            STUCK.set()
        if STUCK.is_set():
            time.sleep(600)
        if content == "stall before headers":
            time.sleep(15)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta=None, finish=None, extra=None):
            chunk = {"choices": [{"delta": delta or {}, "finish_reason": finish}]} if extra is None else extra
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.02)

        if content in ("finish only", "done only"):
            send({"content": "complete"})
            if content == "finish only":
                send(finish="length")
            else:
                self.wfile.write(b"data: [DONE]\n\n")
            return
        if content == "early end":
            send({"content": "partial answer"})
            return
        if content == "early tool end":
            send({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                  "function": {"name": "calculator", "arguments": '{"expression":"2+2"}'}}]})
            return
        if str(body["messages"][0].get("content")).startswith("Create a public task plan."):
            task = json.loads(content)
            steps = ["[answer] Check the request"]
            if "news" in task["request"]:
                steps = ["[web_search] Find release news", "[answer] Summarize the updates"]
                if task["results"] and task["previous_plan"]:
                    steps = ["[answer] Verify the release against the search results"]
            send({"content": json.dumps(steps)})
            send(finish="stop")
            send(extra={"choices": [], "usage": {"prompt_tokens": 45, "completion_tokens": 10, "total_tokens": 55}})
            self.wfile.write(b"data: [DONE]\n\n")
            return

        def tool_call(name, args):
            send({"reasoning_content": "I should search."})
            send({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                  "function": {"name": name, "arguments": ""}}]})
            text = json.dumps(args)
            for i in range(0, len(text), 7):  # arguments arrive in fragments
                send({"tool_calls": [{"index": 0, "function": {"arguments": text[i:i + 7]}}]})
            send(finish="tool_calls")
            self.wfile.write(b"data: [DONE]\n\n")

        def tool_calls(calls):
            tokens = int(os.getenv("FAKE_TOOL_TOKENS", "10"))
            for i, (name, args) in enumerate(calls):
                send({"tool_calls": [{"index": i, "id": f"call_{i}x", "type": "function",
                                      "function": {"name": name, "arguments": ""}}]})
                text = json.dumps(args, ensure_ascii=False)
                room = 4 * (body.get("max_tokens") or len(text))  # the engine stops in the middle of a call too
                step = max(5, len(text) // 20)
                for k in range(0, min(len(text), room), step):
                    send({"tool_calls": [{"index": i, "function": {"arguments": text[k:min(k + step, room)]}}]})
                if len(text) > room:
                    tokens = body["max_tokens"]
                    send(finish="length")
                    break
            else:
                send(finish="tool_calls")
            send(extra={"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": tokens, "total_tokens": 50+tokens},
                        "timings": {"predicted_per_second": 30.0}})
            self.wfile.write(b"data: [DONE]\n\n")

        try:
            if content == "unsolicited call":
                return tool_calls([("calculator", {"expression": "6*7"})])
            if content in ("stall before token", "stall after token"):
                if content == "stall after token":
                    send({"content": "started"})
                for _ in range(150):
                    self.wfile.write(b': heartbeat\n\ndata: {"timings":{"prompt_n":1}}\n\n')
                    self.wfile.flush()
                    WORK["steps"] += 1
                    time.sleep(0.1)
                return
            if str(content).startswith("pause:"):
                send({"content": "started, "})
                WORK["paused"] += 1
                time.sleep(float(content[6:]))
                WORK["paused"] -= 1
                send({"content": "finished"})
                return send(finish="stop")
            tools = [t["function"]["name"] for t in body.get("tools") or []]
            if last["role"] == "user" and len(tools) == 1 and os.environ.get("FAKE_FUNCTIONS"):
                scripted = json.loads(os.environ["FAKE_FUNCTIONS"])
                if tools[0] in scripted:
                    # Families can have different host-bound parameters at each step.
                    fields = body["tools"][0]["function"]["parameters"]["properties"]
                    return tool_calls([(tools[0], {k: v for k, v in scripted[tools[0]].items() if k in fields})])
            text = str(content).lower()
            if last["role"] == "user" and tools and "tool:" in str(content):
                calls = []
                marker = re.compile(r"tool:([\w-]+)\s*")
                pos = 0
                while (m := marker.search(str(content), pos)):
                    pos = m.end()
                    args = {}
                    if str(content).startswith("{", pos):
                        args, pos = json.JSONDecoder().raw_decode(str(content), pos)
                    if m.group(1) in tools:
                        calls.append((m.group(1), args))
                if calls:
                    return tool_calls(calls)
            if last["role"] == "user" and "web_search" in tools and "news" in text:
                return tool_call("web_search", {"query": "llama.cpp latest release"})
            if last["role"] == "user" and "search_documents" in tools and "policy" in text:
                return tool_call("search_documents", {"query": "vacation policy"})
            if os.environ.get("FAKE_PAGE") and isinstance(content, list) and any(p.get("type") == "image_url" for p in content):
                send({"content": os.environ["FAKE_PAGE"]})
            elif last["role"] == "user" and str(content).startswith("repeat:"):
                for w in str(content)[7:].split(" "):
                    send({"content": w + " "})
            elif not tools and os.environ.get("FAKE_TRANSLATION") and text.startswith("translate the following"):
                time.sleep(1.2 if "slowly" in text else 0)
                send({"content": os.environ["FAKE_TRANSLATION"].replace("{}", str(content).partition("\n")[2])})
            elif last["role"] == "tool":
                send({"reasoning_content": "The results answer it."})
                for w in ["The ", "answer ", "is ", "here ", "[1]."]:
                    send({"content": w})
            else:
                for w in ["Let ", "me ", "think."]:
                    send({"reasoning_content": w})
                n = body.get("max_tokens") or 99
                words = ["Hello ", "from ", "the ", "engine."][:n]
                if content == "structured city" and body.get("response_format", {}).get("type") == "json_schema":
                    words = ['{"city":', '"Rome"}'][:n]
                for w in words:
                    send({"content": w})
            send(finish="length" if (body.get("max_tokens") or 99) < 4 else "stop")
            send(extra={"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 8, "total_tokens": 128},
                        "timings": {"predicted_per_second": 41.3, **DRAFT}})
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            pass


def lifetime_guard():
    time.sleep(float(os.environ.get("FAKE_MAX_LIFETIME", "600")))
    os._exit(0)


class Server(ThreadingHTTPServer):
    connections = []

    def get_request(self):
        accepted = super().get_request()
        self.connections.append(accepted[0])
        return accepted


def slow_exit(*_):
    open_door = os.environ.get("FAKE_OPEN_DOOR")
    if not open_door:
        SERVER.socket.close()
    for connection in SERVER.connections:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already closed
    time.sleep(0.5 if open_door else float(os.environ["FAKE_SLOW_EXIT"]))
    os._exit(1)


log("start", gpu=os.environ.get("CUDA_VISIBLE_DEVICES"))
threading.Thread(target=lifetime_guard, daemon=True).start()
SERVER = Server(("127.0.0.1", PORT), Handler)
if os.environ.get("FAKE_SLOW_EXIT") or os.environ.get("FAKE_OPEN_DOOR"):
    signal.signal(signal.SIGTERM, slow_exit)
SERVER.serve_forever()
