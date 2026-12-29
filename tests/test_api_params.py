"""OpenAI/Ollama request options reach the engine, and bad requests get 4xx instead of 500."""
import json

import pytest

from conftest import FAKE_ENGINE

HI = [{"role": "user", "content": "hi"}]
TOOL = {"type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object"}}}
CALL = {"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
LIMITS = {"messages_per_day": 1, "tokens_per_day": 1, "chats_mb": 1, "collections": ["x"], "tools": ["x"]}
SAVED = {"title": "t", "updated": 1, "revision": "", "assistantId": "a", "memory": {"version": 2, "text": "x"},
         "messages": [{"role": "user", "text": "hi", "createdAt": 1, "files": [{"name": "a", "text": "b"}]}]}
CHAT = {"messages": HI, "max_tokens": 1}


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/v1/chat/completions", {**CHAT, "stop": ["x"], "seed": 1, "tools": [TOOL], "tool_choice": "auto"}),
    ("POST", "/v1/chat/completions", {**CHAT, "response_format": {"type": "json_schema", "json_schema": {"schema": {}}},
                                      "chat_template_kwargs": {"enable_thinking": False}, "server_tools": ["x"], "file_ids": ["x"]}),
    ("POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}),
    ("POST", "/v1/chat/completions", {"messages": [*HI, {"role": "assistant", "content": "", "tool_calls": [CALL]},
                                                   {"role": "tool", "tool_call_id": "1", "content": "x"}], "max_tokens": 1}),
    ("POST", "/api/chat", {"messages": [{"role": "user", "content": "hi", "images": ["AAAA"]}], "stream": False, "think": False,
                           "options": {"seed": 1, "num_predict": 1}, "tools": [TOOL], "format": {"type": "object"}}),
    ("POST", "/api/chat", {"messages": [{"role": "assistant", "content": "", "tool_calls": [CALL]},
                                        {"role": "tool", "content": "x", "tool_name": "f"}, *HI], "stream": False}),
    ("POST", "/api/generate", {"prompt": "hi", "system": "s", "images": ["AAAA"], "stream": False}),
    ("PUT", "/api/chats/c", SAVED),
    ("PATCH", "/api/chats", {"ids": ["c"], "folder": "f", "favorite": True}),
    ("POST", "/api/users", {"username": "new", "password": "member-pass-1", "role": "member", "limits": LIMITS}),
    ("PATCH", "/api/users/MEMBER", {"username": "new", "password": "member-pass-1", "limits": LIMITS}),
    ("POST", "/api/keys", {"name": "k", "user": "MEMBER", "limits": {"concurrent": 1}, "expires_at": 1, "scopes": ["chat"]}),
    ("POST", "/api/models/activate", {"path": "x.gguf"}),
    ("POST", "/api/models/delete", {"path": "x.gguf"}),
    ("POST", "/api/downloads", {"repo": "a b", "file": "x.gguf", "mmproj": "m.gguf"}),
], ids=lambda x: x if isinstance(x, str) else "")
def test_odd_values_are_client_errors(make_server, method, path, body):
    """A value of the wrong kind gave a 500. Some were even saved, and the chat or the list never opened again."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", env={"HF_ENDPOINT": "http://127.0.0.1:9"})
    s.client.put("/api/chats/c", json=SAVED).raise_for_status()
    member = s.post("/api/users", json={"username": "maria", "password": "member-pass-1"}).raise_for_status().json()["id"]

    def variants(node, put):
        for key, value in node.items() if isinstance(node, dict) else enumerate(node):
            def put_here(x, key=key):
                return put({**node, key: x} if isinstance(node, dict) else [*node[:key], x, *node[key + 1:]])
            for odd in (5, "x", [1], {"a": [1]}, "\ud800", float("inf")):
                yield put_here(odd)
            if isinstance(value, (dict, list)):
                yield from variants(value, put_here)

    for new in variants(body, lambda x: x):
        raw = json.dumps(new).replace("Infinity", "1e400")  # JSON may say that, and it is read as infinite
        r = s.client.request(method, path.replace("MEMBER", member), content=raw.replace("MEMBER", member),
                             headers={"Content-Type": "application/json"})
        assert r.status_code < 500, (raw, r.text)
        for page in ("/api/chats", "/api/chats/c", "/api/users", "/api/keys") if method != "POST" else ():
            assert s.get(page).is_success, (raw, page)


def test_a_wrong_event_cursor_is_refused(make_server):
    s = make_server("--model", "echo")
    run = s.post("/app/v1/runs", json={"messages": HI}).json()["run_id"]
    assert s.get(f"/app/v1/runs/{run}/events?after=1{'0' * 30}").status_code == 400


def test_ollama_format_reaches_the_engine(make_server):
    """It was ignored: an app that asked for JSON got plain text."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    schema = {"type": "object", "properties": {"age": {"type": "integer"}}, "required": ["age"]}
    wanted = [("json", {"type": "json_object"}), ("", None), (None, None),
              (schema, {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}})]
    for path, ask in (("/api/chat", {"messages": [{"role": "user", "content": "hi"}]}), ("/api/generate", {"prompt": "hi"})):
        for fmt, sent in wanted:
            for stream in (True, False):
                assert s.post(path, json={**ask, "stream": stream, "format": fmt}).is_success
                assert s.engine_requests()[-1]["extras"].get("response_format") == sent
        for wrong in ("xml", 5, ["json"], True):
            r = s.post(path, json={**ask, "format": wrong})
            assert r.status_code == 400 and "JSON schema" in r.text, wrong


def test_stop_seed_and_response_format_reach_the_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    fmt = {"type": "json_object"}
    assert s.chat(stop=["5"], seed=42, response_format=fmt).is_success
    assert s.engine_requests()[-1]["extras"] == {"stop": ["5"], "seed": 42, "response_format": fmt}
    assert s.chat(stop="END").is_success  # a single string is sent as a list
    assert s.engine_requests()[-1]["extras"] == {"stop": ["END"]}
    s.stream(stop=["x"], seed=7)
    assert s.engine_requests()[-1]["extras"] == {"stop": ["x"], "seed": 7}
    assert s.chat(response_format={"type": "text"}).is_success  # the default: nothing to send
    assert s.engine_requests()[-1]["extras"] == {}
    msgs = [{"role": "user", "content": "hi"}]
    assert s.post("/api/chat", json={"messages": msgs, "stream": False,
                                     "options": {"stop": ["5"], "seed": 3}}).is_success
    assert s.engine_requests()[-1]["extras"] == {"stop": ["5"], "seed": 3}


def test_bad_requests_are_client_errors(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    before = len(s.engine_requests())
    for body, code in [
        ({"messages": []}, 400),
        ({"messages": [{"role": "system", "content": "only rules"}]}, 400),
        ({"messages": [{"role": "assistant", "content": "hello"}]}, 400),
        ({"messages": [{"role": "wizard", "content": "hi"}]}, 400),
    ]:
        r = s.post("/v1/chat/completions", json=body)
        assert r.status_code == code, (body, r.text)
    for bad in ({"max_tokens": 0}, {"max_tokens": -1}, {"max_completion_tokens": 0}, {"temperature": -1},
                {"temperature": 2.5}, {"top_p": 1.5}, {"seed": "x"}, {"stop": ["a"] * 17}):
        assert s.chat(**bad).status_code == 422, bad
    r = s.post("/v1/chat/completions", content=b'{"messages":[{"role":"user","content":"hi"}],"temperature":NaN}',
               headers={"Content-Type": "application/json"})
    assert r.status_code == 422, r.text
    assert s.chat(n=2).status_code == 400
    assert s.chat(n=1).is_success
    assert s.chat(logprobs=True).status_code == 400
    assert s.chat(response_format={"type": "xml"}).status_code == 400
    for ask, empty in (("chat", {"message": {"role": "assistant", "content": ""}}), ("generate", {"response": ""})):
        for more in ({}, {"messages": [], "prompt": ""}, {"stream": False, "keep_alive": 0}):   # Ollama's way to load a model
            r = s.post(f"/api/{ask}", json=more).json()
            assert r.pop("created_at") and r == {"model": "Qwen3-4B.gguf", **empty, "done": True, "done_reason": "load"}
        assert s.post(f"/api/{ask}", json={"model": "remote/x"}).status_code == 404
    assert s.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}], "stream": False,
                                     "options": {"seed": 1.5}}).status_code == 400
    assert len(s.engine_requests()) == before + 1  # only the n=1 request reached the engine


def test_engine_refusal_is_a_400(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    r = s.chat("engine rejects this")
    assert r.status_code == 400, r.text
    assert "Failed to load image" in r.text
    r = s.post("/api/chat", json={"messages": [{"role": "user", "content": "engine rejects this"}], "stream": False})
    assert r.status_code == 400, r.text
    assert s.chat().is_success  # the engine is still fine afterwards


def test_unpaired_surrogates_are_refused(make_server):
    """JSON can carry half of a surrogate pair (an emoji cut in two), UTF-8 can't: this was a crash."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    json_type = {"Content-Type": "application/json"}
    ok = '{"messages":[{"role":"user","content":"hi"}],"stream":false%s}'
    for path in ("/v1/chat/completions", "/api/chat"):
        r = s.post(path, content=ok.replace("hi", "x\\ud800y") % "", headers=json_type)
        assert r.status_code == 400 and "Unicode" in r.text, (path, r.text)
    r = s.post("/v1/chat/completions", content=ok % ',"stop":["\\udc00"]', headers=json_type)
    assert r.status_code == 400, r.text
    assert not s.engine_requests()
    for path in ("/v1/embeddings", "/api/embed", "/v1/kb/search"):
        r = s.post(path, content='{"input":"x\\ud800y","query":"x\\ud800y"}', headers=json_type)
        assert r.status_code == 400 and "Unicode" in r.text, (path, r.text)
    s.post("/api/users", json={"username": "maria", "password": "member-pass-1"}).raise_for_status()
    r = s.post("/login", content='{"username":"x\\ud800y","password":"x"}', headers=json_type)
    assert r.status_code == 400 and "Unicode" in r.text, r.text
    r = s.post("/v1/chat/completions", content=ok.replace("hi", "\\ud83c\\udf89") % "", headers=json_type)
    assert r.is_success, r.text  # a whole pair is an ordinary emoji


@pytest.mark.parametrize("url", ["https://pictures.example/a.png", "http://127.0.0.1:9/a.png", "file:///etc/hostname",
                                 "data:text/plain;base64,AAAA"])
def test_a_picture_is_sent_not_linked(make_server, url):
    """Only the picture itself is taken, as documented."""
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    ask = [{"role": "user", "content": [{"type": "text", "text": "what?"}, {"type": "image_url", "image_url": {"url": url}}]}]
    r = s.post("/v1/chat/completions", json={"messages": ask})
    assert r.status_code == 400 and "data:image/" in r.text, r.text
    assert not s.engine_requests()


def test_head_requests(make_server):
    s = make_server()
    for path in ("/", "/login", "/health"):
        r, get = s.client.head(path), s.client.get(path)
        assert r.status_code == get.status_code == 200 and not r.content, path
        assert r.headers["content-type"] == get.headers["content-type"]
    away = {"X-Forwarded-For": "8.8.8.8"}  # not this PC: HEAD gets no more than GET does
    r = s.client.head("/", headers=away)
    assert r.status_code == 307 and r.headers["location"] == "/login"
    assert s.client.head("/health", headers=away).status_code == s.client.get("/health", headers=away).status_code == 401


def test_ollama_invalid_shapes_never_reach_the_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    user = {"role": "user", "content": "hello"}
    for messages in (1, {}, [user, False], [user, {"content": []}], [user, {"images": "QUJD"}],
                     [user, {"images": [3]}], [user, {"role": "tool", "tool_name": []}]):
        r = s.post("/api/chat", json={"messages": messages})
        assert r.status_code == 400, (messages, r.text)
    for calls in (1, {}, [None], [{"function": 1}], [{"function": {}}],
                  [{"function": {"name": "weather", "arguments": []}}],
                  [{"function": {"name": "weather", "arguments": "invalid"}}]):
        r = s.post("/api/chat", json={"messages": [user, {"role": "assistant", "tool_calls": calls}]})
        assert r.status_code == 400, (calls, r.text)
    for bad in ({"prompt": False}, {"prompt": {}}, {"system": []}, {"images": {}}, {"images": [None]}):
        r = s.post("/api/generate", json=bad)
        assert r.status_code == 400, (bad, r.text)
    for path, body in (("/api/chat", {"messages": [user]}), ("/api/generate", {"prompt": "hello"})):
        for bad in ({"stream": "false"}, {"stream": 0}, {"options": []}, {"options": False},
                    {"options": {"num_predict": True}}, {"options": {"num_predict": 1.5}},
                    {"options": {"num_predict": "2"}}, {"options": {"temperature": False}}):
            r = s.post(path, json={**body, **bad})
            assert r.status_code == 400, (path, bad, r.text)
    assert not s.engine_requests()


def test_ollama_load_and_optional_inputs(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf", "--max-tokens", "512")
    load = {"model": "alias", "prompt": None, "system": None, "images": [], "stream": None, "options": None}
    assert s.post("/api/generate", json=load).json()["done_reason"] == "load"
    assert s.post("/api/generate", json={**load, "model": "remote/missing"}).status_code == 404
    assert not s.engine_requests()
    r = s.post("/api/chat", content='{"messages":[{"content":"hi","images":null}],"stream":null}')
    assert r.is_success and r.headers["content-type"].startswith("application/x-ndjson")
    for n, want in ((None, 512), (-2, 512), (-1, 512), (0, 512), (17, 17)):
        r = s.post("/api/generate", json={"prompt": "hi", "stream": False, "model": "alias",
                                          "options": {"num_predict": n, "temperature": 0}})
        assert r.json()["response"] == "Hello from the engine."
        assert s.engine_requests()[-1]["max_tokens"] == want
