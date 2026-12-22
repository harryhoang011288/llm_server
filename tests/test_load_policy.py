from collections import Counter
from types import SimpleNamespace
import time

from llmserver.admission import AGING_SECONDS, Rotation, Ticket, WORKLOADS
from llmserver.scheduler import Scheduler


def test_busy_rotation():
    rotation = Rotation()
    tickets = [Ticket(workload=w) for w in WORKLOADS]
    counts = Counter()
    for _ in range(100):
        head = min(tickets, key=lambda t: rotation.rank(t, time.monotonic(), True))
        counts[head.workload] += 1
        rotation.grant(head, True)
    assert counts == dict(interactive=40, continuation=30, summary=20, background=10)


def test_summary_pressure_and_aging():
    s = Scheduler(SimpleNamespace(ctx=4000), 64, 2)
    s._summaries.add(Ticket(workload="summary"))
    s.rotation.cursor = 2
    notes = [Ticket(workload="summary") for _ in range(4)]
    s._queue.extend(notes)
    assert s._winner(s._order()) is notes[0]
    chat = Ticket()
    s._queue.append(chat)
    assert s._winner(s._order()) is chat
    notes[2].since -= AGING_SECONDS
    assert s._winner(s._order()) is notes[2]
    s._protected = notes[1]
    assert s._winner(s._order()) is notes[1]


def test_engine_timings():
    s = Scheduler(SimpleNamespace(ctx=4000), 64, 2)
    s.metrics.output({"_engine_ms": (250, 500)}, "summary")
    s.metrics.output({"_engine_ms": (None, -1)}, "summary")
    assert list(s.metrics.samples["summary_prefill_seconds"]) == [.25]
    assert list(s.metrics.samples["summary_decode_seconds"]) == [.5]
