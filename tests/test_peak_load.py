"""Check the load driver against representative HTTP and streaming results."""
from collections import Counter

import httpx
import pytest

from tools.load_peak import MIX, Overloaded, percentile, request


def test_mix_and_percentiles():
    assert Counter(MIX) == dict(chat=10, calculator=4, knowledge=3, office=2, summary=1)
    assert percentile(list(range(20))) == 18
    assert percentile([]) is None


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
