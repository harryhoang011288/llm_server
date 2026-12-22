"""Chat API, files, Ollama/OpenAI compatibility, embeddings, queue and parallel replies."""
import asyncio
import json
import time

import httpx

from conftest import FAKE_ENGINE


# ---------------------------------------------------------------- echo model (no engine)

def test_echo_stream_and_usage(make_server):
    s = make_server("--model", "echo")
    text, events = s.stream("hello there", chat_template_kwargs={"enable_thinking": True})
    assert text.startswith("<think>") and "You said: hello there" in text
    assert any(e.get("usage") for e in events), "final usage chunk"
    text, _ = s.stream("hello", chat_template_kwargs={"enable_thinking": False})
    assert "<think>" not in text


def test_non_stream_and_continue_hint(make_server):
    s = make_server("--model", "echo")
    j = s.chat("one two three four five six", max_tokens=3).json()
    assert j["choices"][0]["finish_reason"] == "length"  # -> Continue button in the UI
    assert j["usage"]["completion_tokens"] == 3


def test_queue_full_returns_503(make_server):
    s = make_server("--model", "echo", "--parallel", "1", "--max-queue", "1")

    async def burst():
        async with httpx.AsyncClient(base_url=s.url, timeout=60) as c:
            body = {"messages": [{"role": "user", "content": " ".join(["w"] * 30)}]}
            return [r.status_code for r in await asyncio.gather(*[c.post("/v1/chat/completions", json=body)
                                                                  for _ in range(4)])]
    codes = asyncio.run(burst())
    assert codes.count(200) == 2 and codes.count(503) == 2, codes  # 1 running + 1 waiting


def test_parallel_replies_overlap(make_server):
    def two_at_once(s):
        async def run():
            async with httpx.AsyncClient(base_url=s.url, timeout=60) as c:
                body = {"messages": [{"role": "user", "content": " ".join(["w"] * 25)}]}
                t = time.time()
                await asyncio.gather(c.post("/v1/chat/completions", json=body),
                                     c.post("/v1/chat/completions", json=body))
                return time.time() - t
        return asyncio.run(run())
    one = two_at_once(make_server("--model", "echo", "--parallel", "1"))
    two = two_at_once(make_server("--model", "echo", "--parallel", "2"))
    assert two < one * 0.75, (one, two)


def test_file_extraction(make_server, docs):
    s = make_server("--model", "echo")

    def extract(name):
        with open(docs[name], "rb") as f:
            return s.post("/v1/files/extract", files={"file": (name, f)})
    assert "Launch the beta" in extract("plan.docx").json()["text"]
    assert "GPU\t499" in extract("budget.xlsx").json()["text"]
    pdf = extract("report.pdf").json()["text"]
    assert "[Page 1]" in pdf and "Revenue grew 12 percent" in pdf and "[Page 2]" in pdf
    assert "vacation" in extract("handbook.txt").json()["text"]
    r = extract("app.exe")
    assert r.status_code == 400 and "aren't supported" in r.json()["detail"]


def test_cors_preflight(make_server):
    s = make_server("--model", "echo")
    r = s.client.options("/v1/chat/completions", headers={
        "Origin": "https://someapp.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type"})
    assert r.status_code == 200 and r.headers.get("access-control-allow-origin") == "*"


def test_embeddings_echo(make_server):
    s = make_server("--model", "echo", "--embed-model", "echo")
    j = s.post("/v1/embeddings", json={"input": ["abc", "hello world"]}).json()
    assert len(j["data"]) == 2 and len(j["data"][0]["embedding"]) == 16
    assert len(s.post("/api/embed", content=json.dumps({"input": "x"})).json()["embeddings"][0]) == 16
    assert len(s.post("/api/embeddings", content=json.dumps({"prompt": "x"})).json()["embedding"]) == 16


# ---------------------------------------------------------------- fake llama.cpp engine

def test_engine_reasoning_usage_and_flags(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--ctx", "16384", "--parallel", "2")
    text, events = s.stream("hi")
    assert text.startswith("<think>Let me think.</think>") and text.endswith("engine.")
    usage = [e for e in events if e.get("usage")][-1]
    assert usage["usage"]["total_tokens"] == 128 and usage["tokens_per_second"] == 41.3
    args = json.loads(s.engine_log().splitlines()[0].split("args: ", 1)[1])
    assert args[args.index("-c") + 1] == "16384" and args[args.index("-np") + 1] == "2" and "--kv-unified" in args
    # 8-bit KV cache by default (half the memory of f16); flash attention is left at llama.cpp's "auto"
    assert args[args.index("-ctk") + 1] == "q8_0" and args[args.index("-ctv") + 1] == "q8_0" and "-fa" not in args
    assert s.get("/health").json()["kv_cache"] == "q8_0"
    assert s.engine_requests()[-1]["stream_options"] == {"include_usage": True}


def test_kv_cache_setting_and_fallback(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--kv-cache", "f16", name="f16")
    args = json.loads(s.engine_log().splitlines()[0].split("args: ", 1)[1])
    assert "-ctk" not in args and "-ctv" not in args and s.get("/health").json()["kv_cache"] == "f16"
    # An engine that can't start with a quantized KV cache is started again with f16.
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"FAKE_REJECT_KV": "1"}, name="old")
    assert s.get("/health").json()["kv_cache"] == "f16"
    assert s.get("/health").json()["requested_kv_cache"] == "q8_0"
    engine = next(c for c in s.get("/api/selfcheck").json()["checks"] if c["id"] == "engine")
    assert engine["status"] == "warn" and "f16" in engine["detail"]
    args = json.loads(s.engine_log().splitlines()[0].split("args: ", 1)[1])
    assert "-ctk" not in args
    text, _ = s.stream("hi")
    assert text.endswith("engine.")


def test_images_reach_vision_engine_only(make_server, tmp_path):
    (tmp_path / "mm.gguf").write_bytes(b"GGUF")
    img = [{"type": "text", "text": "what?"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]
    v = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--mmproj", tmp_path / "mm.gguf", name="v")
    v.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": img}]})
    assert v.engine_requests()[-1]["parts"] == ["text", "image_url"] and v.get("/health").json()["vision"]
    t = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", name="t")
    t.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": img}]})
    assert t.engine_requests()[-1]["content_type"] == "str"  # no vision file: text only


def test_ollama_api(make_server, tmp_path):
    (tmp_path / "mm.gguf").write_bytes(b"GGUF")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3.5-9B-Q4_K_M.gguf", "--mmproj", tmp_path / "mm.gguf")
    tags = s.get("/api/tags").json()["models"][0]
    assert tags["details"]["quantization_level"] == "Q4_K_M"
    # streaming NDJSON, sent WITHOUT a Content-Type header (many Ollama clients do this)
    r = s.client.post("/api/chat", content=json.dumps({"think": True, "messages": [{"role": "user", "content": "hi"}]}))
    lines = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    assert "".join(l["message"].get("thinking", "") for l in lines) == "Let me think."
    assert "".join(l["message"]["content"] for l in lines) == "Hello from the engine."
    assert lines[-1]["done"] and lines[-1]["eval_count"] == 8
    g = s.client.post("/api/generate", content=json.dumps({"prompt": "hello", "stream": False})).json()
    assert g["response"] == "Hello from the engine." and g["thinking"] == "Let me think."
    s.client.post("/api/chat", content=json.dumps({"stream": False, "messages": [
        {"role": "user", "content": "what?", "images": ["aGVsbG8="]}]}))
    assert s.engine_requests()[-1]["parts"] == ["text", "image_url"]
    assert s.client.post("/api/chat", content="not json").status_code == 400


def test_thinking_flag_and_settings_apply(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--parallel", "2")
    s.stream("hi", chat_template_kwargs={"enable_thinking": False})
    assert s.engine_requests()[-1]["template_kwargs"] == {"enable_thinking": False}
    assert s.post("/api/settings", json={"parallel": 5}).status_code == 400
    assert s.post("/api/settings", json={"parallel": 3}).status_code == 200
    from conftest import wait_http
    assert wait_http(s.url + "/health")["parallel"] == 3
    assert json.loads(s.config.read_text())["parallel"] == 3
    assert s.post("/api/settings", json={"parallel": 4, "ctx": 24576}).status_code == 200
    h = wait_http(s.url + "/health")
    assert h["parallel"] == 4 and h["ctx"] == 24576
    cfg = json.loads(s.config.read_text())
    assert cfg["parallel"] == 4 and cfg["ctx"] == 24576
