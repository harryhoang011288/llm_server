"""Measure a running local server with a fixed number of concurrent clients.

Example: python tools/benchmark.py embeddings --clients 8 --requests 80
The chat workload reuses a prefix to exercise prompt caching. Run on a test instance:
these calls consume resources and are recorded in usage statistics.
"""
import argparse
import asyncio
import json
import math
import time
import uuid
from collections import Counter
from pathlib import Path

import httpx


def percentiles(samples):
    ordered = sorted(samples)
    return {f"p{p}_ms": round(1000 * ordered[math.ceil(len(ordered) * p / 100) - 1], 2)
            for p in (50, 95) if ordered}


def memory_chat():
    return {"messages": [{"role": "user", "text": "The field team measured soil moisture at dawn. " * 64},
                         {"role": "assistant", "answer": "The measurement was soil moisture."},
                         {"role": "user", "text": "When?"}, {"role": "assistant", "answer": "At dawn."},
                         {"role": "user", "text": "What did we measure?"}]}


async def chat(client, index, start, workload="summary", memory=None):
    if memory:
        path, revision = memory
        response = await client.post(path + "/summary", json={"revision": revision})
        data = response.raise_for_status().json()
        if not data.get("text") or data["upto"] != 2:
            raise ValueError("no memory summary")
        return time.perf_counter() - start, (data.get("usage") or {}).get("completion_tokens")
    if workload == "count":
        prompt = f"Test case {index}. List the integers from 1 to 100, separated by commas. Start now."
        payload = {"messages": [{"role": "user", "content": prompt}], "stream": True,
                   "temperature": 0, "max_tokens": 24}
    else:
        prefix = "The field team measured soil moisture at dawn. " * 64
        payload = {"messages": [{"role": "user", "content": prefix + f"Summarize in one sentence. Trial {index}."}],
                   "stream": True, "max_tokens": 32, "chat_template_kwargs": {"enable_thinking": False}}
    # Preserve the original sampled summary for existing baselines. For
    # paired runs vary neither the prompt nor sampling between builds.
    if workload == "summary-greedy":
        payload["temperature"] = 0
    first = tokens = None
    async with client.stream("POST", "/v1/chat/completions", json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                if first is None:
                    raise ValueError("no output")
                return first, tokens
            event = json.loads(data)
            if "error" in event:
                raise ValueError("stream error")
            count = (event.get("usage") or {}).get("completion_tokens")
            if type(count) is int and count >= 0:
                tokens = count
            for choice in event.get("choices", []):
                if first is None and choice.get("delta", {}).get("content"):
                    first = time.perf_counter() - start
    raise ValueError("incomplete stream")


async def measure(mode, port, clients, requests, workload="summary", offset=0):
    latencies, first_tokens, errors = [], [], Counter()
    completion_counts = []
    jobs = iter(range(offset, offset + requests))

    async def worker():
        for i in jobs:
            start = time.perf_counter()
            try:
                if mode == "chat":
                    first, tokens = await chat(client, i, start, workload, memory)
                    first_tokens.append(first)
                    if tokens is not None:
                        completion_counts.append(tokens)
                else:
                    response = await client.post("/v1/embeddings", json={"input": f"sample number {i}"})
                    response.raise_for_status()
                    data = response.json()["data"]
                    if len(data) != 1 or not data[0]["embedding"]:
                        raise ValueError("missing vector")
                latencies.append(time.perf_counter() - start)
            except httpx.HTTPStatusError as exc:
                errors[str(exc.response.status_code)] += 1
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                errors[type(exc).__name__] += 1

    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=900) as client:
        memory = None
        if mode == "chat" and workload == "memory":
            path = "/app/v1/conversations/benchmark-" + uuid.uuid4().hex
            saved = await client.put(path, json=memory_chat())
            memory = path, saved.raise_for_status().json()["revision"]
        try:
            start = time.perf_counter()
            await asyncio.gather(*(worker() for _ in range(clients)))
            elapsed = time.perf_counter() - start
        finally:
            if memory:
                (await client.delete(path)).raise_for_status()
    result = {"mode": mode, "clients": clients, "requests": requests, "completed": len(latencies),
              "errors": dict(errors), "requests_per_second": round(len(latencies) / elapsed, 2),
              "latency": percentiles(latencies), "first_content": percentiles(first_tokens)}
    if mode == "chat":
        result["workload"] = workload
    # Only report aggregate throughput when every successful reply has usage.
    if completion_counts and len(completion_counts) == len(latencies):
        result["completion_tokens"] = sum(completion_counts)
        result["completion_tokens_per_second"] = round(sum(completion_counts) / elapsed, 2)
    return result


def check_budget(result, min_rps=None, max_p95_ms=None, max_ttft_ms=None):
    """Report failed thresholds for CI and repeatable hardware-specific runs."""
    problems = []
    if result["errors"] or result["completed"] != result["requests"]:
        problems.append("Some requests failed")
    if min_rps is not None and result["requests_per_second"] < min_rps:
        problems.append(f"Throughput below {min_rps} requests/s")
    if max_p95_ms is not None and result["latency"].get("p95_ms", math.inf) > max_p95_ms:
        problems.append(f"P95 latency above {max_p95_ms} ms")
    if max_ttft_ms is not None and result.get("first_content", {}).get("p95_ms", math.inf) > max_ttft_ms:
        problems.append(f"P95 time to first content above {max_ttft_ms} ms")
    return problems


def compare_baseline(result, baseline, tolerance):
    """Compare matching workloads only. Fail closed on incomplete or malformed reference runs."""
    if not isinstance(baseline, dict) or any(result.get(key, 0) != baseline.get(key, 0)
            for key in ("mode", "clients", "requests", "warmup")):
        raise ValueError("Baseline must match mode, clients, requests and warmup")
    if result.get("workload", "summary") != baseline.get("workload", "summary"):
        raise ValueError("Baseline must match the chat workload")
    if baseline.get("failures") or baseline.get("errors") != {} or baseline.get("completed") != result["requests"]:
        raise ValueError("Baseline must be a successful run")

    def positive(value):
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError("Baseline needs positive throughput and P95 data")
        return value

    def p95(key):
        data = baseline.get(key)
        return positive(data.get("p95_ms") if isinstance(data, dict) else None)

    margin = tolerance / 100
    return check_budget(result, positive(baseline.get("requests_per_second")) * (1 - margin),
                        p95("latency") * (1 + margin),
                        p95("first_content") * (1 + margin) if result["mode"] == "chat" else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("chat", "embeddings"))
    parser.add_argument("--workload", choices=("summary", "summary-greedy", "memory", "count"), default="summary",
                        help="Sampled summary, greedy summary, saved-chat memory summary or 24-token count.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--min-rps", type=float, help="Fail below this many successful requests per second")
    parser.add_argument("--max-p95-ms", type=float, help="Fail above this 95th percentile latency")
    parser.add_argument("--max-ttft-ms", type=float, help="Chat P95 time to first streamed content, including queue")
    parser.add_argument("--warmup", type=int, default=0, help="Unmeasured requests before sampling")
    parser.add_argument("--baseline", type=Path, help="Compare against a previous successful JSON run")
    parser.add_argument("--max-regression-pct", type=float, default=15, help="Allowed regression from baseline (default 15%%)")
    args = parser.parse_args()
    if args.workload == "count" and args.mode != "chat":
        parser.error("--workload count requires chat mode")
    if args.max_ttft_ms is not None and args.mode != "chat":
        parser.error("--max-ttft-ms only applies to chat")
    if args.warmup < 0 or not 0 <= args.max_regression_pct < 100:
        parser.error("warmup must be nonnegative and regression tolerance must be in [0, 100)")
    for value in (args.min_rps, args.max_p95_ms, args.max_ttft_ms):
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error("performance thresholds must be finite and positive")
    if not 1 <= args.clients <= 100 or args.requests < args.clients:
        parser.error("use 1 to 100 clients and at least one request per client")
    if args.warmup:
        warm = asyncio.run(measure(args.mode, args.port, min(args.clients, args.warmup), args.warmup,
                                   args.workload, offset=max(1000, args.requests) if args.workload != "summary" else 0))
        if check_budget(warm):
            parser.error("warmup failed: " + str(warm["errors"]))
    result = asyncio.run(measure(args.mode, args.port, args.clients, args.requests, args.workload))
    result["warmup"] = args.warmup
    failures = check_budget(result, args.min_rps, args.max_p95_ms, args.max_ttft_ms)
    if args.baseline:
        try:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8-sig"))
            failures.extend(compare_baseline(result, baseline, args.max_regression_pct))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    result["failures"] = list(dict.fromkeys(failures))
    print(json.dumps(result, indent=2))
    raise SystemExit(1 if result["failures"] else 0)
