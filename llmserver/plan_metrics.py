"""Small, process-local planning samples. Do not retain prompts, answers or tool arguments."""

from collections import Counter, deque
from math import ceil
from statistics import median
from threading import Lock
from time import perf_counter

from .app_events import waiting_for_input
from .ollama import ThinkSplitter
from .verification import evidence_warning


def p95(values):
    """Nearest rank, including the slowest observation for groups under 20."""
    return sorted(values)[ceil(.95 * len(values)) - 1] if values else None


class Sample:
    def __init__(self, start, initial_mode=None):
        self.start = start
        self.initial_mode = initial_mode
        self.draft = self.final = None
        self.draft_text, self.final_text = ThinkSplitter(), ThinkSplitter()
        self.generated = 0
        self.planning = 0
        self.tools = self.successes = self.checked = self.flagged = self.attempts = self.repairs = 0
        self.escalated = self.waiting = self.incomplete = False

    def observe(self, piece):
        if isinstance(piece, str):
            if self.final is None and self.final_text.feed(piece)[1].strip():
                self.final = perf_counter()
            return
        if isinstance(piece.get("draft"), str):
            if self.draft is None and self.draft_text.feed(piece["draft"])[1].strip():
                self.draft = perf_counter()
            return
        if piece.get("stage") == "drafting":
            self.draft_text = ThinkSplitter()
        if piece.get("usage"):
            self.generated = piece["usage"].get("completion_tokens") or 0
        if piece.get("stage") == "escalating":
            self.escalated = True
        if "planning_ms" in piece:
            self.planning = piece["planning_ms"]
        event = piece.get("search")
        if event and event["status"] != "searching" and not event.get("reused"):
            self.tools += 1
            self.successes += int(event["status"] == "done" and event.get("outcome") not in ("insufficient", "partial")
                                  and (event["kind"] == "tool" or bool(event.get("results"))))
        if waiting_for_input(piece):
            self.waiting = True
        if "assessment" in piece:
            report = piece["assessment"]
            self.checked = 1
            self.flagged = int(report.get("unsupported", False))
            self.incomplete = report["state"] != "done"
            self.escalated |= report.get("escalated", False)
            self.repairs = int(report["corrected"])
            self.attempts = int(report.get("attempted", False))
        elif "verification" in piece:
            notes = piece["verification"]
            self.checked = 1
            self.flagged = int(evidence_warning(notes))
            self.incomplete = any(not n.startswith("Calculator result:") for n in notes)

    def finish(self, ok):
        def milliseconds(at):
            return round((at - self.start) * 1000) if at is not None else None

        if self.final is None and self.final_text.flush()[1].strip():
            self.final = perf_counter()
        if self.draft is None and self.draft_text.flush()[1].strip():
            self.draft = perf_counter()
        complete = bool(ok and self.final is not None and not self.incomplete and not self.waiting)
        verdict = "waiting_input" if self.waiting else "completed" if complete else "incomplete"
        first = min((at for at in (self.draft, self.final) if at is not None), default=None)
        return dict(complete=int(complete), initial_mode=self.initial_mode, verdict=verdict, generated_tokens=self.generated,
                    draft_ms=milliseconds(self.draft), final_ms=milliseconds(self.final),
                    tools=self.tools, successes=self.successes, attempts=self.attempts, repairs=self.repairs,
                    checked=self.checked, flagged=self.flagged, escalated=int(self.escalated),
                    planning_ms=self.planning, first_ms=milliseconds(first),
                    total_ms=round((perf_counter() - self.start) * 1000))


class PlanMetrics:
    def __init__(self):
        self.lock = Lock()
        self.samples = {mode: deque(maxlen=128) for mode in ("on", "off", "fast", "auto", "standard", "deep")}

    def record(self, mode, sample, ok):
        row = sample.finish(ok)
        with self.lock:
            # Keep the legacy API breakdown and aggregate individual observations
            # for the two chat settings, including approved and resumed plans.
            if mode not in ("on", "off"):
                self.samples[mode].append(row)
                mode = "off" if row["initial_mode"] == "fast" or mode == "fast" else "on"
            self.samples[mode].append(row)

    def snapshot(self):
        with self.lock:
            data = {mode: list(rows) for mode, rows in self.samples.items()}
        result = {}
        for mode, rows in data.items():
            stats = {"requests": len(rows),
                     "initial_modes": dict(Counter(r["initial_mode"] for r in rows if r["initial_mode"])),
                     "verdicts": dict(Counter(r["verdict"] for r in rows))}
            for field in ("complete", "tools", "successes", "attempts", "repairs", "checked", "flagged", "escalated"):
                stats[field] = sum(row[field] for row in rows)
            for field in ("planning_ms", "first_ms", "draft_ms", "final_ms", "total_ms", "generated_tokens"):
                values = [row[field] for row in rows if row[field] is not None]
                stats[field] = round(median(values), 1) if values else None
                stats["p95_" + field] = p95(values)
            result[mode] = stats
        return result
