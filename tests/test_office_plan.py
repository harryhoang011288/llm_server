"""Shared planning, restricted recovery, and checks on generated artifacts."""
import asyncio
from io import BytesIO
from threading import Event

import pytest
from openpyxl import Workbook, load_workbook

from conftest import FAKE_ENGINE
from llmserver.office_agent import run
from llmserver.office_chat import OfficeChat
from llmserver.office_route import route
from llmserver.office_mcp import OfficeError, execute, operations
from llmserver.office_plan import align_columns, recover_read, sheet_choice
from llmserver.office_verify import run as verify
from llmserver.planning import PlanOptions
from test_office_chat import PLANNED, REPORT, SCRIPT, STEPS, done
from test_office_mcp import PUBLIC, sales, upload, verify_report


def test_native_planner(make_server, tmp_path):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    source = tmp_path / "Sales.xlsx"
    source.write_bytes(sales())
    calls = []
    result = asyncio.run(run(server.url, REPORT + SCRIPT, plan=True, upload=source,
                             trace=lambda name, result: calls.append(name)))
    assert calls == [PUBLIC[n] for n in STEPS]
    assert [e["selection"] for e in result["events"]] == ["bound", "model", "model", "model", "bound"]
    assert len(server.engine_requests()) == 3
    assert result["steps"][1]["mode"] == "aggregate"
    assert all(s["criterion"] and s["output"] and "inputs" in s for s in result["steps"][:-1])
    assert "1,900" in result["answer"]
    verify_report(server, *result["artifacts"][-2:])


def test_filter_report_dependencies():
    text = "filter sales.xlsx to revenue over 1000, create a chart and a word report with a pdf copy."
    messages = [{"role": "user", "content": text}]
    chat = OfficeChat.from_inputs(messages, operations(), [dict(id="source123", name="Sales.xlsx")], False)
    _, plan = chat.prepare(PlanOptions("standard", preview=True))
    assert [s["output"] for s in plan["steps"][:-1]] == ["xlsx", "png", "docx", "converted copy"]
    assert plan["steps"][3]["depends_on"] == ["1", "2", "3"]
    chat.results["data_filter"] = dict(file_id="filtered", saved_rows=2, matched_rows=2, columns=["A", "B"])
    chat.results["chart_create"] = dict(file_id="image123")
    _, args = chat.spec("word_create")
    assert args["data_file_id"] == "filtered" and args["chart_file_id"] == "image123"
    assert not route("do not create a report or filter the rows", {"xlsx"})


def test_worksheet_recovery_and_approval(make_server):
    server = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    book = load_workbook(BytesIO(sales()))
    book.create_sheet("Budget").append(["Cost"])
    buf = BytesIO()
    book.save(buf)
    opts = dict(**PLANNED, office_file_ids=[upload(server, "Results.xlsx", buf.getvalue())])
    prompt = "Profile missing values in the Revenue column in Results.xlsx."
    text, events = server.stream(prompt, **opts)
    assert "Revenue — 0 missing, 7 numeric" in text
    assert done(events)[0]["retry"] and done(events)[0]["recovery"]
    text, events = server.stream("Read cells A1:B2 on worksheet sales.", **opts)
    assert '"Design"' in text and done(events)[0]["retry"]
    text, events = server.stream("Profile missing values in Results.xlsx.", **opts)
    assert "Specify one sheet" in text and not done(events)
    plan = server.chat(prompt, plan_preview=True, **opts).raise_for_status().json()
    approved = [dict(tool=n, label=l) for n, l in zip(plan["plan_tools"], plan["plan"])]
    text, events = server.stream(prompt, approved_plan=approved, **opts)
    assert "Specify one sheet" in text and not done(events)
    assert not server.engine_requests()


def test_no_ambiguous_or_partial_header_binding():
    one = dict(sheet="Sales", columns=2, first_30_headers=["Dept", "Revenue"])
    two = dict(sheet="Costs", columns=2, first_30_headers=["Dept", "Expenses"])
    assert sheet_choice("sum revenue", [one, two]) == one
    assert sheet_choice("sum revenue in a table", [one, two]) == one
    assert sheet_choice("group by dept", [one, two]) is None
    assert sheet_choice("Revenue on sheet Missing", [one, two], "Sales") is None
    assert sheet_choice("Revenue", [one, dict(two, columns=40)]) is None
    args = dict(group_by="dept", column="revenue")
    align_columns(args, one)
    assert args == dict(group_by="Dept", column="Revenue")
    with pytest.raises(ValueError):
        align_columns(dict(column="Cost"), one)


def test_read_only_repair_is_scoped():
    prompt = "Read page 2 of the PDF and give the invoice number."
    assert route(prompt.lower(), {"pdf"})[0][0] == "pdf_read"
    args = dict(file_id="source123", page_number=2)
    empty = dict(success=True, data=dict(characters=0, text=""))
    cancel = Event()

    def repair(name, allowed, q=prompt):
        return recover_read(name, args, empty, q, allowed, None, cancel)

    assert repair("pdf_read", operations())[:2] == ("pdf_ocr", args)
    assert not repair("pdf_read", {})
    assert not repair("pdf_read", operations(), "Read 3 characters")
    assert not repair("word_create", operations())
    cancel.set()
    assert not repair("pdf_read", operations())


class NeverSave:
    def save(self, *args):
        pytest.fail("Unverified output was published")

    def get(self, file_id):
        return dict(name="Sales.csv")

    def read(self, *args):
        return b"Dept,Amount\nSales,20\nSales,30\n"


def test_semantic_failure_prevents_publication():
    def data_aggregate(store, **args):
        book = Workbook()
        book.active.append(["Dept", "Sum of Amount"])
        book.active.append(["Sales", 51])
        buf = BytesIO()
        book.save(buf)
        store.save("Summary", "xlsx", buf.getvalue())
        return dict(columns=["Dept", "Sum of Amount"], saved_rows=1)

    params = dict(file_id="source123", sheet="", group_by="Dept", column="Amount",
                  operation="sum", order="desc", limit=10)
    with pytest.raises(OfficeError, match="group totals"):
        verify(data_aggregate, NeverSave(), params, True)
    result = execute(operations()["ppt_create"], dict(title="Q4", content="## Data\nSales", expected_slide_count=5),
                     NeverSave())
    assert result["error"]["code"] == "VERIFICATION_FAILED"
    assert "requested slide count" in result["error"]["message"]
