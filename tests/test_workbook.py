import openpyxl
import pytest
from tools.workbook_cases import Upload, binary, modify
from office_tools import analyze_table as at, inspection
from conftest import FAKE_ENGINE


def sample(rows):
    b = openpyxl.Workbook()
    for r in rows:
        b.active.append(r)
    return binary(b)


def test_formula_status():
    raw = sample([["ID", "Amount"], ["001", 10], ["002", "=20+5"]])
    args = dict(operation="total", column="Amount")
    out = at.run(args, Upload(raw))
    assert "B3" in out and "INCOMPLETE" in out and "**10**" not in out
    raw = modify(raw, "xl/worksheets/sheet1.xml", lambda b: b.replace(b"<v></v>", b"<v>25</v>"))
    out = at.run(args, Upload(raw))
    assert "**35**" in out and "stale" in out and "exact" not in out
    assert "001" in at.run(dict(operation="rows", where="ID = 001"), Upload(raw))


def test_selected_region():
    raw = sample([["Region", "Units"], ["N", 2], ["Region", "Units"], ["S", 3], ["Grand Total", 5]])
    args = dict(operation="total", column="Units")
    assert "INCOMPLETE" in at.run(args, Upload(raw))
    assert "**5**" in at.run(dict(**args, range="A1:B4"), Upload(raw))
    raw = sample([["Order", "Q1", None], ["ID", "Net", "Tax"], ["001", 15, 3]])
    assert "**15**" in at.run(dict(operation="total", column="Q1 / Net", range="A1:C3", header_rows=2), Upload(raw))


def test_regions_and_errors():
    raw = sample([["ID", "Net"], ["001", 12], [], ["ID", "Net"], ["002", 6]])
    assert "INCOMPLETE" in at.run(dict(operation="total", column="Net"), Upload(raw))
    assert inspection.inspect(raw)["sheets"][0]["regions"] == ["A1:B2", "A4:B5"]
    raw = sample([["ID", "Net"], ["001", "#DIV/0!"]])
    assert "INCOMPLETE" in at.run(dict(operation="describe"), Upload(raw))
    with pytest.raises(ValueError):
        at.run(dict(operation="describe", range="1:100"), Upload(raw))


def test_inspection_api(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    assert not next(t for t in s.get("/api/tools").json()["tools"] if t["name"] == "inspect_workbook")["enabled"]
    s.client.patch("/api/tools/inspect_workbook", json={"enabled": True}).raise_for_status()
    raw = sample([["ID", "Amount"], ["001", "=20+5"]])
    upload = s.post("/v1/files/extract", files={"file": ("a.xlsx", raw)}, data={"keep": "true"}).json()
    assert "formula result unavailable" in upload["text"]
    s.chat('tool:inspect_workbook {"file":"a.xlsx"}', server_tools=["inspect_workbook"], file_ids=[upload["id"]])
    assert "uncached" in s.engine_requests()[-1]["tool_text"]
