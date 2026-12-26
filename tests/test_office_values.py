"""Values and column names of several words, in requests about an attached table (llmserver/office_values.py)."""
import pytest

from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations
from llmserver.office_values import quoted

ALL = operations()
ROWS = [["Mã", "Trạng thái", "Thành phố", "Khách", "Giá"], ["A", "Đã hủy", "Hà Nội", "Trần Văn An", "10"], ["B", "Đã thanh toán", "Huế", "Lê Hà", "9"], ["C", "Chưa thanh toán", "Đà Nẵng", "Lê Hà", "9"]]
XLSX = "## Sheet: Đơn\nBáo cáo\n" + "\n".join("\t".join(row) for row in ROWS)
CSV = "\n".join(",".join(row) for row in ROWS)


def filters(request, name):
    text = f'<file name="{name}">\n{XLSX if name.endswith("xlsx") else CSV}\n</file>\n\n{request}'
    chat = OfficeChat.from_inputs([{"role": "user", "content": text}], ALL, [{"name": name, "id": "a"}], False)
    assert chat.stages == [("data_filter",)]
    query = chat.spec("data_filter")[1]["query"]
    return [(f["column"], f["operator"], f["value"]) for f in query["filters"]], query.get("match"), query.get("exclude", False)


@pytest.mark.parametrize("name", ["Đơn.xlsx", "Đơn.csv"])
@pytest.mark.parametrize("request_, found", [
    ("Lọc các dòng có Trạng thái là Đã hủy và lưu ra Excel", [("Trạng thái", "eq", "Đã hủy")]),
    ("Lọc các dòng có Thành phố là Hà Nội rồi lưu ra Excel", [("Thành phố", "eq", "Hà Nội")]),
    ("Lọc các dòng có Trạng thái khác Đã thanh toán và lưu ra Excel", [("Trạng thái", "ne", "Đã thanh toán")]),
    ("Filter the rows where Khách is Trần Văn An and save to Excel", [("Khách", "eq", "Trần Văn An")]),
    ("Lọc các dòng có Trạng thái là Chưa thanh toán và Giá trên 5 rồi lưu ra Excel", [("Trạng thái", "eq", "Chưa thanh toán"), ("Giá", "gt", "5")])])
def test_a_value_of_several_words_needs_no_quotation_marks(name, request_, found):
    """All of these got "Please quote the complete filter value", or nothing at all for what was cancelled."""
    assert filters(request_, name) == (found, "all", False)


def test_one_of_several_values_and_rows_to_leave_out():
    assert filters("Filter the rows where Thành phố is Hà Nội or Huế and save to Excel", "a.xlsx") == ([("Thành phố", "eq", "Hà Nội"), ("Thành phố", "eq", "Huế")], "any", False)
    assert filters("Lọc bỏ các dòng có Trạng thái là Đã hủy và lưu ra Excel", "a.xlsx") == ([("Trạng thái", "eq", "Đã hủy")], "all", True)


@pytest.mark.parametrize("request_, marked", [
    ("Trạng thái đã hủy rồi lưu", '"Trạng thái" = "đã hủy" rồi lưu'), ("Khách = Lê Hà, Trần Văn An", 'Khách = "Lê Hà", "Trần Văn An"'), ('Khách là "Lê Hà"', 'Khách là "Lê Hà"'),
    ("Thành phố là Hà Nội Mới và lưu", ""), ("Trạng thái không phải là Đã hủy", ""), ("Sắp xếp theo Thành phố", ""), ("Khách là Đã hủy", ""), ("Lọc Giá trên 5", "")])
def test_only_whole_values_of_that_column_are_marked(request_, marked):
    assert quoted(request_, [("a.xlsx", XLSX)]) == (marked or request_) == quoted(request_, [("a.csv", CSV)])
    assert quoted(request_, []) == request_


def test_a_value_that_is_not_in_the_table():
    with pytest.raises(ValueError, match="in quotation marks"):
        filters("Lọc các dòng có Khách là Võ Gia Hân và lưu ra Excel", "a.csv")
