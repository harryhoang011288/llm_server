"""Limits and bounded local feedback for planned requests. No network services."""
from collections import OrderedDict, deque
import json
import re
import statistics
import threading
import time

from .chat_tools import LOOKUPS, exact
from .plan_requirements import routing_text


def task_type(text):
    text = routing_text(text)
    for name, pattern in (
        ("file", r"\b(?:export|xlsx|pptx|powerpoint|excel|docx|xuất|trình chiếu)\b"),
        ("research", r"\b(?:research|web|sources?|search|documents?|news|nghiên cứu|nguồn|tìm|tài liệu)\b"),
        ("format", r"\b(?:json|bullets?|sections?|gạch đầu dòng|các mục)\b"),
        ("math", r"\d\s*[+*/×÷-]\s*\d|\b(?:calculate|convert|percentage|tính|đổi|phần trăm)\b"),
        ("comparison", r"\b(?:compare|contrast|so sánh)\b"),
    ):
        if re.search(pattern, text):
            return name
    return "other"


class Strategies:
    """Request-local decisions from per-user, model and task-type rolling windows."""
    def __init__(self, clock=time.monotonic):
        self.history = OrderedDict()
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.clock = clock

    def remember(self, key, mode, ok, elapsed, actions):
        with self.lock:
            group = self.history.setdefault(key, deque(maxlen=32))
            group.append((mode, bool(ok), elapsed, tuple(actions[:12])))
            self.history.move_to_end(key)
            if len(self.history) > 256:
                self.history.popitem(last=False)

    def recommend(self, key, mode, auto):
        with self.lock:
            rows = list(self.history.get(key, ()))
        standard = [ok for m, ok, _, _ in rows if m == "standard"]
        deep = [ok for m, ok, _, _ in rows if m == "deep"]
        # Keep explicit modes and lightweight requests stable. Explore a deeper
        # audit only after repeated misses, and back off if it does not help.
        if (auto and mode == "standard" and len(standard) >= 5 and sum(standard) / len(standard) < .7
                and (len(deep) < 3 or sum(deep) / len(deep) > sum(standard) / len(standard))):
            mode = "deep"
        times = [ms for m, ok, ms, _ in rows if ok and m == mode]
        estimate = round(statistics.median(times)) if len(times) >= 3 else None
        scores = {}
        for name in LOOKUPS:
            samples = [(ok, ms) for _, _, _, actions in rows for tool, ok, ms in actions if tool == name]
            if len(samples) >= 3:
                scores[name] = (sum(ok for ok, _ in samples) / len(samples),
                                -statistics.median(ms for _, ms in samples))
        return mode, estimate, scores

    def cached(self, key, name, args, run, cancel, refresh=False):
        """Cache only deterministic built-ins. No web, clock, plugin or document entries."""
        if not exact(name):
            return run(), False
        identity = (key, name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if len(identity[2]) > 1024:
            return run(), False
        with self.lock:
            hit = self.cache.get(identity)
            if hit and self.clock() >= hit[0]:
                self.cache.pop(identity)
                hit = None
            if not refresh and hit:
                self.cache.move_to_end(identity)
                return hit[1], True
        value = run()
        if value and len(value) <= 2048 and not cancel.is_set():
            with self.lock:
                self.cache[identity] = (self.clock() + 300, value)
                self.cache.move_to_end(identity)
                if len(self.cache) > 128:
                    self.cache.popitem(last=False)
        return value, False


class LimitReached(Exception):
    pass


class Budget:
    """Proxy all generations, including planner, audits and corrections, through one allowance."""
    def __init__(self, backend, cancel, seconds, tokens):
        self.backend, self.cancel = backend, cancel
        self.deadline = time.monotonic() + seconds if seconds else None
        self.remaining = tokens
        self.usage = {}

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def is_set(self):
        return self.cancel.is_set() or self.expired()

    def expired(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def stream(self, messages, cancel, **opts):
        if self.is_set():
            return
        if self.remaining is not None:
            if self.remaining <= 0:
                raise LimitReached("tokens")
            opts["max_tokens"] = min(opts.get("max_tokens") or self.remaining, self.remaining)
        used = {}
        for piece in self.backend.stream(messages, self, **opts):
            if self.is_set():
                return
            if isinstance(piece, dict) and piece.get("usage"):
                used = piece["usage"]
            yield piece
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            self.usage[field] = self.usage.get(field, 0) + int(used.get(field) or 0)
        if self.remaining is not None:
            # A backend that omits counters cannot safely spend another allowance.
            self.remaining -= max(1, int(used.get("completion_tokens") or opts["max_tokens"]))
