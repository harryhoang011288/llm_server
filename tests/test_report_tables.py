"""Tables as people keep them: a title above the header, a total row and a signature below, formulas with saved results,
real dates, Vietnamese names. No step may count the total twice or lose a date."""
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
import unicodedata

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.office_inputs import real_totals
from llmserver.office_mcp import OfficeError, operations
from office_tools import _details, _xlsx, analyze_table, make_file
from office_tools._area import area
from office_tools._order import letters
from office_tools._tables import fits
from test_office_chain_verify import Files, checked

HEAD = ["Ngày", "Hàng", "Doanh thu"]
SALES = [["03/02/2026", "Bút", 25000], ["15/01/2026", "Vở", 47000], ["20/12/2025", "Thước", 12000]]
TOTAL = ["Tổng cộng", None, 84000]
REPORT = [["BẢNG KÊ BÁN HÀNG", None, None], ["Cửa hàng số 1", None, None], [], HEAD, *SALES, TOTAL, [], [None, None, "Người lập bảng"]]
LEFT_OUT = 'Left out the total row "Tổng cộng" (Doanh thu 84,000)'


def xlsx(rows, merge=None, formats=(), results=None):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    if merge:
        book.active.merge_cells(merge)
    for cell, style in dict(formats).items():
        book.active[cell].number_format = style
    out = BytesIO()
    book.save(out)
    return _xlsx.pack(_xlsx.with_results(_xlsx.package(out.getvalue()), [_xlsx.kept(results)])) if results else out.getvalue()


def saved(raw, step="data_filter", **args):
    """(what the step returns, the rows it saves), after the server's own check of the file"""
    info, blob = checked(Files({"report01.xlsx": raw}), step, file_id="report01.xlsx", **args)
    return info, [list(row) for row in load_workbook(BytesIO(blob)).active.values]


def answer(raw, **analysis):
    return operations()["data_analyze"].func(dict(file_id="report01.xlsx", analysis=analysis), Files({"report01.xlsx": raw}))


def ask(raw, name="Report.xlsx", **args):
    return analyze_table.run(args, SimpleNamespace(files=[SimpleNamespace(name=name, read=lambda: raw)]))


@pytest.mark.parametrize("rows,merge", [(REPORT, "A1:C1"), ([HEAD, *SALES, TOTAL], None), ([[None, *row] for row in REPORT[2:]], None)])
def test_a_report_gives_the_right_sums(rows, merge):
    raw = xlsx(rows, merge)
    result = answer(raw, kind="sum", column="Doanh thu")
    assert result["value"] == 84000 and result["matched_rows"] == 3 and LEFT_OUT in result["note"]
    info, table = saved(raw, "data_aggregate", group_by="Hàng", column="Doanh thu")
    assert table[1:] == [["Vở", 47000], ["Bút", 25000], ["Thước", 12000]] and LEFT_OUT in info["note"]
    assert saved(raw, column="Doanh thu", operation="gt", value=20000)[1] == [HEAD, *SALES[:2]]
    assert saved(raw, sort_by="Ngày")[1] == [HEAD, SALES[2], SALES[1], SALES[0]]
    text = ask(raw, operation="total", column="Doanh thu")
    assert "**84,000**" in text and "INCOMPLETE" not in text and LEFT_OUT in text


def test_the_total_itself_can_be_asked_for():
    assert saved(xlsx(REPORT), column="Ngày", operation="eq", value="tổng cộng")[1][1] == TOTAL


@pytest.mark.parametrize("rows,data", [
    ([["Tổng công ty Điện", 5], ["Sum 41", 7], ["An", 9]], 3),              # names, not totals
    ([["An", 5], ["Bình", 7], [None, 12]], 2),                              # a sum without a label
    ([["Tháng 1", 5], ["Tháng 2", 7], ["Tổng quý 1", 12], ["Tháng 4", 4], ["Tổng cộng", 16]], 3),
    ([["An", 5], ["Bình", 7], ["Total", 12], ["Checked by", None]], 2),
])
def test_which_rows_are_totals(rows, data):
    assert len(_details.split(rows, lambda _, v: v if isinstance(v, int) else None)[0]) == data


def test_where_the_table_is():
    N = None
    groups = [["Lương", N, N, N], ["Tên", "Số lượng", N, "Ghi chú"], [N, "Nhập", "Xuất", N], ["An", 5, 6, N], ["Bình", 6, 6, "x"]]
    assert area(groups, [(1, 1, 4, 1), (2, 2, 3, 2)]).names == ["Tên", "Số lượng / Nhập", "Số lượng / Xuất", "Ghi chú"]
    two = [["Kho 1", N], [], ["Tên", "SL", "Giá"], ["An", 5, 1], [], ["Tên", "SL", "Giá"], ["Lê", 9, 2]]
    assert "Only the table in rows 3-4 was read" in area(two).note
    assert area([[N, N]]) is None
    with pytest.raises(OfficeError, match="Row 1 is the header, and column B has no name"):
        saved(xlsx([["Tên", None, "Ghi chú"], ["An", "x", "y"], ["Bình", "z", "x"]]), sort_by="Tên")


def csv(rows):
    return "\n".join(",".join("" if v is None else str(v) for v in row) for row in rows).encode()


NAMES, LAST = ["Chi nhánh", "Doanh thu", "Chi phí"], ["Tổng cộng", 6000, 2100]
MONTHS = [["Hà Nội", 1000, 500], ["Huế", 2000, 700], ["Hà Nội", 3000, 900]]
COMPANY, TITLE = ["CÔNG TY TNHH ABC"], ["BÁO CÁO DOANH THU THÁNG 3/2026"]


@pytest.mark.parametrize("save", [xlsx, csv])
@pytest.mark.parametrize("rows", [
    [NAMES, *MONTHS, LAST], [TITLE, NAMES, *MONTHS, LAST], [COMPANY, TITLE, NAMES, *MONTHS, LAST],
    [COMPANY, TITLE, [], NAMES, *MONTHS, LAST, [], [None, None, "Hà Nội, ngày 31 tháng 3"], ["Người lập", None, "Giám đốc"]],
    [NAMES, *MONTHS, [], LAST], [[], NAMES, *MONTHS[:2], [], MONTHS[2], [], LAST],
], ids=["plain", "title", "two titles", "signatures", "blank row above the total", "groups"])
def test_the_chat_tool_finds_the_table_too(rows, save):
    """It took the title for the header and answered "no numbers in that column", or refused the blank rows."""
    file = save(rows), "Report." + save.__name__
    text = ask(*file, operation="total", column="Doanh thu")
    assert "3 rows" in text and "**6,000**" in text and "INCOMPLETE" not in text, text
    text = ask(*file, operation="group", by="Chi nhánh", column="Doanh thu")
    assert "| Hà Nội | 4,000 | 2 |" in text and "| Huế | 2,000 | 1 |" in text, text


def test_a_total_by_a_column_has_groups():
    """The model got the sum of all rows and added up the groups in its head."""
    text = ask(xlsx([NAMES, *MONTHS]), operation="total", column="Doanh thu", by="Chi nhánh")
    assert "| Hà Nội | 4,000 | 2 |" in text and "All groups together: 6,000" in text, text
    assert "**6,000**" in ask(xlsx([NAMES, *MONTHS]), operation="total", column="Doanh thu", by="Doanh thu")


@pytest.mark.parametrize("above", [[], [[]], [TITLE], [TITLE, []]])
def test_two_tables_on_a_sheet_are_not_added_up(above):
    assert "INCOMPLETE: separated tables" in ask(xlsx([*above, NAMES, *MONTHS, [], NAMES, *MONTHS]), operation="total", column="Doanh thu")


@pytest.mark.parametrize("below,total,note", [
    ([["Nhân viên", "Lương", "Tuổi"], ["An", 5, 30]], "**6,000**", "Only the table in rows 3-6 was read"),  # it was 6,005
    ([["Nhân viên", "Tuổi"], ["An", 30], ["Bình", 31]], "**6,000**", "Only the table in rows 3-6 was read"),
    ([NAMES, ["Huế", 4000, 5]], "**10,000**", "4 rows"),    # the same columns again
])
def test_the_second_table_of_a_csv_file(below, total, note):
    """Nobody can choose a range in a CSV file. So the first table counts, and the answer says so."""
    text = ask(csv([TITLE, [], NAMES, *MONTHS, [], *below]), "Report.csv", operation="total", column="Doanh thu")
    assert total in text and note in text, text


FORMULAS = [["Hàng", "SL", "Giá", "Tiền"], ["Bút", 10, 5000, "=B2*C2"], ["Vở", 4, 12000, "=B3*C3"], ["Tổng", None, None, "=SUM(D2:D3)"]]


def test_formulas_count_with_the_results_that_excel_saved():
    raw = xlsx(FORMULAS, results=dict(D2=50000, D3=48000, D4=98000))
    assert answer(raw, kind="sum", column="Tiền")["value"] == 98000
    assert answer(raw, kind="range", range="D2:D3", statistics=["max"])["statistics"] == {"max": 50000}
    assert saved(raw, column="Tiền", operation="lt", value=49000)[1][1:] == [["Vở", 4, 12000, 48000]]
    with pytest.raises(OfficeError, match="D2 has no saved result. Open the file in Excel"):
        answer(xlsx(FORMULAS), kind="sum", column="Tiền")
    # only the total has none, and nobody needs it
    assert answer(xlsx(FORMULAS, results=dict(D2=50000, D3=48000)), kind="sum", column="Tiền")["value"] == 98000


def test_dates_and_amounts_keep_their_look():
    day = datetime(2026, 2, 3)
    raw = xlsx([HEAD, [day, "Bút", 25000], [day.replace(day=5), "Vở", 47000]], formats={
        "A2": "dd/mm/yyyy", "A3": "dd/mm/yyyy", "C2": '#,##0" ₫"', "C3": '#,##0" ₫"'})
    for args in (dict(sort_by="Doanh thu"), dict(query=dict(kind="filter", sort_by="Doanh thu"))):
        _, blob = checked(Files({"report01.xlsx": raw}), "data_filter", file_id="report01.xlsx", **args)
        ws = load_workbook(BytesIO(blob)).active
        assert (ws["A2"].value, ws["A2"].number_format, ws["C2"].number_format) == (day, "dd/mm/yyyy", '#,##0" ₫"')
    assert saved(raw, "data_aggregate", group_by="Ngày", column="Doanh thu")[1][2][0] == day


def test_words_are_in_vietnamese_order():
    names = ["An", "Ánh", "Ăn", "Âu", "bình", "Bình", "Dũng", "Đức", "Hà", "Hạ", "Oanh", "Ông Tư", "Ơn", "Tú", "Tuấn", "Ưng", "Vinh"]
    assert sorted(reversed(names), key=lambda n: (letters(n), n.isupper())) in (names, names[:4] + ["Bình", "bình"] + names[6:])
    raw = xlsx([["Tên", "SL"], *[[n, 1] for n in ("Vinh", "Đức", "An", "Ông Tư", "Dũng")]])
    for args in (dict(sort_by="Tên"), dict(query=dict(kind="filter", sort_by="Tên"))):
        assert [row[0] for row in saved(raw, **args)[1][1:]] == ["An", "Dũng", "Đức", "Ông Tư", "Vinh"]


@pytest.mark.parametrize("column,operation,value,hits", [
    ("Tiền", "gt", 1000, [1, 0, 1, 0]), ("Tiền", "eq", "25.000", [1, 0, 0, 0]), ("Tiền", "eq", "12000", [0, 0, 1, 0]),
    ("Nơi", "eq", "hà nội", [1, 1, 1, 0]), ("Nơi", "ne", "Hà Nội", [0, 0, 0, 1]), ("Nơi", "contains", "NỘI", [1, 1, 1, 0]),
    ("Ngày", "gt", "01/02/2026", [0, 1, 0, 1]), ("Ngày", "lte", "2026-01-15", [1, 0, 1, 0]), ("Mã", "eq", "7", [0, 1, 0, 0]),
])
def test_everyday_cells_are_compared_as_people_mean_it(column, operation, value, hits):
    rows = [["Hà Nội", 25000, "15/01/2026", "007"], [" hà  nội", None, "03/02/2026", "7"],
            [unicodedata.normalize("NFD", "Hà Nội"), 12000, "20/12/2025", "x"], ["Huế", "N/A", "01/03/2026", None]]
    assert fits(["Nơi", "Tiền", "Ngày", "Mã"], rows, column, operation, value)[0] == list(map(bool, hits))


def test_a_cell_that_cannot_be_compared_is_named():
    with pytest.raises(OfficeError, match='SL has "12 cái"'):
        fits(["SL"], [[5], ["12 cái"]], "SL", "gt", 3)
    with pytest.raises(OfficeError, match="has none"):
        fits(["Tên"], [["An"], ["Bình"]], "Tên", "gt", 3)


@pytest.mark.parametrize("totals", [False, True])
def test_a_total_that_the_model_wrote_becomes_a_real_sum(totals):
    """It adds up in its head, and =SUM over a typed total counted everything twice."""
    raw = make_file.build_xlsx("Kho", "| Hàng | Tiền |\n|---|---|\n| Bút | 100 |\n| Vở | 250 |\n| Tổng cộng | 360 |", totals)[0]
    assert list(load_workbook(BytesIO(raw)).active.values)[-1] == ("Tổng cộng", "=SUM(B2:B3)")
    assert list(load_workbook(BytesIO(raw), data_only=True).active.values)[-1] == ("Tổng cộng", 350)
    rows = [["Hàng", "Tiền"], ["Bút", 100], ["Vở", 250], ["Tổng cộng", 360]]
    _, blob = checked(Files(), "excel_create", rows=rows, totals=totals)
    assert list(load_workbook(BytesIO(blob)).active.values)[-1] == ("Tổng cộng", "=SUM(B2:B3)" if totals else 360)


@pytest.mark.parametrize("rows,last", [
    ([["Thuê nhà", 5000000], ["Ăn uống", 3500000], ["Đi lại", 800000]], ("Tổng cộng", "=SUM(B1:B3)")),
    ([["Thuê nhà", 5000000], ["Ăn uống", 3500000], ["Tổng cộng", 9000000]], ("Tổng cộng", "=SUM(B1:B2)")),
    ([["Quý", 2025, 2026], ["Q1", 10, 20], ["Q2", 11, 22]], ("Total", "=SUM(B2:B3)", "=SUM(C2:C3)")),
    ([["Region", 1, 2, 3], ["North", 5, 6, 7], ["South", 5, 6, 8]], ("Total", "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)"))])
def test_a_new_table_without_headers(rows, last):
    """The model left them out. The first row was taken for them, and its amount was missing in the total."""
    sheet = load_workbook(BytesIO(checked(Files(), "excel_create", rows=rows, totals=True)[1])).active
    assert list(sheet.values)[-1] == last and bool(sheet.freeze_panes) == (rows[0][1] in (1, 2025)) == bool(sheet.auto_filter.ref)


def test_what_has_no_sum():
    def last(content):
        return list(load_workbook(BytesIO(make_file.build_xlsx("", content, True)[0])).active.values)[-1]
    assert last("| Year | Qty |\n|---|---|\n| 2025 | 3 |\n| 2026 | 4 |") == ("Total", "=SUM(B2:B3)")
    assert last("| Item | Cost |\n|---|---|\n| A | $10 |\n| B | €20 |") == ("B", 20)            # two currencies
    assert last("| Kỳ | Điểm |\n|---|---|\n| 1 | 8 |\n| 2 | 9 |\n| Tổng | 90 |") == ("Tổng", 90)     # not their sum


@pytest.mark.parametrize("question,total,real", [
    ("Make an Excel file of pens and books with a total row", None, True), ("Tạo file Excel có dòng tổng", None, True),
    ("Make an Excel file with columns Region and Total", None, False), ("Make an Excel file of my costs", 360, True),
    ("Make an Excel file: Pens 100, Books 250, Total 360", 360, False),
])
def test_when_the_chat_uses_real_sums(question, total, real):
    rows = [["Item", "Cost"], ["Pens", 100], ["Books", 250], *([["Total", total]] if total else [])]
    assert real_totals(rows, question) is real
