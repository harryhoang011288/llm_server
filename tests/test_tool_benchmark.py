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
