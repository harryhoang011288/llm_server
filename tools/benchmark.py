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
from collections import Counter

import httpx


def percentiles(samples):
    ordered = sorted(samples)
    return {f"p{p}_ms": round(1000 * ordered[math.ceil(len(ordered) * p / 100) - 1], 2)
            for p in (50, 95) if ordered}


async def chat(client, index, start):
    prefix = "The field team measured soil moisture at dawn. " * 64
    payload = {"messages": [{"role": "user", "content": prefix + f"Summarize in one sentence. Trial {index}."}],
               "stream": True, "max_tokens": 32, "chat_template_kwargs": {"enable_thinking": False}}
    first = None
    async with client.stream("POST", "/v1/chat/completions", json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                if first is None:
                    raise ValueError("no output")
                return first
            event = json.loads(data)
            if "error" in event:
                raise ValueError("stream error")
            for choice in event.get("choices", []):
                if first is None and choice.get("delta", {}).get("content"):
                    first = time.perf_counter() - start
    raise ValueError("incomplete stream")


async def measure(mode, port, clients, requests):
    latencies, first_tokens, errors = [], [], Counter()
    jobs = iter(range(requests))

    async def worker():
        for i in jobs:
            start = time.perf_counter()
            try:
                if mode == "chat":
                    first_tokens.append(await chat(client, i, start))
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
        start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(clients)))
        elapsed = time.perf_counter() - start
    return {"mode": mode, "clients": clients, "requests": requests, "completed": len(latencies),
            "errors": dict(errors), "requests_per_second": round(len(latencies) / elapsed, 2),
            "latency": percentiles(latencies), "first_content": percentiles(first_tokens)}


def check_budget(result, min_rps=None, max_p95_ms=None):
    """Report failed thresholds for CI and repeatable hardware-specific runs."""
    problems = []
    if result["errors"] or result["completed"] != result["requests"]:
        problems.append("Some requests failed")
    if min_rps is not None and result["requests_per_second"] < min_rps:
        problems.append(f"Throughput below {min_rps} requests/s")
    if max_p95_ms is not None and result["latency"].get("p95_ms", math.inf) > max_p95_ms:
        problems.append(f"P95 latency above {max_p95_ms} ms")
    return problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("chat", "embeddings"))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--min-rps", type=float, help="Fail below this many successful requests per second")
    parser.add_argument("--max-p95-ms", type=float, help="Fail above this 95th percentile latency")
    args = parser.parse_args()
    for value in (args.min_rps, args.max_p95_ms):
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error("performance thresholds must be finite and positive")
    if not 1 <= args.clients <= 100 or args.requests < args.clients:
        parser.error("use 1 to 100 clients and at least one request per client")
    result = asyncio.run(measure(args.mode, args.port, args.clients, args.requests))
    result["failures"] = check_budget(result, args.min_rps, args.max_p95_ms)
    print(json.dumps(result, indent=2))
    raise SystemExit(1 if result["failures"] else 0)
