"""Read the actual exported data and exercise the ordinary account/tool boundaries."""

import csv
import io
import json
from types import SimpleNamespace

import openpyxl
import pytest

from conftest import FAKE_ENGINE, set_password
from office_tools import spreadsheets as ss


class Context:
    def __init__(self, **files):
        self.files = [SimpleNamespace(name=k, read=lambda v=v: v) for k, v in files.items()]
        self.data = None

    def save_file(self, name, data, mime, *, preserve_existing):
        assert preserve_existing
        self.data = data
        return {"name": name}

    def book(self):
        return openpyxl.load_workbook(io.BytesIO(self.data))


def workbook(rows, extra=False):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    if extra:
        wb.create_sheet("Other")
    wb.active["A2"].number_format = "00000"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_clean_and_export():
    ctx = Context(
        **{"a.csv": "ID;Name;Price;Date;Extra\n001;An Ngô;2,50;24/12/2026;\n001;B;2;24/12/2026;\n;;;;\n".encode()}
    )
    ss.transform(
        dict(
            drop_empty=True,
            where="Price >= 2",
            decimal_comma=True,
            unique_by=["ID"],
            split=dict(column="Name", names=["First", "Last"], separator=" "),
            combine=dict(columns=["Last", "First"], name="Full", separator=" "),
            replace=dict(column="Name", find="An Ngô", value="Lan Ngô"),
            dates=["Date"],
            date_format="%d/%m/%Y",
            numbers=["Price"],
            columns=["ID", "Full", "Price", "Date"],
            rename={"Full": "Tên"},
        ),
        ctx,
    )
    rows = list(ctx.book().active.values)
    assert rows[0] == ("ID", "Tên", "Price", "Date")
    assert len(rows) == 2 and rows[1][:3] == ("001", "Ngô Lan", 2.5)
    assert rows[1][3].isoformat().startswith("2026-12-24")


def test_group_and_full_export():
    data = "ID,Amount\n" + "".join(f"{i},0.1\n" for i in range(1200))
    ctx = Context(**{"a.csv": data.encode()})
    ss.transform(dict(group_by=["Amount"], sum=["Amount"]), ctx)
    assert list(ctx.book().active.values)[1] == ("0.1", 1200, 120)
    ss.transform(dict(sort_by="ID", numeric_sort=True, descending=True, format="csv"), ctx)
    rows = list(csv.reader(io.StringIO(ctx.data.decode("utf-8-sig"))))
    assert len(rows) == 1201 and rows[1][0] == "1199" and rows[-1][0] == "0"


def test_reconcile():
    ctx = Context(
        **{
            "a.csv": b"ID,Value\n00001,3\n2,4\n2,5\n3,6\n",
            "b.xlsx": workbook([["ID", "Value"], [1, 9], ["2", 4], ["4", 1]]),
        }
    )
    ss.compare(dict(before="a.csv", after="b.xlsx", keys=["ID"]), ctx)
    wb = ctx.book()
    assert list(wb["Added"].values)[1:] == [("4", 1)]
    assert list(wb["Removed"].values)[1:] == [("3", "6")]
    assert list(wb["Changes"].values)[1:] == [("00001", "Value", "3", 9)]
    assert list(wb["Duplicates"].values)[1:] == [("Before", "2", "4"), ("Before", "2", "5"), ("After", "2", 4)]


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t=", "  ＝"])
def test_untrusted_text(prefix):
    ctx = Context(**{"a.csv": ("Name,ID\n" + prefix + "SUM(A2),001\n").encode()})
    with pytest.raises(ValueError):
        ss.transform(dict(format="csv"), ctx)
    assert ctx.data is None
    ss.transform({}, ctx)
    cell = ctx.book().active["A2"]
    assert cell.data_type == "s" and cell.value == prefix + "SUM(A2)"


@pytest.mark.parametrize(
    "data,args",
    [
        (b"A,a\n1,2", {}),
        (b"A\n1,2", {}),
        (b"A,B\n1,2", {"limit": 100}),
        (b"A,B\n1,2", {"where": "AA = 1"}),
        (b"A,B\n1,2", {"file": "a"}),
        (b"A,B\n1,2", {"unique_by": []}),
        (b"A,B\n1,2", {"descending": "yes"}),
    ],
)
def test_bad_input(data, args):
    ctx = Context(**{"a.csv": data})
    with pytest.raises(ValueError):
        ss.transform(args, ctx)
    assert ctx.data is None


def test_original_and_deadline(monkeypatch):
    ctx = Context()
    ctx.user_text = '<file name="sample.csv">ID\n1</file>'
    with pytest.raises(ValueError):
        ss.transform({}, ctx)
    ctx = Context(**{"b.xlsx": workbook([["A"], ["=1+1"]], True)})
    with pytest.raises(ValueError, match="worksheet"):
        ss.transform({}, ctx)
    with pytest.raises(ValueError, match="Formula"):
        ss.transform(dict(sheet="Sheet"), ctx)
    ctx = Context(**{"a.csv": b"A\n1"})
    ctx.files *= 2
    with pytest.raises(ValueError):
        ss.transform(dict(file="a.csv"), ctx)
    ctx.files.pop()
    monkeypatch.setattr(ss, "MAX_ROWS", 0)
    with pytest.raises(ValueError):
        ss.transform({}, ctx)
    with pytest.raises(ValueError, match="timed out"):
        ss.write(ctx, [("A", ["X"], [[1]])], "xlsx", "Result", 0)
    assert ctx.data is None


def test_server_exports(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    tools = {t["name"]: t for t in s.get("/api/tools").json()["tools"]}
    for name in ("transform_table", "compare_tables"):
        assert not tools[name]["enabled"]
        assert s.client.patch("/api/tools/" + name, json={"enabled": True}).status_code == 200
    ids = [
        s.post("/v1/files/extract", files={"file": (name, data)}, data={"keep": "true"}).json()["id"]
        for name, data in [("a.csv", b"ID,X\n1,a\n"), ("b.csv", b"ID,X\n1,b\n")]
    ]
    prompt = 'tool:transform_table {"file":"a.csv"}'
    out = s.chat(prompt, server_tools=["transform_table"], file_ids=ids).json()
    url = out["files"][0]["url"]
    assert list(openpyxl.load_workbook(io.BytesIO(s.get(url).content)).active.values)[1] == ("1", "a")
    args = json.dumps(dict(before="a.csv", after="b.csv", keys=["ID"]))
    _, events = s.stream("tool:compare_tables " + args, server_tools=["compare_tables"], file_ids=ids)
    assert any(e.get("search", {}).get("files") for e in events)
    set_password(s, "admin-pass-12")
    s.post(
        "/api/users", json={"username": "ana", "password": "ana-password-1", "limits": {"tools": ["transform_table"]}}
    )
    m = s.login("ana", "ana-password-1")
    assert m.get(url).status_code == 404
    assert [t["name"] for t in m.get("/api/tools").json()["tools"]] == ["transform_table"]
    assert not s.chat(prompt, client=m, server_tools=True, file_ids=ids).json().get("files")


def test_quota_keeps_original(tmp_path):
    from llmserver.tool_files import FileStore

    store = FileStore(str(tmp_path), quota_mb=1)
    upload = store.save("a", "sales.csv", b"X" * 900_000, kind="upload")
    with pytest.raises(ValueError, match="space"):
        store.save("a", "out.xlsx", b"X" * 200_000, preserve_existing=True)
    assert store.get("a", upload["id"])["size"] == 900_000


@pytest.mark.parametrize("mode,count", [("inner", 1), ("left", 2), ("full", 3)])
def test_join(mode, count):
    from office_tools import reports

    ctx = Context(**{"a.csv": b"ID,Line,Price\n001,A,2\n002,A,3", "b.csv": b"Price,Line,ID\n4,A,001\n5,B,001"})
    reports.merge(dict(mode=mode, sources=[dict(file="a.csv"), dict(file="b.csv")], keys=["ID", "Line"]), ctx)
    assert (
        list(ctx.book().active.values)
        == [
            ("ID", "Line", "Price", "Right.Price"),
            ("001", "A", "2", "4"),
            ("002", "A", "3", None),
            ("001", "B", None, "5"),
        ][: count + 1]
    )


def test_append_sheets():
    from office_tools import reports

    book = openpyxl.Workbook()
    book.active.title = "Jan"
    book.active.append(["Mã", "VND"])
    book.active.append(["001", 90])
    ws = book.create_sheet("Feb")
    ws.append(["VND", "Mã"])
    ws.append([125, "002"])
    data = io.BytesIO()
    book.save(data)
    ctx = Context(**{"sales.xlsx": data.getvalue()})
    sources = [dict(file="sales.xlsx", sheet=n) for n in ("Feb", "Jan")]
    reports.merge(dict(mode="append", sources=sources), ctx)
    assert list(ctx.book().active.values) == [("VND", "Mã"), (125, "002"), (90, "001")]


@pytest.mark.parametrize("bad", [b"1,a\n1,b", b",missing"])
@pytest.mark.parametrize("side", [0, 1])
def test_reject_unsafe_keys(bad, side):
    from office_tools import reports

    files = {"a.csv": b"ID,X\n1,a", "b.csv": b"ID,X\n2,b"}
    files[list(files)[side]] = b"ID,X\n" + bad
    ctx = Context(**files)
    with pytest.raises(ValueError, match="key"):
        reports.merge(dict(mode="full", sources=[dict(file=f) for f in files], keys=["ID"]), ctx)
    assert ctx.data is None


def test_append_schema_and_source_guards():
    from office_tools import reports

    ctx = Context(**{"a.csv": b"ID,X\n1,a", "b.csv": b"ID,Y\n1,a"})
    for files in [["a.csv", "a.csv"], ["a.csv", "b.csv"], ["a.csv", "other.csv"]]:
        with pytest.raises(ValueError):
            reports.merge(dict(mode="append", sources=[dict(file=f) for f in files]), ctx)
    assert ctx.data is None


def test_reconciliation_balances_and_variance():
    ctx = Context(
        **{
            "a.csv": b"ID;Amount;Name\n01;0,10;A\n02;10,00;B\n03;7;C\n04;1;D\n04;2;E",
            "b.csv": b"ID;Amount;Name\n01;0,11;Z\n02;9,98;B\n05;3;F\n04;3;E",
        }
    )
    args = dict(before="a.csv", after="b.csv", keys=["ID"], amounts=["Amount"], tolerance="0.01", decimal_comma=True)
    ss.compare(args, ctx)
    book = ctx.book()
    assert list(book["Balances"].values)[1] == ("Amount", 20.1, 16.09, -4.01, 0.01)
    assert list(book["Variances"].values)[1:] == [
        ("01", "Amount", "0,10", "0,11", 0.01, "Within"),
        ("02", "Amount", "10,00", "9,98", -0.02, "Outside"),
    ]
    assert list(book["Changes"].values)[1:] == [("01", "Name", "A", "Z"), ("02", "Amount", "10,00", "9,98")]
    assert len(list(book["Duplicates"].values)) == 4
    assert list(book["Added"].values)[1][0] == "05"
    assert list(book["Removed"].values)[1][0] == "03"


@pytest.mark.parametrize(
    "options",
    [
        dict(tolerance="1"),
        dict(amounts=["X"], tolerance="-1"),
        dict(amounts=["ID"]),
        dict(amounts=["X"], tolerance="NaN"),
        dict(amounts=["X"]),
    ],
)
def test_reconciliation_invalid(options):
    ctx = Context(**{"a.csv": b"ID,X\n1,2", "b.csv": b"ID,X\n2,bad"})
    with pytest.raises(ValueError):
        ss.compare(dict(before="a.csv", after="b.csv", keys=["ID"], **options), ctx)
    assert ctx.data is None


def test_pivot_subtotals():
    from office_tools import reports

    ctx = Context(**{"a.csv": b"Region,City,Quarter,Amount\nB,C,Q1,0.1\nA,C,Q2,0.2\nB,D,Q2,0.3\nB,C,Q1,0.2"})
    args = dict(rows=["Region", "City"], across="Quarter")
    reports.pivot(dict(**args, function="sum", value="Amount"), ctx)
    assert list(ctx.book().active.values) == [
        ("Level", "Region", "City", "Q1", "Q2", "Total"),
        ("Detail", "A", "C", 0, 0.2, 0.2),
        ("Subtotal", "A", None, 0, 0.2, 0.2),
        ("Detail", "B", "C", 0.3, 0, 0.3),
        ("Detail", "B", "D", 0, 0.3, 0.3),
        ("Subtotal", "B", None, 0.3, 0.3, 0.6),
        ("Grand total", None, None, 0.3, 0.5, 0.8),
    ]
    reports.pivot(dict(**args, function="count", subtotals=False), ctx)
    rows = list(ctx.book().active.values)
    assert len(rows) == 5 and rows[-1] == ("Grand total", None, None, 2, 2, 4)


def test_validation_issues():
    from office_tools import reports

    ctx = Context(
        **{"a.csv": b"ID,Day,Net,Tax,Total\n001,2024-02-29,0.1,0.2,0.3\n001,2025-02-29,2,3,6\n,2025-02-28,=1+1,3,6"}
    )
    reports.validate(dict(keys=["ID"], dates=["Day"], total=dict(column="Total", parts=["Net", "Tax"])), ctx)
    book = ctx.book()
    assert list(book["Issues"].values)[1:] == [
        (3, "ID", "Duplicate of row 2", None, None),
        (3, "Day", "Invalid date", "%Y-%m-%d", "2025-02-29"),
        (3, "Total", "Incorrect total", 5, "6"),
        (4, "ID", "Missing", None, None),
        (4, "Net", "Invalid number", None, "=1+1"),
    ]
    assert book["Issues"]["E6"].data_type == "s"
    assert list(book["Summary"].values)[-1] == ("Rows with issues", 2)


def test_bounds_and_no_preview(monkeypatch):
    from office_tools import reports

    ctx = Context()
    ctx.user_text = '<file name="a.csv">ID,X\n1,1</file>'
    with pytest.raises(ValueError):
        reports.validate({}, ctx)
    ctx = Context(**{"a.csv": b"A,B\n1,Q1\n2,Q2\n3,Q3"})
    monkeypatch.setattr(ss, "MAX_COLUMNS", 5)
    with pytest.raises(ValueError, match="pivot columns"):
        reports.pivot(dict(rows=["A"], across="B", function="count"), ctx)
    assert ctx.data is None


def test_report_tools_end_to_end(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    tools = {t["name"]: t for t in s.get("/api/tools").json()["tools"]}
    files = ["a.csv", "b.csv"]
    ids = [
        s.post("/v1/files/extract", files={"file": (name, b"ID,Group,Amount\n001,A,2")}, data={"keep": "true"}).json()[
            "id"
        ]
        for name in files
    ]
    for name, args in [
        ("merge_tables", dict(sources=[dict(file=f) for f in files], mode="append")),
        ("pivot_table", dict(file="a.csv", rows=["ID"], across="Group", value="Amount", function="sum")),
        ("validate_table", dict(file="b.csv", keys=["ID"])),
    ]:
        assert not tools[name]["enabled"]
        assert s.client.patch("/api/tools/" + name, json={"enabled": True}).status_code == 200
        prompt = "tool:" + name + " " + json.dumps(args)
        _, events = s.stream(prompt, server_tools=[name], file_ids=ids)
        url = next(e["search"]["files"][0]["url"] for e in events if e.get("search", {}).get("files"))
        assert s.get(url).content.startswith(b"PK")
    set_password(s, "admin-pass-12")
    s.post(
        "/api/users", json={"username": "ana", "password": "ana-password-1", "limits": {"tools": ["validate_table"]}}
    )
    member = s.login("ana", "ana-password-1")
    assert [t["name"] for t in member.get("/api/tools").json()["tools"]] == ["validate_table"]
    assert member.get(url).status_code == 404
    assert not s.chat(prompt, client=member, server_tools=True, file_ids=ids).json().get("files")
