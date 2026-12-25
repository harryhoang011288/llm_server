"""Spreadsheets as people make them: titles, totals, signatures, dates as text. And how people ask about a column."""
import csv
from io import BytesIO, StringIO
import unicodedata

from conftest import FAKE_ENGINE
import pytest
from openpyxl import load_workbook

from llmserver import office_excel
from llmserver.office_excel_language import conversational
from llmserver.office_mcp import operations
from office_tools import _details, _mcp_tables, analyze_table, dashboard, reports
from test_number_styles import Context, Files, step, xlsx
from test_office_mcp import upload
from test_office_split import PAGE, message

HEADER = ["STT", "Chi nhánh", "Doanh thu", "Chi phí"]
ROWS = [[1, "Hà Nội", 1000, 500], [2, "Huế", 2000, 700], [3, "Hà Nội", 3000, 900]]
TOTAL = ["Tổng cộng", None, 6000, 2100]
REPORT = [["CÔNG TY TNHH ABC"], ["BÁO CÁO DOANH THU THÁNG 3/2026"], [], HEADER, *ROWS, TOTAL, [],
          [None, None, "Hà Nội, ngày 31 tháng 3 năm 2026"], ["Người lập biểu", None, "Kế toán trưởng", "Giám đốc"]]
LEFT_OUT = 'eft out the total row "Tổng cộng" (Doanh thu 6,000, Chi phí 2,100), so nothing is counted twice'


def to_csv(rows):
    out = StringIO()
    csv.writer(out).writerows(rows)
    return out.getvalue().encode()


def ask(rows, name="f.xlsx", **args):
    data = xlsx(*rows) if name.endswith("xlsx") else to_csv(rows)
    return analyze_table.run(args, Context(**{name: data}))


def split(rows):
    return _details.split(rows, lambda _, v: _mcp_tables.number(v))


@pytest.mark.parametrize("label", ["Tổng cộng", "TỔNG CỘNG:", "Tổng cộng (VNĐ)", unicodedata.normalize("NFD", "Tổng"), "Cộng",
                                   "Tổng cộng / Total", "Grand Total", "SUBTOTAL", "tong cong"])
def test_total_rows_are_not_data(label):
    for total in ([label, None, 6000, 2100], [None, label, 6000, 2100], [None, None, 6000, 2100]):
        data, totals = split([*ROWS, total, [None, "Người lập", None, None]])
        assert data == ROWS and [numbers for _, numbers in totals] == [{2: 6000, 3: 2100}]


def test_group_totals():
    rows = [["Hà Nội", "A", 1], ["Hà Nội", "B", 2], ["Tổng Hà Nội", None, 3], ["Huế", "A", 4], ["Tổng Huế", None, 4],
            ["Tổng cộng", None, 7]]
    data, totals = split(rows)
    assert [r[2] for r in data] == [1, 2, 4] and [name for name, _ in totals] == ["Tổng Hà Nội", "Tổng Huế", "Tổng cộng"]
    assert "Left out 3 total rows" in _details.note(totals, ["Nhóm", "Loại", "Tiền"])
    data, totals = split([["Tổng số nhân viên", 50], ["Nam", 30], ["Nữ", 20]])  # a total above its parts
    assert data == [["Nam", 30], ["Nữ", 20]] and len(totals) == 1


@pytest.mark.parametrize("rows", [
    [["Tổng công ty A", 5], ["Công ty B", 7], ["Công ty C", 9]],            # companies
    [["P1", "Total", 5], ["P2", "Shell", 7], ["P3", "BP", 9]],              # a brand
    [["Thu", 10, 10], ["Chi", -4, 6], ["Thu", 8, 14]],                      # a balance
    [["A", 1], ["B", 2], ["C", 4]], [["Cộng hòa Séc", 3], ["Đức", 8]], [["Tổng", 5]], [],
])
def test_data_that_looks_like_a_total_stays(rows):
    assert split(rows) == (rows, [])


@pytest.mark.parametrize("name", ["f.xlsx", "f.csv"])
def test_report_with_title_total_and_signatures(name):
    out = ask(REPORT, name, operation="total", column="Doanh thu")
    assert "**6,000**" in out and "3 rows" in out and "l" + LEFT_OUT in out and "INCOMPLETE" not in out
    out = ask(REPORT, name, operation="group", by="Chi nhánh", column="Doanh thu")
    assert "| Hà Nội | 4,000 | 2 |" in out and "| Huế | 2,000 | 1 |" in out and "All groups together: 6,000" in out
    assert "Giám đốc" not in ask(REPORT, name, operation="rows")


def test_a_total_by_a_column_is_a_table_of_groups():
    for operation in ("total", "top"):
        out = ask([HEADER, *ROWS], operation=operation, by="Chi nhánh", column="Doanh thu", limit=1)
        assert "| Hà Nội | 4,000 | 2 |" in out and "2 groups" in out


def test_a_question_about_the_total_row_finds_it():
    out = ask([HEADER, *ROWS, TOTAL], operation="rows", where="STT = Tổng cộng")
    assert "| 6,000 |" in out or "6000" in out
    result, rows = step(Files({"report12.xlsx": xlsx(HEADER, *ROWS, TOTAL)}), "data_filter", file_id="report12.xlsx",
                        column="STT", operation="eq", value="Tổng cộng")
    assert rows[1:] == [TOTAL] and "note" not in result


@pytest.mark.parametrize("rows,expected", [
    ([HEADER, *ROWS[:2], [], ROWS[2], [], TOTAL], "**6,000**"),                                # groups apart
    ([HEADER, [], *ROWS, TOTAL], "**6,000**"),                                                 # below the names
    ([["Tỷ giá", 25400], ["Kỳ", 3], [], HEADER, *ROWS, TOTAL], "**6,000**"),                   # facts above
    ([["BÁO CÁO"], ["Chỉ tiêu", "2024", "Doanh thu"], ["A", 1, 2], ["B", 1, 4]], "**6**"),
])
def test_finds_the_table(rows, expected):
    assert expected in ask(rows, operation="total", column="Doanh thu")


def test_two_tables_need_a_range_in_excel_only():
    rows = [HEADER, *ROWS, [], ["Tên", "Phòng", "Lương", "Thưởng"], ["An", "Kho", 5, 6]]
    assert "Select one explicit range" in ask(rows, operation="total", column="Doanh thu")
    assert "**6,000**" in ask(rows, "f.csv", operation="total", column="Doanh thu")  # a CSV file has no ranges


def test_an_error_only_stops_its_own_column():
    rows = [["Mã", "Doanh thu", "Tỷ lệ"], ["A", 1000, "#DIV/0!"], ["B", 2000, 0.3]]
    assert "**3,000**" in ask(rows, operation="total", column="Doanh thu")
    out = ask(rows, operation="total", column="Tỷ lệ")
    assert out.startswith("INCOMPLETE") and "C2" in out
    assert "C2" in ask(rows, operation="describe")


def test_dates_as_text():
    rows = [["Ngày", "Tiền"], ["05/01/2026", 10], ["17/01/2026", 20], ["03/02/2026", 30]]
    out = ask(rows, "f.csv", operation="group", by="Ngày", period="month", column="Tiền")
    assert "| 2026-01 | 30 | 2 |" in out and "| 2026-02 | 30 | 1 |" in out and "was read as" not in out
    assert "**30**" in ask(rows, "f.csv", operation="total", column="Tiền", where="Ngày >= 2026-02-01")
    out = ask([rows[0], rows[1], rows[3]], "f.csv", operation="group", by="Ngày", period="month", column="Tiền")
    assert '"05/01/2026" in Ngày was read as 5 January 2026' in out
    out = ask([["Date", "Amount"], ["01/05/2026", 10], ["01/17/2026", 20]], "f.csv", operation="group", by="Date",
              period="month", column="Amount")
    assert "| 2026-01 | 30 | 2 |" in out  # 17 can't be a month
    with pytest.raises(ValueError, match="holds no dates"):
        ask([["Kho", "Tiền"], ["a", 1], ["b", 2]], operation="group", by="Kho", period="month", column="Tiền")


def test_office_steps_leave_totals_out():
    files = Files({"report12.xlsx": xlsx(HEADER, *ROWS, TOTAL), "chart123.xlsx": xlsx(["Chi nhánh", "Doanh thu"], ["A", 1], ["B", 2], ["Tổng", 3])})

    def analyzed(**query):
        return operations()["data_analyze"].func(dict(file_id="report12.xlsx", analysis=query), Files(files))

    assert analyzed(kind="sum", column="Doanh thu")["value"] == 6000
    grouped = analyzed(kind="sum", column="Doanh thu", group_by=["Chi nhánh"])
    assert grouped["rows"] == [["Hà Nội", 4000], ["Huế", 2000]] and "L" + LEFT_OUT in grouped["note"]
    result, rows = step(files, "data_aggregate", file_id="report12.xlsx", group_by="Chi nhánh", column="Doanh thu")
    assert rows[1:] == [["Hà Nội", 4000], ["Huế", 2000]] and "L" + LEFT_OUT in result["note"]
    result, rows = step(files, "data_filter", file_id="report12.xlsx", sort_by="Doanh thu", sort="desc")
    assert [r[2] for r in rows[1:]] == [3000, 2000, 1000] and "L" + LEFT_OUT in result["note"]
    profile = operations()["data_profile"].func(dict(file_id="report12.xlsx"), Files(files))
    assert profile["rows"] == 3 and "L" + LEFT_OUT in profile["note"]
    assert "Left out" in step(files, "chart_create", file_id="chart123.xlsx", title="Doanh thu")[0]["note"]


def test_reports_leave_totals_out():
    from docx import Document
    raw = xlsx(["Region", "Month", "Revenue"], ["N", "T1", 1000], ["S", "T1", 2000], ["N", "T2", 3000], ["Total", None, 6000])
    ctx = Context(**{"a.xlsx": raw})
    assert 'total row "Total"' in dashboard.dashboard(dict(category="Region", values=["Revenue"]), ctx)
    summary = load_workbook(BytesIO(ctx.data))["Summary"]
    assert [list(r) for r in summary.values] == [["Region", "Revenue"], ["N", 4000], ["S", 2000]]
    ctx = Context(**{"a.xlsx": raw})
    assert 'total row "Total"' in reports.pivot(dict(rows=["Region"], across="Month", function="sum", value="Revenue"), ctx)
    assert list(load_workbook(BytesIO(ctx.data)).active.values)[-1][-1] == 6000
    _, briefing = step(Files({"sales123.xlsx": raw}), "executive_report", file_ids=["sales123.xlsx"])
    text = "\n".join(p.text for p in Document(BytesIO(briefing)).paragraphs)
    assert "Revenue total — 6,000" in text and "3 records" in text
    files = Files({"expense1.xlsx": xlsx(["Receipt", "Amount"], ["R1", 1], ["R2", 2], ["Tổng", 3]),
                   "payment1.xlsx": xlsx(["No", "Receipt", "Amount"], [1, "R1", 1], [2, "R2", 5], ["Tổng", None, 6])})
    _, rows = step(files, "expense_reconcile", expense_file_id="expense1.xlsx", payment_file_id="payment1.xlsx")
    assert [(r[0], r[5]) for r in rows[1:]] == [("R1", "Matched"), ("R2", "Amount mismatch")]


@pytest.mark.parametrize("question,kind,column", [
    ("Tính tổng doanh thu trong file này.", "sum", "doanh thu"), ("Tổng doanh thu là bao nhiêu?", "sum", "doanh thu"),
    ("Cho tôi biết tổng doanh thu của file", "sum", "doanh thu"), ("Tính giúp mình tổng thành tiền nhé", "sum", "thành tiền"),
    ("TÍNH TỔNG DOANH THU", "sum", "DOANH THU"), ("tinh tong doanh thu giup toi", "sum", "doanh thu"),
    ("Doanh thu trung bình là bao nhiêu?", "mean", "Doanh thu"), ("Tính tổng cột Giá trị trong bảng này", "sum", "Giá trị"),
    ("Tổng công nợ là bao nhiêu?", "sum", "công nợ"), ("Tổng cộng tiền lương", "sum", "tiền lương"),
    ("Tổng tiền còn lại là bao nhiêu?", "sum", "tiền còn lại"), ("Tổng tiền nhà", "sum", "tiền nhà"),
    ("What is the total revenue?", "sum", "revenue"), ("Sum the Unit price column", "sum", "Unit price"),
    ("What is the average unit price in this file?", "mean", "unit price"), ("Total list price", "sum", "list price"),
])
def test_the_whole_name_of_a_column(question, kind, column):
    operation, args, _ = conversational(question)
    assert operation == "data_analyze" and args["analysis"] == dict(kind=kind, column=column, arithmetic=True)


@pytest.mark.parametrize("question", [
    "Tổng doanh thu của Hà Nội", "Tính tổng doanh thu của Anh", "Tính tổng doanh thu cho Minh", "Tổng doanh thu theo chi nhánh",
    "Tính tổng doanh thu và chi phí", "Chi nhánh nào có doanh thu cao nhất?", "Doanh thu tháng nào cao nhất?",
    "Tổng doanh thu trung bình", "tong cong no", "Tổng số dòng trong tháng",
    "Which region has the highest Revenue?", "Total Revenue without North", "Total Sales for Will", "total Sales for US",
    "Total Amount by Region", "Who has the lowest Revenue?", "What is the grand total?", "Sum up this email exchange and draft a reply.",
])
def test_no_part_of_a_question_is_ignored(question):
    plan = conversational(question)
    assert not plan, plan


def test_what_a_reader_sees():
    files = Files({"report12.xlsx": xlsx(HEADER, *ROWS)})

    def answer(question):
        operation, args, _ = office_excel.parse(question, xlsx=True)
        return office_excel.answer(operations()[operation].func(dict(args, file_id="report12.xlsx"), files))

    assert answer("Tính tổng doanh thu") == "Total (Doanh thu): **6,000**"
    assert answer("Tính tổng C2:C4") == "Sheet, C2:C4:\n\n- Total: 6,000"
    assert "| Hà Nội | 4,000 |" in answer("Sum Doanh thu per Chi nhánh as text")
    assert "- New total: 6,600" in answer("What would the total be if Doanh thu rose 10%?")
    assert "- cell: C2, before: 1,000, after: 5" in answer("Preview: set C2 to 5").replace("  -", "-")


def test_questions_in_the_chat(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    fid = upload(s, "report.xlsx", xlsx(HEADER, *ROWS, TOTAL))

    def chat(question):
        return s.stream(message(question, "report.xlsx"), office_file_ids=[fid], file_ids=[fid], **PAGE)[0]

    assert chat("Tổng doanh thu trong file này là bao nhiêu?") == "Total (Doanh thu): **6,000**\n\nL" + LEFT_OUT + "."
    assert not s.engine_requests()
    assert chat("Tổng thực thu là bao nhiêu?") == "Bạn muốn dùng cột nào (Doanh thu, Chi phí)?"
    assert not s.engine_requests()
    # Normal chat answers when the question says more.
    assert "Office" not in chat("Tổng doanh thu của Hà Nội là bao nhiêu?")
    assert "analyze_table" in s.engine_requests()[-1]["tools"]
