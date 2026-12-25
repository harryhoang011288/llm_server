"""Total rows of new Excel files. The numbers are what the test models wrote: they add up in their heads."""
from io import BytesIO

from openpyxl import load_workbook
import pytest

from conftest import FAKE_ENGINE
from llmserver.extract import extract_text
from llmserver.office_chat import real_totals
from office_tools import make_file
from test_number_styles import Files, step
from test_office_chat import done
from test_office_split import PAGE

PRICES = [["Product", "Price (USD)", "Quantity", "Line Total"], ["Chair", 25, 10, 250], ["Lamp", 12.5, 20, 250],
          ["Cabinet", 85, 5, 425], ["Paper", 4, 50, 200]]
COSTS = [["Thuê nhà", 5000000], ["Ăn uống", 3500000], ["Đi lại", 800000], ["Điện nước", 650000]]
INVOICE = [["Item", "Amount"], ["Room", 1000], ["Food", 500], ["Discount", 150]]


@pytest.mark.parametrize("rows, last", [
    ([*PRICES, ["Total", 0, 0, 1325]], ["Total", None, None, "=SUM(D2:D5)"]),       # it is 1125
    ([*COSTS, ["Tổng cộng", 10000000]], ["Tổng cộng", "=SUM(B1:B4)"]),              # it is 9,950,000. No headers
    (COSTS, ["Tổng cộng", "=SUM(B1:B4)"]),                                          # it left the total row out
    (PRICES, ["Total", None, "=SUM(C2:C5)", "=SUM(D2:D5)"]),                        # nobody adds up unit prices
    ([*INVOICE, ["Total", 1300]], ["Total", "=SUM(B2:B3)-B4"]),                     # not 1650
    ([["Quarter", 2025, 2026], ["Q1", 10, 20], ["Q2", 11, 22]], ["Total", "=SUM(B2:B3)", "=SUM(C2:C3)"]),  # years as headers
    ([["Môn", "Điểm", "Hệ số"], ["Toán", 8, 2], ["Văn", 7, 1], ["Tổng", 7.67, 3]], ["Tổng", 7.67, "=SUM(C2:C3)"]),  # a mean
    ([["City", "Mayor"], ["Hue", "An"]], ["Hue", "An"]),                            # nothing to add up
])
def test_total_row_with_real_sums(rows, last):
    assert step(Files(), "excel_create", rows=rows, totals=True)[1][-1] == last
    assert step(Files(), "excel_create", rows=rows)[1] == rows  # other programs send exact values


def test_the_result_is_saved_too():
    """Previews on a phone and this server don't calculate. Before, they showed no total."""
    table = "| Item | Sum |\n|---|---|\n| Rent | $5,000 |\n| Food | $0.35 |"
    assert "Total\t5000.35" in extract_text("Costs.xlsx", make_file.build_xlsx("Costs", table, True)[0])
    created = step(Files(), "excel_create", rows=PRICES, totals=True, raw=True)[1]
    assert "Total\t\t85 [saved formula result]\t1125 [saved" in extract_text("Prices.xlsx", created)


@pytest.mark.parametrize("question, own, real", [
    ("a price list with line totals and a total row", None, True), ("Tạo bảng chi phí có dòng tổng", None, True),
    ("Expenses with a grand total", None, True), ("Chi phí tháng 12 và tổng cộng", None, True),
    ("a list of cities", None, False), ("a table with a total column", None, False),
    ("a budget for our trip", 12, True), ("costs: a 5, b 6, total 12", 12, False), ("a 5, b 6, tổng là 12 đồng", 12, False),
])
def test_when_a_new_table_gets_real_sums(question, own, real):
    """The user's own total stays, also a wrong one."""
    assert real_totals([["Item", "Sum"], ["a", 5], ["b", 6], *([["Total", own]] if own else [])], question) is real


def test_total_row_in_the_chat(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    rows = str([*PRICES, ["Total", 0, 0, 1325]]).replace("'", '"')
    text, events = s.stream(f'Create an Excel price list with a total row tool:write_excel {{"rows":{rows}}}', **PAGE)
    file = done(events)[0]["files"][0]
    sheet = load_workbook(BytesIO(s.get("/api/files/" + file["id"]).content)).active
    assert [c.value for c in sheet[6]] == ["Total", None, None, "=SUM(D2:D5)"] and sheet.auto_filter.ref == "A1:D5"
