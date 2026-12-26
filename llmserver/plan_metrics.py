"""Small, process-local planning samples. Do not retain prompts, answers or tool arguments."""

from collections import deque
from statistics import median
from threading import Lock
from time import perf_counter

from .app_events import waiting_for_input
from .verification import evidence_warning


class Sample:
    def __init__(self, start):
        self.start = start
        self.first = None
        self.planning = 0
        self.tools = self.successes = self.checked = self.flagged = self.attempts = self.repairs = 0
        self.escalated = self.waiting = self.incomplete = False

    def observe(self, piece):
        text = piece if isinstance(piece, str) else piece.get("draft")
        if text is not None:
            if self.first is None and text.strip():
                self.first = perf_counter()
            return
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
            self.escalated = report.get("escalated", False)
            self.repairs = int(report["corrected"])
            self.attempts = int(report.get("attempted", False))
        elif "verification" in piece:
            notes = piece["verification"]
            self.checked = 1
            self.flagged = int(evidence_warning(notes))
            self.incomplete = any(not n.startswith("Calculator result:") for n in notes)

    def finish(self, ok):
        return dict(complete=int(bool(ok and self.first is not None and not self.incomplete and not self.waiting)),
                    tools=self.tools, successes=self.successes, attempts=self.attempts, repairs=self.repairs,
                    checked=self.checked, flagged=self.flagged, escalated=int(self.escalated),
                    planning_ms=self.planning, first_ms=round((self.first - self.start) * 1000) if self.first else None,
                    total_ms=round((perf_counter() - self.start) * 1000))


class PlanMetrics:
    def __init__(self):
        self.lock = Lock()
        self.samples = {mode: deque(maxlen=128) for mode in ("fast", "auto", "standard", "deep")}

    def record(self, mode, sample, ok):
        with self.lock:
            self.samples[mode].append(sample.finish(ok))

    def snapshot(self):
        with self.lock:
            data = {mode: list(rows) for mode, rows in self.samples.items()}
        result = {}
        for mode, rows in data.items():
            stats = {"requests": len(rows)}
            for field in ("complete", "tools", "successes", "attempts", "repairs", "checked", "flagged", "escalated"):
                stats[field] = sum(row[field] for row in rows)
            for field in ("planning_ms", "first_ms", "total_ms"):
                values = [row[field] for row in rows if row[field] is not None]
                stats[field] = round(median(values), 1) if values else None
            result[mode] = stats
        return result
