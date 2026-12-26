"""Who gets the model under load: turns, summaries that wait, prompt batches, saved notes that fit, cache and engine timings."""
from collections import Counter
from types import SimpleNamespace
import time

from llmserver import backends, tuning
from llmserver.chat_context import select_notes
from llmserver.admission import AGING_SECONDS, Rotation, Ticket, WORKLOADS
from llmserver.scheduler import Scheduler


def test_stable_notes_with_room():
    memory = dict(version=2, records=[dict(kind="fact", text="Port 5511"), dict(kind="fact", text="Code 123")])
    assert select_notes(memory, "Code", "large", 100) == select_notes(memory, "Port", "large", 100)
    assert "Code" in select_notes(memory, "Code", "large", 18)


def test_batch_profiles_and_fallback(monkeypatch):
    sample = dict(total_mib=10240, used_mib=1024)
    assert tuning.gpu_batches(2, sample) == (None, None)
    assert tuning.gpu_batches(4, sample) == (512, 128)
    assert tuning.gpu_batches(3, dict(sample, used_mib=4096)) == (512, 128)
    calls = []

    def start(exe, model, ctx, layers, extra, *args, **kwargs):
        calls.append(extra)
        if len(calls) == 1:
            raise RuntimeError("out of memory")
        return SimpleNamespace()

    monkeypatch.setattr(backends, "LlamaServerBackend", start)
    monkeypatch.setattr(backends, "gpu_sample", lambda: sample)
    args = SimpleNamespace(llama_server="engine", model="main", gpu_layers=-1, auto_batch=True,
                           parallel=4, ctx=16384, llama_args="", log_dir=None, mmproj=None, prompt_cache_mb=0)
    backend = backends.load_backend(args)
    assert calls == ["--batch-size 512 --ubatch-size 128", "--batch-size 256 --ubatch-size 64"]
    assert backend.ubatch_size == 64
    args.batch_size, args.ubatch_size = 1024, 256
    assert backends.load_backend(args).batch_size == 1024
    args.gpu_layers, args.batch_size = 0, None
    assert backends.load_backend(args).batch_size == 128  # its own profile is for GPUs


def test_cache_accounting():
    metrics = Scheduler(SimpleNamespace(ctx=4000), 64, 2).metrics
    metrics.output(dict(usage=dict(prompt_tokens=55, prompt_tokens_details=dict(cached_tokens=40))), "summary")
    assert metrics.by_workload["summary"] == dict(tokens=55, cached=40, hits=1, prompts=1)
    assert metrics.by_workload["interactive"]["tokens"] == 0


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
