"""Bilingual conversational requests through the planner, public schema and real workbook worker."""
from io import BytesIO

import pytest
from openpyxl import Workbook

from llmserver.office_excel_filters import parse as parse_export, unsupported
from llmserver.office_mcp import execute, operations
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store
from test_excel_routing import bound, request_plan


@pytest.fixture
def calculate(tmp_path):
    book = Workbook()
    ws = book.active
    ws.title = "Orders"
    for row in [["Region", "Sales", "Cost"], ["East", 20, 7], ["West", 30, 15], ["East", 10, 9]]:
        ws.append(row)
    buf = BytesIO()
    book.save(buf)
    store = Store(FileStore(str(tmp_path)), "owner")
    fid = store.files.save("owner", "Report.xlsx", buf.getvalue(), kind="upload")["id"]

    def run(prompt=None, **options):
        args = bound(prompt, "data_analyze") if prompt else dict(analysis=options)
        result = execute(operations()["data_analyze"], {**args, "file_id": fid}, store)
        assert result["success"], result
        assert "file_id" not in result["data"]
        return result["data"]

    yield run
    assert store.read(fid, {"xlsx"}) == buf.getvalue()


@pytest.mark.parametrize("prompt", [
    "How much did we bring in altogether? Sum Sales on Orders and tell me here.",
    "Tính tổng cột Sales trên trang Orders nhé.",
    "Cong cot Sales tren trang Orders roi bao minh tong la bao nhieu nhe.",
])
def test_named_total_and_tab(calculate, prompt):
    assert bound(prompt, "data_analyze")["sheet"] == "Orders"
    assert calculate(prompt)["value"] == 60


@pytest.mark.parametrize("prompt", [
    "Could you give me the median for the values in B2:B4?",
    "Cho minh xin trung vi cua vung B2:B4 thoi nhe.",
    "Cho mình xin trung vị của vùng B2:B4 thôi nhé.",
])
def test_median_phrase(calculate, prompt):
    assert calculate(prompt)["statistics"] == {"median": 20}


@pytest.mark.parametrize("prompt", [
    "Report the sum of Sales per Region as text. Leave the workbook as it is.",
    "Cộng Sales theo từng Region rồi báo bằng chữ ở đây. Giữ nguyên file nhé.",
])
def test_inline_grouped_summary(calculate, prompt):
    assert dict(calculate(prompt)["rows"]) == {"East": 30, "West": 30}


@pytest.mark.parametrize("prompt,percent", [
    ("What would the average be if B2:B4 increased by 12.5%?", 12.5),
    ("Nếu B2:B4 giảm 12,5% thì trung bình còn bao nhiêu? Đừng sửa file.", -12.5),
    ("Neu vung B2:B4 tang 10% thi tong la bao nhieu?", 10),
    ("What would the total be if column Sales rose 10%?", 10),
    ("What would happen if Sales fell 10%?", -10),
])
def test_projection_is_not_an_edit(calculate, prompt, percent):
    result = calculate(prompt)
    assert result["kind"] == "scenario" and result["count"] == 3
    assert result["percent"] == percent and result["current_total"] == 60
    factor = 1 + percent/100
    assert result["projected_total"] == pytest.approx(60*factor)
    assert result["projected_mean"] == pytest.approx(20*factor)
    assert result["projected_max"] == pytest.approx(30*factor)
    assert result["projected_min"] == pytest.approx(10*factor)


def test_projection_preserves_fixed_cost(calculate):
    result = calculate(kind="scenario", column="Sales", cost_column="Cost", percent=-10)
    assert (result["current_total"], result["projected_total"], result["change"]) == (29, 23, -6)


def test_lists_and_counts_are_distinct(calculate):
    assert calculate("List the unique entries in A2:A4.")["statistics"] == {"unique": [["East"], ["West"]]}
    assert calculate(kind="unique", column="Region")["rows"] == [["East"], ["West"]]
    assert calculate(kind="distinct", column="Region")["value"] == 2


@pytest.mark.parametrize("analysis", [
    dict(kind="scenario", range="A2:A4", percent=True),
    dict(kind="scenario", range="B2:B4", percent=-101),
    dict(kind="scenario", range="B2:B4", percent=10001),
    dict(kind="scenario", range="B2:B4", percent=10, column="Cost"),
    dict(kind="scenario", range="B2:B4", percent=10, cost_column="Cost"),
    dict(kind="scenario", column="Cost", percent=10, cost_column="Cost"),
    dict(kind="scenario", column="Cost", percent=10, arithmetic="false"),
    dict(kind="range", range="A1:A1001", statistics=["sum"], arithmetic=True),
    dict(kind="range", range="A4:A2", statistics=["sum"], arithmetic=True),
])
def test_invalid_analysis_rejected(analysis):
    from llmserver.office_mcp import OfficeError, validate_operation
    with pytest.raises(OfficeError):
        validate_operation("data_analyze", dict(file_id="samplefile", analysis=analysis))


@pytest.mark.parametrize("prompt", [
    "How do I calculate the median of B2:B6?", "Which formula should I enter in F3?",
    "Nên dùng công thức nào để tính tổng B2:B4?",
    "Don't read anything. If B2:B5 went up 5%, what would the total be?",
    "Không được mở file. Nếu B2:B5 giảm 5% thì sao?",
    "Dừng in đậm dòng 1.", "Huy viec xem ten cac sheet nhe.",
    "If the number 100 increased by 12%, what would it be?",
])
def test_no_file_action(prompt):
    assert request_plan(prompt) is None


@pytest.mark.parametrize("prompt", [
    "What if Sales rises 10% and Cost falls 15%?",
    "Nếu B2:B4 tăng 5% và C2:C4 giảm 10% thì sao?",
    "What would the total of B2:B4 be after a 5% cut for unpaid rows only?",
    "What is the sum of B2:B4 for unpaid orders only?",
    "Calculate the total of column Sales excluding refunds.",
    "Tính tổng B2:B4 trừ 5.",
])
def test_no_partial_calculation(prompt):
    plan = request_plan(prompt)
    assert not plan or (not plan.advanced and not any(plan.tools[n].writes for n in plan.requested))


@pytest.mark.parametrize("prompt", [
    "Put the formula =SUM(B2:B5) in B6 so the total updates automatically.",
    "Điền công thức =SUM(B2:B5) vào B6 để tổng tự cập nhật.",
])
def test_explicit_formula_insert(prompt):
    args = bound(prompt, "excel_batch")
    assert args["changes"] == [dict(kind="formula", cell="B6", formula="=SUM(B2:B5)", arithmetic=True)]


@pytest.mark.parametrize("prompt", [
    "Explain what the formula in G2 is doing.", "Hãy giải thích công thức ở ô G2 giúp tôi, đừng sửa tệp.",
])
def test_explanation_without_edits(prompt):
    assert bound(prompt, "data_analyze")["analysis"] == dict(kind="formulas", cell="G2")


@pytest.mark.parametrize("prompt", [
    "Add =A2+B2 in C2 as a formula when approved.", "Put =A2+B2 in C2 as a formula when blank.",
    "Insert =A2+B2 into C2 for Sheet Costs only.", "Put =A2+B2 in C2 for all blank rows.",
    "Put =A2+B2 into C2 and delete D3.", "Đặt công thức =A2+B2 vào C2 sau khi duyệt.",
])
def test_deferred_or_incomplete_formula_never_bound(prompt):
    chat = request_plan(prompt)
    if chat:
        assert not chat.advanced
        for name in chat.requested:
            if chat.tools[name].writes:
                with pytest.raises(ValueError):
                    chat.spec(name)


@pytest.mark.parametrize("prompt", [
    "Give me rows where Status = Open in Missing.xlsx.",
    "I need rows where Status is Open in the file.",
    "Save rows where Status is missing.", "Export rows where Amount is zero.",
])
def test_ambiguous_filter_stays_unbound(prompt):
    assert not parse_export(prompt)
    assert unsupported(prompt)


@pytest.mark.parametrize("prompt,expected", [
    ("Is this expression correct? Check =F2-D2 against the column names.", "data_analyze"),
    ("Mình dùng =F2-D2. Xem giúp thứ tự phép trừ có đúng không nhé.", "data_analyze"),
    ("Give me total Sales divided by total Units in this chat.", "data_analyze"),
    ("Tính tổng Sales chia cho tổng Units rồi báo kết quả.", "data_analyze"),
    ("Show D2:D5 in order and include all duplicates.", "excel_read"),
    ("Đọc lần lượt D2:D5, giữ những tên bị lặp.", "excel_read"),
    ("Cho mình xem B2 và B3, ghi kèm địa chỉ từng ô.", "excel_read"),
])
def test_describing_a_calculation_or_reply_does_not_authorize_writes(prompt, expected):
    chat = request_plan(prompt)
    assert chat and chat.stages == [(expected,)]
    assert not chat.tools[expected].writes


@pytest.mark.parametrize("prompt", [
    "Chép lần lượt các giá trị trong B2:C4 theo thứ tự.",
    "Can you paste the values from B2:C4 here?", "Chép các giá trị từ B2:C4 vào đây nhé.",
])
def test_read_values_opt_in(prompt):
    assert bound(prompt, "excel_read")["arithmetic"] is True


@pytest.mark.parametrize("prompt", [
    "What is our average per shipment?",
    "Which division had the highest total per quarter?",
    "Who sold the most? Add up Revenue by employee and include ties.",
    "Trung bình mỗi lần giao hàng hết bao nhiêu?",
    "Can you tell me the median of the Cost column in Expenses.xlsx?",
])
def test_statistical_question_cannot_create_a_workbook(prompt):
    plan = request_plan(prompt, "Expenses.xlsx")
    assert plan and plan.stages == [("data_analyze",)]
    assert not any(plan.tools[n].writes for n in plan.requested)
