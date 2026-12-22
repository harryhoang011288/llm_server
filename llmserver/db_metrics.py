"""Bounded per-operation database timings with no request identifiers."""
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
import math
import sqlite3
import threading
import time


class DbMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.samples = defaultdict(lambda: deque(maxlen=512))
        self.count = Counter()
        self.busy = Counter()
        self.errors = Counter()

    def failure(self, name, exc):
        with self.lock:
            self.errors[name] += 1
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (5, 6) or "locked" in str(exc).lower():
                self.busy[name] += 1

    @contextmanager
    def measure(self, name, lock):
        start = time.perf_counter()
        with lock:
            acquired = time.perf_counter()
            try:
                yield
            except sqlite3.Error as exc:
                self.failure(name, exc)
                raise
            finally:
                end = time.perf_counter()
                with self.lock:
                    self.samples[name].append(((acquired - start) * 1000, (end - acquired) * 1000))
                    self.count[name] += 1

    def snapshot(self):
        with self.lock:
            data = {name: dict(calls_total=self.count[name], errors_total=self.errors[name],
                               busy_total=self.busy[name]) for name in self.samples}
            samples = {name: list(values) for name, values in self.samples.items()}
        for name, rows in samples.items():
            for field, values in zip(("lock_wait_ms", "duration_ms"), zip(*rows)):
                ordered = sorted(values)
                for p in (50, 95, 99):
                    data[name][f"{field}_p{p}"] = round(ordered[math.ceil(len(rows) * p / 100) - 1], 4)
        return data
