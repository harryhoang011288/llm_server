"""Exercise isolated real HTTP gateways with up to 50 concurrent members.

Run from a source checkout with development dependencies installed. All data
is synthetic. The launcher creates a fresh directory and never targets a live
gateway. The selected engine consumes compute for the duration of the run.
"""
import argparse
import io
import json
import math
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx

ROOT = Path(__file__).resolve().parents[1]
MIX = ("chat", "calculator", "chat", "knowledge", "chat", "office", "chat", "calculator",
       "summary", "chat", "knowledge", "chat", "calculator", "chat", "office", "chat",
       "calculator", "chat", "knowledge", "chat")


def percentile(values, pct=95):
    if not values:
        return None
    return round(sorted(values)[math.ceil(len(values) * pct / 100) - 1], 2)


def fixtures(server, count, chat_only=False):
    from docx import Document
    from llmserver.accounts import Accounts

    # Only create accounts in this launcher's new temporary database.
    accounts = Accounts(str(server.dir / "accounts.db"))
    try:
        with accounts.db as db:
            accounts.create("fixture", secrets.token_urlsafe(32))
            db.executemany("""INSERT INTO users(id,username,role,pw_hash,created,limits)
                SELECT ?,?,'member',pw_hash,created,limits FROM users WHERE username='fixture'""",
                           [(f"u{i}", f"member{i}") for i in range(998)])
            if db.execute("SELECT count(*) FROM users").fetchone()[0] != 1000:
                raise RuntimeError("Expected fresh account storage")
    finally:
        accounts.db.close()
    keys = [server.post("/api/keys", json={"name": f"load{i}", "user": f"u{i}"}).raise_for_status().json()["key"]
            for i in range(count)]
    if chat_only:
        return keys, None
    server.post("/api/kb/collections", json={"name": "peak"}).raise_for_status()
    server.post("/api/kb/upload", data={"collection": "peak"},
                files={"files": ("notes.txt", b"The Cedar delivery reference is CT73921.")}).raise_for_status()
    for _ in range(100):
        if server.post("/v1/kb/search", json={"query": "CT73921"}).raise_for_status().json()["results"]:
            break
        time.sleep(.1)
    else:
        raise RuntimeError("Test document was not indexed")
    doc = Document()
    doc.add_paragraph("Order reference AB4598")
    buf = io.BytesIO()
    doc.save(buf)
    return keys, buf.getvalue()


class Overloaded(Exception):
    """An explicit queue refusal from the gateway."""


def request(client, headers, kind, index, doc, row, turn=0):
    if kind == "knowledge":
        r = client.post("/v1/kb/search", json={"query": "CT73921"}, headers=headers).raise_for_status()
        return bool(r.json()["results"]), None
    if kind == "office":
        for attempt in range(5):
            r = client.post("/v1/files/extract", files={"file": ("test.docx", doc)}, headers=headers)
            if r.status_code != 503 or attempt == 4:
                r.raise_for_status()
                break
            row["retries"] = attempt + 1
            time.sleep(.25 * 2 ** attempt)
        return "AB4598" in r.json()["text"], None

    body = dict(temperature=0, chat_template_kwargs={"enable_thinking": False}, max_tokens=64, stream=True)
    if kind == "plain":
        path = "/v1/chat/completions"
        body.update(messages=[dict(role="user", content="Once upon a time, a little boy")], max_tokens=16)
    elif kind == "chat":
        path = f"/app/v1/conversations/peak-{index}/runs"
        expected = str(1000 + index + 1000 * turn)
        body.update(background=False, message=f"Reply with just the number {expected}.")
        if turn:
            chat = client.get(path.removesuffix("/runs"), headers=headers)
            if chat.status_code != 404:
                saved = chat.raise_for_status().json()
                body["expected_revision"] = saved["revision"]
                row["history"] = len(saved["messages"])
    else:
        path = "/v1/chat/completions"
        if kind == "summary":
            headers = {**headers, "X-Purpose": "summary"}
            prompt = "The field team measured soil moisture at dawn. " * 64 + "Summarize in one sentence."
            expected = "moisture"
        else:
            prompt = f"Use the calculator tool for {1234 + index} * 5678. Return only the integer."
            expected = str((1234 + index) * 5678)
            body.update(server_tools=["calculator"], max_tokens=160)
        body["messages"] = [dict(role="user", content=prompt)]
    parts, first, tool, done, terminal = [], None, False, False, False
    with client.stream("POST", path, headers=headers, json=body) as response:
        if response.status_code == 503 and "Server busy" in response.read().decode():
            raise Overloaded
        response.raise_for_status()
        for line in response.iter_lines():
            if line == "data: [DONE]":
                done = True
                break
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            if "error" in event or event.get("type") in ("run.failed", "run.interrupted", "run.cancelled"):
                if "Server busy, try again shortly" in str(event.get("error")):
                    raise Overloaded
                raise ValueError("stream failure")
            if event.get("type") == "run.completed":
                terminal = True
            search = event.get("search") or {}
            if search.get("tool") == "calculator" and search.get("status") == "done":
                tool = True
            text = event.get("text") if event.get("type") == "text.delta" else None
            for choice in event.get("choices", []):
                text = choice.get("delta", {}).get("content") or text
                if kind == "plain" and choice.get("finish_reason") in ("stop", "length"):
                    terminal = True
            if text:
                first = first or time.perf_counter()
                parts.append(text)
    if not done or not first or (kind in ("plain", "chat") and not terminal):
        raise ValueError("incomplete stream")
    if kind == "plain":
        row["answer"] = "".join(parts)
        return bool(row["answer"].strip()), first
    return expected in "".join(parts).lower().replace(",", "") and (kind != "calculator" or tool), first


def stage(client, keys, doc, users, spread, offset, turn=0):
    barrier = threading.Barrier(users + 1, timeout=30)
    active = peak = 0
    lock = threading.Lock()

    def worker(i):
        nonlocal active, peak
        kind = "plain" if doc is None else MIX[(offset + i + turn) % len(MIX)]
        barrier.wait()
        if spread:
            time.sleep(spread * i / users)
        with lock:
            active += 1
            peak = max(peak, active)
        start = time.perf_counter()
        row = dict(kind=kind, user=offset + i)
        try:
            ok, first = request(client, {"X-API-Key": keys[offset + i]}, kind, offset + i, doc, row, turn)
            row.update(correct=ok, first_ms=round(1000 * (first - start), 2) if first else None)
        except Overloaded:
            row["error"] = "queue_full"
        except httpx.HTTPStatusError as e:
            row["error"] = str(e.response.status_code)
        except (httpx.HTTPError, ValueError) as e:
            row["error"] = type(e).__name__
        finally:
            with lock:
                active -= 1
        row["ms"] = round(1000 * (time.perf_counter() - start), 2)
        return row

    with ThreadPoolExecutor(users) as pool:
        futures = [pool.submit(worker, i) for i in range(users)]
        start = time.perf_counter()
        barrier.wait()
        cases = [f.result() for f in futures]
        elapsed = time.perf_counter() - start
    completed = [c for c in cases if "error" not in c]
    durations = [c["ms"] for c in completed]
    first = [c["first_ms"] for c in completed if c["first_ms"]]
    return dict(users=users, peak=peak, spread=spread, completed=len(completed),
                correct=sum(c["correct"] for c in completed), errors=users - len(completed),
                rps=round(len(completed) / elapsed, 3), p95_ms=percentile(durations), p99_ms=percentile(durations, 99),
                first_p95_ms=percentile(first), first_p99_ms=percentile(first, 99), cases=cases)


def drained(monitor):
    return not (any(monitor[k] for k in ("active", "waiting", "returning", "inference_occupied", "parked"))
                or any(monitor["storage"].values())
                or any(w["active"] or w.get("waiting") for w in monitor["workers"].values()))


def soak(server, client, keys, doc, args):
    """Rotate ten cohorts through the same saved conversations and record each wave."""
    users = args.users[0]
    started = time.monotonic()
    wave = 0
    with args.output.open("x", encoding="utf-8") as output:
        while time.monotonic() - started < args.soak_minutes * 60:
            turn, cohort = divmod(wave, 10)
            result = stage(client, keys, doc, users, args.spread, cohort * users, turn)
            deadline = time.monotonic() + 10
            while True:
                monitor = server.get("/api/monitor").raise_for_status().json()
                if drained(monitor) or time.monotonic() >= deadline:
                    break
                time.sleep(.1)
            wave += 1
            elapsed = round(time.monotonic() - started, 2)
            result.update(wave=wave, elapsed=elapsed, monitor=monitor,
                          wal_bytes=sum(p.stat().st_size for p in server.dir.rglob("*-wal") if p.is_file()))
            print(json.dumps(result, separators=(",", ":")), file=output, flush=True)
            print(wave, elapsed, result["correct"], result["p95_ms"], flush=True)
            if (result["correct"] != users or not drained(monitor)
                    or monitor["engine_restarts"] or monitor["embedding_restarts"]
                    or any(row["errors_total"] for row in monitor["database"].values())):
                raise RuntimeError(f"Wave {wave} failed. See {args.output}")


def engine_options(args):
    options = ["--parallel", args.parallel, "--ctx", args.ctx]
    if args.queue is not None:
        options.extend(["--max-queue", args.queue])
    if getattr(args, "cpu", False):
        options.extend(["--device", "cpu"])
    if getattr(args, "threads", None) is not None:
        if args.threads < 1:
            raise ValueError("Use at least one CPU thread")
        options.extend(["--threads", args.threads])
    if args.batch_size is not None or args.ubatch_size is not None:
        if not (args.batch_size and args.ubatch_size and 1 <= args.ubatch_size <= args.batch_size <= args.ctx):
            raise ValueError("Require 1 <= ubatch-size <= batch-size <= ctx")
        options.extend(["--batch-size", args.batch_size, "--ubatch-size", args.ubatch_size])
    return options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--llama-server", required=True)
    parser.add_argument("--expect-overload", action="store_true",
                        help="Require explicit queue refusals and validate every accepted request")
    parser.add_argument("--chat-only", action="store_true",
                        help="Use fixed short prompts, record answers and check stream integrity only")
    parser.add_argument("--cpu", action="store_true", help="Disable GPU offload")
    parser.add_argument("--threads", type=int, help="Pin the engine CPU thread count")
    parser.add_argument("--queue", type=int, help="Override the server’s waiting limit")
    parser.add_argument("--parallel", type=int, choices=(1, 2, 3, 4, 6, 8), default=2)
    parser.add_argument("--ctx", type=int, default=16384)
    parser.add_argument("--batch-size", type=int, help="llama.cpp logical batch tokens, paired with --ubatch-size")
    parser.add_argument("--ubatch-size", type=int, help="llama.cpp physical batch tokens")
    parser.add_argument("--users", type=int, nargs="+", default=[5, 10, 20, 30, 50])
    parser.add_argument("--spread", type=float, default=10)
    parser.add_argument("--soak-minutes", type=int, default=0,
                        help="Repeat one group size for 1-60 minutes, saving one JSON line per wave")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 2048 <= args.ctx <= 131072:
        parser.error("Use a context of 2048–131072 tokens")
    try:
        options = engine_options(args)
    except ValueError as exc:
        parser.error(str(exc))
    if not all(1 <= n <= 50 for n in args.users) or (args.queue is not None and args.queue < 0) or not 0 <= args.spread <= 120:
        parser.error("Use 1–50 members, a nonnegative queue and 0–120 seconds of arrival spread")
    if args.soak_minutes and (not 1 <= args.soak_minutes <= 60 or len(args.users) != 1
                              or args.expect_overload or args.output.exists()):
        parser.error("Soak requires 1-60 minutes, a single --users count, no overload and a new output file")
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from conftest import Server

    results = []
    with tempfile.TemporaryDirectory() as tmp:
        server = Server(Path(tmp), ("--host", "127.0.0.1", "--model", args.model, "--llama-server", args.llama_server,
                                    *options))
        try:
            h = server.get("/health").raise_for_status().json()
            if (h["parallel"] != args.parallel or h["ctx"] != args.ctx
                    or args.queue is not None and h["max_queue"] != args.queue
                    or args.batch_size and (h["batch_size"], h["ubatch_size"]) != (args.batch_size, args.ubatch_size)):
                raise RuntimeError("Gateway capacity differs from requested profile")
            count = sum(args.users) * (2 if args.spread else 1)
            if args.soak_minutes:
                count = 10 * args.users[0]
            if count > 997:
                parser.error("Use at most 997 total requests")
            keys, doc = fixtures(server, count + 1, args.chat_only)
            with httpx.Client(base_url=server.url, timeout=180, trust_env=False) as client:
                if not request(client, {"X-API-Key": keys[-1]}, "plain" if args.chat_only else "chat", 99999, doc, {})[0]:
                    raise RuntimeError("Warmup failed")
                offset = 0
                if args.soak_minutes:
                    soak(server, client, keys, doc, args)
                for n in ([] if args.soak_minutes else args.users):
                    for spread in ([args.spread, 0] if args.spread else [0]):
                        result = stage(client, keys, doc, n, spread, offset)
                        print({k: v for k, v in result.items() if k != "cases"}, flush=True)
                        result["queue"] = h["max_queue"]
                        result["profile"] = dict(parallel=args.parallel, ctx=args.ctx,
                                                 batch=h["batch_size"], ubatch=h["ubatch_size"])
                        result["monitor"] = server.get("/api/monitor").raise_for_status().json()
                        results.append(result)
                        args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")
                        offset += n
            with closing(sqlite3.connect(server.dir / "logs/runs.db")) as db:
                if db.execute("SELECT count(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0]:
                    raise RuntimeError("Orphaned runs")
        finally:
            server.stop()
    refused = sum(c.get("error") == "queue_full" for r in results for c in r["cases"])
    return int(bool(refused) != args.expect_overload or refused != sum(r["errors"] for r in results)
               or any(not r["completed"] or r["correct"] != r["completed"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
