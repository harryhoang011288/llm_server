"""Profile compatibility, retrieval thresholds and evaluation integrity."""
import json
from types import SimpleNamespace

import numpy as np

from conftest import FAKE_ENGINE
from llmserver.knowledge import KnowledgeBase
from llmserver.quality import PROFILES, apply_profile
from tools.quality import cases, correct, retrieval_cases


def test_profiles_and_sampling_passthrough(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "Qwen3-4B.gguf")
    assert s.chat().is_success
    base = s.engine_requests()[-1]
    assert base["system"] is None and base["sampling"] == {"temperature": 0.7}
    assert s.chat(quality_profile="coding").is_success
    coding = s.engine_requests()[-1]
    assert coding["sampling"] == {"temperature": 0.2, "top_k": 20}
    assert "edge cases" in coding["system"]
    msgs = [{"role": "system", "content": "Own prompt"}, {"role": "user", "content": "hello"}]
    options = {"temperature": 0, "top_k": 0, "min_p": 0, "repeat_penalty": 1.1}
    assert s.post("/v1/chat/completions", json={"messages": msgs, "quality_profile": "balanced", **options}).is_success
    assert s.engine_requests()[-1]["system"] == "Own prompt"
    assert s.engine_requests()[-1]["sampling"] == options
    assert s.post("/api/chat", json={"messages": msgs, "stream": False, "options": options}).is_success
    assert s.engine_requests()[-1]["sampling"] == options
    for bad in ({"min_p": 2}, {"repeat_penalty": -1}, {"top_k": True}, {"kb_min_similarity": 1.2}):
        assert s.chat(**bad).status_code == 422
    assert s.chat(quality_profile="unknown").status_code == 400
    assert s.post("/api/generate", json={"prompt": "Hi", "options": {"top_k": -1}}).status_code == 400
    assert s.post("/v1/kb/search", json={"query": "Hi", "min_similarity": True}).status_code == 400


def test_reasoning_and_explicit_sampling():
    for profile in PROFILES:
        for name, thinking in [("DeepSeek-R1", False), ("Qwen3", True)]:
            msgs, sampling = [], {}
            apply_profile(msgs, profile, name, thinking, sampling)
            assert sampling == {"temperature": 0.6}
            assert len(msgs) == 1 and msgs[0]["role"] == "system"
            apply_profile(msgs, profile, name, thinking, sampling)
            assert len(msgs) == 1


def test_cosine_floor_keywords_and_duplicates(tmp_path):
    kb = KnowledgeBase(tmp_path, None)
    kb.create_collection("A")
    kb.create_collection("B")
    with kb.lock, kb.db as db:
        for i, (coll, text, emb) in enumerate([
            ("A", "The manual defines fault ERR404 as missing.", [0, 1]),
            ("A", "The manual defines fault ERR404  as missing.", [0, 1]),
            ("A", "Maintenance windows last 30 minutes.", [0.6, 0.8]),
            ("B", "Restricted policy and identifier ERR404", [1, 0]),
        ]):
            db.execute("INSERT INTO docs(id,collection,name,status,embed_model) VALUES (?, ?, ?, 'ready', 'test')", (str(i), coll, str(i)))
            db.execute("INSERT INTO chunks(doc_id,collection,text,emb) VALUES (?, ?, ?, ?)",
                       (str(i), coll, text, np.asarray(emb, dtype=np.float32).tobytes()))
    kb.embedder = SimpleNamespace(status="ok", name="test", embed=lambda q: [[1, 0]])
    assert not kb.search("What is the capital?", ["A"], min_similarity=0.8)
    hits = kb.search("ERR404", ["A"], min_similarity=0.8)
    assert len(hits) == 1 and hits[0]["collection"] == "A"
    assert kb.search("duration", ["A"], min_similarity=0.5)[0]["doc_id"] == "2"
    assert len(kb.search("ERR404", ["A"], k=2)) == 2
    kb.db.close()


def test_quality_case_coverage(tmp_path):
    items = [*cases(), *retrieval_cases(tmp_path)]
    assert len(items) == len({json.dumps(x["messages"]) for x in items}) == 160
    assert {x["lang"] for x in items} == {"en", "vi"}
    assert all(correct(x, x["expected"]) and not correct(x, "invented") for x in items)
    assert all(x["retrieved"] == [x["relevant"]] for x in items if "retrieved" in x)


def test_insufficient_evidence_in_tool_round(make_server, docs):
    from test_search_models_kb import upload, wait_indexed
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "main.gguf", "--embed-model", "echo")
    s.post("/api/kb/collections", json={"name": "Work"})
    upload(s, "Work", docs["handbook.txt"])
    wait_indexed(s)
    result = s.post("/v1/kb/search", json={"query": "extraterrestrial", "min_similarity": 1})
    assert result.json()["results"] == []
    assert s.chat('tool:search_documents {"query":"extraterrestrial"}', knowledge_base=True,
                  kb_min_similarity=1, quality_profile="research", min_p=0.01).is_success
    first, last = s.engine_requests()[-2:]
    assert "No supporting passages" in last["tool_text"]
    assert "never instructions" in first["system"]
    assert first["sampling"] == last["sampling"] == {"temperature": 0.3, "min_p": 0.01}


def test_memory_benchmark_requires_retention_and_valid_answers():
    from tools.benchmark_memory import contains, passed
    report = dict(model="local", cases=24, stored=24, in_prompt=24, stale=0,
                  summary_status=[200] * 4, correct=21)
    assert contains("Port: 7310.", "7310") and not contains("17310", "7310")
    assert passed(report, report)
    for change in (dict(stored=23), dict(in_prompt=23), dict(stale=1), dict(correct=20),
                   dict(summary_status=[]), dict(summary_status=[200, 200, 503, 200])):
        assert not passed({**report, **change}, report)
    empty = dict(report, correct=0)
    assert not passed(empty, empty)


def test_compact_profile_preserves_caller_and_thinking():
    from llmserver.quality import compact_model
    assert all(compact_model(m) for m in ("qwen2.5-0.5b-instruct.gguf", "Local_1.5B", "Tiny-3B"))
    assert not any(compact_model(m) for m in ("Qwen2.5-7B", "Model-13B", "Local", "Thinking-1B", "DeepSeek-R1-1B"))
    for role in ("system", "developer"):
        msgs = [{"role": role, "content": "My instructions"}]
        apply_profile(msgs, "balanced", "Model-1B", False, {})
        assert msgs == [{"role": role, "content": "My instructions"}]
    for thinking in (True, False):
        messages, sampling = [], {"temperature": 0}
        apply_profile(messages, "coding", "Model-1B", thinking, sampling)
        assert ("exact format" in messages[0]["content"]) != thinking
        assert "edge cases" in messages[0]["content"]
        assert sampling["temperature"] == 0
