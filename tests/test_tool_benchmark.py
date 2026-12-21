"""Exercise the real tool loop with scripted predictions, including scoring misses."""
import json
import subprocess
import sys

import httpx

from tools import benchmark_tools as bench


def test_tool_replay(tmp_path):
    path = tmp_path / "tools.json"
    subprocess.run([sys.executable, "tools/benchmark_tools.py", "--output", str(path)], check=True)
    report = json.loads(path.read_text(encoding="utf8"))
    assert report["model"] is None and report["scores"]["success"] == [280, 280]
    assert len({r["prompt"] for r in report["rows"]}) == 280
    assert sum(r["lang"] == "vi" for r in report["rows"]) == 140


def test_bad_prediction():
    case = next(bench.cases())
    catalog = [bench.ToolRegistry(None, None).tools["calculator"]]

    def fake(request):
        body = json.loads(request.content)
        msg = (dict(tool_calls=[bench.call("calculator", {"expression": "1"})])
               if body["messages"][-1]["role"] == "user" else dict(content="wrong"))
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    with httpx.Client(transport=httpx.MockTransport(fake), base_url="http://localhost") as client:
        row = bench.evaluate(case, catalog, client)
        assert row["selected"] and not row["success"] and not row["arguments"] and not row["answer"]


def test_calculator_equivalence_is_limited_to_formatting():
    expected = {"expression": "26*12"}
    for expr in ("26 * 12", " 26×12 "):
        assert bench.matches("calculator", {"expression": expr}, expected)
    for expr in ("12*26", "312", "2 6*12", "26*11", "26+12", "26*12+0"):
        assert not bench.matches("calculator", {"expression": expr}, expected)
    assert not bench.matches("calculator", dict(expected, extra=1), expected)


def test_template_language_and_format():
    en = dict(kind="invoice", language="en")
    vi = dict(kind="invoice", language="vi")
    assert bench.matches("excel_template", dict(kind="invoice"), en)
    assert bench.matches("excel_template", vi, vi)
    for wrong in (en, dict(kind="invoice"), dict(vi, format="usd"), dict(vi, kind="inventory")):
        assert not bench.matches("excel_template", wrong, vi)
    assert bench.template_headers(en)[0] == "Item"
    assert bench.template_headers(vi)[0] == "Mặt hàng"


def test_handler_output_required_even_when_model_echoes_code(monkeypatch):
    registry = bench.ToolRegistry(None, None)
    monkeypatch.setattr(bench, "calculate", lambda expr: "wrong")
    monkeypatch.setattr(bench, "template_headers", lambda args: ["Wrong sheet"])
    for name in ("calculator", "excel_template"):
        case = next(c for c in bench.cases() if c["steps"] and c["steps"][0][0] == name)
        row = bench.evaluate(case, [registry.tools[name]])
        assert row["arguments"] and row["answer"]
        assert not row[name + "_output"] and not row["success"] and not row["result_present"]
