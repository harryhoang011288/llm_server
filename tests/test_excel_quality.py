"""MCP quality operations export auditable issues or a cleaned copy, and replay from account-owned sources."""
from io import BytesIO

from openpyxl import load_workbook
import pytest

from llmserver.office_catalog import resolve
from llmserver.office_mcp import OfficeError, execute, operations
from llmserver.tool_files import FileStore
from office_tools._excel_analysis import analyze, transform, validate_query, verify_transform
from office_tools._mcp_files import Store
from test_excel_analysis import export, upload


@pytest.fixture
def store(tmp_path):
    return Store(FileStore(str(tmp_path)), "owner")


def test_validate_preserves_codes_and_reports_source_records(store):
    fid = upload(store, "Sales.csv", ('ID,Date,Sales,Fees,Total\n0047,01/04/2026,"1.500,75",2,"1.501,75"\n'
                                     '0047,31/04/2026,=1+1,2,20\n\n47,02/02/2026,4,,30\n').encode())
    query = dict(kind="validate", keys=["ID"], locale="vi", dates=["Date"],
                 total={"column": "Total", "parts": ["Sales", "Fees"]})
    assert export(store, fid, query, "") == [
        ("Record", "Column", "Problem", "Expected", "Actual"),
        (1, "Total", "Incorrect total", "1502.75", "1.501,75"),
        (2, "ID", "Duplicate of record 1", None, None),
        (2, "Date", "Invalid date", None, "31/04/2026"),
        (2, "Sales", "Invalid number", None, "=1+1"),
        (3, "Fees", "Missing", None, None),
    ]


def test_clean_verifies_normalized_values_and_deduplicates_explicit_keys(store):
    fid = upload(store, "Data.csv", ('Code,Customer,Amount,Date\n001,  Hà Nội/Lan  ,"1.234,50",17/01/2026\n'
                                     '001,Hanoi/An,1025,01/01/2026\n002,Huế,100,18/01/2026\n').encode())
    q = dict(kind="clean", trim=["Customer"], dates=["Date"], numbers=["Amount"], locale="vi",
             split={"column": "Customer", "names": ["City", "Name"], "separator": "/"}, unique_by=["Code"])
    assert export(store, fid, q, "") == [
        ("Code", "City", "Name", "Amount", "Date"),
        ("001", "Hà Nội", "Lan", 1234.5, "2026-01-17"),
        ("002", "Huế", None, 100, "2026-01-18"),
    ]
    assert export(store, fid, {"kind": "validate", "keys": ["Code", "Date"]}, "") == [
        ("Record", "Column", "Problem", "Expected", "Actual")]


def test_invalid_cleaning_fails_without_saved_file(store):
    fid = upload(store, "Bad.csv", b"ID,Price\n,1234567890123456\n003,broken\n")
    for rule in [dict(unique_by=["ID"]), dict(numbers=["Price"]), dict(dates=["missing"]),
                 dict(split={"column": "Price", "separator": "/", "names": ["ID", "Name"]})]:
        answer = execute(operations()["data_filter"], {"file_id": fid, "query": dict(kind="clean", **rule)}, store)
        assert not answer["success"] and answer["error"]["code"] == "INVALID_ARGUMENT", answer
    assert len(store.files.list(store.user)) == 1


def test_consolidation_checks_every_source_and_replays_all_rows(store):
    first = upload(store, "Jan.csv", b"ID,Value\n01,Excel\n")
    second = upload(store, "Feb.csv", b"Value,ID\n=1+1,02\n")
    third = upload(store, "Mar.tsv", b"ID\tValue\n03\tMarch\n")
    all_ids = [first, second, third]
    op, args = resolve("combine_files", {"file_ids": all_ids, "into": "excel"}, store, frozenset(operations()))
    assert op == "data_filter" and args["query"] == {"kind": "consolidate", "file_ids": [second, third]}
    q = dict(args["query"], source_column="Source")
    assert export(store, first, q, "") == [
        ("ID", "Value", "Source"), ("01", "Excel", "Jan.csv"), ("02", "=1+1", "Feb.csv"), ("03", "March", "Mar.tsv")]
    result = transform(store, first, "", "Sales.xlsx", q)
    saved = load_workbook(BytesIO(store.read(result["file_id"], {"xlsx"})))
    saved.active["A4"] = "unrequested"
    buf = BytesIO()
    saved.save(buf)
    with pytest.raises(OfficeError, match="verification"):
        verify_transform(buf.getvalue(), store, {"file_id": first, "query": q}, result)
    other = store.files.save("different", "Other.csv", b"ID,Value\n1,x\n", kind="upload")["id"]
    wrong = upload(store, "Other.csv", b"Different,Value\n1,x\n")
    with pytest.raises(OfficeError, match="file_id"):
        transform(store, first, "", "Copy.xlsx", dict(q, file_ids=[second, other]))
    for options in (dict(source_column="ID"), dict(file_ids=[first]), dict(file_ids=[second, wrong])):
        with pytest.raises(OfficeError):
            transform(store, first, "", "Copy.xlsx", dict(q, **options))


@pytest.mark.parametrize("query", [
    dict(kind="validate"), dict(kind="validate", keys=[]), dict(kind="validate", numbers=["A"], dates=["A"]),
    dict(kind="validate", total={"column":"A", "parts":["A"]}), dict(kind="validate", required=["A","A"]),
    dict(kind="clean", dates=["A"], trim=[]), dict(kind="clean", trim=["A"], extra=True),
    dict(kind="clean", split={"column":"A", "names":["X","Y"], "separator":""}),
    dict(kind="clean", unique_by=["A"], filters=[{"column":"ID", "operator":"blank"}]),
    dict(kind="consolidate", file_ids=[]), dict(kind="consolidate", file_ids=["a1234567"]*2),
    dict(kind="consolidate", file_ids=[str(i).zfill(9) for i in range(20)]),
    dict(kind="consolidate", file_ids=["unknown_id"], other_sheet="Sheet1"),
    dict(kind="consolidate", file_ids=["invalid"]), dict(kind="validate", file_ids=["unknown_id"]),
])
def test_invalid_quality_queries_rejected_in_preflight(query):
    with pytest.raises(OfficeError):
        validate_query(query)


def test_read_only_english_names_map_to_exact_vietnamese_headers_and_never_rewrite_query(store):
    fid = upload(store, "VN.csv", ("Đội,Doanh thu,Số lượng,Chi phí\nA,200,4,100\nB,120,2,50\nA,300,7,200\n").encode())
    filters = [dict(column="Quantity", operator="gte", value=3)]
    q = dict(kind="sum", column="Revenue", filters=filters, group_by=["Doi"])
    result = analyze(store, fid, "", q)
    assert result["column"] == "Doanh thu"
    assert result["columns"] == ["Đội", "Sum of Doanh thu"]
    assert result["rows"] == [["A", 500]]
    for name in ["Quantity", "Số lượng", "Doanh thu", "Đội"]:
        assert name in result["note"]
    assert q["column"] == "Revenue" and q["filters"][0]["column"] == "Quantity" and q["group_by"] == ["Doi"]
    scenario = analyze(store, fid, "", dict(kind="scenario", column="Revenue", cost_column="Cost", percent=10))
    assert scenario["cost_column"] == "Chi phí" and scenario["projected_total"] == 332
    assert len(store.files.list(store.user)) == 1


def test_read_only_vietnamese_names_resolve_sort_filters_and_totals(store):
    fid = upload(store, "EN.csv", b"Region,Revenue,Cost\nEast,50,20\nWest,20,10\nEast,100,60\n")
    query = dict(kind="rows", sort_by="Doanh thu", sort="desc", filters=[dict(column="Khu vuc", operator="eq", value="East")])
    preview = analyze(store, fid, "", query)
    assert preview["rows"] == [["East", "100", "60"], ["East", "50", "20"]]
    assert "Revenue" in preview["note"] and "Region" in preview["note"]
    ratio = analyze(store, fid, "", dict(kind="percentage", column="CHI PHÍ", total_column="doanh thu"))
    assert ratio["column"] == "Cost" and ratio["value"] == pytest.approx(9000/170)


def test_ambiguous_or_partial_header_matches_fail_and_exact_wins(store):
    fid = upload(store, "Both.csv", "Mã,Má,Chi phí,Cost,Revenue (USD)\n1,2,3,4,5\n".encode())
    for name in ["ma", "chi phi", "Doanh thu", "Rev"]:
        with pytest.raises(OfficeError, match="exact column"):
            analyze(store, fid, "", dict(kind="sum", column=name))
    assert analyze(store, fid, "", dict(kind="sum", column="Chi phí"))["value"] == 3
    assert analyze(store, fid, "", dict(kind="sum", column="cost"))["value"] == 4
    for q in [dict(kind="scenario", column="Mã", cost_column="mã", percent=5),
              dict(kind="sum", column="Cost", group_by=["Mã", "mã"])]:
        with pytest.raises(OfficeError):
            analyze(store, fid, "", q)


def test_export_paths_do_not_authorize_header_aliases(store):
    fid = upload(store, "Book.csv", "Số lượng,Doanh thu,Chi phí\n1,20,10\n".encode())
    for query in [dict(kind="result", analysis=dict(kind="sum", column="So luong")),
                  dict(kind="result", analysis=dict(kind="scenario", column="Revenue", cost_column="Cost", percent=5)),
                  dict(kind="filter", sort_by="Quantity"),
                  dict(kind="filter", filters=[dict(column="Revenue", operator="gte", value=1)])]:
        with pytest.raises(OfficeError, match="exact column"):
            transform(store, fid, "", "Strict.xlsx", query)
    assert len(store.files.list(store.user)) == 1
