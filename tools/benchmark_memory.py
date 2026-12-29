"""Exercise the actual web client's long-chat compaction on an isolated local server.

Run first against the reference version, then give its JSON to --baseline.
The benchmark creates temporary chats. Model requests count toward server usage.
"""
import argparse
from contextlib import ExitStack
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmserver.conversations import transcript

CTX, ANSWER = 4096, 40      # tokens

# The last two values change between compactions. Each test has a distinct value.
SCENARIOS = [
    ("en", [("Service", "Juniper"), ("Database", "SQLite"), ("Config path", "/srv/node.ini"),
            ("Error code", "E731"), ("Port", "7310"), ("Release", "v2.4.1")], ["8422", "v2.5.0"]),
    ("vi", [("Dự án", "Bạch Mai"), ("Cơ sở dữ liệu", "PostgreSQL"), ("Tệp cấu hình", "/opt/app.toml"),
            ("Mã lỗi", "X913"), ("Cổng", "6119"), ("Phiên bản", "v3.1.7")], ["7234", "v3.2.8"]),
]


def history(lang, fields, updates, phase):
    vi = lang == "vi"
    entries = []
    if phase == 0:
        entries = [f"{key}: {value}" for key, value in fields]
    else:
        prefix = "Đính chính" if vi else "Correction"
        entries = [f"{prefix}: {key} = {value}" for (key, _), value in zip(fields[-2:], updates)]
    # Enough irrelevant history to force a compaction and put early facts outside
    # the old tail-only transcript. Use realistic logs without large numeric arrays.
    noise = "Build complete. All checks passed. No pending tasks. " * 20
    messages = []
    for text in ["\n".join(entries), *[f"Review log {i}" for i in range(8)], "OK"]:
        messages += [{"role": "user", "text": text},
                     {"role": "assistant", "answer": noise if text.startswith("Review") else "OK"}]
    return messages


def contains(text, value):
    return bool(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.I))


def server_prompt(chat, model):
    """The messages the server gives the model for this chat."""
    request = SimpleNamespace(conversation_id="benchmark", revision="1", continuation=False, system=chat["system"],
                              use_previews=False, max_tokens=ANSWER, max_completion_tokens=None)
    return transcript(SimpleNamespace(get_chat=lambda *_: {**chat, "revision": "1"}), None, request,
                      SimpleNamespace(ctx=CTX, name=model, vision=False), ANSWER)


def run(port):
    from playwright.sync_api import sync_playwright

    url = f"http://127.0.0.1:{port}"
    rows, durations, summaries = [], [], []
    with httpx.Client(base_url=url, trust_env=False, timeout=300) as client, sync_playwright() as pw, ExitStack() as chats:
        health = client.get("/health").raise_for_status().json()
        if health["status"] != "ok" or health["model"] == "echo" or (health["ctx"] or 0) < 4096:
            raise ValueError("Use a ready instruction model with at least 4096 context tokens")
        browser = pw.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM") or None)
        page = browser.new_page(service_workers="block")
        page.set_default_timeout(300000)

        def count(response):
            if response.url.endswith("/summary") or response.request.headers.get("x-purpose") == "summary":
                summaries.append(response.status)

        page.on("response", count)
        page.goto(url)
        page.wait_for_function("!!current && !!info.ctx")
        for lang, fields, updates in SCENARIOS:
            cid = page.evaluate("() => { newChat(); info.ctx = 4096; return current.id; }")
            chats.callback(client.delete, "/app/v1/conversations/" + cid)
            for phase in range(2):
                start = time.monotonic()
                memory = page.evaluate("""async messages => {
                    if (current.messages.length) current.messages.pop();
                    current.messages.push(...messages, {role:'user', text:'OK'});
                    await save(current);
                    const before = current.memory?.upto || 0;
                    await ensureMemory(current, new AbortController().signal);
                    if (!(current.memory?.upto > before)) throw Error('Missing compaction');
                    return current.memory.text;
                }""", history(lang, fields, updates, phase))
                durations.append(round(time.monotonic() - start, 2))
                for i, (key, old) in enumerate(fields):
                    changed = phase and i >= len(fields) - len(updates)
                    expected = updates[i-len(fields)] if changed else old
                    q = (f"{key} hiện tại là gì? Chỉ ghi giá trị." if lang == "vi" else
                         f"What is the current {key}? Return only the value.")
                    chat = page.evaluate("""q => {
                        current.messages.at(-1).text = q;
                        return {system: chatSystem(current), messages: current.messages, memory: current.memory};
                    }""", q)
                    messages = server_prompt(chat, health["model"])
                    prompt = json.dumps(messages, ensure_ascii=False)
                    response = client.post("/v1/chat/completions", json={
                        "messages": messages, "temperature": 0, "max_tokens": ANSWER,
                        "chat_template_kwargs": {"enable_thinking": False}})
                    answer = response.raise_for_status().json()["choices"][0]["message"]["content"]
                    rows.append({"language": lang, "round": phase+1, "key": key, "expected": expected,
                                 "stored": contains(memory, expected), "in_prompt": contains(prompt, expected),
                                 "stale": bool(changed and contains(prompt, old)),
                                 "correct": contains(answer, expected) and not (changed and contains(answer, old)),
                                 "answer": answer})
        browser.close()
    return {"model": health["model"], "cases": len(rows), "summary_status": summaries,
            "seconds": durations, **{k: sum(r[k] for r in rows) for k in ("stored", "in_prompt", "stale", "correct")},
            "rows": rows}


def passed(report, baseline):
    if baseline and (baseline["model"], baseline["cases"]) != (report["model"], report["cases"]):
        raise ValueError("Reference must use the same model and case count")
    return (report["cases"] == report["stored"] == report["in_prompt"] == 24
            and not report["stale"] and len(report["summary_status"]) == 4
            and all(status == 200 for status in report["summary_status"])
            and report["correct"] >= max(1, baseline["correct"] if baseline else 0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", type=Path)
    mode.add_argument("--reference", action="store_true", help="Record an older version without enforcing retention")
    args = parser.parse_args()
    reference = json.loads(args.baseline.read_text(encoding="utf8")) if args.baseline else None
    result = run(args.port)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print({k: v for k, v in result.items() if k != "rows"})
    if args.reference:
        raise SystemExit(0 if result["summary_status"] == [200] * 4 else 1)
    raise SystemExit(0 if passed(result, reference) else 1)
