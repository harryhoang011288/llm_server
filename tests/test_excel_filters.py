"""Explicit Excel exports use the user's complete filter, sheet and literals."""
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.office_excel_filters import parse, unsupported
from llmserver.office_mcp import execute, operations, validate_operation
from llmserver.tool_files import FileStore
from office_tools._mcp_files import Store


def query(prompt):
    name, args, sources = parse(prompt)
    assert name == "data_filter" and not sources
    validate_operation(name, dict(args, file_id="upload001"))
    return args


@pytest.mark.parametrize("prompt", [
    "I need a separate Excel file (.xlsx) with just the Staff records where Hours is greater than 40.",
    "Mình cần một tệp Excel (.xlsx) riêng chỉ gồm các dòng trên trang Staff có số giờ ở cột Hours lớn hơn 40.",
    "Xuat giup toi cac dong tren trang Staff co Hours tren 40 ra file Excel moi.",
    "Could you save the rows in the Staff sheet where Hours > 40 to a different workbook?",
])
def test_indirect_export(prompt):
    args = query(prompt)
    assert args["sheet"] == "Staff"
    assert args["query"]["filters"] == [{"column": "Hours", "operator": "gt", "value": "40", "type": "number"}]


@pytest.mark.parametrize("prompt", [
    'Save records where Code = "0041" or Region equals “Hà Nội” as a new Excel workbook.',
    'Tạo một tệp Excel chỉ gồm các dòng có Code là "0041" hoặc Region bằng “Hà Nội”.',
])
def test_literal_values_and_alternatives(prompt):
    assert query(prompt)["query"] == dict(kind="filter", match="any", filters=[
        dict(column="Code", operator="eq", value="0041"),
        dict(column="Region", operator="eq", value="Hà Nội"),
    ])


@pytest.mark.parametrize("prompt,expected", [
    ("From the Staff sheet, export only records where Date is between 2026-02-01 and 2026-02-28.", ["A", "B"]),
    ("Xuất các dòng có Date từ ngày 01/02/2026 đến hết ngày 28/02/2026 trên trang Staff ra file Excel.", ["A", "B"]),
    ('Lọc các dòng trên trang Staff có Hours > 39,5 và City là “Hà Nội” rồi lưu kết quả vào tệp Excel mới.', ["A"]),
    ('Filter rows from Staff where Hours >= 40 and City equals "Hà Nội" and save matching rows in a new workbook.', ["A"]),
    ('Save the rows on Staff where City contains "and" to a new Excel file.', ["B"]),
    ('Lưu các dòng trên trang Staff có Hours không quá 39,5 vào tệp Excel mới.', ["C"]),
    ('Export the rows on Staff where "Pay Rate" is at least 1,000 as a new spreadsheet.', ["B", "C"]),
])
def test_export_and_reopen(prompt, expected, tmp_path):
    store = Store(FileStore(str(tmp_path)), "owner")
    book = Workbook()
    book.active.title = "Other"
    book.active["A1"] = "Unrelated"
    ws = book.create_sheet("Staff")
    ws.append(["ID", "Date", "Hours", "City", "Pay Rate"])
    ws.append(["A", "2026-02-01", 40, "Hà Nội", 100])
    ws.append(["B", "2026-02-28", 50, "Portland", 1000])
    ws.append(["C", "2026-03-01", 39.5, "Hà Nội", 1500])
    original = BytesIO()
    book.save(original)
    data = original.getvalue()
    fid = store.files.save(store.user, "Work.xlsx", data, kind="upload")["id"]
    args = query(prompt)
    assert args["sheet"] == "Staff"
    result = execute(operations()["data_filter"], dict(args, file_id=fid), store)
    assert result["success"] and result["verification"]
    output = store.read(result["data"]["file_id"], {"xlsx"})
    exported = list(load_workbook(BytesIO(output)).active.values)
    assert exported == [r for r in ws.values if r[0] == "ID" or r[0] in expected]
    assert store.read(fid, {"xlsx"}) == data


@pytest.mark.parametrize("prompt", [
    "Filter rows where Hours > 20 in the workbook.",
    "Select orders where Status is Open in the workbook.",
    "Lọc đừng lưu các dòng có Hours trên 40 vào tệp Excel mới.",
    "Put if on routes R2 and R3 together in one new XLSX, excluding all other Route values.",
    "If approved, save the rows where Hours is above 40 to a new file.",
    "How do I export the rows where Hours is above 40?",
    "Preview the rows where Hours > 40. Don't save them.",
    "Show the rows where Hours > 40 in chat.",
    "Filter rows where Hours > 40.",
    "Export rows where Hours > 40 but don't create a file.",
    "Export rows where Hours > 40. Actually wait for approval.",
    "Export rows where Hours > 40 as CSV.",
    "Xuất các dòng có Hours lớn hơn 25.000 vào tệp Excel mới.",
    "Chỉ cho tôi cách xuất các dòng có Hours trên 40.",
    "Đừng lưu các dòng có Hours trên 40 vào tệp Excel mới.",
    "Export rows where Hours > 30% to a new Excel file.",
    "Save the rows from Staff on the Other sheet where Hours is over 40.",
    "Export rows where City is Hà Nội and Hours > 40.",
    'Export rows where Region = "North" then email the file.',
    'Export rows where Region = "North" or Region = "South" and Hours > 40.',
    "Save records where Date is between 2026-02-01 and 2026-02-28 or Hours > 40.",
    "Export rows where Hours > 30 and < 40 into another spreadsheet.",
    "I don't want a new workbook with rows where Cost > 50.",
    "Save the rows where Hours > 40 if there's enough time.",
    "Export rows where Region is not blank to a new file.",
])
def test_refuse_unsupported_incomplete_or_unauthorized(prompt):
    assert parse(prompt) is None


@pytest.mark.parametrize("prompt", [
    "Export rows where Date is after 2026-01-01 and before 2026-02-01.",
    "Export rows where Region is North or Region is South and Hours > 40.",
    'Xuất các dòng có Date từ ngày 01/02/2026 đến ngày 28/02/2026 hoặc Qty > 20.',
])
def test_cannot_fall_back_to_single_condition(prompt):
    assert unsupported(prompt)


def test_named_export():
    args = query("Save only the orders where Status = Pending as a new XLSX named Pending.xlsx.")
    assert args["filename"] == "Pending.xlsx"
    assert args["query"]["filters"] == [dict(column="Status", operator="eq", value="Pending")]


@pytest.mark.parametrize("prompt", [
    "Export rows where Date during February 2024 to a new workbook.",
    "Xuất các dòng có Date trong tháng 2 năm 2024 ra tệp Excel mới.",
])
def test_interval_uses_calendar_year(prompt):
    q = query(prompt)["query"]
    assert q["match"] == "all"
    assert q["filters"] == [
        dict(column="Date", operator="gte", type="date", value="2024-02-01"),
        dict(column="Date", operator="lte", type="date", value="2024-02-29"),
    ]


def test_implicit_alternative():
    q = query("Save a new XLSX containing orders with Status equal to Open or Pending.")["query"]
    assert q["match"] == "any"
    assert q["filters"] == [dict(column="Status", operator="eq", value=s) for s in ("Open", "Pending")]


def test_negative_balance():
    q = query("Put all classes with a negative Balance in a separate .xlsx file for review.")["query"]
    assert q["filters"] == [dict(column="Balance", operator="lt", type="number", value="0")]
