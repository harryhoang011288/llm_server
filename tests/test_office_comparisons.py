"""Every way to say a comparison means the same wherever a condition is read, and never the opposite."""
import pytest

from llmserver import office_catalog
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
FILES = [dict(name="Orders.csv", id="orders.csv", preview=ROWS),
         dict(name="Orders.xlsx", id="orders.xlsx", preview="## Sheet: Sheet\n" + ROWS.replace(",", "\t"))]


def bound(question, file=FILES[0]):
    """The first step for this question, and the filter that it is sure of."""
    chat = OfficeChat.from_inputs([{"role": "user", "content": question}], operations(), [file], False)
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
