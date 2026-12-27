"""Dates and amounts that a table holds as text mean the same in the chat's table tool and in every Office step."""
import random
import re
from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.office_mcp import OfficeError
from llmserver.raw_files import MAX_FILE_BYTES, TEXT_EXTS
from office_tools import _dates, _numbers, analyze_table
from office_tools._excel_analysis import validate_query
from office_tools._tables import in_order
from test_office_chain_verify import Files, checked

STYLES = {"day first": "{d}/{m}/{y}", "day first, padded": "{d:02}.{m:02}.{y}", "month first": "{m}/{d}/{y}", "ISO": "{y}-{m:02}-{d:02}"}


def ask(csv, **args):
    """What the chat's table tool answers about this file."""
    raw = csv.encode()
    return analyze_table.run(args, SimpleNamespace(files=[SimpleNamespace(name="Orders.csv", read=lambda: raw)]))


def saved(csv, step="data_filter", **args):
    """(what the Office step returns, the rows it saves without the header), after the server's own check of the file."""
    info, blob = checked(Files({"orders.csv": csv.encode()}), step, file_id="orders.csv", **args)
    return info, [[str(v) for v in row] for row in list(load_workbook(BytesIO(blob)).active.values)[1:]]


@pytest.fixture(params=STYLES)
def dated(request):
    """(days, a CSV file with them in one style)"""
    pick = random.Random(7)
    days = [date(2025, 1, 25), *(date(2025, 1, 1) + timedelta(days=pick.randrange(700)) for _ in range(39))]
    rows = [f"{n},{STYLES[request.param].format(d=d.day, m=d.month, y=d.year)},{n + 1}\n" for n, d in enumerate(days)]
    return days, "Code,Date,Price\n" + "".join(rows)


def test_a_total_since_a_date(dated):
    days, csv = dated
    for limit in (date(2025, 3, 7), date(2025, 12, 1), date(2026, 5, 20)):
        wanted = sum(n + 1 for n, d in enumerate(days) if d >= limit)
        assert f"**{wanted}**" in ask(csv, operation="total", column="Price", where=f"Date >= {limit}")
        _, rows = saved(csv, query=dict(kind="filter", filters=[dict(column="Date", operator="gte", value=str(limit), type="date")]))
        assert sum(int(row[2]) for row in rows) == wanted
        _, rows = saved(csv, column="Date", operation="gte", value=str(limit))
        assert sum(int(row[2]) for row in rows) == wanted


def test_groups_by_month_and_order_by_date(dated):
    days, csv = dated
    months = re.findall(r"^\| (\d{4}-\d\d) \|", ask(csv, operation="group", by="Date", period="month", column="Price"), re.M)
    assert months == sorted({f"{d:%Y-%m}" for d in days})[-len(months):] and len(months) > 5
    for sort in ("asc", "desc"):
        wanted = [str(n) for n in sorted(range(len(days)), key=lambda n: days[n], reverse=sort == "desc")]
        assert [row[0] for row in saved(csv, sort_by="Date", sort=sort)[1]] == wanted
        assert [row[0] for row in saved(csv, query=dict(kind="filter", sort_by="Date", sort=sort))[1]] == wanted


def test_a_date_that_can_be_read_in_two_ways():
    unclear, settled = "Code,Date\n1,5/1/2026\n2,2/12/2025\n", "Mã,Ngày\n1,5/1/2026\n2,2/12/2025\n"
    assert "5 January 2026. If the month comes first" in ask(unclear, operation="rows", where="Date >= 2026-01-01")
    assert "5 January 2026" in saved(unclear, sort_by="Date")[0]["note"]
    assert "month comes first" not in ask(settled, operation="rows", where="Ngày >= 2026-01-01")  # a Vietnamese file
    assert "note" not in saved(settled, sort_by="Ngày")[0]
    assert "| 1 | 2026-01-05 |" in ask(unclear, operation="rows", where="Date = 5/1/2026")        # as the file writes it
    assert "2 match" in ask(unclear, operation="rows", where="Date in (5/1/2026, 2/12/2025)")
    assert "1 match" in ask(unclear, operation="rows", where="Date contains /2026")


def test_dates_in_both_orders_are_refused():
    mixed = "Code,Date\n1,25/1/2026\n2,1/25/2026\n"
    with pytest.raises(ValueError, match="day first and others the month"):
        ask(mixed, operation="rows", where="Date >= 2026-01-01")
    for args in (dict(sort_by="Date"), dict(query=dict(kind="filter", sort_by="Date", sort_type="date"))):
        with pytest.raises(OfficeError, match="day first and others the month"):
            saved(mixed, **args)


@pytest.mark.parametrize("text, day", [
    ("5/1/2026", (2026, 1, 5, 0, 0)), ("05-01-2026 14:30", (2026, 1, 5, 14, 30)), ("5/1/2026 2:30 PM", (2026, 1, 5, 14, 30)),
    ("2026/1/5", (2026, 1, 5, 0, 0)), ("2026-01-05T10:00:00Z", (2026, 1, 5, 10, 0)), ("31/2/2026", None), ("1.2.3", None),
    ("5-1.2026", None), ("12/13/14", None), ("", None), (45000, None), (None, None),
])
def test_what_counts_as_a_date(text, day):
    found = _dates.read(text)
    assert (found and (*found.timetuple()[:5],)) == day


@pytest.mark.parametrize("text, value", [
    ("1,200", "1200"), ("$12.50", "12.5"), ("1,200 USD", "1200"), ("(40)", "-40"), ("12%", "0.12"), ("1.000.000 đ", "1000000"),
    ("−5", "-5"), ("€ 4,50", "4.5"), ("5 kg", None), ("n/a", None), ("", None),
])
def test_both_readers_know_the_same_amounts(text, value):
    column = [[text], [text]]
    thousands, _ = _numbers.Dots(["Price"], column).column(0)
    office, chat = _numbers.number(text, thousands), analyze_table._num(text, thousands)
    assert (office, chat) == (None, None) if value is None else float(office) == chat == float(value)


@pytest.mark.parametrize("amounts, order", [
    (['"1,200"', "900", '"15,000"'], "201"), (["$1200.00", "$900.00", "$15000.00"], "201"), (["9%", "100%", "10%"], "120"),
    (["1.200.000", "900.000", "15.000.000"], "201"), (["1200", "900", "n/a"], "012"),
])
def test_amounts_are_sorted_as_numbers(amounts, order):
    csv = "Code,Zone,Price\n" + "".join(f"{n},Z{n},{a}\n" for n, a in enumerate(amounts))
    assert "".join(row[0] for row in saved(csv, sort_by="Price", sort="desc")[1]) == order
    if "n/a" not in amounts:
        info, _ = saved(csv, "data_aggregate", group_by="Zone", column="Price")
        assert [label[1] for label, _ in info["rows"]] == list(order)
        assert "".join(row[0] for row in saved(csv, query=dict(kind="filter", sort_by="Price", sort="desc"))[1]) == order


def test_an_unclear_limit_or_two_currencies():
    percent = "Code,Rate\n1,9%\n2,40%\n"
    for args in (dict(column="Rate", operation="gt"), None):
        def over(value, args=args):
            return saved(percent, **(dict(args, value=value) if args else dict(
                query=dict(kind="filter", filters=[dict(column="Rate", operator="gt", value=value)]))))[1]
        assert over("10%") == [["2", "40%"]] and len(over("0")) == 2
        with pytest.raises(OfficeError, match="percent sign"):
            over("10")
    both = "Zone,Price\nA,$5\nB,500 đ\n"
    assert "amounts in $ and ₫" in saved(both, "data_aggregate", group_by="Zone", column="Price")[0]["note"]
    assert "amounts in $ and ₫" in ask(both, operation="total", column="Price")


def test_the_language_of_a_request_settles_only_a_guess():
    def over(csv, value, **more):
        rule = dict(column="Price", operator="gt", value=value, type="number")
        return [row[0] for row in saved(csv, query=dict(kind="filter", filters=[rule], **more))[1]]
    english = 'Code,Price\n1,"1,200"\n2,900\n3,"15,000"\n'
    assert over(english, "1000") == over(english, "1000", vietnamese=True) == ["1", "3"]
    unclear = "Code,Price\n1,12.345\n2,9.123\n"
    assert over(unclear, "10000", vietnamese=True) == ["1"] and over(unclear, "10") == ["1"]


def test_a_timeline_and_checks_read_typed_dates():
    plan = "Task,Start,End\nA,25/1/2026,3/2/2026\nB,1/2/2026,5/2/2026\n"
    info, _ = saved(plan, "project_timeline")
    assert info["summary"] == "2 tasks over 3 weeks."
    vietnamese, rows = saved(plan.replace("Task,Start,End", "Công việc,Ngày bắt đầu,Ngày kết thúc,Người phụ trách").replace("2026\n", "2026,Lan\n"), "project_timeline")
    assert vietnamese["summary"] == info["summary"] and rows[0][:2] == ["A", "Lan"]
    _, rows = saved("ID,Date\n1,25/1/2026\n2,3/2/2026\n", query=dict(kind="clean", dates=["Date"]))
    assert [row[1] for row in rows] == ["2026-01-25", "2026-02-03"]
    _, rows = saved("ID,Date\n1,25/1/2026\n2,31/2/2026\n", query=dict(kind="validate", dates=["Date"]))
    assert [row[2] for row in rows] == ["Invalid date"]


def test_real_and_typed_dates_in_one_column():
    """Excel keeps 25/1/2026 as text where it expects the month first."""
    rows = [[date(2026, 3, 1)], ["25/1/2026"], [None], ["2/2/2026"]]
    assert in_order(["Date"], rows, "Date")[0] == [["25/1/2026"], ["2/2/2026"], [date(2026, 3, 1)], [None]]


@pytest.mark.parametrize("where, codes", [
    ("Zone in (North, South)", 2), ("Zone in North, South", 2), ("Zone not in (North, South)", 1), ("Code in ['1', 3]", 2)])
def test_a_list_in_brackets(where, codes):
    """The tool's own description writes it as "in (A, B)"."""
    assert f"**{codes}**" in ask("Code,Zone\n1,North\n2,South\n3,East\n", operation="total", function="count", where=where)


def test_rows_to_leave_out_keep_the_blank_ones():
    csv = "Code,Zone,Qty\n1,North,1\n2,,9\n3,South,5\n"
    def without(*rules, **more):
        return [row[0] for row in saved(csv, query=dict(kind="filter", exclude=True, filters=[
            dict(zip(("column", "operator", "value"), rule)) for rule in rules], **more))[1]]
    assert without(("Zone", "eq", "North")) == ["2", "3"]
    assert without(("Zone", "eq", "North"), ("Qty", "gt", 4)) == ["1", "2", "3"]
    assert without(("Zone", "eq", "North"), ("Qty", "gt", 4), match="any") == []
    with pytest.raises(OfficeError):
        validate_query(dict(kind="filter", sort_by="Qty", exclude=True))


def test_one_size_limit(monkeypatch):
    """A file that can be uploaded can be read."""
    book = BytesIO()
    Workbook().save(book)
    for module in (analyze_table, analyze_table._xlsx):
        assert module.MAX_FILE_BYTES == MAX_FILE_BYTES
    monkeypatch.setattr(analyze_table._xlsx, "MAX_FILE_BYTES", len(book.getvalue()) - 1)
    with pytest.raises(ValueError, match="exceeds 30 MB"):
        analyze_table._xlsx.package(book.getvalue())


def test_the_page_offers_every_file_that_the_server_reads():
    from pathlib import Path
    from llmserver.knowledge import KnowledgeBase
    page = (Path(__file__).resolve().parents[1] / "static/index.html").read_text(encoding="utf-8")
    for picker in ("fileInput", "kbFiles"):
        offered = {e.strip().lstrip(".") for e in re.search(rf'id="{picker}"[^>]*accept="([^"]*)"', page)[1].split(",")}
        assert offered >= TEXT_EXTS | {"pdf", "docx", "pptx", "xlsx", "xlsm"}
        if picker == "kbFiles":
            assert all(KnowledgeBase.supported("a." + e) for e in offered)


NAMES = 'Code,Customer,Day,Price\n1,"Lê, An",2026-01-05,1000\n2,"Hà, Bình",2026-02-05,2000\n3,An,2026-02-15 10:30,3000\n4,O\'Neil,,4000\n5,An,2026-03-01,\n'


@pytest.mark.parametrize("where, price", [
    ("Customer in ('Lê, An', 'Hà, Bình')", "3,000"), ("Customer = 'Lê, An' or Customer = 'Hà, Bình'", "3,000"), ("Customer in ('O''Neil', 'An')", "7,000"), ("Customer not in ('Lê, An', 'An')", "6,000"),
    ("Customer in An, O'Neil", "7,000"), ("Price in ('1,000', '3,000')", "4,000"), ("Price in (1000, 3000)", "4,000"), ("Day in ('2026-02-15', '2026-01-05')", "4,000"), ("Code in [1, 2]", "3,000")])
def test_a_list_of_values(where, price):
    """"in ('Lê, An', 'Hà, Bình')" added up the orders of An: a comma inside a name divided it."""
    assert f"**{price}**" in ask(NAMES, operation="total", column="Price", where=where)
    assert analyze_table.listed("('Lê, An', \"Hà, Bình\", O'Neil, 'O''Neil')") == ["Lê, An", "Hà, Bình", "O'Neil", "O'Neil"]     # the company's tables use it, too


def test_one_name_in_several_spellings():
    """"Which city sold the most?" named Huế, because the sales of Hà Nội stood under two spellings."""
    csv = "City,Zone,Sales\nHà Nội,North,60\nhà nội,north,50\nHuế,Middle,70\nHUẾ ,Middle,5\nHà  Nội,North,1\n,North,2\n"
    text = ask(csv, operation="group", by="City", column="Sales")
    assert re.findall(r"^\| (.+?) \| (\d+) \| (\d) \|$", text, re.M) == [("Hà Nội", "111", "3"), ("Huế", "75", "2"), ("(empty)", "2", "1")]
    assert re.findall(r"^\| (.+?) \| (.*?) \| (.*?) \| (\d+) \|$", ask(csv, operation="group", by="City", across="Zone", column="Sales"), re.M) == [
        ("Hà Nội", "", "111", "111"), ("Huế", "75", "", "75"), ("(empty)", "", "2", "2")]
    assert "**2**" in ask(csv, operation="total", function="count_distinct", column="City") and "**111**" in ask(csv, operation="total", column="Sales", where="City = hà nội")
    assert saved(csv, "data_aggregate", group_by="City", column="Sales")[1] == [["Hà Nội", "111"], ["Huế", "75"], ["(empty)", "2"]]
    assert saved(csv, query=dict(kind="aggregate", group_by=["City"], column="Sales"))[1] == [["Hà Nội", "111"], ["Huế", "75"], ["(empty)", "2"]]
    assert saved(csv, query=dict(kind="pivot", group_by=["City"], pivot_by="Zone", column="Sales"))[1][0][:2] == ["Hà Nội", "111"]
