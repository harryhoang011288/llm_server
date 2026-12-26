"""Ordinary questions about a spreadsheet: the whole name of a column counts, no condition is ignored, the answer is readable,
and what isn't about the file goes to the model."""
import pytest

from llmserver import office_excel
from llmserver.office_mcp import operations
from conftest import FAKE_ENGINE
from test_office_chain_verify import Files
from test_office_mcp import upload
from test_office_split import PAGE, message
from test_report_tables import xlsx

SALES = [["STT", "Chi nhánh", "Doanh thu", "Chi phí"], [1, "Hà Nội", 1000, 500], [2, "Huế", 2000, 700], [3, "Hà Nội", 3000, 900]]


@pytest.mark.parametrize("question,kind,column", [
    ("Tổng doanh thu là bao nhiêu?", "sum", "doanh thu"), ("Tính tổng doanh thu trong file này.", "sum", "doanh thu"),
    ("Cho tôi biết tổng doanh thu của file", "sum", "doanh thu"), ("Tính giúp mình tổng thành tiền nhé", "sum", "thành tiền"),
    ("TÍNH TỔNG DOANH THU CHO MÌNH", "sum", "DOANH THU"), ("tinh tong doanh thu giup toi", "sum", "doanh thu"),
    ("Tổng doanh thu là bao nhiêu ạ?", "sum", "doanh thu"), ("Doanh thu cao nhất là bao nhiêu?", "max", "Doanh thu"),
    ("Doanh thu trung bình là bao nhiêu?", "mean", "Doanh thu"), ("Tính tổng cột Giá trị trong bảng này", "sum", "Giá trị"),
    ("Tổng công nợ là bao nhiêu?", "sum", "công nợ"), ("Tổng cộng tiền lương", "sum", "tiền lương"),
    ("Tổng tiền còn lại là bao nhiêu?", "sum", "tiền còn lại"), ("Tổng tiền lương tháng 3", "sum", "tiền lương tháng 3"),
    ("What is the total revenue in this file?", "sum", "revenue"), ("Same file, sum the Unit price column", "sum", "Unit price"),
    ("What is the average unit price in this file?", "mean", "unit price"), ("Total list price", "sum", "list price"),
])
def test_the_whole_name_of_a_column(question, kind, column):
    operation, args, _ = office_excel.parse(question)
    assert operation == "data_analyze" and args["analysis"] == dict(kind=kind, column=column, arithmetic=True)


@pytest.mark.parametrize("question,percent,column", [
    ("Nếu Doanh thu tăng 10% thì tổng là bao nhiêu?", 10, "Doanh thu"),
    ("Tổng sẽ là bao nhiêu nếu mọi giá trị đơn hàng giảm 5%?", -5, "giá trị đơn hàng"),
    ("What would the total be if Unit price rose 10%?", 10, "Unit price"),
    ("What would the total be if every Revenue went up 10%?", 10, "Revenue"),
    ("What would the total be if we cut Sales by 10%?", -10, "Sales"),
])
def test_what_if_a_column_changes(question, percent, column):
    assert office_excel.parse(question)[1]["analysis"] == dict(kind="scenario", percent=percent, column=column, arithmetic=True)


@pytest.mark.parametrize("question,column,group", [
    ("Tính tổng Doanh thu theo Chi nhánh rồi báo ở đây.", "Doanh thu", "Chi nhánh"),
    ("Report the sum of Unit price per Sales region as text.", "Unit price", "Sales region"),
])
def test_a_total_for_each_group(question, column, group):
    assert office_excel.parse(question)[1]["analysis"] == dict(kind="sum", column=column, group_by=[group], arithmetic=True)


@pytest.mark.parametrize("question", [
    "Tổng doanh thu của Hà Nội", "Tính tổng doanh thu của Anh", "Tính tổng doanh thu cho Minh", "Tính tổng doanh thu cho Minh nhé",
    "Tổng doanh thu theo chi nhánh", "Tổng Sales từng Region", "Tính tổng doanh thu và chi phí", "Chi nhánh nào có doanh thu cao nhất?",
    "Doanh thu tháng nào cao nhất?", "Tổng doanh thu trung bình", "tong cong no", "Tổng số dòng trong tháng", "Bỏ các dòng bị trùng",
    "Which region has the highest Revenue?", "Total Revenue without North", "Total Sales for Will", "total Sales for US",
    "Who has the lowest Revenue?", "The total is 30", "Sum up this email exchange and draft a reply.",
    "Tổng quan về file này", "Tổng thống Mỹ hiện nay là ai?", "Ai là tổng giám đốc của Vingroup?",
])
def test_no_part_of_a_question_is_ignored(question):
    plan = office_excel.parse(question)
    assert not plan, plan


def test_what_a_member_reads():
    files = Files({"report12.xlsx": xlsx(SALES)})

    def answer(question):
        operation, args, _ = office_excel.parse(question)
        return office_excel.answer(operations()[operation].func(dict(args, file_id="report12.xlsx"), files))

    assert answer("Tính tổng doanh thu") == "Doanh thu = 6000"
    assert answer("What are the min and max of C2:C4?") == "Sheet, C2:C4:\n\n- lowest: 1,000\n- highest: 3,000"
    assert "| Hà Nội | 4,000 |" in answer("Sum Doanh thu per Chi nhánh as text")
    assert answer("What would the total be if Doanh thu rose 10%?").startswith("Doanh thu +10%:\n\n- total now: 6,000\n- new total: 6,600\n")
    assert "- cell: C2, before: 1000, after: 5" in answer("Preview: set C2 to 5")


def test_results_as_lists_and_tables():
    """Years and codes keep their look, calculated numbers get separators, and nothing found is said in words."""
    files = Files({"report12.xlsx": xlsx([["Mã", "Năm", "Tiền | *", "Phí"], [10023, 2025, 1000, 0.125], [10024, 2026, 2500.5, 700], [10025, 2026, 4000, 900]])})

    def answer(**analysis):
        return office_excel.answer(operations()["data_analyze"].func(dict(file_id="report12.xlsx", analysis=analysis), files))

    money = "Tiền | *"
    assert answer(kind="sum", column=money, group_by=["Năm"]) == (
        "| Năm | Sum of Tiền \\| \\* |\n| --- | --- |\n| 2025 | 1,000 |\n| 2026 | 6,500.5 |")
    assert "| 10024 | 2026 | 2500.5 | 700 |" in answer(kind="rows", filters=[dict(column="Mã", operator="gte", value=10024)])
    assert answer(kind="rows", filters=[dict(column="Mã", operator="gt", value=99999)]) == "No matching rows."
    assert answer(kind="duplicates", column="Mã") == "No repeated values."
    assert answer(kind="duplicates", column="Năm").endswith("| 2026 | 2 |")
    assert answer(kind="lookup", column="Năm", filters=[dict(column="Mã", operator="eq", value=10024)]) == "Năm: 2026"
    text = answer(kind="scenario", column=money, cost_column="Phí", percent=-2.5)
    assert text.startswith("Tiền \\| \\* -2.5% minus Phí:\n\n- total now: 5,900.375\n") and "- new average: 1,904.2875\n" in text


def test_questions_in_the_chat(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")

    def ask(question, *rows, name="report.xlsx"):
        """(the answer, whether the model wrote it)"""
        fid, before = upload(s, name, xlsx([*SALES, *rows])), len(s.engine_requests())
        text = s.stream(message(question, name), office_file_ids=[fid], file_ids=[fid], **PAGE)[0]
        return text, len(s.engine_requests()) > before

    text, model = ask("Tổng doanh thu trong file này là bao nhiêu?", ["Tổng cộng", None, 6000, 2100])
    assert text.startswith("Doanh thu = 6000\n\nLeft out the total row") and not model
    assert ask("Tổng thực thu là bao nhiêu?") == ("Bạn muốn dùng cột nào (Doanh thu, Chi phí)?", False)
    # The model answers when the question says more, or isn't about the file at all.
    for question in ("Tổng doanh thu của Hà Nội là bao nhiêu?", "Tổng doanh thu cho Minh", "Chi nhánh nào có doanh thu cao nhất?", "Tổng thống Mỹ hiện nay là ai?"):
        text, model = ask(question)
        assert model and "Office operation failed" not in text, question
    assert "analyze_table" in s.engine_requests()[-3]["tools"]
