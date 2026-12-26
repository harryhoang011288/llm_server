"""Checks of a finished answer: arithmetic, sources, what the API reports."""
from llmserver.verification import AnswerCheck, arithmetic, clarification


def test_local_checks():
    assert arithmetic("Tính 12 × 4 bằng bao nhiêu?") == "48"
    for q in ("2026-01-01", "2**900", "2/0", "print(3)", "one", None):
        assert arithmetic(q) is None
    assert clarification("Đổi 7 kg").startswith("Bạn")
    assert not clarification("Convert 5 kg to lb")
    check = AnswerCheck("7*6", True)
    check.add("<think>42</think>43")
    assert "mismatch" in check.report()[0]
    assert AnswerCheck("7*6", False).report() == []


def test_source_audit():
    check = AnswerCheck("", False)
    check.add({"search": {"kind": "docs", "results": [{"n": 1, "passage": "Port 8345"}]}})
    check.add("Port 8345 [1].\n")
    assert check.report() == []
    check.add("Port 8346 [1].\nPort 3 [2].")
    assert len(check.report()) == 2


def test_api_verification(make_server):
    s = make_server("--model", "echo")
    opts = dict(server_tools=["calculator"], verify_answers=True)
    assert s.chat("7*6", **opts).json()["verification"] == ["Calculator result: 42"]
    assert "verification" not in s.chat("7*6").json()
    assert any(e.get("verification") for e in s.stream("7*6", **opts)[1])
    assert "Which unit" in s.chat("Convert 8 kg", server_tools=["convert_units"]).json()["choices"][0]["message"]["content"]
