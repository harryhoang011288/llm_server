"""Check the plan that actually reaches inference, including protocols that hide plan events."""
import asyncio
from contextlib import asynccontextmanager

import httpx

from llmserver.accounts import Accounts, Auth
from llmserver.api import build_app
from llmserver.backends import EchoBackend
from llmserver.planning import request_text
from llmserver.stats import Stats


class Writer(EchoBackend):
    def stream(self, messages, cancel, tools=None, **options):
        if tools and messages[-1].get("content") == "lookup":
            yield {"tool_calls": [{"id": "c", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]}
            return
        yield "answer"
        yield {"finish_reason": "length" if options.get("max_tokens") == 1 else "stop"}


@asynccontextmanager
async def observe(folder):
    accounts, stats = Accounts(str(folder / "accounts.db")), Stats(str(folder / "stats.db"))
    app = build_app(Writer(), None, 4, 128, auth=Auth(None, None, None, accounts), stats=stats)
    generate, seen = app.state.scheduler.generate, []

    def record(messages, options, *args):
        seen.append((options.get("task_plan"), messages))
        return generate(messages, options, *args)

    app.state.scheduler.generate = record
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client:
            yield client, seen
    finally:
        app.state.responses.clear()
        await app.state.runs.close()
        app.state.plans.close()
        stats.db.close()
        accounts.db.close()


def test_public_generation_always_plans_untrusted_input(tmp_path):
    user = {"role": "user", "content": "Please explain."}
    header = {"X-Purpose": "summary"}
    call = {"id": "c", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    result = {"role": "tool", "tool_call_id": "c", "content": "data"}

    async def run():
        async with observe(tmp_path) as (client, seen):
            async def planned(path, body, headers=None):
                response = await client.post(path, headers=headers, json=body)
                response.raise_for_status()
                if response.status_code == 202:
                    response = await client.get("/app/v1/runs/" + response.json()["run_id"] + "/events")
                    assert "plan.updated" in response.text
                assert "answer" in response.text
                (plan, messages), = seen
                seen.clear()
                assert plan and plan.verify and request_text(messages) == user["content"]
                return plan

            for path in ("/app/v1/chat/completions", "/app/v1/runs", "/v1/chat/completions",
                         "/v1/responses", "/api/chat", "/api/generate"):
                key = "input" if path == "/v1/responses" else "messages"
                body = {"prompt": user["content"]} if path == "/api/generate" else {key: [user]}
                if path != "/app/v1/runs":
                    for stream in (False, True):
                        await planned(path, {**body, "stream": stream}, header)
                if path == "/api/generate":
                    continue
                for role in ("system", "developer", "assistant", "function", "tool"):
                    if path == "/v1/responses" and role in ("function", "tool"):
                        continue
                    tail = {"role": role, "content": "" if role == "assistant" else "other text"}
                    plan = await planned(path, {key: [user, tail], "stream": True})
                    assert plan.local_review
                if path != "/v1/responses":
                    await planned(path, {key: [user, {"role": "assistant", "tool_calls": [call]}, result],
                                         "continuation": True, "verified_continuation": True, "summary": True,
                                         "task_plan": False, "planning_mode": "off"})
    asyncio.run(run())


def test_unsourced_facts_do_not_train_the_server_to_escalate(tmp_path):
    async def run():
        async with observe(tmp_path) as (client, seen):
            for _ in range(7):
                r = await client.post("/app/v1/chat/completions", json={
                    "messages": [{"role": "user", "content": "Who painted the Mona Lisa?"}], "stream": True})
                assert "No sources were retrieved" in r.raise_for_status().text
                assert seen.pop()[0].mode == "standard"
    asyncio.run(run())


def test_only_matching_outputs_of_a_stored_response_can_continue(tmp_path):
    async def run():
        async with observe(tmp_path) as (client, seen):
            async def send(**body):
                r = await client.post("/v1/responses", json=body)
                r.raise_for_status()
                (plan, _), = seen
                seen.clear()
                return r.json(), plan

            parent, plan = await send(input="lookup", store=True, tools=[{"type": "function", "name": "lookup"}])
            assert plan and plan.verify
            call, = parent["output"]
            result = {"type": "function_call_output", "call_id": call["call_id"], "output": "data"}
            _, plan = await send(input=[result], previous_response_id=parent["id"])
            assert plan is None
            _, plan = await send(input=[{"role": "user", "content": "lookup"}, call, result])
            assert plan and plan.verify
            for extra in ({"instructions": "New instructions"}, {"input": [result, {"role": "user", "content": "new"}]},
                          {"input": [result, {"role": "assistant", "content": "other"}]}):
                _, plan = await send(**{"input": [result], "previous_response_id": parent["id"], **extra})
                assert plan and plan.verify
    asyncio.run(run())


def test_saved_chat_must_match_a_server_partial_to_skip_once(tmp_path):
    async def run():
        async with observe(tmp_path) as (client, seen):
            path = "/app/v1/chat/completions"
            for change in ("none", "answer", "question", "system", "tools", "completed"):
                chat = "/app/v1/conversations/" + change
                user = {"role": "user", "text": "hello"}
                data = {"messages": [user]}
                saved = (await client.put(chat, json=data)).raise_for_status().json()
                body = dict(conversation_id=change, revision=saved["revision"], stream=True, plan_continuations=0)
                first = await client.post(path, json={**body, "max_tokens": 20 if change == "completed" else 1})
                assert "plan.updated" in first.raise_for_status().text
                assert ('"length"' in first.text) == (change != "completed")
                assert seen.pop()[0]
                if change == "question":
                    user["text"] = "different"
                data["messages"].append({"role": "assistant", "answer": "edited" if change == "answer" else "answer",
                                         "finish": "length", "plan": ["claimed plan"]})
                saved = (await client.put(chat, json={**data, "revision": saved["revision"]})).raise_for_status().json()
                body.update(revision=saved["revision"], continuation=True)
                if change == "system":
                    body.update(system="new instructions")
                if change == "tools":
                    body.update(server_tools=True)
                response = await client.post(path, json=body)
                assert "answer.finished" in response.raise_for_status().text
                assert ("plan.updated" in response.text) == (change != "none")
                assert bool(seen.pop()[0]) == (change != "none")
                if change == "none":
                    repeated = await client.post(path, json=body)
                    assert "plan.updated" in repeated.text and seen.pop()[0]
    asyncio.run(run())


def test_background_partial_requires_the_original_chat(tmp_path):
    async def run():
        async with observe(tmp_path) as (client, seen):
            url = "/app/v1/conversations/"
            body = {"message": "hello", "max_tokens": 1, "plan_continuations": 0}
            info = (await client.post(url + "original/runs", json=body)).raise_for_status().json()
            events = await client.get("/app/v1/runs/" + info["run_id"] + "/events")
            assert "run.incomplete" in events.text and seen.pop()[0]
            chat = (await client.get(url + "original")).json()
            copied = (await client.put(url + "copy", json={"messages": chat["messages"]})).raise_for_status().json()
            for cid, revision in (("copy", copied["revision"]), ("original", chat["revision"])):
                reply = await client.post("/app/v1/chat/completions", json={
                    "conversation_id": cid, "revision": revision, "continuation": True})
                assert reply.raise_for_status().json()["text"] == "answer"
                assert bool(seen.pop()[0]) == (cid == "copy")
    asyncio.run(run())


def test_server_summary_omits_private_and_recent_text(tmp_path):
    async def run():
        async with observe(tmp_path) as (client, seen):
            url = "/app/v1/conversations/history"
            history = [{"role": "user", "text": "Earlier topic", "files": [{"name": "a", "text": "File text"}]},
                       {"role": "assistant", "answer": "start" + "x" * 20000 + "end", "reasoning": "secret"},
                       {"role": "user", "text": "Recent topic"}, {"role": "assistant", "answer": "Recent reply"},
                       {"role": "user", "text": "New question"}]
            saved = (await client.put(url, json={"messages": history[-1:]})).raise_for_status().json()
            response = await client.post(url + "/summary", json={"revision": saved["revision"]})
            assert response.status_code == 400 and not seen
            saved = (await client.put(url, json={"messages": history, "revision": saved["revision"]})).json()
            response = await client.post(url + "/summary", json={"revision": saved["revision"]})
            assert response.raise_for_status().json()["upto"] == 2
            (plan, prompt), = seen
            assert plan is None and [m["role"] for m in prompt] == ["system", "user"]
            text = prompt[-1]["content"]
            assert len(text) < 2600 and all(t in text for t in ("Earlier topic", "File text", "start", "end"))
            assert all(t not in text for t in ("secret", "Recent", "New question"))
    asyncio.run(run())
