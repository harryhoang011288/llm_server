"""Check the load driver against representative HTTP and streaming results."""
from collections import Counter

import httpx
import pytest

from tools.load_peak import MIX, Overloaded, drained, percentile, request, soak


def test_soak_validates_drain_and_reuses_cohorts(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from tools import load_peak

    state = dict(active=0, waiting=0, returning=0, inference_occupied=0, parked=0, storage={},
                 engine_restarts=0, embedding_restarts=0, workers={"document": dict(active=0)}, database={})
    assert drained(state)
    assert not drained(dict(state, storage={"pending_usage": 1}))
    assert not drained(dict(state, workers={"document": dict(active=0, waiting=1)}))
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


def test_mix_and_percentiles():
    assert Counter(MIX) == dict(chat=10, calculator=4, knowledge=3, office=2, summary=1)
    assert percentile(list(range(20))) == 18
    assert percentile([]) is None


def test_load_driver_inherits_server_queue_and_keeps_explicit_zero():
    from types import SimpleNamespace
    from tools.load_peak import engine_options

    args = SimpleNamespace(parallel=1, ctx=8192, queue=None, batch_size=None, ubatch_size=None)
    assert "--max-queue" not in engine_options(args)
    args.queue = 0
    assert engine_options(args)[-2:] == ["--max-queue", 0]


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
    frames = ['data: {"choices":[{"delta":{"content":"7006652"}}]}', 'data: [DONE]']

    def respond(req):
        return httpx.Response(200, text="\n\n".join(frames))

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
        assert not request(client, {}, "calculator", 0, b"", {})[0]
        frames.insert(0, 'data: {"search":{"tool":"calculator","status":"done"}}')
        assert request(client, {}, "calculator", 0, b"", {})[0]
        frames.pop()
        with pytest.raises(ValueError):
            request(client, {}, "calculator", 0, b"", {})
        frames[:] = ['data: {"type":"run.failed","error":{"message":"Server busy, try again shortly"}}']
        with pytest.raises(Overloaded):
            request(client, {}, "chat", 1, b"", {})
