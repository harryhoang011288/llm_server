"""Grounding invariants that don't depend on a running language model."""
from llmserver.grounding import evidence_budget, local_query, rerank, select_evidence
from llmserver import websearch
from tools.benchmark_grounding import passed, run


def test_replay_all_categories(tmp_path):
    report = run(tmp_path)
    assert passed(report)
    assert report["metrics"]["first"] == 225
    assert report["metrics"]["hit"] == 250
    assert not passed(dict(report, rows=[]))
    assert not passed(report, dict(report, metrics={**report["metrics"], "correct": 1}))


def test_corrected_subject_and_ambiguous_followups():
    def follow(previous, query="its port"):
        return local_query(query, [{"role": "user", "content": previous}, {"role": "assistant", "content": "Oracle9"},
                                   {"role": "user", "content": query}])
    assert follow("Configure PostgreSQL") == "PostgreSQL its port"
    assert follow("Configure PostgreSQL or MySQL") == "its port"
    assert follow("Configure PostgreSQL", "firewall") == "firewall"
    assert follow("Configure PostgreSQL", "what about E731") == "what about E731"
    assert follow("API key: Secret42") == "its port"
    assert follow("Earlier chat notes\nCorrections · Service = Raven42\n\nCurrent conversation:\nOK",
                  "cổng của nó") == "Raven42 cổng của nó"


def test_rank_and_clip_identifiers_without_partial_matches():
    rows = [(0, "a", "old", "A", 2, "release v3.1.40"), (1, "b", "v3.1.4", "A", 3, "release notes")]
    scores = {0: .018, 1: .016}
    rerank("release v3.1.4", ["release"], rows, scores)
    assert scores[1] > scores[0]
    hits = [dict(name="manual", text="Note. " * 135 + "E731 port 3000", page=2),
            dict(name="update", text="E731 port 3100", page=4),
            dict(name="other", text="E7310 port 8000", page=8)]
    parts = select_evidence(hits, "E731 port", 400)
    assert [r["page"] for r in parts] == [2, 4]
    assert "3000" in parts[0]["text"] and "3100" in parts[1]["text"]
    assert sum(len(r["text"]) for r in parts) <= 400
    assert not select_evidence(hits, "E732", 500)
    assert evidence_budget(4096, [{"content": "x" * 9000}], 1024) < evidence_budget(4096, [], 1024)


def test_web_ranking_keeps_query_and_fetch_limits(monkeypatch):
    calls = []
    def search(q):
        calls.append(q)
        return [dict(url=f"https://example.org/{i}", title=title, snippet="manual")
                for i, title in enumerate(["E7311", "E731", "old", "other"])]
    monkeypatch.setattr(websearch, "search_one", search)
    monkeypatch.setattr(websearch, "fetch_page_text", lambda url: "read")
    results = websearch.web_search("E731 fix")
    assert calls == ["E731 fix"]
    assert [r["title"] for r in results] == ["E731", "E7311", "old", "other"]
    assert sum(bool(r.get("text")) for r in results) == 3
