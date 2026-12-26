"""Run a test installer under continuous chat traffic. No client retries.

    python tools/check_continuity.py --port 8000 -- bash dist/install.sh --cpu

Use only on a test instance. --ci-proxy alternates local calls with the test
site at https://llm.localhost, using its disposable password and local certificate.
"""
import argparse
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import http.client
import json
import os
import ssl
import subprocess
import time


class FailedReply(ValueError):
    """A known failure after receiving an HTTP response."""


def failure(error, fallback):
    if isinstance(error, dict):
        if error.get("code") in ("queue_full", "queue_timeout"):
            return error["code"]
        message = str(error.get("message", ""))
        if "first token" in message or "next token" in message:
            return "engine_timeout"
    return fallback


def completion(response, streaming):
    if response.status != 200:
        try:
            error = json.load(response).get("error")
        except (ValueError, AttributeError):
            error = None
        raise FailedReply(failure(error, f"http_{response.status}"))
    text, finish, done, first = "", None, False, None
    if streaming:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if done:
                raise FailedReply("stream_interrupted")
            if data == b"[DONE]":
                done = True
                continue
            event = json.loads(data)
            if "error" in event:
                raise FailedReply(failure(event.get("error"), "stream_interrupted"))
            for choice in event.get("choices", []):
                text += choice.get("delta", {}).get("content") or ""
                finish = choice.get("finish_reason") or finish
                if text and first is None:
                    first = time.monotonic()
    else:
        event = json.load(response)
        if "error" in event:
            raise FailedReply(failure(event["error"], "response_error"))
        choice = event["choices"][0]
        text, finish, done = choice["message"]["content"], choice["finish_reason"], True
    if not done or finish not in ("stop", "length") or not (text or "").strip():
        raise ValueError("incomplete reply")
    return first


def test_proxy(timeout=60):
    # Only the disposable local CI site uses its own certificate authority.
    return http.client.HTTPSConnection("llm.localhost", 443, context=ssl._create_unverified_context(), timeout=timeout)


def login():
    conn = test_proxy()
    try:
        body = json.dumps({"username": "admin", "password": os.environ["TEST_PASSWORD"]})
        conn.request("POST", "/login", body, {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200 or not r.getheader("Set-Cookie"):
            raise ValueError("Test login failed")
        return r.getheader("Set-Cookie").split(";", 1)[0]
    finally:
        conn.close()


def ask(number, port, cookie, submitted):
    streaming = number % 2 == 0
    proxy = bool(cookie and number % 4 >= 2)
    wait = time.monotonic() - submitted
    remaining = 60 - wait
    row = dict(number=number, stream=streaming, proxy=proxy, local_seconds=wait, attempts=0)
    if remaining <= 0:
        return dict(row, outcome="client_timeout", seconds=wait)
    conn = test_proxy(remaining) if proxy else http.client.HTTPConnection("127.0.0.1", port, timeout=remaining)
    try:
        headers = {"Content-Type": "application/json", "X-Request-Timeout-Ms": str(max(1, int(remaining * 1000)))}
        if proxy:
            headers["Cookie"] = cookie
        body = {"stream": streaming, "max_tokens": 12, "temperature": 0,
                "messages": [{"role": "user", "content": f"Story {number}. Once upon a time there was a little"}]}
        row["attempts"] = 1
        conn.request("POST", "/v1/chat/completions", json.dumps(body), headers)
        response = conn.getresponse()
        row.update(status=response.status, request_id=response.getheader("X-Request-ID"))
        first = completion(response, streaming)
        row.update(outcome="complete" if row["request_id"] else "missing_id",
                   first_seconds=first - submitted if first else None)
    except TimeoutError:
        row["outcome"] = "client_timeout"
    except FailedReply as exc:
        row["outcome"] = str(exc)
    except (ValueError, KeyError, TypeError, IndexError, http.client.HTTPException, OSError) as exc:
        row.update(outcome="stream_interrupted" if streaming else "incomplete", error=type(exc).__name__)
    finally:
        conn.close()
    row["seconds"] = time.monotonic() - submitted
    if row["seconds"] > 60 and row["outcome"] == "complete":
        row["outcome"] = "client_timeout"
    return row


def run(command, port, cookie, max_in_flight=8, report=None):
    attempts = []
    with ThreadPoolExecutor(max_workers=max_in_flight) as pool:
        def send():
            number = len(attempts)
            if sum(not f.done() for f in attempts) >= max_in_flight + 64:
                # Preserve the offered schedule and account for every local refusal.
                full = Future()
                full.set_result(dict(number=number, attempts=0, outcome="local_queue_full", seconds=0))
                attempts.append(full)
            else:
                attempts.append(pool.submit(ask, number, port, cookie, time.monotonic()))

        send()
        code = 1
        if attempts[0].result()["outcome"] == "complete":
            installer = subprocess.Popen(command)
            while installer.poll() is None:
                send()
                time.sleep(0.25)
            code = installer.returncode
            for _ in range(4):
                send()
    ids = set()
    rows = [attempt.result() for attempt in attempts]
    for row in rows:
        request_id = row.get("request_id")
        if request_id:
            if request_id in ids:
                row["outcome"] = "duplicate_id"
            ids.add(request_id)
        if row["outcome"] != "complete":
            print(f"Request {row['number']} failed ({row['outcome']})")
    counts = Counter(r["outcome"] for r in rows)
    longest = max(r["seconds"] for r in rows)
    first = max(r.get("first_seconds") or 0 for r in rows)
    print(f"{counts['complete']}/{len(rows)} complete, longest wait {longest:.2f}s, longest time to first token {first:.2f}s")
    if report:
        Path(report).write_text(json.dumps(dict(counts=counts, requests=rows), indent=2), encoding="utf-8")
    return code or int(counts["complete"] != len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ci-proxy", action="store_true")
    parser.add_argument("--report", type=Path, help="Write per-request outcomes and timings as JSON")
    limits = parser.add_mutually_exclusive_group()
    limits.add_argument("--max-in-flight", type=int, default=8)
    # At four submissions per second a 60-second budget holds at most 240 plus the final four.
    limits.add_argument("--uncapped", dest="max_in_flight", action="store_const", const=256,
                        help="Offer the full schedule with a 256-thread safety ceiling")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--":
        parser.error("Put -- before the installer command")
    if not 1 <= args.max_in_flight <= 256:
        parser.error("Use 1–256 simultaneous calls")
    raise SystemExit(run(args.command[1:], args.port, login() if args.ci_proxy else None, args.max_in_flight, args.report))
