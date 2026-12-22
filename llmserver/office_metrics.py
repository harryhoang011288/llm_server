"""Process-local stage timings. Never store request content or identifiers."""
from collections import defaultdict, deque
from contextlib import contextmanager
from threading import Lock
from time import perf_counter

_samples = defaultdict(lambda: deque(maxlen=256))
_lock = Lock()


def observe(stage, ms):
    with _lock:
        _samples[stage].append(ms)


@contextmanager
def measure(stage):
    start = perf_counter()
    try:
        yield
    finally:
        observe(stage, (perf_counter() - start) * 1000)


def snapshot():
    with _lock:
        windows = {name: sorted(values) for name, values in _samples.items()}
    return {name: dict(count=len(v), mean_ms=round(sum(v)/len(v), 3),
                       p95_ms=round(v[(95*len(v)-1)//100], 3)) for name, v in windows.items()}
