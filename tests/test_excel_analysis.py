"""Exercise bounded table queries on actual uploads and XLSX output."""

import re
import zipfile
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.extract import extract_text
from llmserver.office_mcp import OfficeError, execute, operations
from llmserver.tool_files import FileStore
from office_tools import _tables
from office_tools._excel_analysis import analyze, transform, validate_analysis, validate_query, verify_transform
from office_tools._excel_navigation import inspect_sheets
from office_tools._mcp_files import Store


def upload(store, name, data):
    return store.files.save(store.user, name, data, kind="upload")["id"]


@pytest.fixture
def sales(tmp_path):
    store = Store(FileStore(str(tmp_path)), "owner")
    book = Workbook()
    sheet = book.active
    sheet.title = "Sales"
    sheet.append(["ID", "City", "Agent", "Date", "Amount", "Paid"])
    sheet.append(["01", "Hà Nội", "An", "02/03/2026", "1.000,50", 100])
    sheet.append(["02", "Hà Nội", "An", "05/03/2026", "2.000,00", 150])
    sheet.append(["03", "Huế", "Linh", "16/04/2026", "1.500,00", 200])
    sheet.append(["04", "Hà Nội", "Bảo", "18/04/2026", "3.250,00", None])
    regions = book.create_sheet("Regions")
    regions.append(["Location", "Region"])
    regions.append(["Hà Nội", "North"])
    buf = BytesIO()
    book.save(buf)
    fid = upload(store, "Book.xlsx", buf.getvalue())
    yield store, fid
    assert store.read(fid, {"xlsx"}) == buf.getvalue()


def export(store, fid, query, sheet="Sales", other=""):
    sheet = "" if store.get(fid)["name"].endswith(".csv") else sheet
    result = transform(store, fid, sheet, "Report.xlsx", query, other)
    raw = store.read(result["file_id"], {"xlsx"})
    args = dict(file_id=fid, sheet=sheet, query=query, other_file_id=other)
    assert verify_transform(raw, store, args, result)
    book = load_workbook(BytesIO(raw))
    assert book.active.max_row == result["saved_rows"] + 1
    assert all(c.data_type != "f" for row in book.active for c in row)
    return list(book.active.values)


@pytest.mark.parametrize("kind,expected", [
    ("sum", 450), ("mean", 150), ("median", 150), ("min", 100), ("max", 200), ("growth", 100),
    ("count", 3), ("distinct", 3),
])
def test_read_only_stats_do_not_save(sales, kind, expected):
    store, fid = sales
    result = analyze(store, fid, "Sales", dict(kind=kind, column="Paid"))
    assert result["value"] == expected
    assert len(store.files.list(store.user)) == 1


def test_read_only_tables_and_lookups(sales):
    store, fid = sales

    def read(kind, **kw):
        return analyze(store, fid, "Sales", dict(kind=kind, locale="vi", **kw))

    assert read("percentage", column="Paid", total_column="Amount")["value"] == pytest.approx(45000 / 7750.5)
    assert read("duplicates", column="City")["rows"] == [["Hà Nội", 3]]
    assert read("profile", column="Paid")["rows"] == [["Paid", 1, 3, 3, 100, 200, 150, 150]]
    assert read("sum", column="Amount", group_by=["City"])["rows"] == [["Hà Nội", 6250.5], ["Huế", 1500]]
    assert read("lookup", column="Agent", filters=[dict(column="ID", operator="eq", value="03")])["values"] == ["Linh"]
    assert read("lookup", column="ID", filters=[dict(column="Paid", operator="blank")])["values"] == ["04"]
    assert len(store.files.list(store.user)) == 1


def test_localized_ranges_and_disjunction(sales):
    store, fid = sales
    bounds = [dict(column="Date", operator="gte", value="01/03/2026", type="date"),
              dict(column="Date", operator="lt", value="01/04/2026", type="date"),
              dict(column="Amount", operator="gt", value="1.000,50")]
    q = dict(kind="filter", locale="vi", filters=bounds)
    assert [r[0] for r in export(store, fid, q)[1:]] == ["02"]
    q = dict(q, filters=bounds[1:], match="any", sort_by="Amount", sort="desc", limit=2)
    assert [r[0] for r in export(store, fid, q)[1:]] == ["04", "02"]
    csv = upload(store, "Dates.csv", b'Date,Sales\n03/25/2026,"$2,500.40"\n04/13/2026,10\n')
    analysis = dict(kind="sum", locale="en", column="Sales",
                    filters=[dict(column="Date", type="date", operator="lt", value="2026-04-01")])
    assert analyze(store, csv, "", analysis)["value"] == 2500.4
    with pytest.raises(OfficeError):
        analyze(store, csv, "", dict(analysis, locale="vi"))


def test_group_and_pivot_reopen_literal_cells(sales):
    store, fid = sales
    grouped = dict(kind="aggregate", group_by=["City", "Agent"], column="Amount", locale="vi",
                   sort_by="Sum of Amount", sort="desc")
    assert export(store, fid, grouped)[1:] == [
        ("Hà Nội", "Bảo", 3250), ("Hà Nội", "An", 3000.5), ("Huế", "Linh", 1500)]
    pivot = dict(kind="pivot", group_by=["City"], pivot_by="Agent", column="Amount", locale="vi")
    assert export(store, fid, pivot) == [
        ("City", "An", "Linh", "Bảo"), ("Hà Nội", 3000.5, None, 3250), ("Huế", None, 1500, None)]


def test_join_and_reconcile(sales):
    store, fid = sales
    join = dict(kind="join", key="City", other_key="Location", other_sheet="Regions", how="left")
    assert [r[-1] for r in export(store, fid, join)] == ["Region", "North", "North", None, "North"]
    assert len(export(store, fid, dict(join, how="inner"))) == 4
    csv = upload(store, "Revenue.csv", b'Order,Value\n01,"1.000,50"\n02,1950\n06,20\n')
    q = dict(kind="reconcile", key="ID", other_key="Order", column="Amount", other_column="Value", locale="vi")
    assert export(store, fid, q, other=csv)[1:] == [
        ("01", "Matched", 1000.5, 1000.5, 0), ("02", "Mismatch", 2000, 1950, 50),
        ("03", "Removed", 1500, None, None), ("04", "Removed", 3250, None, None),
        ("06", "Added", None, 20, None)]


def test_compare_and_consolidate_align_headers(sales):
    store, _ = sales
    a = upload(store, "A.csv", b"ID,Cost\n01,10\n02,20\n03,30\n")
    b = upload(store, "B.csv", b"Cost,ID\n10,01\n=2+2,02\n32,04\n")
    result = export(store, a, dict(kind="compare", key="ID"), "", b)
    assert result[1:] == [("02", "Changed", "Cost", "20", "=2+2"), ("03", "Removed", None, None, None),
                          ("04", "Added", None, None, None)]
    assert export(store, a, dict(kind="consolidate"), "", b)[-1] == ("04", "32")


def test_keys_in_several_spellings(sales):
    """As for a lookup in Excel: "hà nội " found no region, and invoice inv-1 was both missing and new."""
    store, _ = sales
    a = upload(store, "A.csv", "Code,City,Cost\nINV-1,Hà Nội,10\nINV-2,hà nội ,20\n".encode())
    zones = upload(store, "Zones.csv", "Town,Zone\nHÀ NỘI,North\n".encode())
    assert [r[-1] for r in export(store, a, dict(kind="join", key="City", other_key="Town", how="left"), other=zones)] == ["Zone", "North", "North"]
    b = upload(store, "B.csv", "Code,City,Cost\ninv-1,Hà Nội,10\nInv-2 ,hà nội ,25\nINV-3,Huế,1\n".encode())
    assert export(store, a, dict(kind="compare", key="Code"), other=b)[1:] == [("INV-2", "Changed", "Cost", "20", "25"), ("INV-3", "Added", None, None, None)]
    assert [r[:2] for r in export(store, a, dict(kind="reconcile", key="Code", column="Cost"), other=b)[1:]] == [("INV-1", "Matched"), ("INV-2", "Mismatch"), ("INV-3", "Added")]
    both = upload(store, "Both.csv", b"Code,City,Cost\nINV-1,Hue,10\ninv-1,Hue,11\n")        # codes that differ in nothing else
    assert export(store, both, dict(kind="compare", key="Code"), other=upload(store, "C.csv", b"Code,City,Cost\nINV-1,Hue,10\ninv-1,Hue,12\n"))[1:] == [("inv-1", "Changed", "Cost", "11", "12")]


def test_one_of_several_values(sales):
    """Beside another condition, "from Huế or Hà Nội" had to be two requests."""
    store, fid = sales
    where = lambda *filters, **more: [row[0] for row in export(store, fid, dict(kind="filter", filters=[dict(column=c, operator=o, value=v) for c, o, v in filters], **more))[1:]]
    assert where(("Agent", "in", ["an", "Linh"]), ("Paid", "gt", 100)) == ["02", "03"] and where(("Agent", "not_in", ["An"])) == ["03", "04"]
    assert where(("Paid", "in", ["100", "200"])) == ["01", "03"] and where(("Paid", "not_in", ["100", "200"])) == ["02", "04"]       # an empty cell is none of them
    assert where(("Agent", "in", ["An"]), ("City", "in", ["Huế"]), match="any") == ["01", "02", "03"] and where(("Agent", "in", ["An", "Linh"]), exclude=True) == ["04"]


def test_reject_corrupt_export_and_missing_right_file(sales):
    store, fid = sales
    q = dict(kind="filter", sort_by="ID")
    result = transform(store, fid, "Sales", "Copy.xlsx", q)
    saved = load_workbook(BytesIO(store.read(result["file_id"], {"xlsx"})))
    saved.active["A2"] = "=2+2"
    buf = BytesIO()
    saved.save(buf)
    with pytest.raises(OfficeError, match="verification"):
        verify_transform(buf.getvalue(), store, dict(file_id=fid, sheet="Sales", query=q), result)
    stolen = store.files.save("other", "Private.csv", b"ID\nA\n", kind="upload")["id"]
    with pytest.raises(OfficeError, match="file_id"):
        transform(store, fid, "Sales", "Copy.xlsx", dict(kind="join", key="ID"), stolen)


@pytest.mark.parametrize("query", [
    {}, {"kind": []}, {"kind": "join", "key": "X"}, {"kind": "aggregate", "group_by": [], "column": "X"},
    {"kind": "filter", "filters": []}, {"kind": "filter", "sort_by": "Cost", "other_file_id": "secret_id"},
    {"kind": "filter", "filters": [{"column": "Cost", "operator": "gt", "value": "1,000"}]},
    {"kind": "filter", "filters": [{"column": "Cost", "operator": "nonblank"}] * 9},
    {"kind": "filter", "filters": [{"column": "Cost", "operator": "contains", "value": []}]},
    {"kind": "filter", "filters": [{"column": "Cost", "operator": "in", "value": []}]}, {"kind": "filter", "filters": [{"column": "Cost", "operator": "in", "value": "A"}]},
    {"kind": "filter", "filters": [{"column": "Cost", "operator": "not_in"}]}, {"kind": "filter", "filters": [{"column": "Cost", "operator": "in", "value": ["A", ["B"]]}]},
    {"kind": "filter", "filters": [{"column": "Date", "operator": "lt", "value": "2026-02-30", "type": "date"}]},
    {"kind": "pivot", "pivot_by": "X", "group_by": ["X"], "column": "Y"},
    {"kind": "filter", "sort_by": "Cost", "limit": True},
])
def test_malformed_queries_fail_before_file_access(query):
    with pytest.raises(OfficeError):
        validate_query(query)


@pytest.mark.parametrize("analysis", [
    {"kind": "growth", "column": "Cost", "filename": "Out.xlsx"}, {"kind": "percentage", "column": "Cost"},
    {"kind": "lookup", "column": "Cost"}, {"kind": "profile", "locale": "auto"},
    {"kind": "sum", "column": "Price", "group_by": ["X", "X"]},
])
def test_analysis_cannot_save_or_guess(analysis):
    with pytest.raises(OfficeError):
        validate_analysis(analysis)


def test_advanced_analysis_uses_only_requested_rectangle_and_owner(tmp_path):
    from llmserver.office_mcp import execute, operations

    store = Store(FileStore(str(tmp_path)), "owner")
    store.cache_tables = True
    book = Workbook()
    sheet = book.active
    sheet.append(["Title"])
    sheet.append(["Label", "Region", "Cost", "Count"])
    sheet.append(["First", "North", 11, "=1+2"])
    sheet.append(["Second", "West", 75, 2])
    sheet.append(["Third", "South", 20, 3])
    sheet["XFD100"] = "Footnote"
    buf = BytesIO()
    book.save(buf)
    fid = upload(store, "Sales.xlsx", buf.getvalue())

    def calc(**options):
        args = dict(file_id=fid, analysis=dict(kind="sum", column="Cost", **options))
        return execute(operations()["data_analyze"], args, store)

    assert calc(cell_range="B2:C4")["data"]["value"] == 86
    assert calc(cell_range="B2:C5")["data"]["value"] == 106
    # Only literal table values in the chosen rectangle may be analyzed.
    assert calc(cell_range="B2:D5")["error"]["code"] == "INVALID_ARGUMENT"
    assert not calc(cell_range="B2:C5", header_row=2)["success"]
    assert not calc(header_row=2)["success"]
    assert not calc(cell_range="B2:C101")["success"]
    assert len(store.files.list(store.user)) == 1
    store.user = "other"
    assert calc(cell_range="B2:C5")["error"]["code"] == "FILE_NOT_FOUND"


def test_advanced_export_rechecks_saved_values_and_rejects_duplicate_keys(sales):
    from llmserver.office_mcp import execute, operations

    store, fid = sales
    csv = upload(store, "Prices.csv", b"Totals\nID,Cost\n01,100\n02,250\n")
    args = dict(file_id=csv, other_file_id=fid, query=dict(kind="join", key="ID", other_sheet="Sales", header_row=2))
    result = execute(operations()["data_filter"], args, store)
    assert result["success"] and result["verification"]
    rows = list(load_workbook(BytesIO(store.read(result["data"]["file_id"], {"xlsx"}))).active.values)
    assert len(rows) == 3 and rows[1][:4] == ("01", "100", "Hà Nội", "An")
    args["query"]["other_key"] = "City"
    assert execute(operations()["data_filter"], args, store)["error"]["code"] == "INVALID_ARGUMENT"
    assert len(store.files.list(store.user)) == 3


def test_public_modes_validate_second_grant_and_keep_read_only_separate(sales):
    from llmserver.office_mcp import execute, family, validate_call

    store, fid = sales
    profile = family("profile_data", ("data_profile", "data_analyze"))
    assert not profile.writes
    read = dict(file_id=fid, sheet="Sales", mode="analyze", analysis=dict(kind="median", column="Paid"))
    validate_call("profile_data", read, profile.parameters)
    assert execute(profile, read, store)["data"]["value"] == 150
    query = dict(kind="pivot", group_by=["City"], pivot_by="Agent", column="Amount", locale="vi")
    args = dict(file_id=fid, sheet="Sales", mode="filter", query=query)
    restricted = family("query_data", ("data_filter",))
    with pytest.raises(OfficeError, match="Aggregation"):
        validate_call("query_data", args, restricted.parameters)
    assert execute(restricted, args, store)["error"]["code"] == "PERMISSION_DENIED"
    assert len(store.files.list(store.user)) == 1
    granted = family("query_data", ("data_filter", "data_aggregate"))
    validate_call("query_data", args, granted.parameters)
    report = execute(granted, args, store)
    assert report["success"] and report["verification"]
    assert len(store.files.list(store.user)) == 2
    with pytest.raises(OfficeError):
        validate_call("query_data", {**args, "sort_by": "Amount"}, granted.parameters)


@pytest.mark.parametrize("literal,locale", [
    ("1e50000", ""), ("9e-101", ""), ("1e+00000000000000001" * 8, ""), (float("inf"), ""), (float("nan"), ""),
    ("1,200.50", "vi"), ("1.200,50", "en"), ("1,2,3", "vi"), ("01.200", "vi"), ("$3.50₫", "en"), (True, ""),
])
def test_numeric_filters_reject_invalid_or_oversized_amounts(literal, locale):
    with pytest.raises(OfficeError):
        validate_query(dict(kind="filter", locale=locale,
                            filters=[dict(column="Cost", operator="gt", value=literal)]))


def test_filters_sort_types_and_fields_are_closed(sales):
    store, fid = sales
    clause = dict(column="Date", operator="gte", type="date", value="2026-03-01")
    for invalid in [dict(clause, extra="ignored"), dict(clause, value="2026-03-01 25:79:00")]:
        with pytest.raises(OfficeError):
            validate_analysis(dict(kind="mean", column="Paid", filters=[invalid]))
    dates = export(store, fid, dict(kind="filter", sort_by="Date", locale="vi", sort_type="date", sort="desc"))
    assert [r[0] for r in dates[1:]] == ["04", "03", "02", "01"]
    csv = upload(store, "Mixed.csv", b"Label\n10\nBad\n02\n")
    with pytest.raises(OfficeError, match="sort_type"):
        transform(store, csv, "", "Sorted.xlsx", dict(kind="filter", sort_by="Label"))
    literal = export(store, csv, dict(kind="filter", sort_by="Label", sort_type="text"), "")
    assert literal[1:] == [("02",), ("10",), ("Bad",)]


def test_identical_sources_are_rejected_including_implicit_ranges(sales):
    store, _ = sales
    book = Workbook()
    book.active.append(["ID", "Amount", "ID2", "Price"])
    book.active.append(["A", 10, "A", 15])
    buf = BytesIO()
    book.save(buf)
    fid = upload(store, "Ledger.xlsx", buf.getvalue())
    q = dict(kind="reconcile", key="ID", column="Amount")
    for sheet, extra, other in [
        ("", dict(other_sheet="Sheet"), ""), ("Sheet", {}, fid),
        ("Sheet", dict(other_sheet="Sheet", other_cell_range="a1:d2"), ""),
        ("", dict(cell_range="A1:B2", other_cell_range="a1:b2"), fid),
    ]:
        with pytest.raises(OfficeError, match="different source"):
            transform(store, fid, sheet, "Result.xlsx", {**q, **extra}, other)
    report = export(store, fid, dict(q, cell_range="A1:B2", other_cell_range="C1:D2", other_sheet="Sheet",
                                     other_key="ID2", other_column="Price"), "")
    assert report[1] == ("A", "Mismatch", 10, 15, -5)
    csv = upload(store, "Prices.csv", b"ID,Amount\nA,25\n")
    with pytest.raises(OfficeError):
        transform(store, csv, "", "Result.xlsx", dict(q, other_sheet="Sheet"))
    with pytest.raises(OfficeError):
        transform(store, csv, "", "Result.xlsx", q, csv)


def test_aggregation_and_comparison_distinguish_logical_from_numeric_cells(sales):
    store, _ = sales
    book = Workbook()
    book.active.append(["ID", "Key", "Quantity"])
    book.active.append(["A", True, 2])
    book.active.append(["B", 1, 4])
    book.active.append(["C", "1", 8])
    second = book.copy_worksheet(book.active)
    second["B2"] = 1
    buf = BytesIO()
    book.save(buf)
    fid = upload(store, "Keys.xlsx", buf.getvalue())
    report = analyze(store, fid, "Sheet", dict(kind="sum", column="Quantity", group_by=["Key"]))
    assert report["rows"] == [[True, 2], [1, 4], ["1", 8]]
    assert analyze(store, fid, "Sheet", dict(kind="distinct", column="Key"))["value"] == 3
    assert export(store, fid, dict(kind="compare", key="ID", other_sheet=second.title), "Sheet")[1:] == [
        ("A", "Changed", "Key", True, 1)]


def test_range_analysis_is_headerless_and_bounded(sales):
    from llmserver.office_mcp import execute, family, validate_call

    store, fid = sales
    profile = family("profile_data", ("data_profile", "data_analyze"))
    stats = ["sum", "mean", "median", "min", "max", "count", "distinct", "duplicates"]
    args = dict(file_id=fid, sheet="Sales", mode="analyze",
                analysis=dict(kind="range", range="e2:f4", statistics=stats, locale="vi"))
    validate_call("profile_data", args, profile.parameters)
    result = execute(profile, args, store)["data"]
    assert result["cell_range"] == "E2:F4" and result["kind"] == "range" and result["sheet"] == "Sales"
    assert result["statistics"] == dict(sum=4950.5, mean=pytest.approx(4950.5 / 6), median=600.25,
                                        min=100, max=2000, count=6, distinct=6, duplicates=[])
    assert result["units"]["count"] == "nonblank cells"
    assert analyze(store, fid, "Sales", dict(kind="range", range="F2", statistics=["sum"]))["statistics"] == {"sum": 100}
    assert len(store.files.list(store.user)) == 1


def test_range_analysis_preserves_types_and_refuses_unsupported_cells(sales):
    store, _ = sales
    book = Workbook()
    book.active.append([1, True, "1", "=2+3", "#REF!"])
    book.active.append([1, True, "1"])
    data = BytesIO()
    book.save(data)
    fid = upload(store, "Typed.xlsx", data.getvalue())
    q = dict(kind="range", range="A1:C3", statistics=["count", "distinct", "duplicates"])
    stats = analyze(store, fid, "", q)["statistics"]
    assert stats["count"] == 6 and stats["distinct"] == 3
    assert stats["duplicates"] == [[1, 2], [True, 2], ["1", 2]]
    assert [type(r[0]) for r in stats["duplicates"]] == [int, bool, str]
    for area in ("D1", "E1"):
        with pytest.raises(OfficeError, match="formulas or errors"):
            analyze(store, fid, "", dict(q, range=area))
    for area in ("A1:A3", "F1:F2"):
        with pytest.raises(OfficeError, match="blanks"):
            analyze(store, fid, "", dict(q, range=area, statistics=["mean"]))
    assert analyze(store, fid, "", dict(q, range="F1:F2"))["statistics"]["count"] == 0
    with pytest.raises(OfficeError, match="number"):
        analyze(store, fid, "", dict(q, range="B1:B2", statistics=["sum"]))


@pytest.mark.parametrize("options", [
    {"range": "B2:A1"}, {"range": "A1:A101"}, {"range": "A1:AE3"}, {"range": "XFE1"},
    {"range": "XFD1048577"}, {"range": "A1:A3,C1:C2"}, {"range": "A1", "filters": []},
    {"statistics": ["unknown"]}, {"statistics": []}, {"statistics": ["sum", "sum"]}, {"statistics": "sum"},
    {"statistics": [["sum"]]}, {"locale": "auto"},
])
def test_bad_range_queries_rejected_in_preflight(options):
    with pytest.raises(OfficeError):
        validate_analysis({**dict(kind="range", range="A1:AD100", statistics=["mean"]), **options})


@pytest.mark.parametrize("change", [
    (rb"<dimension [^>]*>", b""),                               # optional, openpyxl's write-only mode leaves it out
    (rb"<dimension [^>]*>", b'<dimension ref="A1"/>'),          # some export programs always write this
    (rb"<dimension [^>]*>", b'<dimension ref="A1:XFD1048576"/>'),
    (rb'<dimension [^>]*>|(?<=<c) r="[A-Z]+\d+"|(?<=<row) r="\d+"', b""),   # so are the addresses of the cells
])
def test_the_whole_sheet_is_read_whatever_size_the_file_gives(tmp_path, change):
    store = Store(FileStore(str(tmp_path)), "owner")
    book = Workbook()
    book.active.append(["Region", "Amount"])
    for i in range(1, 61):
        book.active.append(["North" if i % 2 else "South", i])
    book.create_sheet("Empty")
    saved, data = BytesIO(), BytesIO()
    book.save(saved)
    with zipfile.ZipFile(saved) as old, zipfile.ZipFile(data, "w") as new:
        for name in old.namelist():
            new.writestr(name, re.sub(*change, old.read(name)) if name.startswith("xl/worksheets/") else old.read(name))
    fid = upload(store, "Sales.xlsx", data.getvalue())

    lines = extract_text("Sales.xlsx", data.getvalue()).splitlines()
    assert len(lines) == 62 and lines[1] == "Region\tAmount" and lines[-1] == "South\t60"
    assert [(s["rows"], s["columns"], s["first_30_headers"]) for s in inspect_sheets(store, fid)["sheets"]][0] == (
        61, 2, ["Region", "Amount"])
    for area in ("", "A1:B61"):
        headers, rows = _tables.table(store, fid, "Sheet", cell_range=area)
        assert headers == ["Region", "Amount"] and len(rows) == 60 and sum(r[1] for r in rows) == 1830
    cells = execute(operations()["excel_read"], dict(file_id=fid, cell_range="A61:B61", sheet="Sheet"), store)
    assert cells["data"]["rows"] == [["South", 60]]
    with pytest.raises(OfficeError, match="within the worksheet"):
        _tables.table(store, fid, "Sheet", cell_range="A1:B62")
