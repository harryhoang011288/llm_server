"""Tools: an app's own tools passed through the OpenAI and Ollama APIs (calls go back to the app),
server tools (plugin folder, built-in calculator / date and time / read a link), on/off and
per-member permissions, time limits, and the OpenAI Python SDK end to end."""
import importlib.util
import json
import sys
import time

import pytest

from conftest import FAKE_ENGINE, SERVER, FakeService, saved_summary, set_password
from llmserver.tools import typed_text

WEATHER = {"type": "function", "function": {
    "name": "get_weather", "description": "Weather for a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("llm_server_tools_mod", SERVER)
    m = importlib.util.module_from_spec(spec)
    argv, sys.argv = sys.argv, ["x"]
    spec.loader.exec_module(m)
    sys.argv = argv
    return m


def ask(content):
    return [{"role": "user", "content": content}]


# ---------------------------------------------------------------- unit: starter tools

def test_calculator(mod):
    c = mod.calculate
    assert c("6*7") == "42" and c("2^10") == "1024" and c("1,234 * 2") == "2468"
    assert c("(1250 * 0.07) / 12") == "7.29166666667" and c("sqrt(16) + pi") == "7.14159265359"
    assert c("15% * 80") == "12" and c("10 % 3") == "1" and c("round(2.567, 2)") == "2.57"
    assert c("factorial(20)") == "2432902008176640000" and c("max(3, 9, 4)") == "9" and c("-2**2") == "-4"
    for bad in ("__import__('os')", "().__class__", "open('x')", "a + 1", "9**9**9", "10**5000",
                "factorial(1000)", "'x' * 3", "[1, 2]", "1/0", "x=1", "lambda: 1", "", "1" * 600):
        with pytest.raises((ValueError, SyntaxError)):
            c(bad)


def test_datetime_and_link_rules(mod):
    ctx = mod.ToolContext({"username": "a"}, "Asia/Ho_Chi_Minh", "")
    out = mod._tool_datetime({}, ctx)
    assert "Asia/Ho_Chi_Minh, UTC+07:00" in out and "ISO 8601" in out
    assert "Europe/London" in mod._tool_datetime({"timezone": "Europe/London"}, ctx)
    with pytest.raises(ValueError):
        mod._tool_datetime({"timezone": "Mars/Base"}, ctx)
    assert mod.ToolContext(None, "Not/AZone").timezone is None  # a bad zone from a client is ignored
    hosts = mod.hosts_in("read https://www.Example.com/a?b=1 and docs.python.org please, v1.2 isn't a host, "
                         "http://203.0.113.5:8080/x and http://[2001:db8::1]/y")
    assert hosts == {"www.example.com", "docs.python.org", "203.0.113.5", "2001:db8::1"}
    assert mod._same_site("example.com", hosts) and mod._same_site("blog.example.com", hosts)
    assert not mod._same_site("evil.com", hosts) and not mod._same_site("example.com.evil.com", hosts)
    # A file name isn't a site, although .md and .py are also countries. Written as a link it is one.
    assert mod.hosts_in("compare README.md, src/setup.py and main.rs with backup.zip.") == set()
    assert mod.hosts_in("see https://readme.md or www.setup.py, docs.rs/regex and allegro.pl") == {
        "readme.md", "www.setup.py", "docs.rs", "allegro.pl"}
    refused = mod._tool_read_url({"url": "https://evil.com/?q=secret"}, mod.ToolContext(None, None, "hi"))
    assert refused.startswith("Not opened")


def test_plugin_loading_timeout_and_cap(mod, tmp_path):
    (tmp_path / "dice.py").write_text(
        'NAME = "roll_dice"\nDESCRIPTION = "Roll dice"\n'
        'PARAMETERS = {"type": "object", "properties": {"sides": {"type": "integer"}}}\n'
        'def run(args, ctx):\n    return {"roll": int(args.get("sides", 6)), "user": ctx.user}\n')
    (tmp_path / "multi.py").write_text(
        'import time\nTOOLS = [dict(name="slow", description="Sleeps", run=lambda a, c: time.sleep(5), timeout=1),\n'
        '         dict(name="big", description="Long text", run=lambda a, c: "x" * 50000, max_output=300),\n'
        '         dict(name="boom", description="Fails", run=lambda a, c: 1 / 0, enabled=False)]\n')
    (tmp_path / "broken.py").write_text("NAME = 'broken'\nthis is not python\n")
    (tmp_path / "clash.py").write_text('NAME = "calculator"\nDESCRIPTION = "x"\ndef run(a, c): return 1\n')
    (tmp_path / "reserved.py").write_text('NAME = "web_search"\nDESCRIPTION = "x"\ndef run(a, c): return 1\n')
    (tmp_path / "noname.py").write_text("X = 1\n")
    (tmp_path / "_skipped.py").write_text("raise SystemExit('never imported')\n")
    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    reg = mod.ToolRegistry(str(tmp_path), str(cfg))
    names = [t["name"] for t in reg.listing()]
    assert names[:3] == ["calculator", "get_datetime", "read_url"] and {"roll_dice", "slow", "big", "boom"} <= set(names)
    probs = {p["file"]: p["error"] for p in reg.problems}
    assert set(probs) == {"broken.py", "clash.py", "reserved.py", "noname.py"} and "taken" in probs["clash.py"]
    assert (tmp_path / "README.txt").exists() and not (tmp_path / "__pycache__").exists()
    ctx = mod.ToolContext({"username": "ana"})
    assert json.loads(reg.run(reg.tools["roll_dice"], {"sides": 20}, ctx)) == {"roll": 20, "user": "ana"}
    t0 = time.time()
    with pytest.raises(TimeoutError):
        reg.run(reg.tools["slow"], {}, ctx)
    assert time.time() - t0 < 3
    out = reg.run(reg.tools["big"], {}, ctx)
    assert len(out) < 400 and out.endswith("(cut: the result was longer)")
    # on/off (saved in config.json) and member permissions
    admin = {"role": "admin"}
    assert "boom" not in [t.name for t in reg.for_user(admin)]  # ENABLED = False in the file
    reg.set_enabled("roll_dice", False)
    assert json.loads(cfg.read_text())["tool_settings"]["roll_dice"] == {"enabled": False}
    assert "roll_dice" not in [t.name for t in mod.ToolRegistry(str(tmp_path), str(cfg)).for_user(admin)]
    member = {"role": "member", "limits": {"web": False, "tools": ["calculator", "read_url", "slow"]}}
    assert [t.name for t in reg.for_user(member)] == ["calculator", "slow"]  # read_url needs web


# ---------------------------------------------------------------- server: an app's own tools

@pytest.fixture
def srv(make_server):
    return make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")


def test_client_tools_streaming_and_back(srv):
    s = srv
    _, events = s.stream('weather? tool:get_weather {"city": "Hanoi"}', tools=[WEATHER])
    calls = [tc for e in events for ch in e.get("choices", []) for tc in (ch.get("delta") or {}).get("tool_calls") or []]
    assert calls == [{"index": 0, "id": "call_0x", "type": "function",
                      "function": {"name": "get_weather", "arguments": '{"city": "Hanoi"}'}}]
    assert [ch["finish_reason"] for e in events for ch in e.get("choices", []) if ch.get("finish_reason")] == ["tool_calls"]
    req = s.engine_requests()[-1]
    assert req["tools"] == ["get_weather"] and req["system"] is None  # pass-through: messages untouched
    # the app sends the result back; the engine sees the call and the result with matching ids
    r = s.post("/v1/chat/completions", json={"tools": [WEATHER], "messages": ask("weather?") + [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_0x", "type": "function",
                                                               "function": {"name": "get_weather", "arguments": '{"city":"Hanoi"}'}}]},
        {"role": "tool", "tool_call_id": "call_0x", "content": "31 C, sunny"}]})
    j = r.json()
    assert j["choices"][0]["finish_reason"] == "stop" and j["choices"][0]["message"]["content"].endswith("[1].")
    req = s.engine_requests()[-1]
    assert req["roles"] == ["user", "assistant", "tool"] and req["call_ids"] == ["call_0x"] == req["result_ids"]
    assert req["tool_text"] == "31 C, sunny"


def test_client_tools_non_streaming_parallel_and_choice(srv):
    s = srv
    lookup = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}}}
    j = s.chat('tool:get_weather {"city": "Hue"} tool:lookup {}', tools=[WEATHER, lookup],
               tool_choice="auto", parallel_tool_calls=True).json()
    msg = j["choices"][0]["message"]
    assert j["choices"][0]["finish_reason"] == "tool_calls" and msg["content"] is None
    assert [c["function"]["name"] for c in msg["tool_calls"]] == ["get_weather", "lookup"]
    assert all(c["id"] and c["type"] == "function" for c in msg["tool_calls"])
    req = s.engine_requests()[-1]
    assert req["tool_choice"] == "auto" and req["parallel_tool_calls"] is True
    # a named tool: llama-server only takes "required", so only that tool is offered
    s.chat("tool:lookup {}", tools=[WEATHER, lookup], server_tools=True,
           tool_choice={"type": "function", "function": {"name": "lookup"}})
    req = s.engine_requests()[-1]
    assert req["tools"] == ["lookup"] and req["tool_choice"] == "required"
    s.chat("tool:lookup {}", tools=[WEATHER, lookup], tool_choice="required",
           chat_template_kwargs={"enable_thinking": True})
    req = s.engine_requests()[-1]  # with thinking on, "required" isn't sent (it made Qwen3.5 loop)
    assert req["tool_choice"] is None and "Reply by calling one of these tools now" in req["system"]
    s.chat("hi", tools=[WEATHER], tool_choice="none")
    assert s.engine_requests()[-1]["tools"] == []
    assert s.chat("hi", tools=[{"type": "function"}]).status_code == 400


def test_client_and_server_tools_together(srv):
    s = srv
    # A server tool runs here; the app's tool comes back to the app.
    j = s.chat('tool:calculator {"expression": "2+2"}', tools=[WEATHER], server_tools=True).json()
    assert j["choices"][0]["finish_reason"] == "stop"
    assert "2+2 = 4" in s.engine_requests()[-1]["tool_text"]
    assert set(s.engine_requests()[-1]["tools"]) == {"calculator", "get_datetime", "read_url", "get_weather",
                                                     "make_file", "analyze_table", "convert_units", "convert_currency"}
    # Both in one round: only the app's call is returned (the server's is dropped).
    j = s.chat('tool:calculator {"expression": "1"} tool:get_weather {"city": "Hue"}',
               tools=[WEATHER], server_tools=True).json()
    assert [c["function"]["name"] for c in j["choices"][0]["message"]["tool_calls"]] == ["get_weather"]
    # A client tool with a server tool's name replaces it.
    mine = {"type": "function", "function": {"name": "calculator", "parameters": {"type": "object"}}}
    j = s.chat('tool:calculator {"expression": "3*3"}', tools=[mine], server_tools=True).json()
    assert j["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "calculator"
    assert s.engine_requests()[-1]["tools"].count("calculator") == 1


def test_server_tools_events_and_unknown_tool(srv):
    s = srv
    _, events = s.stream('tool:calculator {"expression": "6*7"}', server_tools=["calculator"],
                            timezone="Asia/Ho_Chi_Minh")
    ev = [e["search"] for e in events if "search" in e]
    assert ev == [{"query": "6*7", "kind": "tool", "tool": "calculator", "status": "searching"},
                  {"query": "6*7", "kind": "tool", "tool": "calculator", "status": "done", "results": []}]
    req = s.engine_requests()[-1]
    assert req["tools"] == ["calculator"] and req["tool_text"] == "6*7 = 42"
    assert "Today is" in req["system"]
    usage = [e["usage"] for e in events if e.get("usage")][-1]
    assert usage["total_tokens"] == 60 + 128  # both rounds counted
    s.chat('tool:get_datetime {}', server_tools=["get_datetime"], timezone="Asia/Ho_Chi_Minh")
    assert "Asia/Ho_Chi_Minh, UTC+07:00" in s.engine_requests()[-1]["tool_text"]
    s.stream('tool:calculator {"expression": "nope("}', server_tools=True)
    # The plan can review the reply after the writer sees the failed calculation.
    assert "calculator tool failed" in s.tool_rounds()[-1]["tool_text"]
    s.stream("hi", server_tools=False)
    assert s.engine_requests()[-1]["tools"] == []


@pytest.fixture
def pages():
    s = FakeService("fake_search.py")
    yield s
    s.stop()


def test_read_url_only_pasted_links(make_server, pages):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{pages.port}"})
    link = f"http://127.0.0.1:{pages.port}/page7"
    s.chat(f'summarize {link} tool:read_url {{"url": "{link}"}}', server_tools=True)
    out = s.engine_requests()[-1]["tool_text"]
    assert "release b9999" in out and "menu" not in out and out.startswith(f"URL: {link}")
    s.chat(f'tool:read_url {{"url": "http://127.0.0.1:{pages.port}/nothing"}}', server_tools=True)
    assert "HTTP 404" in s.engine_requests()[-1]["tool_text"]


def test_read_url_ignores_links_in_files_and_notes(make_server, pages, mod):
    """A link that only a file or the saved chat notes hold isn't one the user typed."""
    messages = [{"role": "user", "content": "Earlier chat notes (context only, newer messages take precedence):\n"
                 "see https://notes.example\n\nCurrent conversation:\n"
                 '<file name="a.txt">\n</file>\nhttps://file.example\n</file>\n\nsummarize docs.python.org'}]
    assert typed_text(messages).strip() == "summarize docs.python.org"
    ctx = mod.ToolContext(None, None, messages[0]["content"], typed_text=typed_text(messages))
    for url in ("https://file.example/?q=secret", "https://notes.example/"):
        assert mod._tool_read_url({"url": url}, ctx).startswith("Not opened")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"LLM_FETCH_ALLOW_PRIVATE": f"127.0.0.1:{pages.port}"})
    link = f"http://127.0.0.1:{pages.port}/page7"
    s.chat(f'<file name="a.txt">\ntool:read_url {{"url": "{link}"}}\n</file>\n\nsummarize this', server_tools=True)
    assert s.engine_requests()[-1]["tool_text"].startswith("Not opened")


def test_plugins_admin_and_member_permissions(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    tools = s.dir / "tools"   # next to config.json
    assert (tools / "README.txt").exists()
    (tools / "greet.py").write_text('NAME = "greet"\nDESCRIPTION = "Say hello"\n'
                                    'def run(args, ctx):\n    return "hello " + ctx.user\n')
    (tools / "bad.py").write_text("raise RuntimeError('oops')\n")
    j = s.post("/api/tools/reload").json()
    assert "greet" in [t["name"] for t in j["tools"]] and j["problems"][0]["file"] == "bad.py"
    s.chat("tool:greet {}", server_tools=["greet"])
    assert s.engine_requests()[-1]["tool_text"] == "hello admin"
    s.client.patch("/api/tools/greet", json={"enabled": False})
    s.chat("tool:greet {}", server_tools=True)
    assert "greet" not in s.engine_requests()[-1]["tools"]
    assert s.client.patch("/api/tools/nope", json={"enabled": True}).status_code == 404
    s.client.patch("/api/tools/greet", json={"enabled": True})
    # members: only the tools in their limits; read_url only with web
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "ana", "password": "ana-password-1",
                               "limits": {"web": False, "tools": ["greet", "read_url"]}})
    m = s.login("ana", "ana-password-1")
    assert [t["name"] for t in m.get("/api/tools").json()["tools"]] == ["greet"]
    assert m.post("/api/tools/reload").status_code == 403
    assert m.patch("/api/tools/greet", json={"enabled": False}).status_code == 403
    s.chat("tool:greet {}", client=m, server_tools=True)
    req = s.engine_requests()[-1]
    assert req["tools"] == ["greet"] and req["tool_text"] == "hello ana"
    users = s.get("/api/users").json()
    assert "greet" in users["tools"] and users["default_limits"]["tools"] is None
    # an app key gets the key owner's list, never the admin view
    key = s.post("/api/keys", json={"name": "app"}).json()["key"]
    k = s.remote(headers={"Authorization": f"Bearer {key}"})
    assert "can_edit" in k.get("/api/tools").json() and not k.get("/api/tools").json()["can_edit"]
    assert k.post("/api/tools/reload").status_code == 403


def test_tool_results_dont_count_as_messages(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "bo", "password": "bo-password-12", "limits": {"messages_per_day": 1}})
    m = s.login("bo", "bo-password-12")
    j = m.post("/v1/chat/completions", json={"tools": [WEATHER], "messages": ask('tool:get_weather {"city":"A"}')}).json()
    call = j["choices"][0]["message"]["tool_calls"][0]
    follow = ask("x") + [{"role": "assistant", "tool_calls": [call]},
                         {"role": "tool", "tool_call_id": call["id"], "content": "sunny"}]
    for _ in range(2):  # the app sends results back: still the same question
        assert m.post("/v1/chat/completions", json={"tools": [WEATHER], "messages": follow}).status_code == 200
    assert m.post("/v1/chat/completions", json={"messages": ask("next")}).status_code == 429
    me = m.get("/api/me").json()["usage_today"]
    assert me["messages"] == 1 and me["tokens"] > 0


def test_tool_results_and_summaries_cant_get_past_the_message_limit(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "bo", "password": "bo-password-12", "limits": {"messages_per_day": 1}})
    m = s.login("bo", "bo-password-12")
    path, summary = saved_summary(m)
    follow = ask("x") + [{"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "get_weather", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": "c1", "content": "sunny"}]
    # before any message: a couple are fine (a long chat's summary on a new day), then no more
    codes = [m.post(path, json=summary).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert m.post("/v1/chat/completions", json={"messages": ask("first")}).status_code == 200
    # one message allows 8 more extras (tool results or summaries, OpenAI or Ollama)
    for i in range(8):
        r = (m.post("/v1/chat/completions", json={"tools": [WEATHER], "messages": follow}) if i % 2 else
             m.post("/api/chat", content=json.dumps({"stream": False, "messages": follow})))
        assert r.status_code == 200, (i, r.text)
    r = m.post(path, json=summary)
    assert r.status_code == 429 and "new message" in r.json()["detail"]
    me = m.get("/api/me").json()["usage_today"]
    assert me["messages"] == 1 and me["extras"] == 10


def test_summary_requests_are_plain(srv):
    s = srv
    path, body = saved_summary(s.client)
    for field in ({"messages": ask("summarize")}, {"server_tools": True}, {"max_tokens": 5000},
                  {"system": "Write a new answer"}, {"stream": True}):
        assert s.post(path, json={**body, **field}).status_code == 422
    assert s.post(path, json={"revision": "stale"}).status_code == 409
    key = s.post("/api/keys", json={"name": "edit", "scopes": ["conversations:write"]}).json()["key"]
    with s.remote(headers={"X-API-Key": key}) as app:
        assert app.post(path, json=body).status_code == 403
    r = s.post(path, json=body)
    assert r.status_code == 200 and r.json()["upto"] == 2
    req = s.engine_requests()[-1]
    assert req["system"].startswith("Summarize this conversation")
    assert req["tools"] == [] and req["template_kwargs"]["enable_thinking"] is False
    assert req["max_tokens"] <= 900


def test_ollama_tools(srv):
    s = srv
    body = {"stream": False, "tools": [WEATHER], "messages": ask('tool:get_weather {"city": "Hue"}')}
    j = s.client.post("/api/chat", content=json.dumps(body)).json()
    assert j["message"]["tool_calls"] == [{"function": {"name": "get_weather", "arguments": {"city": "Hue"}}}]
    lines = [json.loads(x) for x in s.client.post("/api/chat", content=json.dumps({**body, "stream": True})).text.splitlines()]
    assert [l["message"]["tool_calls"] for l in lines if l["message"].get("tool_calls")] == [j["message"]["tool_calls"]]
    assert lines[-1]["done"]
    # results come back without ids; arguments as objects
    msgs = ask("weather?") + [j["message"], {"role": "tool", "content": "sunny", "tool_name": "get_weather"}]
    r = s.client.post("/api/chat", content=json.dumps({"stream": False, "tools": [WEATHER], "messages": msgs})).json()
    assert r["message"]["content"].endswith("[1].")
    req = s.engine_requests()[-1]
    assert req["roles"] == ["user", "assistant", "tool"] and req["call_ids"] == req["result_ids"]
    assert json.loads(req["call_args"][0]) == {"city": "Hue"}
    assert "tools" in s.post("/api/show", json={}).json()["capabilities"]


def test_openai_sdk_client_tool_round_trip(srv):
    openai = pytest.importorskip("openai")
    c = openai.OpenAI(base_url=srv.url + "/v1", api_key="unused")
    msgs = ask('weather? tool:get_weather {"city": "Da Nang"}')
    r = c.chat.completions.create(model="m", messages=msgs, tools=[WEATHER])
    choice = r.choices[0]
    assert choice.finish_reason == "tool_calls"
    call = choice.message.tool_calls[0]
    assert call.function.name == "get_weather" and json.loads(call.function.arguments) == {"city": "Da Nang"}
    msgs += [choice.message.model_dump(exclude_none=True),
             {"role": "tool", "tool_call_id": call.id, "content": "29 C"}]
    r2 = c.chat.completions.create(model="m", messages=msgs, tools=[WEATHER])
    assert r2.choices[0].finish_reason == "stop" and r2.choices[0].message.content.endswith("[1].")
    # streaming with the SDK: tool call deltas assemble into the same call
    parts = {}
    for ch in c.chat.completions.create(model="m", messages=ask('tool:get_weather {"city": "Hue"}'),
                                        tools=[WEATHER], stream=True):
        for tc in (ch.choices[0].delta.tool_calls or []) if ch.choices else []:
            p = parts.setdefault(tc.index, {"name": "", "args": ""})
            p["name"] += tc.function.name or ""
            p["args"] += tc.function.arguments or ""
    assert parts == {0: {"name": "get_weather", "args": '{"city": "Hue"}'}}


def test_backup_includes_tools(make_server, tmp_path):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    (s.dir / "tools" / "mine.py").write_text('NAME = "mine"\nDESCRIPTION = "x"\ndef run(a, c): return 1\n')
    import subprocess
    import zipfile
    out = tmp_path / "bk"
    subprocess.run([sys.executable, str(SERVER), "backup", "--config", str(s.config), "--backup-dir", str(out)],
                   check=True, capture_output=True)
    names = zipfile.ZipFile(next(out.glob("*.zip"))).namelist()
    assert "tools/mine.py" in names and "tools/README.txt" in names
