"""Check the load driver against representative HTTP and streaming results."""
from collections import Counter
import json
import threading
from types import SimpleNamespace

import httpx
import pytest

from tools.load_peak import MIX, Overloaded, drained, fixed_rate, measure, percentile, request, soak


def test_soak_validates_drain_and_reuses_cohorts(monkeypatch, tmp_path):
    from tools import load_peak

    state = dict(active=0, waiting=0, returning=0, inference_occupied=0, parked=0, storage={},
                 engine_restarts=0, embedding_restarts=0, workers={"document": dict(active=0)}, database={})
    assert drained(state)
    assert not drained(dict(state, storage={"pending_usage": 1}))
    assert not drained(dict(state, workers={"document": dict(active=0, waiting=1)}))
    for field in ("queue_reserved_places", "queue_waiting_bytes", "restart_waiting_bytes"):
        assert not drained(dict(state, **{field: 1}))
    calls = []

    def stage(client, keys, doc, users, spread, offset, turn):
        calls.append((offset, turn))
        return dict(correct=users, p95_ms=100)

    response = httpx.Response(200, request=httpx.Request("GET", "http://localhost"), json=state)
    server = SimpleNamespace(dir=tmp_path, get=lambda url: response)
    monkeypatch.setattr(load_peak, "stage", stage)
    monkeypatch.setattr(load_peak, "time", SimpleNamespace(monotonic=lambda: len(calls) * 5))
    args = SimpleNamespace(users=[50], spread=0, output=tmp_path / "out", soak_minutes=1)
    soak(server, None, [], None, args)
    assert len(args.output.read_text().splitlines()) == 12
    assert calls[9:11] == [(450, 0), (0, 1)]


def test_fixed_rate_overlaps_requests_and_reports_in_submission_order(monkeypatch, tmp_path):
    from tools import load_peak

    now = 100
    second = threading.Event()
    sent = {}

    def sleep(seconds):
        nonlocal now
        now += seconds

    def record(client, key, doc, kind, user, index, scheduled):
        sent[index] = (scheduled, key, kind)
        if index == 0:
            assert second.wait(5)
        if index == 1:
            second.set()
        return dict(sequence=index, correct=True, first_ms=10, ms=20)

    monkeypatch.setattr(load_peak, "measure", record)
    monkeypatch.setattr(load_peak, "time", SimpleNamespace(sleep=sleep, perf_counter=lambda: now, monotonic=lambda: now))
    state = dict(active=0, waiting=0, returning=0, inference_occupied=0, parked=0, storage={}, workers={},
                 engine_restarts=0, embedding_restarts=0, database={})
    response = httpx.Response(200, request=httpx.Request("GET", "http://localhost"), json=state)
    server = SimpleNamespace(get=lambda url: response)
    args = SimpleNamespace(users=[2], rate=.05, output=tmp_path / "rate.jsonl", soak_minutes=1)
    fixed_rate(server, None, ["a", "b"], b"doc", args)
    result = json.loads(args.output.read_text().splitlines()[-1])
    assert sent == {0: (100, "a", "chat"), 1: (120, "b", "calculator"), 2: (140, "a", "chat")}
    assert result["elapsed"] == 60 and result["offered"] == result["correct"] == 3
    assert [c["sequence"] for c in result["cases"]] == [0, 1, 2]


def test_fixed_rate_counts_office_refusal_without_retries():
    calls = []

    def refuse(req):
        calls.append(req)
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://localhost") as client:
        row = measure(client, "key", b"doc", "office", 0, 1, scheduled=0)
    assert len(calls) == 1 and row["error"] == "503"


@pytest.mark.parametrize("status, payload, expected", [
    (503, {"detail": "Server busy with your other requests, try again shortly"}, "queue_full"),
    (503, {"error": {"code": "queue_timeout"}}, "queue_timeout"),
    (503, {"error": {"code": "model_loading"}}, "503"),
    (200, {"type": "run.failed", "error": {"code": "queue_timeout"}}, "queue_timeout"),
    (200, {"error": {"code": "queue_full"}}, "queue_full"),
])
def test_load_driver_tells_deadline_from_capacity_even_after_headers(status, payload, expected):
    def respond(req):
        if status == 200:
            return httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")
        return httpx.Response(status, json=payload)

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
        row = measure(client, "key", b"", "chat", 0, 1, scheduled=0)
    assert row["error"] == expected


def test_mix_and_percentiles():
    assert Counter(MIX) == dict(chat=10, calculator=4, knowledge=3, office=2, summary=1)
    assert percentile(list(range(20))) == 18
    assert percentile([]) is None


def test_load_driver_inherits_server_queue_and_keeps_explicit_zero():
    from tools.load_peak import engine_options

    args = SimpleNamespace(parallel=1, ctx=8192, queue=None, batch_size=None, ubatch_size=None)
    assert "--max-queue" not in engine_options(args)
    args.queue = 0
    assert engine_options(args)[-2:] == ["--max-queue", 0]


def test_mixed_workload_member_can_find_synthetic_document(make_server):
    from tools.load_peak import fixtures

    s = make_server("--model", "echo")
    keys, doc = fixtures(s, 2)
    assert request(s.client, {"X-API-Key": keys[0]}, "knowledge", 0, doc, {})[0]
    assert request(s.client, {"X-API-Key": keys[1]}, "summary", 1, doc, {})[0]


def test_plain_cpu_probe_requires_a_complete_reply():
    frames = ['data: {"choices":[{"delta":{"content":"story"}}]}', 'data: [DONE]']

    def respond(req):
        return httpx.Response(200, text="\n\n".join(frames))

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
        with pytest.raises(ValueError):
            request(client, {}, "plain", 0, None, {})
        frames.insert(1, 'data: {"choices":[{"finish_reason":"length"}]}')
        row = {}
        assert request(client, {}, "plain", 0, None, row)[0] and row["answer"] == "story"


def test_driver_rejects_wrong_tool_and_partial_answers():
    frames = ['data: {"choices":[{"delta":{"content":"7006652"}}]}',
              'data: {"choices":[{"finish_reason":"stop"}]}', 'data: [DONE]']

    def respond(req):
        return httpx.Response(200, text="\n\n".join(frames))

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
        assert not request(client, {}, "calculator", 0, b"", {})[0]
        frames.insert(0, 'data: {"search":{"tool":"calculator","status":"done"}}')
        assert request(client, {}, "calculator", 0, b"", {})[0]
        terminal = frames.pop(-2)
        with pytest.raises(ValueError):
            request(client, {}, "calculator", 0, b"", {})
        frames.insert(-1, terminal)
        frames.pop()
        with pytest.raises(ValueError):
            request(client, {}, "calculator", 0, b"", {})
        frames[:] = ['data: {"type":"run.failed","error":{"message":"Server busy, try again shortly"}}']
        with pytest.raises(Overloaded):
            request(client, {}, "chat", 1, b"", {})
