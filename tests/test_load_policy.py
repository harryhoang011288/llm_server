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


def test_fresh_background_work_briefly_yields_to_interactive_peak():
    s = Scheduler(SimpleNamespace(ctx=8192), 64, 1)
    jobs = [Ticket(str(i), "background") for i in range(3)]
    chat = Ticket("human")
    s.rotation.cursor = 6
    s._queue.extend([*jobs, chat])
    s._wake()
    assert s.interactive_pressure and s._winner(s._order()) is chat
    jobs[0].since -= 2
    assert s._winner(s._order()) is jobs[0]
    s._queue.remove(chat)
    s._wake()
    assert not s.interactive_pressure


def test_workload_limits_apply_before_reservation(make_server):
    from conftest import FAKE_ENGINE, saved_summary

    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf",
                    env={"LLM_BACKGROUND_PROMPT_TOKENS": "80", "LLM_BACKGROUND_MAX_TOKENS": "2",
                         "LLM_SUMMARY_MAX_TOKENS": "3"})
    path = "/app/v1/runs"
    body = {"messages": [{"role": "user", "content": "hello " * 100}], "max_tokens": 35}
    rejected = s.post(path, json=body)
    assert rejected.status_code == 413 and "background" in rejected.text
    assert not s.engine_requests()
    assert s.post("/v1/chat/completions", json=body).status_code == 200
    body["messages"][0]["content"] = "short"
    created = s.post(path, json=body)
    assert created.status_code == 202
    events = s.get(path + "/" + created.json()["run_id"] + "/events").text
    assert "run.incomplete" in events and '"finish_reason": "length"' in events
    path, summary = saved_summary(s.client)
    assert s.post(path, json=summary).status_code == 200
    # The background plan tries to continue the short reply under the same cap.
    assert [(r["role"], r["max_tokens"]) for r in s.engine_requests()] == [
        ("user", 35), ("user", 2), ("assistant", 2), ("user", 3)]


def test_engine_timings():
    s = Scheduler(SimpleNamespace(ctx=4000), 64, 2)
    s.metrics.output({"_engine_ms": (250, 500)}, "summary")
    s.metrics.output({"_engine_ms": (None, -1)}, "summary")
    assert list(s.metrics.samples["summary_prefill_seconds"]) == [.25]
    assert list(s.metrics.samples["summary_decode_seconds"]) == [.5]
