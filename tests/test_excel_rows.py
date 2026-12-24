"""Whole rows, columns and sheets: removed, sorted, marked, calculated, hidden and renamed in a copy."""
from datetime import datetime
from io import BytesIO

import openpyxl
from openpyxl.styles import Font

from test_excel_edits import Store

HEAD = ["Date", "City", "Revenue", "Cost"]
ROWS = [["03/02/2026", "Hanoi", 900, 300], [None, None, None, None], ["15/01/2026", "Hue", 1500, 700],
        ["03/02/2026", "Hanoi", 900, 300], ["20/12/2025", "Da Nang", 1200, 200], [None, " ", None, None]]


def book(rows=ROWS, total=None, profit=False, second=None):
    data = openpyxl.Workbook()
    ws = data.active
    ws.title = "Sales"
    ws.append(HEAD + (["Profit"] if profit else []))
    for r, row in enumerate(rows, 2):
        ws.append([*row, *([f"=C{r}-D{r}"] if profit and row[2] is not None else [])])
    if total:
        ws.append(total)
    if second:
        data.create_sheet("Notes")["A1"] = second
    return data


def change(data, **item):
    """The saved copy, and what the tool says it did."""
    store = Store(data)
    reply = store.run([item])
    assert reply["success"] and reply["verification"], reply
    return openpyxl.load_workbook(BytesIO(store.outputs[0])), reply["data"]


def refused(data, **item):
    store = Store(data)
    reply = store.run([item])
    assert not reply["success"] and not store.outputs, reply
    return reply["error"]["message"]


def rows(saved, title="Sales"):
    return [list(r) for r in saved[title].iter_rows(min_row=2, values_only=True)]


def test_empty_and_duplicate_rows_are_removed():
    saved, result = change(book(), kind="remove_rows", rows="empty")
    assert rows(saved) == [ROWS[0], ROWS[2], ROWS[3], ROWS[4]] and result["note"] == "Removed 1 empty row"
    saved, result = change(book(), kind="remove_rows", rows="duplicate")
    assert [r[1] for r in rows(saved)] == ["Hanoi", None, "Hue", "Da Nang"] and result["note"] == "Removed 1 duplicate row"
    assert "no duplicate rows" in refused(book(ROWS[:3]), kind="remove_rows", rows="duplicate")


def test_rows_are_sorted_by_date_number_and_text():
    saved, result = change(book(), kind="sort_rows", column="date", descending=True)
    assert [r[0] for r in rows(saved)] == ["03/02/2026", "03/02/2026", "15/01/2026", "20/12/2025"]
    assert "largest or newest first" in result["note"]
    saved, _ = change(book(), kind="sort_rows", column="Revenue")
    assert [r[2] for r in rows(saved)] == [900, 900, 1200, 1500]
    saved, _ = change(book(), kind="sort_rows", column="B")
    assert [r[1] for r in rows(saved)] == ["Da Nang", "Hanoi", "Hanoi", "Hue"]      # empty rows go last
    real = [[datetime(2026, 3, 1), "a", 1, 1], [datetime(2025, 3, 1), "b", 2, 1], [datetime(2026, 1, 1), "c", 3, 1]]
    assert [r[1] for r in rows(change(book(real), kind="sort_rows", column="Date")[0])] == ["b", "c", "a"]
    amounts = [["x", "a", "1.200.000 ₫", 1], ["x", "b", "950.000 ₫", 1], ["x", "c", "20.000.000 ₫", 1]]
    assert [r[1] for r in rows(change(book(amounts), kind="sort_rows", column="Revenue")[0])] == ["b", "a", "c"]


def test_formulas_styles_and_the_total_move_with_their_rows():
    data = book([r for r in ROWS if r[2]], total=["Total", None, "=SUM(C2:C5)", "=SUM(D2:D5)", "=C6-D6"], profit=True)
    data["Sales"]["B3"].font = Font(bold=True)      # Hue
    data["Sales"].row_dimensions[3].height = 33
    saved, _ = change(data, kind="sort_rows", column="Revenue", descending=True)
    ws = saved["Sales"]
    assert [c.value for c in ws["E"]] == ["Profit", "=C2-D2", "=C3-D3", "=C4-D4", "=C5-D5", "=C6-D6"]
    assert ws["B2"].value == "Hue" and ws["B2"].font.bold and ws.row_dimensions[2].height == 33 and not ws["B3"].font.bold
    assert [c.value for c in ws[6]][:4] == ["Total", None, "=SUM(C2:C5)", "=SUM(D2:D5)"]
    saved, _ = change(data, kind="remove_rows", rows="duplicate")
    ws = saved["Sales"]
    assert [c.value for c in ws[5]] == ["Total", None, "=SUM(C2:C4)", "=SUM(D2:D4)", "=C5-D5"] and ws.max_row == 5


def test_rows_stay_where_moving_them_would_change_a_formula():
    running = book([r for r in ROWS if r[2]])
    running["Sales"]["E1"] = "Running"
    for r in range(2, 6):
        running["Sales"][f"E{r}"] = f"=SUM(C$2:C{r})"
    assert "can't be moved safely" in refused(running, kind="sort_rows", column="Revenue")
    assert "another sheet" in refused(book(second="=Sales!C2"), kind="remove_rows", rows="empty")
    merged = book()
    merged["Sales"].merge_cells("A2:B2")
    assert "merged" in refused(merged, kind="remove_rows", rows="empty")
    part = book([r for r in ROWS if r[2]], total=["Tổng cộng", None, "=SUM(C3:C4)", None])
    assert "only some rows" in refused(part, kind="sort_rows", column="City")


def test_cells_are_marked_by_value():
    saved, result = change(book(), kind="mark_cells", column="", operator="gt", value="1000", color="red")
    ws = saved["Sales"]
    marked = [c.coordinate for row in ws for c in row if c.fill.patternType]
    assert marked == ["C4", "C6"] and "Marked 2 cells > 1000 in red" == result["note"]
    saved, _ = change(book(), kind="mark_cells", column="City", operator="eq", value="hanoi", color="yellow")
    assert [c.coordinate for row in saved["Sales"] for c in row if c.fill.patternType] == ["B2", "B5"]
    assert "No cells match" in refused(book(), kind="mark_cells", column="Cost", operator="gt", value=9999, color="red")
    assert "Compare with a number" in refused(book(), kind="mark_cells", column="Cost", operator="gt", value="a lot", color="red")


def test_a_calculated_column_is_added():
    saved, result = change(book(), kind="add_column", name="Profit", left="Revenue", operator="-", right="Cost")
    assert [c.value for c in saved["Sales"]["E"]] == ["Profit", "=C2-D2", None, "=C4-D4", "=C5-D5", "=C6-D6", None]
    assert result["changes"][0]["column"] == "E"
    assert "exists already" in refused(book(), kind="add_column", name="cost", left="Revenue", operator="-", right="Cost")
    assert "holds text" in refused(book(), kind="add_column", name="X", left="City", operator="-", right="Cost")


def test_columns_are_hidden_and_shown():
    data = book()
    data["Sales"].column_dimensions.group("B", "D", hidden=False)       # one entry for three columns
    saved, result = change(data, kind="hide_columns", columns=["D", "City"])
    shown = {k: d.hidden for k, d in saved["Sales"].column_dimensions.items()}
    assert shown["B"] and shown["D"] and not shown.get("C") and result["note"] == "Hid columns B, D"
    saved, result = change(saved, kind="hide_columns", columns=["B"], show=True)
    assert not saved["Sales"].column_dimensions["B"].hidden and saved["Sales"].column_dimensions["D"].hidden
    assert "must stay visible" in refused(book(), kind="hide_columns", columns=["A", "B", "C", "D"])


def test_a_sheet_is_renamed_with_the_formulas_that_use_it():
    saved, result = change(book(second="=SUM(Sales!C2:C6)+'Sales'!D2"), kind="rename_sheet", name="Ngân sách 2027")
    assert saved.sheetnames == ["Ngân sách 2027", "Notes"]
    assert saved["Notes"]["A1"].value == "=SUM('Ngân sách 2027'!C2:C6)+'Ngân sách 2027'!D2"
    assert result["sheet"] == "Ngân sách 2027"
    assert "Another sheet" in refused(book(second="x"), kind="rename_sheet", name="notes")
    assert "sheet name" in refused(book(), kind="rename_sheet", name="a/b")


def test_such_a_change_stands_alone_and_names_a_real_column():
    store = Store(book())
    both = store.run([dict(kind="remove_rows", rows="empty"), dict(kind="set", cell="A1", value="x")])
    assert not both["success"] and "on its own" in both["error"]["message"]
    assert "Date" in refused(book(), kind="sort_rows", column="Price")
