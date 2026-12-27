"""Reject requests that would silently select other columns or a broader set of rows."""

import pytest

from llmserver.office_queries import named_column, row_comparison
from test_office_queries import plan


HEADERS = ("Region", "Sales", "Price", "Status")


@pytest.mark.parametrize("prompt", [
    "Filter rows where Unit Price > 20.",
    "Filter Unit Price > 20.",
    "Lọc các dòng có Unit Price trên 20.",
    "Sum Sales by Region Code.",
    "Tính tổng Sales theo Region Code.",
    "Sort by Sales Representative descending.",
    "Sắp xếp theo Sales Representative giảm dần.",
    "Keep records where Region starts with A and sort by Price.",
    "Lọc các dòng có Region bắt đầu bằng A rồi sắp xếp theo Price.",
    'Filter rows whose Region is "North" and "East".',
    "Filter rows where Region is North and East.",
    "Lọc các hàng có Region là “Bắc” và “Đông”.",
    "Filter Sales above 1 000.",
    "Lọc Sales trên 1 000.",
    "Lọc Sales ít nhất 2,5.",
])
def test_do_not_dispatch_partial_query(prompt):
    chat = plan(prompt, csv=",".join(HEADERS) + "\nWest,12,4,OK\n")
    assert chat.stages[0][0] in ("data_filter", "data_aggregate")
    with pytest.raises(ValueError):
        chat.spec(chat.stages[0][0])


@pytest.mark.parametrize("prompt", ["Filter Sales above 2 million.", "Lọc Sales trên 2 triệu."])
def test_amounts_in_words(prompt):
    chat = plan(prompt, csv=",".join(HEADERS) + "\nWest,12,4,OK\n")
    step = chat.spec("data_filter")[1]
    step = step["query"]["filters"][0] if "query" in step else step
    assert (step["column"], step.get("operator") or step["operation"], step["value"]) == ("Sales", "gt", "2000000")
    chat = plan(prompt, csv="Region,Sales (million),Price\nWest,12,4\n")       # its own unit: ask
    with pytest.raises(ValueError):
        chat.spec("data_filter")


def test_a_range_beside_another_condition():
    chat = plan("Filter Sales > 100 and Price between 20 and 50.", csv=",".join(HEADERS) + "\nWest,12,4,OK\n")
    assert [(f["column"], f["operator"], f["value"]) for f in chat.spec("data_filter")[1]["query"]["filters"]] == [("Sales", "gt", "100"), ("Price", "gte", "20"), ("Price", "lte", "50")]


def test_longest_matching_header_is_still_supported():
    headers = HEADERS + ("Unit Price", "Region Code", "Sales Representative")
    assert row_comparison("Filter rows where Unit Price >= 1,000.50", headers) == {
        "column": "Unit Price", "operator": "gte", "value": "1000.50"}
    assert named_column("Sum Sales by Region Code.", headers, "group_by") == "Region Code"
    assert named_column("Sắp xếp theo Sales Representative giảm dần.", headers, "sort_by") == "Sales Representative"


def test_masked_value_does_not_trigger_unsupported_predicate():
    assert row_comparison('Filter rows where Status is "Starts with A and B".', HEADERS) == {
        "column": "Status", "operator": "eq", "value": "Starts with A and B"}


def test_a_subsequent_action_is_not_a_second_value():
    assert row_comparison("Filter rows where Region is East and sort by Sales.", HEADERS) == {
        "column": "Region", "operator": "eq", "value": "East"}
