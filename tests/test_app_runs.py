"""App protocol, concurrent edits, background replay, and scoped keys."""
import json
import time

from conftest import set_password
from llmserver.runs import Journal


def frames(response):
    return [json.loads(line[6:]) for line in response.raise_for_status().text.splitlines() if line.startswith("data: {")]


def test_app_transcript_and_revision(make_server):
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/one"
    data = {"messages": [{"role": "user", "text": "saved"}]}
    rev = s.client.put(url, json=data).raise_for_status().json()["revision"]
    before = s.get(url).json()
    assert before["revision"] == rev
    request = {"conversation_id": "one", "revision": rev, "stream": True}
    events = frames(s.post("/app/v1/chat/completions", json=request))
    assert all("choices" not in e for e in events)
    assert "".join(e.get("text", "") for e in events) == "You said: saved"
    assert s.client.put(url, json=before).is_success
    assert s.client.put(url, json=before).status_code == 409
    assert s.post("/app/v1/chat/completions", json=request).status_code == 409
    assert s.post("/v1/chat/completions", json=request).status_code == 422
    assert s.get("/api/chats/one").json() == {**data, "id": "one"}


def test_background_replay_owner_cancel_and_idempotency(make_server):
    s = make_server("--model", "echo", "--parallel", 1)
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1"})
    member = s.login("maria", "maria-pass-1")
    url = "/app/v1/runs"
    data = {"messages": [{"role": "user", "content": "hello world"}]}
    headers = {"Idempotency-Key": "one"}
    result = s.post(url, headers=headers, json=data)
    assert result.status_code == 202, result.text
    rid = result.json()["run_id"]
    assert s.post(url, headers=headers, json=data).json()["run_id"] == rid
    assert s.post(url, headers=headers, json={**data, "temperature": .3}).status_code == 409
    path = url + "/" + rid
    assert member.get(path).status_code == member.get(path + "/events").status_code == 404
    assert member.post(path + "/cancel").status_code == 404
    output = frames(s.get(path + "/events"))
    assert output[-1]["status"] == "completed"
    assert "".join(e.get("text", "") for e in output) == "You said: hello world"
    assert frames(s.get(path + "/events?after=2")) == output[2:]
    data["messages"][0]["content"] = "test " * 80
    run = member.post(url, json=data).raise_for_status().json()["run_id"]
    path = url + "/" + run
    deadline = time.monotonic() + 5
    while member.get(path).json()["status"] == "queued":
        assert time.monotonic() < deadline
        time.sleep(.05)
    assert member.post(path + "/cancel").json()["status"] == "cancelled"
    assert s.get("/health").json()["active"] == 0


def test_interrupted_runs_never_restart(tmp_path):
    path = tmp_path / "journal.db"
    log = Journal(path)
    rid, _ = log.create("me", "write", "sig")
    log.db.close()
    log = Journal(path)
    assert log.read("me", rid)["status"] == "interrupted"
    assert log.create("me", "write", "sig") == (rid, False)
    log.db.close()


def test_key_scopes_apply_to_remote_and_local(make_server):
    s = make_server("--model", "echo")
    assert s.post("/api/keys", json={"name": "bad", "scopes": ["wrong"]}).status_code == 400
    key = s.post("/api/keys", json={"name": "generation", "scopes": ["generation:create"]}).json()["key"]
    h = {"X-API-Key": key}
    for client in (s.client, s.remote()):
        assert client.get("/v1/models", headers=h).status_code == 403
        assert client.get("/api/chats", headers=h).status_code == 403
        assert client.get("/api/keys", headers=h).status_code == 403
        assert client.post("/api/generate", json={"prompt": "hi"}, headers=h).is_success
        data = {"messages": [{"role": "user", "content": "hi"}]}
        assert client.post("/v1/chat/completions", json=data, headers=h).is_success
        for feature in ("web_search", "office_tools", "server_tools", "knowledge_base"):
            assert client.post("/v1/chat/completions", json={**data, feature: True}, headers=h).status_code == 403


def test_explicit_peer_and_capability_limits(make_server):
    peer = make_server("--model", "echo", "--api-key", "peer-secret")
    primary = make_server("--model", "echo", env={
        "LLM_INFERENCE_URL": peer.url, "LLM_INFERENCE_MODEL": "echo", "LLM_INFERENCE_KEY": "peer-secret"})
    models = primary.get("/app/v1/models").json()["models"]
    assert [m["location"] for m in models] == ["local", "remote"]
    assert models[1]["tools"] is False
    assert primary.chat(model="remote/fallback").status_code == 404
    assert primary.chat(model="remote/echo", server_tools=True).status_code == 400
    assert primary.chat().json()["model"] == "echo"
    assert peer.get("/health").json()["served"] == 0
    reply = primary.chat("test", model="remote/echo").raise_for_status().json()
    assert reply["model"] == "remote/echo"
    assert reply["choices"][0]["message"]["content"] == "You said: test"
    assert peer.get("/health").json()["served"] == 1
    assert primary.get("/health").json()["served"] == 1
