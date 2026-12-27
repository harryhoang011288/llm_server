"""Check public query mode, host binding and real XLSX output together."""
from io import BytesIO

import pytest
from openpyxl import load_workbook

from llmserver.office_chat import OfficeChat
from llmserver.office_queries import row_comparison
from llmserver.office_route import route
from llmserver.office_mcp import operations
from llmserver.office_pool import encode
from test_office_chain_verify import Files, checked


CSV = ("Code,Zone,Unit Price,Qty\n"
       "001,North,11.5,2\n"
       "002,South,9,5\n"
       "003,North,14,3\n"
       "004,South,20,7\n")


def plan(prompt, tools=None, csv=CSV):
    return OfficeChat.from_inputs([{"role": "user", "content": prompt}], tools or operations(),
                                  [dict(name="Orders.csv", id="orders.csv", preview=csv)], False)


def execute(prompt, operation):
    chat = plan(prompt)
    assert chat.stages == [(operation,)]
    spec, args = chat.spec(operation)
    assert spec["function"]["name"] == "query_data"
    assert not spec["function"]["parameters"]["properties"]
    original = CSV.encode()
    store = Files({"orders.csv": original})
    info, blob = checked(store, operation, **args)
    assert store["orders.csv"] == original
    return encode(operation, args), info, list(load_workbook(BytesIO(blob)).active.values)


@pytest.mark.parametrize("prompt", [
    "Filter orders where Unit Price >= 11.5, then sort by qty descending and save to Excel.",
    "Lọc đơn hàng có Unit Price ít nhất 11.5, rồi sắp xếp theo qty giảm dần và lưu ra Excel.",
])
def test_filter_sort_export(prompt):
    params, info, rows = execute(prompt, "data_filter")
    assert params["mode"] == "filter" and params["sort_by"] == "Qty" and params["sort"] == "desc"
    assert params["filter"] == {"column": "Unit Price", "operator": "gte", "value": "11.5"}
    assert info["matched_rows"] == info["saved_rows"] == 3
    assert rows == [("Code", "Zone", "Unit Price", "Qty"), ("004", "South", "20", "7"),
                    ("003", "North", "14", "3"), ("001", "North", "11.5", "2")]


@pytest.mark.parametrize("prompt", [
    'Keep only the orders with Code equal to "001" in a new workbook.',
    'From the CSV, save the rows where Code = "001" as an Excel file.',
    "Từ CSV tạo một tệp Excel chỉ gồm các dòng có Code là “001”.",
    "Lưu riêng các đơn hàng có Code bằng “001” thành tệp Excel mới.",
    "Từ tệp CSV, lưu các dòng có Code bằng “001” vào một tệp Excel mới.",
])
def test_literal_predicate_preserves_a_code(prompt):
    params, info, rows = execute(prompt, "data_filter")
    rule, = params["query"]["filters"] if "query" in params else [params["filter"]]
    assert rule == {"column": "Code", "operator": "eq", "value": "001"}
    assert info["matched_rows"] == 1 and rows[1][0] == "001"


@pytest.mark.parametrize("prompt", [
    "Calculate the sum of Qty by Zone for rows where Unit Price > 10. Save an Excel workbook.",
    "Tính tổng cột Qty theo từng Zone cho các dòng có Unit Price trên 10. Lưu ra tệp Excel nhé.",
])
def test_aggregate_an_explicit_subset(prompt):
    params, info, rows = execute(prompt, "data_aggregate")
    assert params["mode"] == "aggregate" and params["aggregation"] == "sum"
    assert params["metric"] == "Qty" and params["group_by"] == "Zone"
    assert params["filter"] == {"column": "Unit Price", "operator": "gt", "value": "10"}
    assert info["groups"] == 2
    assert rows == [("Zone", "Sum of Qty"), ("South", 7), ("North", 5)]


@pytest.mark.parametrize("prompt", [
    "Group by Zone and calculate the maximum of Qty. Save the results in an Excel file.",
    "Nhóm theo Zone, tính giá trị lớn nhất của Qty và lưu kết quả thành tệp Excel.",
])
def test_grouped_results_are_not_a_blank_sheet(prompt):
    params, _, rows = execute(prompt, "data_aggregate")
    assert params["aggregation"] == "max"
    assert rows == [("Zone", "Max of Qty"), ("South", 7), ("North", 3)]


@pytest.mark.parametrize("prompt", [
    "Sort by Missing descending.",
    "Lọc các dòng có Unknown trên 20.",
    "Filter rows with Qty >= 10%.",
    "Lọc những dòng có Qty > 2,5.",
    "Calculate sum of Qty by Zone filtered to qualified customers.",
    "Group by Unknown and calculate the sum of Qty.",
    "Calculate the sum of Missing by Zone.",
])
def test_missing_or_uncertain_columns_and_compound_predicates(prompt):
    chat = plan(prompt)
    with pytest.raises(ValueError):
        chat.spec(chat.stages[0][0])


@pytest.mark.parametrize("prompt, filters", [
    ("Filter rows with Qty > 10 and Qty < 20.", [("Qty", "gt", "10"), ("Qty", "lt", "20")]), ("Filter rows with Qty > 10 and < 20.", [("Qty", "gt", "10"), ("Qty", "lt", "20")]),
    ('Filter rows where Zone is "South" or "North".', [("Zone", "in", ["South", "North"])])])
def test_compound_predicates(prompt, filters):
    """They had to be asked for one by one."""
    query = plan(prompt).spec("data_filter")[1]["query"]
    assert [(f["column"], f["operator"], f["value"]) for f in query["filters"]] == filters and query["match"] == "all"


def test_filtering_out_reverses_the_condition():
    assert row_comparison("Rank regions after filtering out rows where Qty is 20 or less.") == {
        "column": "Qty", "operator": "gt", "value": "20"}
    assert row_comparison("Loại bỏ các hàng có Qty trên 20.") == {
        "column": "Qty", "operator": "lte", "value": "20"}


def test_contains_in_value_cannot_supply_an_extra_comparison():
    assert row_comparison('Filter rows where Zone contains "Total > 2"') == {
        "column": "Zone", "operator": "contains", "value": "Total > 2"}


def test_filtered_aggregate_requires_both_grants():
    allowed = {k: v for k, v in operations().items() if k != "data_filter"}
    assert plan('Calculate the sum of Qty by Zone for rows where Code is "001".', allowed).blocked


@pytest.mark.parametrize("prompt, ext, expected", [
    ("I need the column headings on the Prices tab.", "xlsx", "excel_inspect"),
    ("Vùng đã sử dụng trên trang tính Prices có mấy hàng và cột?", "xlsx", "excel_inspect"),
    ("Check the CSV for blank fields.", "csv", "data_profile"),
    ("Hãy thống kê dữ liệu bị thiếu của từng cột.", "csv", "data_profile"),
    ("Filter the orders with Qty above 10, then plot Qty by Zone.", "csv", "data_filter chart_create"),
    ("Lọc các đơn hàng có Qty lớn hơn 10 rồi vẽ biểu đồ Qty theo Zone.", "csv", "data_filter chart_create"),
    ("Filter the rows with Qty over 50 only in your reply.", "csv", ""),
    ("Filter by Qty over 10 and paste the results here.", "csv", ""),
    ("Sort by Qty ascending, no file.", "csv", ""),
    ("Lọc các dòng có Qty trên 50 và trả lời ở đây.", "csv", ""),
    ("Create a fresh Excel workbook with columns Item and Qty.", "", "excel_create"),
])
def test_table_request_routing(prompt, ext, expected):
    assert [s[0] for s in route(prompt.casefold(), set(ext.split()))] == expected.split()


@pytest.mark.parametrize("prompt", [
    "Keep records where Qty > 20, no new files.",
    "Keep rows where Qty > 100 in the reply.",
    "Is the maximum Qty by Zone accurate? No new files please.",
    "The minimum Qty by Zone was calculated last week.",
    "I already know the mean Qty by Zone.",
    "Giá trị lớn nhất Qty theo Zone có chính xác không?",
    "Chỉ giữ các dòng có Qty trên 20 trong câu trả lời.",
    "Tính giá trị nhỏ nhất của Qty theo Zone, không cần tệp.",
])
def test_data_questions_do_not_request_exports(prompt):
    assert plan(prompt) is None


@pytest.mark.parametrize("prompt,operation,chart", [
    ("Filter Qty above 2 and sum Unit Price by Zone, then create a chart.", "sum", True),
    ("Lọc Qty trên 2 và tính tổng Unit Price theo Zone, rồi tạo biểu đồ.", "sum", True),
    ("Filter Qty > 2 and count orders per Zone.", "count", False),
    ("Lọc Qty trên 2 rồi đếm theo Zone.", "count", False),
])
def test_aggregation_still_applies_to_filtered_rows(prompt, operation, chart):
    chat = plan(prompt)
    assert chat.stages == [("data_aggregate",)] + ([("chart_create",)] if chart else [])
    _, params = chat.spec("data_aggregate")
    assert params["operation"] == operation and params["group_by"] == "Zone"
    assert params["filter"] == dict(column="Qty", operator="gt", value="2")


@pytest.mark.parametrize("prompt", [
    "Keep records where Qty <= 5 sorted by Unit Price descending.",
    "Lọc các dòng có Qty không quá 5 rồi sắp xếp theo Unit Price giảm dần.",
])
def test_keep_matching_rows_with_order(prompt):
    params, _, rows = execute(prompt, "data_filter")
    params = params.get("query") or params
    assert params["sort_by"] == "Unit Price" and params["sort"] == "desc"
    assert [r[0] for r in rows[1:]] == ["003", "001", "002"]


def test_sort_highest_to_lowest_is_not_a_grouped_ranking():
    params, _, rows = execute("Sort the list by Qty from highest to lowest and keep the first 2 rows.", "data_filter")
    assert params["sort"] == "desc"
    assert [r[0] for r in rows[1:]] == ["004", "002"]
