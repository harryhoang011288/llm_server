"""Every way to say a comparison means the same wherever a condition is read, and never the opposite."""
import pytest

from llmserver import office_catalog, office_excel_filters
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import OfficeError, operations

# A new word in office_comparisons.py belongs here too.
SAID = {
    "gte": ["at least", "no less than", "not less than", "no fewer than", "greater than or equal to", "at or above", "not below", ">=", "≥",
            "ít nhất", "ít nhất là", "tối thiểu", "không dưới", "không ít hơn", "không nhỏ hơn", "không thấp hơn", "lớn hơn hoặc bằng"],
    "lte": ["at most", "up to", "no more than", "not more than", "less than or equal to", "at or below", "not over", "<=", "≤",
            "nhiều nhất", "tối đa", "tối đa là", "không quá", "không hơn", "không vượt quá", "không lớn hơn", "không cao hơn", "nhỏ hơn hoặc bằng"],
    "gt": ["more than", "over", "above", "greater than", "higher than", "larger than", "exceeding", ">",
           "trên", "hơn", "lớn hơn", "nhiều hơn", "cao hơn", "vượt", "vượt quá"],
    "lt": ["less than", "under", "below", "fewer than", "lower than", "smaller than", "<", "dưới", "nhỏ hơn", "ít hơn", "thấp hơn"],
    "ne": ["not", "not equal to", "different from", "!=", "<>", "khác", "khác với", "không bằng"],
    "eq": ["equal to", "exactly", "=", "==", "là", "bằng"],
}
CASES = [(op, words) for op, said in SAID.items() for words in said]
ROWS = "Code,Zone,Price,Qty\n001,North,11,2\n002,South,9,5\n003,North,14,30\n"
OPS = operations()
FILES = [dict(name="Orders.csv", id="orders.csv", preview=ROWS),
         dict(name="Orders.xlsx", id="orders.xlsx", preview="## Sheet: Sheet\n" + ROWS.replace(",", "\t"))]


def bound(question, file=FILES[0]):
    """The first step for this question, and the filter that it is sure of."""
    chat = OfficeChat.from_inputs([{"role": "user", "content": question}], OPS, [file], False)
    step = chat.stages[0][0]
    args = chat.spec(step)[1]
    args = args.get("query") or args.get("analysis") or args.get("filter") or args
    rule, = args.get("filters") or [args]
    return step, rule.get("operator") or rule.get("operation"), rule.get("value")


@pytest.mark.parametrize("op, words", CASES)
def test_the_same_condition_in_every_reader(op, words):
    question = "Lọc đơn hàng có Qty {} 5 và lưu ra Excel." if not words.isascii() and words not in "≥≤" else "Filter the orders where Qty is {} 5 and save to Excel."
    for file in FILES:
        assert bound(question.format(words), file) == ("data_filter", op, "5")
    total = "Tổng Price của các dòng có Qty {} 5 là bao nhiêu?" if not words.isascii() and words not in "≥≤" else "What is the total Price for rows with Qty {} 5?"
    if words not in ("not", "exactly"):
        assert bound(total.format(words), FILES[1]) == ("data_analyze", op, "5")
    said, = office_catalog.conditions(f"Qty is {words} 5" if words.isascii() else f"Qty {words} 5")["filters"]  # as a model writes it
    assert (said["column"], said["operator"], str(said["value"])) == ("Qty", op, "5")


@pytest.mark.parametrize("question", [
    "Filter rows where Zone does not contain North and save to Excel", "Lọc các dòng có Zone không chứa North và lưu ra Excel",
    "Filter orders where Qty isn't more than 5 and save to Excel", "Filter the orders where Qty is up to 5,5 and save to Excel",
])
def test_ask_instead_of_the_opposite(question):
    for file in FILES:
        with pytest.raises(ValueError):
            bound(question, file)


@pytest.mark.parametrize("question", [
    "Filter the orders where Qty >= 5 and write a Word report of up to 200 words",
    "Filter the orders where Qty >= 5 and write a Word report with more than 2 pages",
    "Lọc đơn hàng có Qty ít nhất 5 rồi viết báo cáo Word hơn 200 từ",
])
def test_the_length_of_a_text_is_no_condition(question):
    assert bound(question) == ("data_filter", "gte", "5")


def test_conditions_from_a_model():
    def read(text):
        return [(f["column"], f["operator"], f.get("value")) for f in office_catalog.conditions(text)["filters"]]
    assert read("City = Hue and Units up to 5") == [("City", "eq", "Hue"), ("Units", "lte", 5)]
    assert read("Over time > 5") == [("Over time", "gt", 5)] and read("Loại khác = 5") == [("Loại khác", "eq", "5")]
    assert read("Note is over the top") == [("Note", "eq", "over the top")]  # a name, no number to compare with
    assert read("Formula contains =SUM") == [("Formula", "contains", "=SUM")]
    for text in ("Units is", "Units over 5 pieces", "is 20"):
        with pytest.raises(OfficeError):
            read(text)


LEFT_OUT = [f"{verb} the rows where Zone is North and save the rest to Excel" for verb in (
    "Filter out", "Exclude", "Remove", "Delete", "Leave out", "Omit", "Get rid of", "Take out", "Drop", "Please drop", "Skip", "Ignore", "Eliminate", "Throw out")] + [
    f"{verb} các dòng có Zone là North và lưu ra Excel" for verb in (
        "Lọc bỏ", "Loại bỏ", "Loại", "Bỏ", "Bỏ qua", "Bỏ đi", "Xóa", "Xoá", "Trừ", "Không lấy", "Gạt bỏ", "Lọc và loại bỏ")] + [
    "Export everything but the rows where Zone is North to Excel", "Export all rows except where Zone is North to Excel",
    "Export all rows except Zone North to Excel", "Filter the orders, leaving out Zone = North, and save to Excel",
    "Filter orders without Zone = North and save to Excel", "Lọc đơn hàng, trừ các dòng có Zone là North, và lưu ra Excel",
    "Xuất tất cả các dòng ngoại trừ các dòng có Zone là North ra Excel", "Lọc bỏ các dòng có Zone là North trong Orders.csv và lưu ra Excel"]


@pytest.mark.parametrize("question", LEFT_OUT)
def test_rows_to_leave_out(question):
    for file in FILES[:1 if ".csv" in question else 2]:
        chat = OfficeChat.from_inputs([{"role": "user", "content": question}], OPS, [file], False)
        assert chat.stages == [("data_filter",)]
        query = chat.spec("data_filter")[1]["query"]
        assert query["exclude"] is True and query["filters"] == [dict(column="Zone", operator="eq", value="North")]


@pytest.mark.parametrize("question", ["Lọc các dòng có Loại là North và lưu ra Excel", "Filter the rows where Zone is North and save to Excel",
                                      "Lọc các dòng có Zone là North và lưu ra Excel"])
def test_words_that_leave_nothing_out(question):
    from llmserver.office_queries import row_comparison
    assert "exclude" not in str(office_excel_filters.parse(question)) and row_comparison(question)["operator"] == "eq"


def test_not_yet_is_not_contains():
    """Without accents "chưa" (not yet) and "chứa" (contains) are one word: the unpaid rows came out as the paid ones."""
    from llmserver.office_queries import row_comparison
    for question in ("Lọc các dòng có Status chưa Paid và lưu ra Excel", "loc cac dong co Status chua Paid va luu ra Excel"):
        assert "contains" not in str(office_excel_filters.parse(question)) and "contains" not in str(row_comparison(question))
    assert "contains" in str(office_excel_filters.parse("Lọc các dòng có Status chứa Paid và lưu ra Excel"))


@pytest.mark.parametrize("question", ["Filter the rows with Qty over 5 and remove the ones from North, save to Excel", "Filter the rows with Qty over 5, then drop the Price column",
                                      "Lọc các dòng có Qty trên 5 và bỏ các dòng North rồi lưu ra Excel", "Filter the orders where Zone is North and remove the duplicates, save to Excel"])
def test_half_a_request_is_not_enough(question):
    """The second half was left undone without a word."""
    with pytest.raises(ValueError, match="which rows to keep"):
        bound(question)
    assert bound("Filter the rows with Qty over 5, remove the rest and save to Excel") == ("data_filter", "gt", "5")


@pytest.mark.parametrize("question, change", [
    ("Drop the rows where Zone is North", True), ("Actually, drop the last column", True), ("Skip the blank rows", True), ("Ignore the orders where Zone is North", True), ("Drop page 3", True),
    ("Drop the chart", False), ("Drop it", False), ("Skip the chart", False), ("Skip the report for now", False), ("Ignore my last message", False), ("Drop the sales report", False)])
def test_dropping_rows_is_a_request_and_dropping_a_request_is_not(question, change):
    from llmserver.office_intent import action_text
    assert bool(action_text(question.casefold())) == change


@pytest.mark.parametrize("question", ["Rank the top 3 Zone by total Price excluding rows where Qty is under 5", "Tổng Price theo Zone, không tính các dòng có Qty dưới 5"])
def test_a_ranking_without_some_rows(question):
    from llmserver.office_queries import row_comparison
    assert row_comparison(question) == dict(column="Qty", operator="gte", value="5")


@pytest.mark.parametrize("question", [
    "Export the rows with Price over 9 and Qty under 30 to Excel", "Lọc đơn hàng có Price trên 9 và Qty dưới 30 rồi lưu ra Excel",
    "Filter the orders where Qty is between 5 and 30 and save to Excel", "Lọc đơn hàng có Qty từ 5 đến 30 và lưu ra Excel",
    "Export rows with Price over 9 or Qty under 30 to Excel",
])
def test_a_csv_file_is_filtered_like_a_workbook(question):
    def query(file):
        chat = OfficeChat.from_inputs([{"role": "user", "content": question}], OPS, [file], False)
        return {k: v for k, v in chat.spec(chat.stages[0][0])[1]["query"].items() if k != "arithmetic"}
    assert query(FILES[0]) == query(FILES[1]) and len(query(FILES[0])["filters"]) == 2
