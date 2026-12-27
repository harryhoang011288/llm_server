"""Which rows of an attached table a request asks for, read without the model (llmserver/office_asked.py)."""
import datetime as dt

import pytest

from llmserver import office_periods
from llmserver.grounding import unaccented
from llmserver.office_asked import amounts, rows, scaled, values
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations

ALL = operations()
ROWS = [["Mã", "Ngày", "Trạng thái", "Thành phố", "Khách", "Giá"], ["A", "2026-03-05", "Đã hủy", "Hà Nội", "Trần Văn An", "10"], ["B", "2026-06-30", "Đã thanh toán", "Huế", "Lê Hà", "9"],
        ["C", "2026-07-01", "Chưa thanh toán", "Đà Nẵng", "Lê Hà", "9"], ["D", "2026-09-10", "Đã thanh toán", "Huế", "An", "7"]]
XLSX = "## Sheet: Đơn\nBáo cáo\n" + "\n".join("\t".join(row) for row in ROWS)
CSV = "\n".join(",".join(row) for row in ROWS)
ENGLISH = "\n".join("\t".join(r) for r in [["Code", "Date", "Status", "City", "Amount"], ["A", "2026-03-05", "Paid", "Vinh", "10"], ["B", "2026-06-30", "Unpaid", "York", "9"], ["C", "2026-07-01", "New", "York", "8"]])
STATUS, CITY, WHO, PRICE, DAY = "Trạng thái", "Thành phố", "Khách", "Giá", "Ngày"


def query(request, table=XLSX, name="a.xlsx"):
    """The whole query for a request, through the same door as a chat."""
    chat = OfficeChat.from_inputs([{"role": "user", "content": f'<file name="{name}">\n{table}\n</file>\n\n{request}'}], ALL, [{"name": name, "id": "a"}], False)
    assert chat.stages == [("data_filter",)] and not chat.unclear
    return chat.spec("data_filter")[1]["query"]


def short(found):
    return [(f["column"], f["operator"], f["value"]) for f in found.get("filters", [])], found.get("match", "all"), bool(found.get("exclude"))


def alone(request, table=XLSX):
    """What rows() makes of it: a query, a question to the user, or None."""
    step = rows(scaled(request, [("a.xlsx", table)]), [("a.xlsx", table)])
    return step[1][1]["query"] if isinstance(step, tuple) else step


@pytest.mark.parametrize("name", ["Đơn.xlsx", "Đơn.csv"])
@pytest.mark.parametrize("request_, found, exclude", [
    ("Xuất các đơn đã hủy ra Excel", [(STATUS, "eq", "Đã hủy")], False), ("Export the orders from Hà Nội to Excel", [(CITY, "eq", "Hà Nội")], False),
    ("Save the orders of Trần Văn An to a new Excel file", [(WHO, "eq", "Trần Văn An")], False), ("Tạo file Excel gồm các đơn chưa thanh toán", [(STATUS, "eq", "Chưa thanh toán")], False),
    ("Remove the customers from Huế and Đà Nẵng, save the others to Excel", [(CITY, "in", ["Huế", "Đà Nẵng"])], True),
    ("Lọc các đơn chưa thanh toán của Lê Hà và lưu ra Excel", [(STATUS, "eq", "Chưa thanh toán"), (WHO, "eq", "Lê Hà")], False),
    ("Bỏ các đơn đã hủy rồi lưu ra Excel", [(STATUS, "eq", "Đã hủy")], True), ("Give me an Excel file with the orders from Huế", [(CITY, "eq", "Huế")], False),
    ("Lọc các đơn chưa được thanh toán ra Excel", [(STATUS, "eq", "Chưa thanh toán")], False), ("Lọc các đơn bị hủy ra Excel", [(STATUS, "eq", "Đã hủy")], False),
    ("Lọc các đơn đã huỷ ra Excel", [(STATUS, "eq", "Đã hủy")], False), ("Loại bỏ đơn của Lê Hà và lưu ra Excel", [(WHO, "eq", "Lê Hà")], True),
    ("Export the orders that are not from Huế to Excel", [(CITY, "eq", "Huế")], True), ("Remove everything except the orders from Huế, save to Excel", [(CITY, "eq", "Huế")], False),
    ("Lọc các đơn trên 5 triệu trừ đơn đã hủy ra Excel", [(PRICE, "gt", "5000000"), (STATUS, "not_in", ["Đã hủy"])], False)])
def test_rows_named_by_their_values_need_no_model(name, request_, found, exclude):
    """The 4B chose no action for some of these, typed the table again for others, and took one of two cities."""
    assert short(query(request_, CSV if name.endswith("csv") else XLSX, name)) == (found, "all", exclude)


@pytest.mark.parametrize("request_", [
    "Export the orders to Excel", "Export the orders of Võ Hân from Huế to Excel", "Export the orders from Huế over 25.000 to Excel", "Export the orders from Huế as CSV",
    "Create a chart of the orders from Huế", "Don't export the orders from Huế", "Should I export the orders from Huế to Excel?", "Which orders are from Huế?", "Xóa Lê Hà", "Tô vàng các đơn ở Huế",
    "Export at least 5 orders to Excel", "Export no more than 10 cancelled orders to Excel", "Lọc các đơn của Võ Hân trên 5 triệu ra Excel", "Export the rows from 5 to 10 to Excel",
    "Export the cancelled orders to Excel with only Mã and Giá", "Export the cancelled orders from US to Excel", "Export the orders in June and August to Excel", "Export the first 2 orders to Excel"])
def test_anything_more_is_left_to_the_other_steps(request_):
    assert alone(request_) is None


@pytest.mark.parametrize("request_, found", [
    ("Export the unpaid orders of An to an Excel file", ["Unpaid", "An"]), ("export the unpaid orders of an to excel", None), ("Export the unpaid orders to an Excel file", ["Unpaid"]),
    ("Export the new orders to Excel", ["New"]), ("export the unpaid orders of my to excel", None), ("Export the New orders to a new Excel file", ["New"]), ("Export the unpaid orders to a new file", ["Unpaid"])])
def test_a_value_that_is_also_an_ordinary_word(request_, found):
    """All unpaid orders were saved for "the unpaid orders of An": the name was taken for "an"."""
    table = "Code\tStatus\tCustomer\tTotal\nA\tUnpaid\tAn\t5\nB\tUnpaid\tMy\t6\nC\tNew\tHoa\t7"
    asked = alone(request_, table)
    assert (asked and [f["value"] for f in asked["filters"]]) == found


@pytest.mark.parametrize("request_, found", [
    ("Export the orders of An to Excel", [["Trần Văn An", "Nguyễn Văn An"]]), ("Lọc các đơn chưa thanh toán của Thành rồi lưu ra Excel", ["Chưa thanh toán", "Lê Văn Thành"]),
    ("xuat cac don chua thanh toan cua an ra excel", ["Chưa thanh toán", ["Trần Văn An", "Nguyễn Văn An"]]), ("Export the unpaid orders of Danh to Excel", None), ("Export the orders of An and Thành to Excel", [["Trần Văn An", "Nguyễn Văn An", "Lê Văn Thành"]]),
    ("Remove the orders of An and save to Excel", [["Trần Văn An", "Nguyễn Văn An"]]), ("Lọc các đơn chưa thanh toán. Lưu ra file Excel", ["Chưa thanh toán"]), ("Lọc các đơn ở Thành phố Huế rồi lưu thành file Excel", ["Huế"]),
    ("Export the unpaid orders. An Excel file, please", ["Unpaid"]), ("Export the unpaid orders to An Excel file", ["Unpaid"])])
def test_a_first_name_is_no_small_word(request_, found):
    """The customers are "Trần Văn An" and "Nguyễn Văn An". "Of An" was left out as if it were "an", and the file had everybody's orders."""
    table = "Mã\tTrạng thái\tKhách hàng\tThành phố\tSố tiền\nA\tChưa thanh toán\tTrần Văn An\tHuế\t5000\nB\tUnpaid\tNguyễn Văn An\tHà Nội\t6000\nC\tChưa thanh toán\tLê Văn Thành\tHuế\t7000"
    asked = alone(request_, table)
    assert (asked and [f["value"] for f in asked["filters"]]) == found


@pytest.mark.parametrize("request_, vi, said", [
    ("Export the orders that haven't been paid to Excel", False, "Kept the rows where Status is Unpaid."), ("Who hasn't paid yet? Put them in an Excel file", False, "Kept the rows where Status is Unpaid."),
    ("Export every order that isn't cancelled to Excel", False, "Left out the rows where Status is Cancelled."), ("Tách riêng các đơn chưa thanh toán ra một file Excel mới giúp em", True, "Kept the rows where Trạng thái is Chưa thanh toán."),
    ("Mình cần danh sách đơn trên 8 triệu, xuất Excel nhé", True, "Kept the rows where Giá is over 8000000."), ("Bỏ các đơn dưới 1 triệu đi rồi lưu lại file Excel", True, "Left out the rows where Giá is under 1000000."),
    ("Xuất các đơn trên một triệu ra Excel", True, "Kept the rows where Giá is over 1000000."), ("Lọc giúp mình mấy đơn của Lê Hà dưới nửa triệu", True, "Kept the rows where Khách is Lê Hà and Giá is under 500000."),
    ("Lấy ra các đơn mà khách còn nợ tiền, lưu Excel", True, "Kept the rows where Trạng thái is Chưa thanh toán."), ("Xuất Excel các đơn ở Huế với Đà Nẵng đã trả tiền", True, "Kept the rows where Thành phố is Huế or Đà Nẵng and Trạng thái is Đã thanh toán."),
    ("Export the orders of customers who still owe us money to Excel", None, "Kept the rows where Status is Unpaid."), ("Filter for Mai and Hoa, only the unpaid ones", None, "Kept the rows where Customer is Mai or Hoa and Status is Unpaid."),
    ("Export orders with a total under a million that were paid", None, "Kept the rows where Total is under 1000000 and Status is Paid.")])
def test_the_way_people_ask(request_, vi, said):
    """An amount in words was left out, and the file had every paid order. "Lọc" alone took one condition of two."""
    table = XLSX if vi else "## Sheet: S\nCode\tCustomer\tStatus\tTotal\nA\tLê Hà\tPaid\t5000000\nB\tMai\tUnpaid\t20000\nC\tHoa\tCancelled\t900000"
    assert rows(scaled(request_, [("a.xlsx", table)]), [("a.xlsx", table)])[0] == said


@pytest.mark.parametrize("name", ["Đơn.xlsx", "Đơn.csv"])
@pytest.mark.parametrize("request_, found", [
    ("Lọc các dòng có Giá trên 5 triệu và lưu ra Excel", [(PRICE, "gt", "5000000")]), ("Lọc các đơn đã hủy trên 5 triệu và lưu ra Excel", [(STATUS, "eq", "Đã hủy"), (PRICE, "gt", "5000000")]),
    ("Export the orders over 5,000,000 to Excel", [(PRICE, "gt", "5000000")]), ("Filter the orders of Lê Hà under 2.5 million and save to Excel", [(WHO, "eq", "Lê Hà"), (PRICE, "lt", "2500000")]),
    ("Xuất đơn của Lê Hà từ 500k trở lên ra Excel", [(WHO, "eq", "Lê Hà"), (PRICE, "gte", "500000")]), ("Xuất các đơn 5 triệu trở xuống ra Excel", [(PRICE, "lte", "5000000")]),
    ("Export the orders between 2 and 5 million to Excel", [(PRICE, "gte", "2000000"), (PRICE, "lte", "5000000")]), ("Lọc các đơn từ 500k đến 1,5 triệu ra Excel", [(PRICE, "gte", "500000"), (PRICE, "lte", "1500000")]),
    ("Lọc các đơn 2-5 triệu ở Huế ra Excel", [(PRICE, "gte", "2000000"), (PRICE, "lte", "5000000"), (CITY, "eq", "Huế")])])
def test_amounts_and_values_together(name, request_, found):
    """"The paid orders over 5000" saved the unpaid ones too, and 5 triệu had to be written with all its digits."""
    assert short(query(request_, CSV if name.endswith("csv") else XLSX, name)) == (found, "all", False)


@pytest.mark.parametrize("request_, said", [("Lọc khách có trên 3 đơn ra Excel", "trên 3 đơn"), ("Lọc các đơn trên 30 ngày ra Excel", "trên 30 ngày"), ("Export the customers with more than 3 orders to Excel", "more than 3 orders")])
def test_a_count_or_an_age_is_no_amount(request_, said):
    """The file had every order with a price over 3."""
    assert alone(request_) == f'No column of the table says "{said}". Which one should I compare? For example: Giá over 1000.'
    assert "No column" not in str(alone(request_, "Khách\tSố đơn\tSố ngày\tOrders\nAn\t5\t40\t5\nHà\t2\t3\t2"))


@pytest.mark.parametrize("request_, together", [
    ("Export the Đã hủy orders or the ones over 5 million to Excel", "any"), ("Remove the orders under 1 million and over 9 million, save to Excel", "any"), ("Lọc các đơn dưới 1 triệu hoặc trên 9 triệu ra Excel", "any"),
    ("Remove the Đã hủy orders and the orders from Huế, save to Excel", "any"), ("Export the orders from Huế or Hà Nội to Excel", "all"), ("Export the orders over 1 million and under 9 million to Excel", "all"),
    ("Export the Đã hủy orders from Huế over 5 million to Excel", "all"), ("Export the Đã hủy orders greater than or equal to 5 million to Excel", "all"),
    ("Export the orders greater than or equal to 5 million to Excel", "all"), ("Export the Đã hủy orders from Huế or Hà Nội to Excel", "all"), ("Lọc các đơn ở Huế và Hà Nội trên 5 triệu ra Excel", "all"),
    ("Export the Đã hủy orders over 5 million and the Đã thanh toán ones over 1 million to Excel", None), ("Export the Đã hủy orders or those between 2 and 5 million to Excel", None)])
def test_and_or(request_, together):
    """The 4B wrote both conditions for "the unpaid orders or the ones over 5 million", and the file had 7 of the 44 rows."""
    asked = alone(request_)
    assert asked["match"] == together if together else asked.startswith("Ask for this in two steps")


@pytest.mark.parametrize("request_, order", [
    ("Export the 2 largest orders to Excel", (PRICE, "desc", 2)), ("Lấy 2 đơn mới nhất ở Huế lưu ra Excel", (DAY, "desc", 2)), ("Keep the top 3 orders from Huế, save to Excel", (PRICE, "desc", 3)),
    ("Export the orders from Huế sorted by Giá to Excel", (PRICE, "asc", None)), ("Lọc đơn ở Huế sắp xếp theo Ngày giảm dần rồi lưu ra Excel", (DAY, "desc", None)),
    ("Xuất đơn ở Huế, sắp xếp theo Ngày mới nhất trước, ra Excel", (DAY, "desc", None)), ("Export the orders from Huế to Excel, largest Giá first", (PRICE, "desc", None)),
    ("Xuất đơn ở Huế ra Excel, mới nhất lên đầu", (DAY, "desc", None)), ("I need the 2 most recent orders as an Excel file", (DAY, "desc", 2)),
    ("Sort the orders from Huế by Giá, largest first, and save to Excel", (PRICE, "desc", None)), ("Lấy 2 đơn có Giá thấp nhất ra Excel", (PRICE, "asc", 2)), ("Export the two oldest orders to Excel", (DAY, "asc", 2))])
def test_an_order_or_the_first_ones(request_, order):
    asked = alone(request_)
    assert (asked["sort_by"], asked["sort"], asked.get("limit")) == order and (("Huế" in str(asked.get("filters"))) == ("Huế" in request_))


def test_the_words_without_accents():
    """Many people type Vietnamese this way. The answer was "Specify the exact Excel action and target", or rows of the wrong status."""
    for request_ in ("Xuất các đơn chưa thanh toán trên 5 triệu ra Excel", "Lọc các đơn đã hủy ở Hà Nội ra Excel", "Bỏ các đơn đã hủy rồi lưu ra Excel", "Lọc đơn từ 5 đến 10 triệu ra Excel",
                     "Lấy 2 đơn mới nhất ở Huế lưu ra Excel", "Lọc các đơn từ tháng 7 trở đi ra Excel", "Lọc đơn quý 1 đã hủy ra Excel", "Lọc các đơn trên 5 triệu trừ đơn đã hủy ra Excel",
                     "Lọc đơn có Giá dưới 1 triệu hoặc trên 9 triệu ra Excel", "Lọc đơn từ 5 triệu trở lên ra Excel", "Lọc đơn ở Huế sắp xếp theo Ngày giảm dần ra Excel", "Lọc các đơn chưa được thanh toán ra Excel"):
        assert (asked := alone(request_)) and {**asked, "vietnamese": 1} == {**alone(unaccented(request_).lower()), "vietnamese": 1}, request_
    assert alone("xuat cac don chua giao ra excel") is None


@pytest.mark.parametrize("request_, low, high", [
    ("Export the orders after 30 June 2026 to Excel", "2026-07-01", None), ("Export the orders since 1 July to Excel", "2026-07-01", None), ("Export the orders in March to Excel", "2026-03-01", "2026-04-01"),
    ("Lọc các đơn từ tháng 7 trở đi ra Excel", "2026-07-01", None), ("Lọc các đơn trước ngày 30/6/2026 ra Excel", None, "2026-06-30"), ("Export the orders of the first quarter to Excel", "2026-01-01", "2026-04-01"),
    ("Export the orders from 2026-03-05 to 2026-06-30 to Excel", "2026-03-05", "2026-07-01"), ("Lọc đơn từ tháng 3 đến tháng 6 ra Excel", "2026-03-01", "2026-07-01"),
    ("Export the orders until 30 June to Excel", None, "2026-07-01"), ("Export the orders with Ngày on or after 2026-07-01 to Excel", "2026-07-01", None),
    ("Export the orders in the second half of the year to Excel", "2026-07-01", "2027-01-01"), ("Xuất đơn 6 tháng đầu năm 2026 ra Excel", "2026-01-01", "2026-07-01"), ("Xuất đơn nửa cuối năm ra Excel", "2026-07-01", "2027-01-01")])
def test_days_and_months(request_, low, high):
    assert short(query(request_))[0] == [(DAY, op, value) for op, value in (("gte", low), ("lt", high)) if value]


def test_a_date_that_could_be_two_days_is_not_guessed():
    english = "Export the orders before 5/6/2026 to Excel"
    assert alone(english, ENGLISH) is None and alone(english.replace("5/6", "25/6"), ENGLISH)["filters"][0]["value"] == "2026-06-25"
    assert alone(english)["filters"][0]["value"] == "2026-06-05"        # a Vietnamese table
    assert alone(english, ENGLISH.replace("2026-03-05", "3/25/2026").replace("2026-06-30", "6/30/2026").replace("2026-07-01", "7/1/2026"))["filters"][0]["value"] == "2026-05-06"
    assert alone("Export the orders in March to Excel", ENGLISH.replace("2026-07", "2025-07")) is None      # of which year?


def test_days_that_count_from_today():
    def read(text, today=dt.date(2026, 2, 11)):
        found = []
        office_periods.replaced(text, None, True, today, lambda m, low, high: found.append((str(low), str(high))) or " ")
        return found
    assert read("orders of last month") == read("đơn tháng trước") == read("don thang truoc") == [("2026-01-01", "2026-02-01")]
    assert read("this quarter") == read("quý này") == [("2026-01-01", "2026-04-01")] and read("last quarter") == [("2025-10-01", "2026-01-01")]
    assert read("last week") == [("2026-02-02", "2026-02-09")] and read("since yesterday") == [("2026-02-10", "None")] and read("năm ngoái") == read("last year") == [("2025-01-01", "2026-01-01")]
    assert read("orders that may be late") == read("over 2026") == read("model 12.5.2026.1") == [] and read("in June and August 2026") == [("None", "None")]
    assert read("the last 6 months") == [] and read("nửa đầu tháng 3/2026") == [("2026-03-01", "2026-04-01")]      # and "nửa đầu" stays in the text


def test_a_table_in_millions_keeps_its_numbers():
    table = XLSX.replace("Giá", "Giá (triệu đồng)")
    assert scaled("Lọc các đơn trên 5 triệu", [("a.xlsx", table)]) == "Lọc các đơn trên 5 triệu" and scaled("Lọc các đơn trên 5 triệu", [("a.xlsx", XLSX)]) == "Lọc các đơn trên 5000000"
    assert scaled("Ghi 5 triệu vào ô B2", [("a.xlsx", XLSX)]) == "Ghi 5 triệu vào ô B2" and amounts("don tren 5 trieu", [("a.xlsx", XLSX)]) == ["5000000"]


def test_two_sheets_are_not_mixed():
    assert alone("Export the orders from Huế to Excel", XLSX.replace("Báo cáo\n", "")) and not alone("Export the orders from Huế to Excel", XLSX + "\n" + XLSX)
    assert values("the orders from Huế and Hà Nội, not Lê Hà", [("a.xlsx", XLSX)]) == [(CITY, "Huế"), (CITY, "Hà Nội"), (WHO, "Lê Hà")]
