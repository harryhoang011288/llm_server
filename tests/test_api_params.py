"""OpenAI/Ollama request options reach the engine, and bad requests get 4xx instead of 500."""
from conftest import FAKE_ENGINE


def test_stop_seed_and_response_format_reach_the_engine(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    fmt = {"type": "json_object"}
    assert s.chat(stop=["5"], seed=42, response_format=fmt).is_success
    assert s.engine_requests()[-1]["extras"] == {"stop": ["5"], "seed": 42, "response_format": fmt}
    assert s.chat(stop="END").is_success  # a single string is sent as a list
    assert s.engine_requests()[-1]["extras"] == {"stop": ["END"]}
    text, _ = s.stream(stop=["x"], seed=7)
    assert s.engine_requests()[-1]["extras"] == {"stop": ["x"], "seed": 7}
    assert s.chat(response_format={"type": "text"}).is_success  # the default: nothing to send
    assert s.engine_requests()[-1]["extras"] == {}
    msgs = [{"role": "user", "content": "hi"}]
    assert s.post("/api/chat", json={"messages": msgs, "stream": False,
                                     "options": {"stop": ["5"], "seed": 3}}).is_success
    assert s.engine_requests()[-1]["extras"] == {"stop": ["5"], "seed": 3}


def test_bad_requests_are_client_errors(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    before = len(s.engine_requests())
    for body, code in [
        ({"messages": []}, 400),
        ({"messages": [{"role": "system", "content": "only rules"}]}, 400),
        ({"messages": [{"role": "assistant", "content": "hello"}]}, 400),
        ({"messages": [{"role": "wizard", "content": "hi"}]}, 400),
    ]:
        r = s.post("/v1/chat/completions", json=body)
        assert r.status_code == code, (body, r.text)
    for bad in ({"max_tokens": 0}, {"max_tokens": -1}, {"max_completion_tokens": 0}, {"temperature": -1},
                {"temperature": 2.5}, {"top_p": 1.5}, {"seed": "x"}, {"stop": ["a"] * 17}):
        assert s.chat(**bad).status_code == 422, bad
    r = s.post("/v1/chat/completions", content=b'{"messages":[{"role":"user","content":"hi"}],"temperature":NaN}',
               headers={"Content-Type": "application/json"})
    assert r.status_code == 422, r.text
    assert s.chat(n=2).status_code == 400
    assert s.chat(n=1).is_success
    assert s.chat(logprobs=True).status_code == 400
    assert s.chat(response_format={"type": "xml"}).status_code == 400
    assert s.post("/api/chat", json={"messages": [], "stream": False}).status_code == 400
    assert s.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}], "stream": False,
                                     "options": {"seed": 1.5}}).status_code == 400
    assert len(s.engine_requests()) == before + 1  # only the n=1 request reached the engine


def test_engine_refusal_is_a_400(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    r = s.chat("engine rejects this")
    assert r.status_code == 400, r.text
    assert "Failed to load image" in r.text
    r = s.post("/api/chat", json={"messages": [{"role": "user", "content": "engine rejects this"}], "stream": False})
    assert r.status_code == 400, r.text
    assert s.chat().is_success  # the engine is still fine afterwards
