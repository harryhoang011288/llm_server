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
    assert s.get(url, params={"known": rev}).json() == {"id": "one", "revision": rev}      # the page has it already
    assert s.get(url, params={"known": "older"}).json() == before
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
    assert member.get(path + "/events", headers={"Last-Event-ID": "1"}).status_code == 404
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


def test_eventsource_reconnect_and_cursor_validation(make_server):
    s = make_server("--model", "echo")
    request = {"messages": [{"role": "user", "content": "hello"}]}
    rid = s.post("/app/v1/runs", json=request).raise_for_status().json()["run_id"]
    path = f"/app/v1/runs/{rid}/events"
    response = s.get(path)
    events = frames(response)
    assert events[-1]["type"] == "run.completed"
    ids = [line[4:] for line in response.text.splitlines() if line.startswith("id: ")]
    assert ids == [str(e["sequence"]) for e in events]
    assert frames(s.get(path, headers={"Last-Event-ID": ids[0]})) == events[1:]
    # Automatic reconnect retains the original query. Neither cursor can rewind the other.
    assert frames(s.get(path + "?after=1", headers={"Last-Event-ID": ids[1]})) == events[2:]
    assert frames(s.get(path + "?after=2", headers={"Last-Event-ID": ids[0]})) == events[2:]
    for cursor in (ids[-1], str(2**53 - 1)):
        assert s.get(path, headers={"Last-Event-ID": cursor}).text == "data: [DONE]\n\n"
    for bad in ("-1", "abc", "1.5", str(2**53), "9" * 100):
        for result in (s.get(path, headers={"Last-Event-ID": bad}), s.get(path + "?after=" + bad)):
            assert result.status_code == 400 and result.json()["detail"], result.text
    assert s.get("/health").json()["served"] == 1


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


def wait_for_result(s, rid):
    deadline = time.monotonic() + 12
    while True:
        info = s.get("/app/v1/runs/" + rid).raise_for_status().json()
        if info["status"] not in ("queued", "running"):
            return info
        assert time.monotonic() < deadline
        time.sleep(.05)


def test_detached_turn_and_idempotent_concurrent_start(make_server):
    from concurrent.futures import ThreadPoolExecutor
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/c"
    data = {"message": "first question", "background": True}
    headers = {"Idempotency-Key": "detached"}
    with ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(s.post, url + "/runs", json=data, headers=headers) for _ in range(2)]
        first, again = [r.result().raise_for_status().json() for r in requests]
    rid = first["run_id"]
    assert again["run_id"] == rid
    assert wait_for_result(s, rid)["status"] == "completed"
    chat = s.get(url).json()
    assert chat["messages"][-1]["answer"] == "You said: first question"
    assert "backgroundRun" not in chat["messages"][-1]
    assert s.get(url + "/messages/" + rid).json() == chat["messages"][-1]
    assert s.post(url + "/runs", json=data, headers=headers).json()["run_id"] == rid
    assert s.get("/health").json()["served"] == 1
    assert s.post(url + "/runs", json=data).status_code == 409
    other = {"expected_revision": chat["revision"], "message": "second"}
    rid2 = s.post(url + "/runs", json=other).raise_for_status().json()["run_id"]
    assert wait_for_result(s, rid2)["status"] == "completed"
    assert [m["role"] for m in s.get(url).json()["messages"]] == ["user", "assistant"] * 2
    assert [r["run_id"] for r in s.get(url + "/runs").json()["runs"]] == [rid2, rid]


def test_existing_conversation_waiting_and_limited_answers(make_server):
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/pdf"
    revision = s.client.put(url, json={"messages": [{"role": "user", "text": "Summarize the attached PDF"}]}).json()["revision"]
    args = dict(conversation_id="pdf", revision=revision, task_plan=True, planning_mode="standard")
    rid = s.post("/app/v1/runs", json=args).raise_for_status().json()["run_id"]
    assert wait_for_result(s, rid)["status"] == "waiting_input"
    chat = s.get(url).json()
    assert chat["revision"] != revision and "attach" in chat["messages"][-1]["answer"]
    data = {"message": "write a story", "expected_revision": chat["revision"], "max_tokens": 1}
    rid = s.post(url + "/runs", json=data).json()["run_id"]
    assert wait_for_result(s, rid)["status"] == "incomplete"
    assert s.get(url).json()["messages"][-1]["finish"] == "length"
    path = "/app/v1/runs/" + rid + "/events"
    events = frames(s.get(path))
    assert events[-1]["type"] == "run.incomplete"
    assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
    assert all(e["version"] == 1 and e["run_id"] == rid and e["timestamp"] for e in events)
    assert frames(s.get(path + "?after=" + str(len(events)))) == []


def test_approve_pause_resume_and_conflict(make_server):
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/approval"
    rid = s.post(url + "/runs", json={"message": "work " * 20, "require_approval": True}).json()["run_id"]
    path = "/app/v1/runs/" + rid
    assert s.get(path).json()["status"] == "waiting_approval"
    assert s.get("/health").json()["served"] == 0
    headers = {"Idempotency-Key": "approve"}
    child = s.post(path + "/approve", headers=headers).raise_for_status().json()["run_id"]
    assert s.post(path + "/approve", headers=headers).json()["run_id"] == child
    assert s.post(path + "/approve").status_code == 409
    path = "/app/v1/runs/" + child
    current = s.get(url).json()
    assert s.client.put(url, json={**current, "messages": []}).status_code == 409
    assert s.get("/app/v1/runs?status=active").json()["runs"][0]["run_id"] == child
    assert s.post(path + "/pause").json()["status"] == "paused"
    retry = s.post(path + "/resume").raise_for_status().json()
    assert retry["parent_run_id"] == child
    assert wait_for_result(s, retry["run_id"])["status"] == "completed"
    assert len(s.get(url).json()["messages"]) == 2
    assert not s.get("/app/v1/runs?status=active").json()["runs"]


def test_deleted_conversation_and_attachment_ownership(make_server):
    s = make_server("--model", "echo")
    set_password(s, "admin-pass-1")
    s.post("/api/users", json={"username": "maria", "password": "maria-pass-1"})
    member = s.login("maria", "maria-pass-1")
    upload = s.post("/v1/files/extract", data={"keep": "true"}, files={"file": ("notes.txt", b"hello")}).json()
    url = "/app/v1/conversations/doc"
    data = {"message": "read " * 15, "attachment_ids": [upload["id"]]}
    assert member.post(url + "/runs", json=data).status_code == 404
    rid = s.post(url + "/runs", json=data).raise_for_status().json()["run_id"]
    assert member.get(url + "/runs").json()["runs"] == []
    assert member.post("/app/v1/runs/" + rid + "/retry").status_code == 404
    assert s.get(url).json()["messages"][0]["files"][0]["text"] == "hello"
    assert s.client.delete(url).is_success
    wait_for_result(s, rid)
    assert s.get(url).status_code == s.get(url + "/messages/" + rid).status_code == 404


def test_journal_restart_and_pruning_preserve_turns(tmp_path):
    import sqlite3
    from llmserver.accounts import Accounts
    from llmserver.app_events import event_frame
    accounts = Accounts(str(tmp_path / "accounts.db"))
    path = tmp_path / "runs.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, owner TEXT, created REAL, status TEXT, request_id TEXT,"
                   "signature TEXT, UNIQUE(owner, request_id))")
    db.close()
    log = Journal(path, accounts)
    owner = accounts.admin()["id"]
    rid, _ = log.create(owner, "once", "sig", {"conversation_id": "one"}, {"role": "user", "text": "hi"})
    frame = event_frame(rid, 1, {"type": "text.delta", "text": "partial"})
    log.append(rid, "running", [(rid, 1, json.dumps(frame))])
    log.db.close()
    log = Journal(path, accounts)
    try:
        assert log.read(owner, rid)["status"] == "interrupted"
        for i in range(33):
            job, _ = log.create(owner, str(i), "sig")
            log.append(job, "completed")
        assert not log.previous(owner, "once", "sig")
        reply = accounts.get_chat(owner, "one")["messages"][-1]
        assert reply["answer"] == "partial" and "backgroundRun" not in reply
        assert reply["status"] == "interrupted"
    finally:
        log.db.close()
        accounts.db.close()


def test_app_events_queued_and_foreground_contract(make_server):
    s = make_server("--model", "echo", "--parallel", 1)
    body = {"messages": [{"role": "user", "content": "long " * 15}]}
    rid = s.post("/app/v1/runs", json=body).json()["run_id"]
    path = "/app/v1/chat/completions"
    req = {"messages": [{"role": "user", "content": "hello"}]}
    chunks = frames(s.post(path, json={**req, "stream": True, "queue_updates": True}))
    assert chunks[0]["type"] == "run.queued" and chunks[0]["queue_position"] == 1
    assert [e["sequence"] for e in chunks] == list(range(1, len(chunks) + 1))
    assert len({e["run_id"] for e in chunks}) == 1
    assert all(e["version"] == 1 and e["type"] for e in chunks)
    assert wait_for_result(s, rid)["status"] == "completed"
    app = s.post(path, json=req).json()
    assert "choices" not in app and app["text"] == "You said: hello"
    assert "choices" in s.post("/v1/chat/completions", json=req).json()


def test_foreground_turn_and_declined_approval(make_server):
    s = make_server("--model", "echo")
    url = "/app/v1/conversations/instant"
    events = frames(s.post(url + "/runs", json={"message": "hello", "background": False}))
    assert events[-1]["status"] == "completed"
    chat = s.get(url).json()
    assert chat["messages"][-1]["answer"] == "You said: hello"
    run = s.post(url + "/runs", json={"message": "do this", "expected_revision": chat["revision"],
                                      "require_approval": True}).json()
    path = "/app/v1/runs/" + run["run_id"]
    assert s.post(path + "/cancel").json()["status"] == "cancelled"
    assert s.post(path + "/approve").status_code == 409
    assert s.get(url).json()["messages"][-1]["status"] == "cancelled"
    assert s.get("/health").json()["served"] == 1


def test_retry_requires_safe_tool_checkpoint(make_server):
    s = make_server("--model", "echo")
    run = s.post("/app/v1/runs", json={"messages": [{"role": "user", "content": "say hello"}],
                                       "max_tokens": 1, "server_tools": True}).json()
    rid = run["run_id"]
    assert wait_for_result(s, rid)["status"] == "incomplete"
    assert s.post("/app/v1/runs/" + rid + "/retry").status_code == 409
    assert s.get("/health").json()["served"] == 1
