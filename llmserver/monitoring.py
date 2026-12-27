"""Bounded, process-local generation measurements. No user or prompt data."""

import asyncio
import math
import os
import subprocess
import time
from collections import Counter, deque

from .admission import WORKLOADS
from . import workers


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


class WindowsResources:
    """Sample host counters on demand. The first CPU reading needs a baseline."""

    def __init__(self):
        self.previous = None
        self.last = None
        self.sample = None

    def read(self):
        if os.name != "nt":
            return None
        now = time.monotonic()
        if self.last is not None and now - self.last < 1:
            return self.sample
        import ctypes as c

        class Memory(c.Structure):
            _fields_ = [("size", c.c_uint32), ("load", c.c_uint32), ("total", c.c_uint64),
                        ("available", c.c_uint64), ("rest", c.c_uint64 * 5)]

        mem = Memory()
        mem.size = c.sizeof(mem)
        idle, kernel, user = c.c_uint64(), c.c_uint64(), c.c_uint64()
        api = c.windll.kernel32
        if not api.GlobalMemoryStatusEx(c.byref(mem)):
            return None
        cpu = None
        if api.GetSystemTimes(c.byref(idle), c.byref(kernel), c.byref(user)):
            total = kernel.value + user.value
            if self.previous and total > self.previous[0]:
                busy = 1 - (idle.value - self.previous[1]) / (total - self.previous[0])
                cpu = round(100 * max(0, min(1, busy)))
            self.previous = total, idle.value
        self.last = now
        self.sample = {"cpu_percent": cpu, "used_mib": (mem.total - mem.available) // 1048576,
                       "total_mib": mem.total // 1048576}
        return self.sample


class ResourceMonitor:
    """Adjust admission only. Never resize the engine or evict an active request."""

    def __init__(self, scheduler, adaptive):
        self.scheduler = scheduler
        self.adaptive = adaptive
        self.gpu = None
        self.host = WindowsResources()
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
        self.refusals = Counter()
        self.predicted_late = 0
        self.counts = dict(completed=0, failed=0, timed_out=0, cancelled=0, rejected=0)
        self.samples = {name: deque(maxlen=512) for name in
                        ("queue_seconds", "ttft_seconds", "first_output_seconds", "generation_seconds", "tokens_per_second")}
        for name in ("first_answer_seconds", "tool_wait_seconds", "follower_read_seconds",
                     *(w + phase for w in WORKLOADS for phase in ("_prefill_seconds", "_decode_seconds")),
                     *(w + "_queue_seconds" for w in WORKLOADS),
                     *(w + "_first_answer_seconds" for w in WORKLOADS if w != "continuation")):
            self.samples[name] = deque(maxlen=512)
        self.by_workload = {w: dict(prompts=0, hits=0, tokens=0, cached=0) for w in WORKLOADS}
        self.cached = self.prompt = self.cache_hits = self.measured_prompts = 0

    def output(self, item, workload="interactive"):
        for phase, ms in zip(("_prefill_seconds", "_decode_seconds"), item.get("_engine_ms", ())):
            if type(ms) in (float, int) and math.isfinite(ms) and ms >= 0:
                self.samples[workload + phase].append(ms / 1000)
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
            usage_counts = self.by_workload[workload]
            usage_counts["prompts"] += 1
            usage_counts["hits"] += int(cached > 0)
            usage_counts["tokens"] += total
            usage_counts["cached"] += cached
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
            "queue_refusals": dict(self.refusals), "predicted_late": self.predicted_late,
            "max_queue": scheduler.max_queue, "queue_reserved_places": len(scheduler._booked),
            "queue_waiting_bytes": scheduler.waiting_bytes,
            "restart_waiting_bytes": scheduler.restart.size if scheduler.restart else 0,
            "queue_oldest_seconds": time.monotonic() - scheduler._queue[0].since if scheduler.waiting else 0,
            "active": scheduler.active, "inference_occupied": scheduler.occupied, "parked": scheduler.parked,
            "context_blocked_seconds": scheduler.context_blocked_seconds,
            "context_bypasses": scheduler.context_bypasses,
            "context_reserved": scheduler.reserved, "context_capacity": scheduler.capacity,
            "returning": len(scheduler._returning),
            "waiting": scheduler.waiting + scheduler.held, "limit": scheduler.limit,
            "restart_waiting": scheduler.held,
            "restart_oldest_seconds": (time.monotonic() - scheduler.restart.waiters[0].since if scheduler.held else 0),
            "others": [place.snapshot() for place in scheduler.others],
            "parallel": scheduler.parallel, "adaptive": monitor.adaptive, "gpu": monitor.gpu,
            "host": monitor.host.read(), "workers": workers.snapshot(),
            "embedding_waiting": len(batches.pending) if batches else 0,
            "engine_restarts": watch.get("restarts", 0), "embedding_restarts": getattr(embedder, "restarts", 0),
            "draft": draft, "ctx": getattr(engine, "ctx", None), "requested_ctx": getattr(args, "ctx", None),
            "cache_by_workload": {w: dict(counts) for w, counts in self.by_workload.items()},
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

    for key in ("uptime_seconds", "active", "inference_occupied", "parked", "waiting", "limit", "parallel", "embedding_waiting", "cache_ratio"):
        emit(key, snapshot[key])
    for reason, value in snapshot.get("queue_refusals", {}).items():
        emit(f"queue_refusals_{reason}_total", value, "counter")
    emit("predicted_late_total", snapshot.get("predicted_late"), "counter")
    for key in ("restart_waiting", "restart_oldest_seconds", "queue_oldest_seconds", "max_queue",
                "queue_reserved_places", "queue_waiting_bytes", "restart_waiting_bytes"):
        emit(key, snapshot.get(key))
    for key in ("cache_hits", "measured_prompts", "cached_tokens", "measured_prompt_tokens"):
        emit(key + "_total", snapshot[key], "counter")
    for workload, counts in snapshot.get("cache_by_workload", {}).items():
        for key, value in counts.items():
            emit(f"{workload}_cache_{key}_total", value, "counter")
    for key in ("ctx", "requested_ctx", "context_reserved", "context_capacity", "returning"):
        emit(key, snapshot[key])
    emit("context_blocked_seconds_total", snapshot["context_blocked_seconds"], "counter")
    emit("context_bypasses_total", snapshot["context_bypasses"], "counter")
    for key in ("depth", "next_depth", "recent_acceptance"):
        emit("draft_" + key, (snapshot["draft"] or {}).get(key))
    emit("adaptive", int(snapshot["adaptive"]))
    for key in ("engine_restarts", "embedding_restarts"):
        emit(key + "_total", snapshot[key], "counter")
    for name, value in snapshot["counts"].items():
        emit("generations_" + name + "_total", value, "counter")
    for worker, counts in snapshot["workers"].items():
        for key, value in counts.items():
            name = "worker_" + worker + "_" + key
            if key in ("active", "limit", "waiting", "waiting_bytes"):
                emit(name, value)
            else:
                emit(name + "_total", value, "counter")
    for name, quantiles in snapshot["samples"].items():
        for quantile, value in quantiles.items():
            emit(name + "_" + quantile, value)
    emit("run_followers", snapshot.get("run_followers", 0))
    for operation, metrics in snapshot.get("database", {}).items():
        for field, value in metrics.items():
            emit(f"db_{operation}_{field}", value, "counter" if field.endswith("_total") else "gauge")
    for name, value in snapshot.get("storage", {}).items():
        if name.endswith("_failures"):
            emit(name + "_total", value, "counter")
        else:
            emit(name, int(value) if isinstance(value, bool) else value)
    for name, value in (snapshot["gpu"] or {}).items():
        emit("gpu_" + name, value)
    return "\n".join(lines) + "\n"
