"""Values and column names of several words, in requests about an attached table (llmserver/office_values.py)."""
import pytest

from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations
from llmserver.office_values import quoted, rows, scaled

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


@pytest.mark.parametrize("name", ["Đơn.xlsx", "Đơn.csv"])
@pytest.mark.parametrize("request_, found, match, exclude", [
    ("Xuất các đơn đã hủy ra Excel", [("Trạng thái", "Đã hủy")], "all", False), ("Export the orders from Hà Nội to Excel", [("Thành phố", "Hà Nội")], "all", False),
    ("Save the orders of Trần Văn An to a new Excel file", [("Khách", "Trần Văn An")], "all", False), ("Tạo file Excel gồm các đơn chưa thanh toán", [("Trạng thái", "Chưa thanh toán")], "all", False),
    ("Remove the customers from Huế and Đà Nẵng, save the others to Excel", [("Thành phố", "Huế"), ("Thành phố", "Đà Nẵng")], "any", True),
    ("Lọc các đơn chưa thanh toán của Lê Hà và lưu ra Excel", [("Trạng thái", "Chưa thanh toán"), ("Khách", "Lê Hà")], "all", False),
    ("Bỏ các đơn đã hủy rồi lưu ra Excel", [("Trạng thái", "Đã hủy")], "all", True), ("Give me an Excel file with the orders from Huế", [("Thành phố", "Huế")], "all", False)])
def test_rows_named_by_their_values_need_no_model(name, request_, found, match, exclude):
    """The 4B chose no action for some of these, typed the table again for others, and took one of two cities."""
    assert filters(request_, name) == ([(column, "eq", value) for column, value in found], match, exclude)


@pytest.mark.parametrize("request_", [
    "Export the orders to Excel", "Export the orders that are not from Huế to Excel", "Remove everything except the orders from Huế", "Export the orders of Võ Hân from Huế to Excel",
    "Export the orders from Huế over 25.000 to Excel", "Export the orders from Huế as CSV", "Create a chart of the orders from Huế", "Don't export the orders from Huế",
    "Should I export the orders from Huế to Excel?", "Which orders are from Huế?", "Xóa Lê Hà", "Tô vàng các đơn ở Huế"])
def test_anything_more_is_left_to_the_other_steps(request_):
    assert rows(request_, [("a.xlsx", XLSX)]) is None


@pytest.mark.parametrize("name", ["Đơn.xlsx", "Đơn.csv"])
@pytest.mark.parametrize("request_, found", [
    ("Lọc các dòng có Giá trên 5 triệu và lưu ra Excel", [("Giá", "gt", "5000000")]), ("Lọc các đơn đã hủy trên 5 triệu và lưu ra Excel", [("Trạng thái", "eq", "Đã hủy"), ("Giá", "gt", "5000000")]),
    ("Export the orders over 5,000,000 to Excel", [("Giá", "gt", "5000000")]), ("Filter the orders of Lê Hà under 2.5 million and save to Excel", [("Khách", "eq", "Lê Hà"), ("Giá", "lt", "2500000")]),
    ("Xuất đơn của Lê Hà từ 500k trở lên ra Excel", [("Khách", "eq", "Lê Hà"), ("Giá", "gte", "500000")]), ("Xuất các đơn 5 triệu trở xuống ra Excel", [("Giá", "lte", "5000000")])])
def test_amounts_and_values_together(name, request_, found):
    """"The paid orders over 5000" saved the unpaid ones too, and 5 triệu had to be written with all its digits."""
    assert filters(request_, name) == (found, "all", False)


@pytest.mark.parametrize("request_", [
    "Export the customers with more than 3 orders to Excel", "Lọc khách có trên 3 đơn ra Excel", "Lọc các đơn trên 30 ngày ra Excel", "Export at least 5 orders to Excel",
    "Export no more than 10 cancelled orders to Excel", "Lọc các đơn của Võ Hân trên 5 triệu ra Excel",
    "Export the cancelled orders to Excel with only Mã and Giá"])
def test_what_is_not_a_condition(request_):
    assert rows(scaled(request_, [("a.xlsx", XLSX)]), [("a.xlsx", XLSX)]) is None


@pytest.mark.parametrize("request_,together", [
    ("Export the Đã hủy orders or the ones over 5 million to Excel", "any"), ("Remove the orders under 1 million and over 9 million, save to Excel", "any"), ("Lọc các đơn dưới 1 triệu hoặc trên 9 triệu ra Excel", "any"),
    ("Remove the Đã hủy orders and the orders from Huế, save to Excel", "any"), ("Export the orders from Huế or Hà Nội to Excel", "any"), ("Export the orders over 1 million and under 9 million to Excel", "all"),
    ("Export the Đã hủy orders from Huế over 5 million to Excel", "all"), ("Export the Đã hủy orders greater than or equal to 5 million to Excel", "all"),
    ("Export the orders greater than or equal to 5 million to Excel", "all"), ("Export the Đã hủy orders from Huế or Hà Nội to Excel", None), ("Lọc các đơn ở Huế và Hà Nội trên 5 triệu ra Excel", None), ("Export the orders of Lê Hà and Trần Văn An from Huế to Excel", None)])
def test_and_or(request_, together):
    """The 4B wrote both conditions for "the unpaid orders or the ones over 5 million", and the file had 7 of the 44 rows."""
    step = rows(scaled(request_, [("a.xlsx", XLSX)]), [("a.xlsx", XLSX)])
    assert step[1]["query"]["match"] == together if together else step.startswith("Ask for this in two steps")


def test_a_table_in_millions_keeps_its_numbers():
    table = XLSX.replace("Giá", "Giá (triệu đồng)")
    assert scaled("Lọc các đơn trên 5 triệu", [("a.xlsx", table)]) == "Lọc các đơn trên 5 triệu" and scaled("Lọc các đơn trên 5 triệu", [("a.xlsx", XLSX)]) == "Lọc các đơn trên 5000000"
    assert scaled("Ghi 5 triệu vào ô B2", [("a.xlsx", XLSX)]) == "Ghi 5 triệu vào ô B2"


def test_two_sheets_are_not_mixed():
    assert rows("Export the orders from Huế to Excel", [("a.xlsx", XLSX.replace("Báo cáo\n", ""))]) and not rows("Export the orders from Huế to Excel", [("a.xlsx", XLSX + "\n" + XLSX)])
