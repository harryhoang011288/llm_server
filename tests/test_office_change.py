"""One cell or one new column of a workbook, read from the request (llmserver/office_change.py)."""
import pytest

from llmserver.office_change import step
from llmserver.office_chat import OfficeChat
from llmserver.office_mcp import operations

VI = "## Sheet: Đơn\nMã\tNgày\tKhách hàng\tThành phố\tTrạng thái\tSố tiền\nD001\t2026-03-05\tTrần Văn An\tHuế\tĐã thanh toán\t5000000\nD003\t2026-07-05\tLê Hà\tHà Nội\tChưa thanh toán\t2000000\nD004\t2026-07-05\tLê Hà\tHà Nội\tĐã hủy\t2000000"
EN = "## Sheet: Orders\nCode\tDate\tCustomer\tCity\tStatus\tAmount\n1001\t2026-03-05\tTrần Văn An\tHuế\tPaid\t5000000\n1003\t2026-07-05\tLê Hà\tHà Nội\tUnpaid\t2000000\n1004\t2026-07-06\tLê Hà\tHà Nội\tCancelled\t2000000"


def change(request, table=None, name="O.xlsx"):
    table = table or (EN if request.isascii() or " to " in request else VI)
    found = step(request, [(name, table)])
    return found and found[1][1]["changes"][0]


@pytest.mark.parametrize("request_, key, column, value", [
    ("Đổi trạng thái đơn D003 thành Đã hủy", "D003", "Trạng thái", "Đã hủy"), ("Đổi trạng thái đơn D003 từ chưa thanh toán thành đã thanh toán", "D003", "Trạng thái", "Đã thanh toán"),
    ("Đánh dấu D003 là đã thanh toán", "D003", "Trạng thái", "Đã thanh toán"), ("Đổi số tiền của D003 thành 2,5 triệu", "D003", "Số tiền", 2500000), ("Đổi số tiền của D003 thành 2.500.000", "D003", "Số tiền", 2500000),
    ("Sửa thành phố của Trần Văn An thành Đà Nẵng rồi lưu lại", "Trần Văn An", "Thành phố", "Đà Nẵng"), ("Change the status of 1003 to cancelled", 1003, "Status", "Cancelled"), ("Mark 1003 as paid", 1003, "Status", "Paid"),
    ("Set Amount to 3 million where Code is 1003", 1003, "Amount", 3000000), ("Set the status of Trần Văn An to Unpaid and save it as a new file", "Trần Văn An", "Status", "Unpaid"),
    ("Change the status of 1003 from Unpaid to Paid", 1003, "Status", "Paid"), ("Update Status = Paid for 1004", 1004, "Status", "Paid")])
def test_a_cell_named_by_its_row(request_, key, column, value):
    """The answer was "Please specify one destination cell", or the 4B looked for another text."""
    found = change(request_)
    assert (found["kind"], found["value"], found["values"]) == ("update_by_key", key, {column: value})


@pytest.mark.parametrize("request_", [
    "Change the amount of Lê Hà to 5", "Change the status of 1003 from Paid to Unpaid", "Set the status of all unpaid orders to Paid", "Change Huế to Hà Nội", "Change the color of 1003 to red",
    "Change the date of 1003 to 2026-07-06", "Update the status of 1003 to Paid and the amount to 5", "Change status of 1001 and 1003 to Paid", "Make a chart of 1003 to Excel", "Change the customer name to Mai", "Đổi tên khách hàng thành Lê Hòa",
    "Rename the sheet to Orders", "Rename Amount to Status",
    "Set cell B3 to Paid", "Đổi trạng thái đơn D009 thành Đã hủy", "Sửa D003 thành D005", "Add a column Status with 10% of Amount", "Add a column Notes with 5% of the text",
    "Add a Profit column", "Add a column that shows 10% of Amount", "Add a blank column after City", "Thêm cột trống", "Hide the Date column", "Don't delete the Date column", "Delete the rows with the Date column empty",
    "Delete the Paid column", "Xóa cột Ngày rồi sắp xếp theo Số tiền", "Which columns can I delete?"])
def test_anything_else_is_left_to_the_other_steps(request_):
    assert change(request_) is None


@pytest.mark.parametrize("request_, name, column, number", [
    ("Thêm cột VAT bằng 10% của Số tiền", "VAT", "Số tiền", .1), ("Thêm một cột mới tên là Thuế bằng 8% Số tiền rồi lưu lại", "Thuế", "Số tiền", .08), ("Thêm cột Tổng bằng Số tiền nhân 1,1", "Tổng", "Số tiền", 1.1),
    ("Add a VAT column that is 10% of Amount", "VAT", "Amount", .1), ("Add a column Total = Amount * 1.1", "Total", "Amount", 1.1)])
def test_a_column_with_a_part_of_another(request_, name, column, number):
    """No action of the menu had a number, so the 4B gave up after a minute."""
    assert change(request_) == dict(kind="add_column", name=name, left=column, operator="*", right=number)


@pytest.mark.parametrize("request_, name", [
    ("Thêm cột Ghi chú để trống", "Ghi chú"), ("Thêm cột Ghi chú", "Ghi chú"), ("Add an empty column Checked by", "Checked by"), ("Add a column called Notes and leave it empty", "Notes"), ("Add a Notes column", "Notes")])
def test_an_empty_column(request_, name):
    """The answer was "The column Mã holds text. Turn it into numbers first"."""
    assert change(request_) == dict(kind="add_column", name=name)


@pytest.mark.parametrize("request_, columns", [
    ("Xóa cột Ngày", ["Ngày"]), ("Xoá cột “Ngày” rồi lưu lại file mới", ["Ngày"]), ("Bỏ các cột Ngày, Thành phố và Trạng thái đi giúp mình", ["Ngày", "Thành phố", "Trạng thái"]),
    ("Delete the Date column", ["Date"]), ("Remove the columns Date and City and save it as a new file", ["Date", "City"]), ("Delete columns B and C", ["B", "C"]),
    ("Keep only the Code and Amount columns", ["Date", "Customer", "City", "Status"]), ("Export only the columns Code, Customer and Amount to Excel", ["Date", "City", "Status"]),
    ("Chỉ giữ lại cột Mã và Số tiền", ["Ngày", "Khách hàng", "Thành phố", "Trạng thái"]), ("Xóa tất cả các cột trừ Mã và Số tiền", ["Ngày", "Khách hàng", "Thành phố", "Trạng thái"])])
def test_columns_that_go(request_, columns):
    """The 4B hid the five others for "Xóa cột Ngày"."""
    assert change(request_) == dict(kind="remove_columns", columns=columns)
    assert change("xoa cot ngay va thanh pho", VI) == dict(kind="remove_columns", columns=["Ngày", "Thành phố"])


@pytest.mark.parametrize("request_, old, new", [
    ("Đổi tên cột Mã thành Mã đơn", "Mã", "Mã đơn"), ("Sửa tiêu đề cột Số tiền thành Doanh thu rồi lưu lại", "Số tiền", "Doanh thu"), ("Rename the column Amount to Total", "Amount", "Total"),
    ("Change the Amount header to Total and save it", "Amount", "Total"), ("Change the name of the column Amount to Total paid", "Amount", "Total paid")])
def test_a_column_gets_another_name(request_, old, new):
    """The 4B gave the new name to the sheet."""
    assert change(request_) == dict(kind="replace", old=old, new=new)


def test_only_a_workbook():
    assert change("Change the status of 1003 to Paid", EN, "O.csv") is None and change("Change the status of 1003 to Paid", EN + "\n" + EN) is None
    chat = OfficeChat.from_inputs([{"role": "user", "content": f'<file name="O.xlsx">\n{EN}\n</file>\n\nMark 1003 as paid'}], operations(), [dict(name="O.xlsx", id="a", preview=EN)], False)
    assert chat.stages == [("excel_batch",)] and chat.told == "Changed Status of 1003 to Paid."
