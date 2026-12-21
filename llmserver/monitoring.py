"""Bounded, process-local generation measurements. No user or prompt data."""

import asyncio
import math
import subprocess
import time
from collections import deque


def gpu_sample():
    """Read the first NVIDIA device in one call. Missing telemetry is not zero usage."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader,nounits", "-i", "0"],
            capture_output=True, text=True, timeout=3, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        used, total, busy = result.stdout.strip().splitlines()[0].split(",")
        used, total = int(used), int(total)
        if 0 <= used <= total and total > 0:
            return {"used_mib": used, "total_mib": total,
                    "busy_percent": int(busy) if busy.strip().isdigit() else None}
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        pass
    return None


class ResourceMonitor:
    """Adjust admission only. Never resize the engine or evict an active request."""

    def __init__(self, scheduler, adaptive):
        self.scheduler = scheduler
        self.adaptive = adaptive
        self.gpu = None
        self.high = self.low = self.missing = 0

    def update(self, sample):
        self.gpu = sample
        s = self.scheduler
        if sample is None:
            self.high = self.low = 0
            self.missing += 1
            if self.adaptive and self.missing >= 3:
                s.set_limit(s.parallel)
            return
        self.missing = 0
        if not self.adaptive:
            return
        fraction = sample["used_mib"] / sample["total_mib"]
        self.high = self.high + 1 if fraction >= 0.95 else 0
        self.low = self.low + 1 if fraction <= 0.85 else 0
        if self.high >= 2:
            s.set_limit(s.limit - 1)
            self.high = 0
        elif self.low >= 3:
            s.set_limit(s.limit + 1)
            self.low = 0

    async def poll(self):
        while True:
            self.update(await asyncio.to_thread(gpu_sample))
            await asyncio.sleep(5 if self.gpu or self.missing < 3 else 30)


class Measurements:
    def __init__(self):
        self.started = time.monotonic()
        self.counts = dict(completed=0, failed=0, timed_out=0, cancelled=0, rejected=0)
        self.samples = {name: deque(maxlen=512) for name in
                        ("queue_seconds", "ttft_seconds", "first_output_seconds", "generation_seconds", "tokens_per_second")}
        self.cached = self.prompt = self.cache_hits = self.measured_prompts = 0

    def output(self, item):
        speed = item.get("tokens_per_second")
        if isinstance(speed, (int, float)) and math.isfinite(speed) and speed >= 0:
            self.samples["tokens_per_second"].append(speed)
        usage = item.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        total = usage.get("prompt_tokens")
        if type(cached) is int and type(total) is int and total > 0 and 0 <= cached <= total:
            self.measured_prompts += 1
            self.cache_hits += int(cached > 0)
            self.cached += cached
            self.prompt += total

    def snapshot(self, scheduler, monitor, batches, embedder):
        stats = {}
        for name, values in self.samples.items():
            ordered = sorted(values)
            stats[name] = {f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] if ordered else None
                           for p in (50, 95, 99)}
        watch = getattr(scheduler.backend, "watch", {})
        engine = getattr(scheduler.backend, "backend", None)
        window = getattr(engine, "draft_window", None)
        args = getattr(scheduler.backend, "args", None)
        draft = window.snapshot() if window else None
        if draft is not None:
            draft["adaptive"] = bool(getattr(args, "adaptive_draft", False))
            if not draft["adaptive"]:
                draft["next_depth"] = draft["depth"]
        return {
            "uptime_seconds": int(time.monotonic() - self.started),
            "active": scheduler.active, "waiting": scheduler.waiting, "limit": scheduler.limit,
            "parallel": scheduler.parallel, "adaptive": monitor.adaptive, "gpu": monitor.gpu,
            "embedding_waiting": len(batches.pending) if batches else 0,
            "engine_restarts": watch.get("restarts", 0), "embedding_restarts": getattr(embedder, "restarts", 0),
            "draft": draft, "ctx": getattr(engine, "ctx", None), "requested_ctx": getattr(args, "ctx", None),
            "cache_hits": self.cache_hits, "measured_prompts": self.measured_prompts,
            "cached_tokens": self.cached, "measured_prompt_tokens": self.prompt,
            "cache_ratio": self.cached / self.prompt if self.prompt else None,
            "counts": dict(self.counts), "samples": stats,
        }


def prometheus(snapshot):
    """Prometheus text format with a fixed set of series and no user labels."""
    lines = []

    def emit(name, value, kind="gauge"):
        if value is not None:
            lines.extend((f"# TYPE llm_server_{name} {kind}", f"llm_server_{name} {value}"))

    for key in ("uptime_seconds", "active", "waiting", "limit", "parallel", "embedding_waiting", "cache_ratio"):
        emit(key, snapshot[key])
    for key in ("cache_hits", "measured_prompts", "cached_tokens", "measured_prompt_tokens"):
        emit(key + "_total", snapshot[key], "counter")
    for key in ("ctx", "requested_ctx"):
        emit(key, snapshot[key])
    for key in ("depth", "next_depth", "recent_acceptance"):
        emit("draft_" + key, (snapshot["draft"] or {}).get(key))
    emit("adaptive", int(snapshot["adaptive"]))
    for key in ("engine_restarts", "embedding_restarts"):
        emit(key + "_total", snapshot[key], "counter")
    for name, value in snapshot["counts"].items():
        emit("generations_" + name + "_total", value, "counter")
    for name, quantiles in snapshot["samples"].items():
        for quantile, value in quantiles.items():
            emit(name + "_" + quantile, value)
    for name, value in (snapshot["gpu"] or {}).items():
        emit("gpu_" + name, value)
    return "\n".join(lines) + "\n"
