"""Run a test installer under continuous chat traffic. No client retries.

    python tools/check_continuity.py --port 8000 -- bash dist/install.sh --cpu

Use only on a test instance. --ci-proxy alternates local calls with the test
site at https://llm.localhost, using its disposable password and local certificate.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import ssl
import subprocess
import time


def completion(response, streaming):
    if response.status != 200:
        raise ValueError(f"HTTP {response.status}")
    text, finish, done, first = "", None, False, None
    if streaming:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                done = True
                continue
            event = json.loads(data)
            if event.get("error") or done:
                raise ValueError("stream error or data after end")
            for choice in event.get("choices", []):
                text += choice.get("delta", {}).get("content") or ""
                finish = choice.get("finish_reason") or finish
                if text and first is None:
                    first = time.monotonic()
    else:
        event = json.load(response)
        if event.get("error"):
            raise ValueError("response contained an error")
        choice = event["choices"][0]
        text, finish, done = choice["message"]["content"], choice["finish_reason"], True
    if not done or finish not in ("stop", "length") or not (text or "").strip():
        raise ValueError("incomplete reply")
    return first


def test_proxy():
    # Only the disposable local CI site uses its own certificate authority.
    return http.client.HTTPSConnection("llm.localhost", 443, context=ssl._create_unverified_context(), timeout=60)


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
    proxy = cookie and number % 4 >= 2
    conn = test_proxy() if proxy else http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        headers = {"Content-Type": "application/json"}
        if proxy:
            headers["Cookie"] = cookie
        body = {"stream": streaming, "max_tokens": 12, "temperature": 0,
                "messages": [{"role": "user", "content": f"Story {number}. Once upon a time there was a little"}]}
        conn.request("POST", "/v1/chat/completions", json.dumps(body), headers)
        response = conn.getresponse()
        first = completion(response, streaming)
        request_id = response.getheader("X-Request-ID")
        if not request_id:
            raise ValueError("missing request ID")
        return request_id, time.monotonic() - submitted, first - submitted if first else 0
    finally:
        conn.close()


def run(command, port, cookie):
    attempts = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        def send():
            attempts.append(pool.submit(ask, len(attempts), port, cookie, time.monotonic()))

        send()
        attempts[0].result()
        installer = subprocess.Popen(command)
        while installer.poll() is None:
            if sum(not f.done() for f in attempts) < 8:
                send()
            time.sleep(0.25)
        for _ in range(4):
            send()
    ids, elapsed, ttft = set(), [], []
    for i, attempt in enumerate(attempts):
        try:
            request_id, duration, first = attempt.result()
            if request_id in ids:
                raise ValueError("duplicate response ID")
            ids.add(request_id)
            elapsed.append(duration)
            ttft.append(first)
        except Exception as exc:
            print(f"Request {i} failed ({exc})")
    print(f"{len(ids)}/{len(attempts)} complete, longest wait {max(elapsed):.2f}s, longest time to first token {max(ttft):.2f}s")
    return installer.returncode or int(len(ids) != len(attempts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ci-proxy", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--":
        parser.error("Put -- before the installer command")
    raise SystemExit(run(args.command[1:], args.port, login() if args.ci_proxy else None))
