"""Execute bilingual Office plans against local workers and inspect each dependency."""
from io import BytesIO
from threading import Event
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook, load_workbook

from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import execute, operations
from llmserver.office_plan import valid_output
from llmserver.planning import PlanOptions
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store


def planned(prompt, files, tools=None):
    return OfficeChat.from_inputs([{"role": "user", "content": prompt}], tools or operations(), files, False)


def run_steps(chat, store, backend=None):
    calls = {}

    def dispatch(name, args):
        assert name not in calls
        calls[name] = args
        return execute(chat.tools[name], args, store)

    chat.dispatch = dispatch
    messages = [{"role": "user", "content": chat.question}]
    events = list(chat.stream(backend, messages, Event(), PlanOptions("standard"), {}, lambda *_: None))
    assert not any(isinstance(e, dict) and e.get("stage") == "waiting" for e in events), events
    return calls


@pytest.mark.parametrize("prompt,value", [
    ("Set F9 to -42.5 and zip the updated workbook.", -42.5),
    ("Set F9 to 13, then put the new copy in a ZIP file.", 13),
    ("Sửa ô F9 thành 32 rồi nén bản vừa sửa thành tệp ZIP.", 32),
    ("Đổi ô F9 thành “Đã duyệt” rồi tạo tệp ZIP chỉ chứa bản Excel vừa cập nhật.", "Đã duyệt"),
])
def test_zip_contains_exactly_the_verified_edit(tmp_path, prompt, value):
    book = Workbook()
    book.active["F9"] = 1
    book.active["D2"] = "unchanged"
    buf = BytesIO()
    book.save(buf)
    store = Store(FileStore(str(tmp_path)), "owner")
    source = store.files.save("owner", "Budget.xlsx", buf.getvalue(), kind="upload")
    private = store.files.save("owner", "Other.pdf", b"private", kind="upload")
    chat = planned(prompt, [source, private])
    assert chat.stages == [("excel_write",), ("office_package_files",)]
    calls = run_steps(chat, store)
    assert list(calls) == ["excel_write", "office_package_files"]
    changed = chat.results["excel_write"]["file_id"]
    assert calls["office_package_files"]["file_ids"] == [changed]
    assert store.read(source["id"], {"xlsx"}) == buf.getvalue()
    with ZipFile(BytesIO(store.read(chat.results["office_package_files"]["file_id"], {"zip"}))) as bundle:
        assert bundle.namelist() == ["Edited.xlsx"]
        saved = bundle.read("Edited.xlsx")
        assert saved == store.read(changed, {"xlsx"})
        sheet = load_workbook(BytesIO(saved)).active
        assert sheet["F9"].value == value and sheet["D2"].value == "unchanged"


def test_zip_requires_its_own_permission_and_completed_prerequisite():
    text = "Set E9 to 8, then zip it."
    files = [dict(name="Only.xlsx", id="input123")]
    denied = planned(text, files, {"excel_write": operations()["excel_write"]})
    assert denied.blocked
    events = list(denied.stream(None, [], Event(), PlanOptions("standard"), {}, lambda *_: None))
    assert any(isinstance(e, dict) and e.get("stage") == "waiting" for e in events)
    with pytest.raises(ValueError, match="preceding"):
        planned(text, files).spec("office_package_files")


def test_resume_rejects_a_shortened_office_plan(tmp_path):
    from llmserver.plan_store import Checkpoint, PlanStore
    from llmserver.tool_contract import ToolProtocolError

    prompt = "Set E9 to 8 and zip it."
    chat = planned(prompt, [dict(name="Book.xlsx", id="input123")])
    store = PlanStore(str(tmp_path / "stats.db"))
    cp = Checkpoint(store, "owner", [prompt], ["input123"], [])
    try:
        chat.prepare(PlanOptions("standard", checkpoint=cp))
        # An older client could have dropped the second operation before approval.
        cp.graph.steps = [step for step in cp.graph.steps if step.tool != "office_package_files"]
        cp.save()
        resume = Checkpoint(store, "owner", [prompt], ["input123"], [], {"id": cp.token})
        with pytest.raises(ToolProtocolError, match="saved Office steps"):
            chat.prepare(PlanOptions("standard", checkpoint=resume))
    finally:
        store.close()


@pytest.mark.parametrize("text", [
    "Set E9 to “Zip the results”.",
    "Đặt ô E9 thành “Nén thành tệp ZIP”.",
    "Put the zip code “02115” in E9.",
])
def test_literal_or_postal_zip_never_authorizes_an_archive(text):
    chat = planned(text, [dict(name="Data.xlsx", id="source123")])
    assert chat.stages == [("excel_write",)]


@pytest.mark.parametrize("text", [
    "Set E9 to 1. Don't zip the copy.",
    "Nếu được duyệt, hãy sửa ô E9 thành 1 rồi nén bản mới.",
    "How can I set E9 to 15 and zip it?",
    "Đừng sửa ô E9 và nén thành tệp ZIP.",
])
def test_unauthorized_chain_is_not_dispatched(text):
    assert planned(text, [dict(name="Table.xlsx", id="input123")]) is None


@pytest.mark.parametrize("prompt,chart_title,report_title", [
    ("Filter Costs.csv to Sales above 12. Create a chart of Sales by Region titled “Earned” and write a Word report "
     "titled “Summary”. Export a PDF copy and zip only the Word and PDF files.", "Earned", "Summary"),
    ("Lọc Costs.csv để giữ Sales trên 12. Tạo biểu đồ Sales theo Region có tiêu đề “Số liệu” và lập báo cáo Word "
     "có tiêu đề “Tóm tắt”. Xuất sang PDF và chỉ nén hai bản Word và PDF.", "Số liệu", "Tóm tắt"),
])
def test_filter_chart_report_and_final_pair(tmp_path, prompt, chart_title, report_title):
    store = Store(FileStore(str(tmp_path)), "owner")
    raw = b"Region,Sales\nWest,20\nEast,3\nNorth,17\n"
    source = store.files.save("owner", "Costs.csv", raw, kind="upload")
    other = store.files.save("owner", "Unrelated.docx", b"private", kind="upload")
    chat = planned(prompt, [dict(source, preview=raw.decode()), other])
    assert chat.stages == [("data_filter",), ("chart_create",), ("word_create",),
                           ("file_convert",), ("office_package_files",)]
    class SelectColumn:
        def stream(self, messages, cancel, *, tools, **options):
            assert [tool["function"]["name"] for tool in tools] == ["query_data"]
            yield {"tool_calls": [{"id": "header", "type": "function",
                                   "function": {"name": "query_data", "arguments": '{"column":"Sales"}'}}]}

    calls = run_steps(chat, store, backend=SelectColumn())
    assert list(calls) == [s[0] for s in chat.stages]
    filtered = chat.results["data_filter"]
    assert calls["chart_create"]["file_id"] == filtered["file_id"]
    assert calls["chart_create"]["title"] == chart_title
    report = chat.results["word_create"]["file_id"]
    pdf = chat.results["file_convert"]["file_id"]
    assert calls["word_create"]["data_file_id"] == filtered["file_id"]
    assert calls["word_create"]["chart_file_id"] == chat.results["chart_create"]["file_id"]
    assert calls["file_convert"]["file_id"] == report
    assert calls["office_package_files"]["file_ids"] == [report, pdf]
    with ZipFile(BytesIO(store.read(chat.results["office_package_files"]["file_id"], {"zip"}))) as bundle:
        assert set(bundle.namelist()) == {"Report.docx", "Report.pdf"}
        assert bundle.read("Report.pdf") == store.read(pdf, {"pdf"})
        doc = Document(BytesIO(bundle.read("Report.docx")))
        assert doc.core_properties.title == report_title and len(doc.inline_shapes) == 1
        assert [r.cells[0].text for r in doc.tables[0].rows] == ["Region", "West", "North"]


@pytest.mark.parametrize("prompt,chart_title,report_title", [
    ("Sum Sales by Region in Costs.csv and create a chart titled “Regions” and a Word report titled “Totals”.",
     "Regions", "Totals"),
    ("Tính tổng Sales theo Region trong Costs.csv và tạo biểu đồ có tiêu đề “Khu vực” và báo cáo Word "
     "có tiêu đề “Tổng số”.", "Khu vực", "Tổng số"),
])
def test_chart_and_report_share_the_same_ranking(tmp_path, prompt, chart_title, report_title):
    store = Store(FileStore(str(tmp_path)), "owner")
    raw = b"Region,Sales\nWest,20\nEast,3\nWest,17\n"
    source = store.files.save("owner", "Costs.csv", raw, kind="upload")
    chat = planned(prompt, [dict(source, preview=raw.decode())])
    calls = run_steps(chat, store)
    assert list(calls) == ["data_aggregate", "chart_create", "word_create"]
    summary = chat.results["data_aggregate"]
    assert summary["rows"] == [["West", 37], ["East", 3]]
    assert calls["word_create"]["data_file_id"] == calls["chart_create"]["file_id"] == summary["file_id"]
    assert calls["word_create"]["chart_file_id"] == chat.results["chart_create"]["file_id"]
    assert calls["chart_create"]["title"] == chart_title
    assert calls["word_create"]["title"] == report_title


@pytest.mark.parametrize("bad", [
    {"saved_rows": 5}, {"matched_rows": "two"}, {"columns": ["Region", "Region"]}, {"columns": [None]},
])
def test_filtered_metadata_must_be_usable_by_dependents(bad):
    data = dict(file_id="filtered1", kind="made", url="/api/files/filtered1", size=100, name="Subset.xlsx",
                columns=["Region", "Sales"], saved_rows=2, matched_rows=3)
    result = dict(success=True, data=data, verification=["Rows saved"])
    assert valid_output("data_filter", result, set())
    data.update(bad)
    assert not valid_output("data_filter", result, set())
