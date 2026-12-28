# Diagnose slow replies and capacity limits

Start with a symptom and a workload. A slow first word, pauses while another
chat reads a file, and low throughput under load need different measurements.
See [TECHNICAL.md](../../../../TECHNICAL.md) §§12 and 26.5 for the scheduler and engine.

## Establish a baseline

1. Record the commit, llama.cpp build, model and quantization, device, RAM,
   VRAM, prompt and output sizes, arrival pattern and concurrent users.
2. Use an isolated loopback gateway with synthetic requests. Each call uses
   capacity and records usage. Check `GET /health` for an idle, ready server,
   the intended model, `ctx`, `parallel`, `effective_parallel`, `kv_cache`,
   `batch_size` and `ubatch_size`. Startup fallbacks can change effective settings.
3. Without a model, check scheduling, admission and stream handling locally.
   Echo and fake engines cannot predict CPU or GPU generation speed.

```sh
python -m pytest -q tests/test_performance.py tests/test_load_policy.py tests/test_document_queue.py tests/test_fair_line.py tests/test_shared_context.py
```

## Compare two builds

Run from the checkout root. Replace `8765` with the test gateway port and
create a fresh directory such as `dev/perf/` for the reports. The first
command saves the original run. After changing **one** variable, repeat on
the candidate with identical warmup, clients, workload and request count.
In Windows PowerShell 5.1 replace each `>` with `| Out-File -Encoding utf8`
so the baseline reader can decode the JSON.

```sh
python tools/benchmark.py chat --port 8765 --workload summary-greedy --clients 2 --requests 40 --warmup 4 > dev/perf/before.json
python tools/benchmark.py chat --port 8765 --workload summary-greedy --clients 2 --requests 40 --warmup 4 --baseline dev/perf/before.json > dev/perf/after.json
```

Inspect `completed`, `errors` and `failures` before comparing p50/p95
`first_content` and total `latency` in milliseconds, requests/s and aggregate
`completion_tokens_per_second` when all replies report usage. The default
regression allowance is 15% for throughput and p95 times. Repeat paired runs
to distinguish variance from a gain. This workload reuses a prompt prefix.
Run a separate pair with `--workload count` for short prompts, `memory` for
summary traffic, or mode `embeddings` for a configured embedding engine.

## Locate the delay

Sample the admin endpoint `GET /api/monitor` before and during each run.
Compare changes in counters. Its `samples` percentiles cover recent requests.

| Observation | Next check |
|---|---|
| Slow first text | Compare queue-inclusive `ttft_seconds`, `queue_seconds` and generation-only `first_output_seconds`. A reasoning chunk counts as output. Inspect `cache_by_workload` for lost prefix reuse. |
| Queue grows despite free slots | Compare `inference_occupied` with `limit`, `context_reserved` with `context_capacity`, and changes in `context_blocked_seconds`. Trace `scheduler.py` and `admission.py` before raising limits. |
| Refusals or stalls | Check `queue_refusals`, `queue_oldest_seconds`, `restart_waiting`, `engine_restarts` and `database` waits. Inspect terminal stream errors even after HTTP 200. |
| Slow decoding or memory pressure | Compare `tokens_per_second`, `draft`, engine logs and GPU usage. Check `backends.py`, `draft.py` and `tuning.py`. The monitor samples GPU 0 and Windows host memory. Measure Linux process RAM separately. Missing samples mean unknown usage. |

For mixed client traffic, `tools/load_peak.py` launches its own temporary
gateway. Use a real tool-capable model, matching engine, free hardware and
absolute paths. Add `--cpu` for CPU runs. Check per-case correctness and
refusals alongside speed. Keep deliberate overload tests separate.

```sh
python tools/load_peak.py --model /path/model.gguf --llama-server /path/llama-server --users 5 --spread 10 --output dev/perf/peak.json
```

For pauses during long prompts, run `python llm_server.py measure --config dev/perf/config.json`
with an existing test configuration and the gateway stopped. It loads the model
repeatedly. Omit `--save` for diagnosis. The platform wrappers stop and restart
services. Report the measured trade-off, any skipped hardware checks and the
original settings needed to reverse the change.
