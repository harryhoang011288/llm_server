"""Real XLSX values, ownership, bounds, and rejected formulas in opt-in arithmetic mode."""
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from llmserver.office_mcp import OfficeError, execute, operations
from llmserver.tool_files import FileStore
from office_tools._excel_arithmetic import read_rectangle
from office_tools._mcp_files import Store
from office_tools._mcp_tables import table, workbook


@pytest.fixture
def prices(tmp_path):
    store = Store(FileStore(str(tmp_path)), "owner")
    store.cache_tables = True
    book = Workbook()
    ws = book.active
    ws.append(["Bảng giá"])
    ws.append(["Qty", "Price", "Revenue", "Cost", "Lãi", "Half"])
    ws.append([3, 2.5, "=A3*B3", 2, "=C3-D3", "=e3 / D3"])
    ws.append([2, 10, "=A4*B4", 2, "=C4-D4", "=E4/D4"])
    buf = BytesIO()
    book.save(buf)
    fid = store.files.save("owner", "Prices.xlsx", buf.getvalue(), kind="upload")["id"]
    yield store, fid
    store.user = "owner"
    assert store.read(fid, {"xlsx"}) == buf.getvalue()


def test_arithmetic_tables_and_rectangles(prices):
    store, fid = prices
    with workbook(store, fid) as source:
        assert read_rectangle(source.active, (5, 3, 6, 4)) == [5.5, 2.75, 18, 9]
    options = dict(header_row=2, arithmetic=True)
    headers, rows = table(store, fid, **options)
    assert headers[-2:] == ["Lãi", "Half"]
    assert rows == [[3, 2.5, 7.5, 2, 5.5, 2.75], [2, 10, 20, 2, 18, 9]]
    rows[0][2] = 0
    assert table(store, fid, **options)[1][0][2] == 7.5
    assert table(store, fid, arithmetic=True, cell_range="E2:F3") == (["Lãi", "Half"], [[5.5, 2.75]])
    with pytest.raises(OfficeError, match="Formula"):
        table(store, fid, header_row=2)
    with pytest.raises(OfficeError, match="literal headers"):
        table(store, fid, arithmetic=True, header_row=3)
    with pytest.raises(OfficeError, match="true or false"):
        table(store, fid, arithmetic=1, header_row=2)
    store.user = "other"
    with pytest.raises(OfficeError, match="file_id"):
        table(store, fid, **options)


def test_arithmetic_calculations_and_literal_exports(prices):
    store, fid = prices

    def run(op, **kwargs):
        return execute(operations()[op], {"file_id": fid, **kwargs}, store)

    stats = dict(kind="range", range="E3:E4", statistics=["sum", "mean"])
    assert not run("data_analyze", analysis=stats)["success"]
    result = run("data_analyze", analysis=dict(stats, arithmetic=True))
    assert result["data"]["statistics"] == {"sum": 23.5, "mean": 11.75}
    scenario = dict(kind="scenario", percent=-20, range="C3:C4", arithmetic=True)
    assert run("data_analyze", analysis=scenario)["data"]["projected_total"] == 22
    assert len(store.files.list(store.user)) == 1
    query = dict(kind="filter", filters=[dict(column="Lãi", operator="gt", value=7)], header_row=2, arithmetic=True)
    result = run("data_filter", query=query)
    assert result["success"] and result["verification"]
    exported = load_workbook(BytesIO(store.read(result["data"]["file_id"], {"xlsx"})))
    assert list(exported.active.values)[1:] == [(2, 10, 20, 2, 18, 9)]
    assert not run("data_filter", query=dict(query, arithmetic=False))["success"]
    assert len(store.files.list(store.user)) == 2


@pytest.mark.parametrize("expression", [
    "=A2+B3", "=A2+C2", "=D2+B2", "=A2+B2+1", "=SUM(A2:B2)", "=Sheet!A2+B2",
    "=[book.xlsx]Data!A2+B2", '=HYPERLINK("https://example.org")', "=A2\n+B2", "#VALUE!",
])
def test_reject_unsupported_arithmetic(expression):
    ws = Workbook().active
    ws.append(["A", "B", "C", "D"])
    ws.append([4, 1, expression, "=C2+B2"])
    with pytest.raises(OfficeError):
        read_rectangle(ws, (4, 2, 4, 2))


@pytest.mark.parametrize("denominator", [0, "2", None, True, "#N/A", float("inf"), float("nan"), 1e101])
def test_arithmetic_requires_valid_operands(denominator):
    ws = Workbook().active
    ws.append([4, denominator, "=A1/B1"])
    with pytest.raises(OfficeError):
        read_rectangle(ws, (3, 1, 3, 1))


def test_independent_cells_and_bounded_repeated_dependencies():
    from openpyxl.utils import get_column_letter

    ws = Workbook().active
    ws.append(["=SUM(A1:A5)", 1])
    for j in range(3, 101):
        source = get_column_letter(j - 1) + "1"
        ws.cell(1, j, f"={source}+{source}")
    assert read_rectangle(ws, (100, 1, 100, 1)) == [2 ** 98]
    ws["B1"] = 1e100
    with pytest.raises(OfficeError, match="result"):
        read_rectangle(ws, (100, 1, 100, 1))
    for bounds in [(1, 1, 101, 1), (1, 1, 1, 1001), (2, 1, 1, 2)]:
        with pytest.raises(OfficeError, match="100 columns"):
            read_rectangle(ws, bounds)


def test_value_read_is_distinct_from_formula_text(prices):
    store, fid = prices
    args = dict(file_id=fid, cell_range="C3:E4")
    operation = operations()["excel_read"]
    assert execute(operation, args, store)["data"]["rows"][0] == ["=A3*B3", 2, "=C3-D3"]
    actual = execute(operation, dict(args, arithmetic=True), store)
    assert actual["data"]["rows"] == [[7.5, 2, 5.5], [20, 2, 18]]
