"""Whole rows, columns and sheets: removed, sorted, marked, calculated, hidden and renamed in a copy."""
from datetime import datetime
from io import BytesIO

import openpyxl
from openpyxl.styles import Font

from llmserver.office_mcp import operations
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
    assert [c.value for c in change(book(), kind="add_column", name="VAT", left="Revenue", operator="*", right=0.1)[0]["Sales"]["E"]][:2] == ["VAT", "=C2*0.1"]
    saved, result = change(book(), kind="add_column", name="Notes")
    assert [c.value for c in saved["Sales"][1]] == [*HEAD, "Notes"] and result["note"] == "Added the empty column Notes"
    assert "none of them" in refused(book(), kind="add_column", name="X", left="Cost")
    assert "exists already" in refused(book(), kind="add_column", name="cost", left="Revenue", operator="-", right="Cost")
    assert "holds text" in refused(book(), kind="add_column", name="X", left="City", operator="-", right="Cost")


def test_columns_are_removed_and_the_others_close_the_gap():
    data = book([r for r in ROWS if r[2]], total=["Total", None, "=SUM(C2:C5)", "=SUM(D2:D5)", "=C6-D6"], profit=True)
    ws = data["Sales"]
    ws["G1"] = "Sales report"       # a title over several columns
    ws.merge_cells("G1:I1")
    ws.auto_filter.ref, ws.print_area, ws.print_title_cols, ws.freeze_panes = "A1:E5", "A1:E6", "A:B", "C2"
    ws.column_dimensions["B"].width, ws.column_dimensions["E"].hidden, ws["C1"].font = 30, True, Font(bold=True)
    saved, result = change(data, kind="remove_columns", columns=["date", "H"])
    ws = saved["Sales"]
    assert [c.value for c in ws[1]] == ["City", "Revenue", "Cost", "Profit", None, "Sales report", None] and result["note"] == "Removed the columns Date, H"
    assert [c.value for c in ws["D"]] == ["Profit", *(f"=B{r}-C{r}" for r in range(2, 7))] and [c.value for c in ws[6]][:3] == [None, "=SUM(B2:B5)", "=SUM(C2:C5)"]
    assert (ws.auto_filter.ref, ws.print_area, ws.print_title_cols, ws.freeze_panes) == ("A1:D5", "'Sales'!$A$1:$D$6", "$A:$A", "B2") and [str(m) for m in ws.merged_cells.ranges] == ["F1:G1"]
    assert ws.column_dimensions["A"].width == 30 and ws.column_dimensions["D"].hidden and ws["B1"].font.bold and not ws["C1"].font.bold
    title = book()
    title["Sales"].insert_rows(1)
    title["Sales"]["A1"] = "Sales report"
    title["Sales"].merge_cells("A1:D1")
    ws = change(title, kind="remove_columns", columns=["Date"])[0]["Sales"]
    assert ws["A1"].value == "Sales report" and [c.value for c in ws[2]] == HEAD[1:] and [str(m) for m in ws.merged_cells.ranges] == ["A1:C1"]


def test_a_column_that_something_needs_stays():
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.worksheet.filters import FilterColumn
    assert "A formula uses the column Cost" in refused(book(profit=True), kind="remove_columns", columns=["Cost"])
    assert "another sheet" in refused(book(second="=Sales!C2"), kind="remove_columns", columns=["Date"])
    assert "must stay" in refused(book(), kind="remove_columns", columns=["A", "B", "C", "D"])
    for formula in ("=SUM(C:C)", "=COUNTA(2:2)"):
        whole = book()
        whole["Sales"]["F1"] = formula
        assert "single cells and areas" in refused(whole, kind="remove_columns", columns=["Date"])
    filtered = book()
    filtered["Sales"].auto_filter.ref = "A1:D7"
    filtered["Sales"].auto_filter.filterColumn.append(FilterColumn(colId=2))
    assert "filtered by Revenue" in refused(filtered, kind="remove_columns", columns=["Revenue"])
    kept = change(filtered, kind="remove_columns", columns=["City"])[0]["Sales"].auto_filter
    assert kept.ref == "A1:C7" and [f.colId for f in kept.filterColumn] == [1]
    ruled = book()
    ruled["Sales"].conditional_formatting.add("C2:C7", CellIsRule(operator="greaterThan", formula=["5"], font=Font(bold=True)))
    assert "conditional rules" in refused(ruled, kind="remove_columns", columns=["Date"])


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


def report(**options):
    """A report: titles, a blank row, the table, its total, a signature in merged cells."""
    data = openpyxl.Workbook()
    ws = data.active
    ws.title = "Sales"
    for row in (["Bảng kê tháng 3", None, None, "=SUM(C5:C7)"], [], [], ["Ngày", "Hàng", "Tiền"],
                [datetime(2026, 2, 3), "Vở", 47000], [], [datetime(2026, 1, 15), "Bút", 25000],
                ["Tổng cộng", None, "=SUM(C5:C7)"], [], [None, "Người lập bảng"]):
        ws.append(row)
    ws.merge_cells("A1:C1")
    ws.merge_cells("B10:C10")
    ws["A5"].number_format = ws["A7"].number_format = "dd/mm/yyyy"
    return data


def test_a_table_below_titles_is_sorted_and_cleaned():
    ws = change(report(), kind="sort_rows", column="Ngày")[0]["Sales"]
    assert [ws[f"B{r}"].value for r in range(4, 9)] == ["Hàng", "Bút", "Vở", None, None] and ws["C8"].value == "=SUM(C5:C7)"
    saved, result = change(report(), kind="remove_rows", rows="empty")
    ws = saved["Sales"]
    assert result["note"] == "Removed 1 empty row"      # not the ones below the titles
    assert [ws[f"A{r}"].value for r in (1, 4, 7)] == ["Bảng kê tháng 3", "Ngày", "Tổng cộng"]
    assert ws["C7"].value == ws["D1"].value == "=SUM(C5:C6)" and ws["B9"].value == "Người lập bảng"
    assert sorted(map(str, ws.merged_cells.ranges)) == ["A1:C1", "B9:C9"]
    ws = change(report(), kind="mark_cells", column="Ngày", operator="gte", value="01/02/2026", color="red")[0]["Sales"]
    assert [c.coordinate for row in ws for c in row if c.fill.patternType] == ["A5"]


def test_a_new_row_goes_above_the_total_and_is_read_like_its_columns():
    saved, result = change(report(), kind="add_row", values=["05/03/2026", "Thước", "12.000"])
    ws = saved["Sales"]
    assert [c.value for c in ws[8]][:3] == [datetime(2026, 3, 5), "Thước", 12000] and ws["A8"].number_format == "dd/mm/yyyy"
    assert ws["A9"].value == "Tổng cộng" and ws["C9"].value == ws["D1"].value == "=SUM(C5:C8)"
    assert "B11:C11" in map(str, ws.merged_cells.ranges) and "Added row 8" in result["note"]
    typed = book([["01/02/2026", "Hue", 5, 1], ["02/02/2026", "Vinh", 7, 1]], total=["Total", None, 12, 2])
    saved, result = change(typed, kind="add_row", values=["03/02/2026", "0047", "8", None])
    assert rows(saved)[2:] == [["03/02/2026", "0047", 8, None], ["Total", None, 12, 2]]
    assert "typed, not calculated, so it doesn't count the new Revenue" in result["note"]
    assert "Give 4 values" in refused(book(), kind="add_row", values=["x"])
    assert "like 2026-01-31" in refused(report(), kind="add_row", values=["soon", "Thước", 1])


def test_a_rule_reaches_the_new_row():
    from openpyxl.worksheet.datavalidation import DataValidation
    data = book([r for r in ROWS if r[2]])
    rule = DataValidation(type="list", formula1='"Hanoi,Hue"')
    rule.add("B2:B5")
    data["Sales"].add_data_validation(rule)
    ws = change(data, kind="add_row", values=["01/03/2026", "Hue", 1, 1])[0]["Sales"]
    assert str(ws.data_validations.dataValidation[0].sqref) == "B2:B6"


def test_similar_names_stay_apart():
    data = book([["1/1/2026", "Vinh", 3, 1], ["2/1/2026", "An", 1, 1], ["3/1/2026", "Đà Nẵng", 2, 1], ["Tổng công ty", "Hue", 2, 1]])
    data.create_sheet("NetSales")["A1"] = 5
    data["NetSales"]["A2"] = "=NetSales!A1+Sales!C2+'Sales'!C3"
    saved, _ = change(data, kind="rename_sheet", name="Q1")
    assert saved["NetSales"]["A2"].value == "=NetSales!A1+'Q1'!C2+'Q1'!C3"
    del data["NetSales"]
    saved, _ = change(data, kind="sort_rows", column="City")
    assert [r[1] for r in rows(saved)] == ["An", "Đà Nẵng", "Hue", "Vinh"]      # a name that starts like a total


def test_other_changes_find_the_header_too():
    data = report()
    data["Sales"]["D1"] = None
    ws = change(data, kind="add_column", name="Gấp đôi", left="Tiền", operator="+", right="Tiền")[0]["Sales"]
    assert [ws[f"D{r}"].value for r in range(4, 9)] == ["Gấp đôi", "=C5+C5", None, "=C7+C7", None]
    ws = change(report(), kind="update_by_key", key="Hàng", value="Bút", values={"Tiền": 9})[0]["Sales"]
    assert ws["C7"].value == 9
    ws = change(report(), kind="style", used=True, freeze=True)[0]["Sales"]
    assert ws.freeze_panes == "A5"
    ws = change(report(), kind="style", column="Tiền", format="vnd")[0]["Sales"]
    assert "₫" in ws["C5"].number_format and "₫" not in ws["C4"].number_format
    inspected = operations()["excel_inspect"].func(dict(file_id="uploaded"), Store(report()))["sheets"][0]
    assert inspected["first_30_headers"] == ["Ngày", "Hàng", "Tiền", ""] and inspected["header_row"] == 4
