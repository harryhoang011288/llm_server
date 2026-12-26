"""Every way to say an order means the same wherever a request is read, and never the opposite."""
import pytest

from llmserver import office_menu
from llmserver.office_inputs import ranking_constraints
from llmserver.office_queries import named_column
from llmserver.office_sorting import named, order
from test_office_comparisons import FILES, OPS
from llmserver.office_chat import OfficeChat

# A new word in office_sorting.py belongs here too.
SAID = {
    "desc": ["from largest to smallest", "largest first", "biggest first", "highest first", "from high to low", "high to low", "descending",
             "in decreasing order", "newest first", "latest first", "most recent first", "from newest to oldest", "Z to A", "Z-A",
             "in reverse alphabetical order", "most expensive first", "highest price first", "the cheapest last", "newest orders on top",
             "giảm dần", "từ cao đến thấp", "từ cao xuống thấp", "từ lớn đến nhỏ", "từ nhiều đến ít", "từ mới đến cũ", "mới nhất trước",
             "lớn nhất trước", "đắt nhất trước", "từ Z đến A", "mới nhất lên đầu", "cao nhất ở trên", "giá cao trước", "tu lon den nho"],
    "asc": ["from smallest to largest", "smallest first", "lowest first", "from low to high", "ascending", "in increasing order", "oldest first",
            "from oldest to newest", "A to Z", "A-Z", "cheapest first", "alphabetically", "highest last",
            "tăng dần", "từ thấp đến cao", "từ thấp lên cao", "từ nhỏ đến lớn", "từ bé đến lớn", "từ ít đến nhiều", "từ cũ đến mới", "cũ nhất trước",
            "nhỏ nhất trước", "rẻ nhất trước", "từ A đến Z", "theo bảng chữ cái", "tu thap den cao"],
}


def bound(question, file=FILES[0]):
    chat = OfficeChat.from_inputs([{"role": "user", "content": question}], OPS, [file], False)
    return chat.spec(chat.stages[0][0])[1]


@pytest.mark.parametrize("way, words", [(way, words) for way, said in SAID.items() for words in said])
def test_the_same_order_in_every_reader(way, words):
    pause = "," * (words.startswith(("the ", "giá ")))
    vietnamese = not words.isascii() or words.startswith("tu ")
    question = f"Sắp xếp theo Price{pause} {words} và lưu ra Excel" if vietnamese else f"Sort by Price{pause} {words} and save to Excel"
    for file in FILES:
        assert bound(question, file)["sort"] == way
    assert bound(question)["sort_by"] == "Price"
    assert ranking_constraints(f"Total Price by Zone {words}")["order"] == way
    assert named(question)
    if words not in ("the cheapest last", "highest last"):
        assert office_menu.named_order(question) is (way == "desc")


@pytest.mark.parametrize("text", [
    "at most 5", "at least 5", "ít nhất 5", "nhiều nhất là 5", "the latest file", "file mới nhất", "for the first quarter", "trước ngày 5",
    "giảm giá", "tăng trưởng", "from A2 to B9", "từ 5 đến 10", "Qty lớn hơn 5 trên sheet Sales", "mới nhất trước ngày 5", "a copy first",
])
def test_words_that_name_no_order(text):
    assert order(text) is None and bound(f"Sort by Price {'theo' if not text.isascii() else 'for'} {text}, save to Excel".replace("Price theo", "Price,").replace("Price for", "Price,"))["sort"] == "asc"


@pytest.mark.parametrize("question, limit, way", [
    ("Sắp xếp theo Price giảm dần, lấy 2 dòng đầu và lưu ra Excel", 2, "desc"), ("Sort by Price, cheapest first, keep the first 2 rows, save to Excel", 2, "asc"),
    ("Rank the 3 Zone with the lowest total Price", 3, "asc"), ("Rank the 3 worst Zone by total Price", 3, "asc"),
    ("Xếp hạng 3 Zone có tổng Price nhỏ nhất", 3, "asc"), ("Xếp hạng Zone theo tổng Price từ nhỏ đến lớn", None, "asc"),
    ("Tổng Price 3 tháng đầu năm theo Zone", None, None),
])
def test_how_many_rows_and_which(question, limit, way):
    found = ranking_constraints(question)
    assert (found.get("limit"), found.get("order")) == (limit, way)
    assert found.get("operation") == ("sum" if "tổng" in question.casefold() or "total" in question else None)


@pytest.mark.parametrize("question", ["Rank the top 2 Zone by total Price, lowest first", "Sort by Price and keep the last 2 rows, save to Excel",
                                      "Sắp xếp theo Price, lấy 2 dòng cuối, lưu ra Excel"])
def test_ask_which_rows_to_keep(question):
    with pytest.raises(ValueError):
        bound(question)


def test_an_order_may_follow_the_column():
    headers = ("Code", "Unit Price", "Price")
    assert named_column("Sort by Price high to low", headers, "sort_by") == "Price"
    with pytest.raises(ValueError):
        named_column("Sort by Price Total", headers, "sort_by")
