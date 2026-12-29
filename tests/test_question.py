"""What a question about a table asks for, when the model's call says something else (office_tools/_question.py)."""
from types import SimpleNamespace

import pytest

from office_tools import _question, analyze_table

ROWS = [("Date", "Branch", "Product", "Sales person", "Customer", "Revenue", "Unit price")] + [
    (f"2026-{month:02}-{day}", branch, product, person, customer, revenue, price) for month, day, branch, product, person, customer, revenue, price in [
        (1, 10, "Huế", "Pen", "An", "Bao Long", 60, 2), (1, 20, "Huế", "Book", "Bình", "Minh Tâm", 60, 9), (2, 10, "Hà Nội", "Pen", "An", "Bao Long", 100, 3),
        (3, 10, "Huế", "Pen", "Bình", "Minh Tâm", 50, 2), (4, 10, "Vinh", "Book", "An", "Minh Tâm", 20, 7), (5, 10, "Vinh", "Book", "Bình", "Bao Long", 75, 7)]]


def asked(question, **args):
    file = SimpleNamespace(name="sales.csv", read=lambda: "\n".join(",".join(map(str, row)) for row in ROWS).encode())
    text = analyze_table.run(args, SimpleNamespace(files=[file], typed_text=question))
    return [[c.strip() for c in line[2:-2].split(" | ")] for line in text.splitlines() if line.startswith("| ")][1:], text


@pytest.mark.parametrize("question,first", [
    ("Which branch has the highest revenue?", ["Huế", "170", "3"]), ("Chi nhánh... Branch nào doanh thu cao nhất?", ["Huế", "170", "3"]),
    ("Which product brings in the most?", ["Pen", "210", "3"]), ("Who sold the most?", ["Bình", "185", "3"]), ("Who bought the most?", ["Bao Long", "235", "3"]),
    ("Which month was the best?", ["2026-01", "120", "2"]), ("Tháng nào yếu nhất?", ["2026-04", "20", "1"])])
def test_the_best_one_is_added_up(question, first):
    """Asked for the best branch, small models ask for the largest single row."""
    rows, text = asked(question, operation="top", column="Revenue", limit=1)
    assert rows == [first] and "For single rows, use operation rows" in text


@pytest.mark.parametrize("question,column,first", [
    ("What was the largest order?", "Revenue", ["2026-02-10", "Hà Nội"]), ("Which customer placed the largest order?", "Revenue", ["2026-02-10", "Hà Nội"]),
    ("Which product has the highest unit price?", "Unit price", ["2026-01-20", "Huế"]), ("Top row", "Revenue", ["2026-02-10", "Hà Nội"]),
    ("What is the oldest sale?", "Date", ["2026-01-10", "Huế"]), ("What is the smallest sale?", "Revenue", ["2026-04-10", "Vinh"])])
def test_a_single_row_stays_one(question, column, first):
    rows, text = asked(question, operation="top", column=column, limit=1)
    assert rows[0][:2] == first and "added up" not in text


@pytest.mark.parametrize("args", [dict(operation="top"), dict(operation="top", by="Product"), dict(operation="group", by="Product")])
def test_the_product_that_sold_least_is_not_the_smallest_line(args):
    """Asked which product sold least, the 4B asked for the smallest line of each one, and all of them had sold 1."""
    rows, text = asked("Which product sold the least?", column="Revenue", function="min", order="asc", limit=1, **args)
    assert rows[0][:2] == ["Book", "155"] and "added up for each Product" in text
    assert asked("What is the smallest order of each product?", column="Revenue", function="min", operation="group", by="Product", order="asc")[0][0][1] == "20"


def test_top_with_by_is_a_group():
    assert asked("Top 2 branches", operation="top", by="Branch", column="Revenue", limit=2)[0] == [["Huế", "170", "3"], ["Hà Nội", "100", "1"]]


@pytest.mark.parametrize("question,order,months", [
    ("Which month had the highest revenue?", "desc", ["2026-01"]), ("Which month had the lowest revenue?", "desc", ["2026-04"]), ("Tháng nào thấp nhất?", None, ["2026-04"]),
    ("Revenue of the last 2 months", "desc", ["2026-04", "2026-05"]), ("Doanh thu 2 tháng gần nhất", "asc", ["2026-04", "2026-05"]),
    ("The best 2 months", "desc", ["2026-01", "2026-02"]), ("Doanh thu 2 tháng đầu năm", "asc", ["2026-01", "2026-02"]), ("", "desc", ["2026-01"])])
def test_which_months_are_shown(question, order, months):
    rows, _ = asked(question, operation="group", by="Date", period="month", column="Revenue", order=order, limit=len(months))
    assert [r[0] for r in rows] == months


def test_all_months_stand_in_their_order():
    rows, text = asked("Revenue by month. Which one was the best?", operation="group", by="Date", period="month", column="Revenue")
    assert [r[0] for r in rows] == [f"2026-{m:02}" for m in range(1, 6)] and "highest 2026-01, lowest 2026-04" in text
    pivot, _ = asked("The best 2 months, by branch", operation="group", by="Date", period="month", across="Branch", column="Revenue", order="desc", limit=2)
    assert [[r[0], r[-1]] for r in pivot] == [["2026-01", "120"], ["2026-02", "100"]]


def test_a_month_that_is_not_over():
    month = f"{_question.dt.date.today():%Y-%m}"
    groups = [("2025-01", 50, 1), ("2025-02", 90, 1), ("2025-03", 60, 1), (month, 5, 1), ("(empty)", None, 1)]
    _, shown, notes = _question.arrange(groups, "Which month was the weakest?", dict(limit=1), "month")
    assert shown[0][0] == month and notes == [f"{month} isn't over yet, so it can't be compared with the others"]
    assert _question.arrange(groups, "Which month was the best?", dict(limit=1), "month")[1:] == ([groups[1]], [])


def test_a_filter_in_the_words_of_sql():
    assert asked("", operation="total", column="Revenue", where="not Branch = 'Huế'")[1].count("**195**") == 1
    assert "**195**" in asked("", operation="total", column="Revenue", where="NOT (Branch = N'Huế')")[1] and "**60**" in asked(
        "", operation="total", column="Revenue", where="(Branch = N'Huế') and (Product = 'Book')")[1]


@pytest.mark.parametrize("where,total", [
    ("Customer = 'Smith and Sons'", 10), ("Customer = 'Black or White' and Amount > 5", 40), ("Customer = 'R&D; Co'", 50), ("Customer = 'O''Brien'", 20), ("Customer = O'Brien", 20),
    ("(Customer = Huế (cũ))", 30), ("Note = 'between 5 and 6'", 10), ("Amount between 20 and 40 and Region != North", 60), ("Day between '2026-02-01' and '2026-03-31'", 50),
    ("Region like 'Nor%'", 40), ("Note is null", 30), ("Note IS NOT NULL", 120), ("Region in ('North', 'East')", 90),
    ("Region = North or Region = East", 90), ("(Region = 'North' OR Region = 'East') and Amount > 10", 80), ("Amount > 10 and (Customer = 'Smith and Sons' or Customer = 'Black or White')", 40)])
def test_names_and_forms_that_a_filter_has_to_know(where, total):
    rows = ["Customer,Region,Amount,Note,Day", "Smith and Sons,North,10,between 5 and 6,2026-01-05", '"O\'Brien",South,20,late,2026-02-05', "Huế (cũ),North,30,,2026-03-05",
            "Black or White,South,40,a=b,2026-04-05", "R&D; Co,East,50,new,2026-05-05"]
    file = SimpleNamespace(name="s.csv", read=lambda: "\n".join(rows).encode())
    assert f"**{total}**" in analyze_table.run(dict(operation="total", column="Amount", where=where), SimpleNamespace(files=[file], typed_text=""))


def test_or_between_two_columns_is_asked_back():
    for where in ("Branch = 'Huế' or Product = 'Book'", "Revenue > 5 and Branch = 'Huế' or Branch = 'Vinh'", "Branch = 'Huế' or Branch != 'Vinh'"):
        with pytest.raises(ValueError, match="'or' isn't supported"):
            asked("", operation="total", column="Revenue", where=where)


def test_a_column_that_is_not_there_is_no_other_one():
    """Asked for 2026, a file with 2025 answered with that year's figures."""
    table = SimpleNamespace(header=["Region", "2025", "Order ID", "Q1 sales", "Revenue"])
    for name in ("2026", "Order date", "OrderDate", "Q2 sales"):
        with pytest.raises(ValueError, match="no column"):
            analyze_table.find_col(table, name)
    assert [analyze_table.find_col(table, n) for n in ("Regoin", "Order IDs", "Q1 sale", "Revenu", "revenues", "orderid")] == [0, 2, 3, 4, 4, 2]


@pytest.mark.parametrize("question,names,place", [
    ("Which product group sells best?", [["Product"], ["Product group"]], 1), ("Which product sells best?", [["Product"], ["Product group"]], 0),
    ("sản phẩm nào bán chạy nhất", [["KhachHang"], ["TenSP", "SanPham"]], 1), ("Which categories sell best?", [["tblCategories"]], 0),
    ("Who are our top 3 customers by total sales?", [["Name", "Customers"], ["Name", "Employees"]], 0),
    ("Who owes us most?", [["Name", "Customers"], ["Name", "Employees"]], 0), ("Who is it?", [["Name", "Customers"], ["Name", "Employees"]], None), ("Which one?", [["Name"], []], None)])
def test_what_it_asks_one_of(question, names, place):
    assert _question.which(question, names) == place
