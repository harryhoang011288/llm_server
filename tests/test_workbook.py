"""Excel tools on real workbooks: formulas, regions, charts, templates, checks and copies."""
import openpyxl
import pytest
from tools.workbook_cases import Upload, binary, modify
from office_tools import analyze_table as at, inspection
from conftest import FAKE_ENGINE


def sample(rows):
    b = openpyxl.Workbook()
    for r in rows:
        b.active.append(r)
    return binary(b)


def test_formula_status():
    raw = sample([["ID", "Amount"], ["001", 10], ["002", "=20+5"]])
    args = dict(operation="total", column="Amount")
    out = at.run(args, Upload(raw))
    assert "B3" in out and "INCOMPLETE" in out and "**10**" not in out
    raw = modify(raw, "xl/worksheets/sheet1.xml", lambda b: b.replace(b"<v></v>", b"<v>25</v>"))
    out = at.run(args, Upload(raw))
    assert "**35**" in out and "stale" in out and "exact" not in out
    assert "001" in at.run(dict(operation="rows", where="ID = 001"), Upload(raw))


def test_selected_region():
    raw = sample([["Region", "Units"], ["N", 2], ["Region", "Units"], ["S", 3], ["Grand Total", 5]])
    args = dict(operation="total", column="Units")
    assert "INCOMPLETE" in at.run(args, Upload(raw))
    assert "**5**" in at.run(dict(**args, range="A1:B4"), Upload(raw))
    raw = sample([["Order", "Q1", None], ["ID", "Net", "Tax"], ["001", 15, 3]])
    assert "**15**" in at.run(dict(operation="total", column="Q1 / Net", range="A1:C3", header_rows=2), Upload(raw))


def test_regions_and_errors():
    raw = sample([["ID", "Net"], ["001", 12], [], ["ID", "Net"], ["002", 6]])
    assert "INCOMPLETE" in at.run(dict(operation="total", column="Net"), Upload(raw))
    assert inspection.inspect(raw)["sheets"][0]["regions"] == ["A1:B2", "A4:B5"]
    raw = sample([["ID", "Net"], ["001", "#DIV/0!"]])
    assert "INCOMPLETE" in at.run(dict(operation="describe"), Upload(raw))
    with pytest.raises(ValueError):
        at.run(dict(operation="describe", range="1:100"), Upload(raw))


def test_inspection_api(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    assert not next(t for t in s.get("/api/tools").json()["tools"] if t["name"] == "inspect_workbook")["enabled"]
    s.client.patch("/api/tools/inspect_workbook", json={"enabled": True}).raise_for_status()
    raw = sample([["ID", "Amount"], ["001", "=20+5"]])
    upload = s.post("/v1/files/extract", files={"file": ("a.xlsx", raw)}, data={"keep": "true"}).json()
    assert "formula result unavailable" in upload["text"]
    s.chat('tool:inspect_workbook {"file":"a.xlsx"}', server_tools=["inspect_workbook"], file_ids=[upload["id"]])
    assert "uncached" in s.engine_requests()[-1]["tool_text"]


def test_preserve_chart_and_cache():
    from office_tools import preserve, _xlsx as x
    from openpyxl.chart import BarChart, Reference
    import io

    b = openpyxl.Workbook()
    ws = b.active
    ws.append(["x", 2])
    ws["B2"] = "=B1*2"
    b.create_sheet("Other").sheet_state = "hidden"
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=2))
    ws.add_chart(chart, "E1")
    data = modify(binary(b), "xl/worksheets/sheet1.xml", lambda raw: raw.replace(b"<v></v>", b"<v>4</v>"))
    ctx = Upload(data)
    args = dict(
        file="test.xlsx",
        sheet="Sheet",
        changes=[
            dict(kind="replace", source="x", value="=1+1", range="A1:A2"),
            dict(kind="number", range="B1", value="9"),
        ],
    )
    assert "Preview" in preserve.run(args, ctx) and ctx.data is None
    preserve.run(dict(**args, save=True), ctx)
    parts = x.package(ctx.data)
    for p, raw in x.package(data).items():
        if p not in ("xl/workbook.xml", "xl/worksheets/sheet1.xml"):
            assert parts[p] == raw
    ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
    assert ws["A1"].data_type == "s" and ws["B1"].value == 9 and ws["B2"].value == "=B1*2"
    assert openpyxl.load_workbook(io.BytesIO(ctx.data), data_only=True).active["B2"].value is None


@pytest.mark.parametrize(
    "op,target",
    [
        ("rename", "VN"),
        ("duplicate", "VN"),
        ("add", "VN"),
        ("insert_row", "A1"),
        ("delete_row", "A1"),
        ("insert_column", "A1"),
        ("delete_column", "A1"),
    ],
)
def test_structure(op, target):
    from office_tools import preserve
    import io

    ctx = Upload(sample([[1, 2], [3, 4]]))
    args = dict(file="test.xlsx", sheet="Sheet", save=True, structure=op, target=target)
    preserve.run(args, ctx)
    wb = openpyxl.load_workbook(io.BytesIO(ctx.data))
    if target == "VN":
        assert wb[target]["A1"].value == (None if op == "add" else 1)
    else:
        assert wb.active["A1"].value == {"delete_row": 3, "delete_column": 2}.get(op)
    with pytest.raises(ValueError):
        preserve.run(args, Upload(sample([["=1+1"]])))


@pytest.mark.parametrize("cell", ["=1+1", "=WEBSERVICE(A2)"])
def test_refuse_formula_overwrite(cell):
    from office_tools import preserve

    ctx = Upload(sample([[cell]]))
    with pytest.raises(ValueError):
        preserve.run(dict(file="test.xlsx", sheet="Sheet", save=True, changes=[dict(range="A1", kind="clear")]), ctx)
    assert ctx.data is None


def test_structured_table():
    from office_tools import preserve
    from openpyxl.worksheet.table import Table
    import io

    b = openpyxl.Workbook()
    b.active.append(["ID", "Qty"])
    b.active.append(["001", 3])
    b.active.add_table(Table(displayName="Sales", ref="A1:B2"))
    ctx = Upload(binary(b))
    args = dict(file="test.xlsx", sheet="Sheet", save=True, changes=[dict(kind="number", value="5", range="B2")])
    preserve.run(args, ctx)
    ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
    assert ws["B2"].value == 5 and ws.tables["Sales"].ref == "A1:B2"
    args["changes"][0]["range"] = "B1"
    with pytest.raises(ValueError):
        preserve.run(args, ctx)


def test_formula_audit():
    from office_tools import audit

    raw = sample([[2, "=(A1+1)*4", "=B1/2", "=1/0", "=#REF!", "=Absent!A1", "=VLOOKUP(A1,A1:B1,3,FALSE)"]])
    raw = modify(raw, "xl/worksheets/sheet1.xml", lambda b: b.replace(b"<v></v>", b"<v>4</v>", 1))
    r = audit.review(raw, "Sheet")
    assert r["details"][0]["decimal_check"] == "12" and "decimal_check" not in r["details"][1]
    assert ["B1", "possible stale result"] in r["findings"]
    assert ["D1", "division by zero"] in r["findings"]
    assert ["E1", "formula error literal", "#REF!"] in r["findings"]
    assert ["F1", "missing sheet or external dependency"] in r["findings"]
    assert ["G1", "lookup index outside range"] in r["findings"]


def test_templates():
    from office_tools import workbook as w

    for fn, sig in w.SIGNATURES.items():
        item = dict(function=fn, cell="E5")
        if sig:
            item["arguments"] = [dict(T='a"b', R="B1:B2", C="A1", N="1", V="A2")[k] for k in sig]
        f = w.formula(item)
        assert fn + "(" in f and f.startswith("=")
        if "T" in sig:
            assert '"a""b"' in f
    for args in [["E5"], ["A1+1"], ["=NOW()"], ["http://a"], ["x!A1"]]:
        with pytest.raises(ValueError):
            w.formula(dict(function="ABS", cell="E5", arguments=args))
    with pytest.raises(ValueError, match="cycl|ircular"):
        w.run(
            dict(
                file="test.xlsx",
                sheet="Sheet",
                formulas=[
                    dict(function="ABS", cell="A1", arguments=["B1"]),
                    dict(function="ABS", cell="B1", arguments=["A1"]),
                ],
            ),
            Upload(sample([[1, 2]])),
        )


@pytest.mark.parametrize(
    "op,opts,expected",
    [
        ("trend", {"date": "Day"}, ["2025-01", 2, "30", None, None]),
        ("pareto", {"group": "ID"}, ["A", 2, "30", "1", "1"]),
        ("customers", {"group": "ID"}, ["A", 2, "30", "1", "1"]),
        ("aging", {"date": "Day", "as_of": "2025-01-31"}, ["0–30", 2, "30"]),
        ("budget", {"compare": "Cost"}, ["All", 2, "30", "20", "10", "0.5"]),
        ("margin", {"compare": "Cost"}, ["All", 2, "30", "20", "10", "0.333333333333333"]),
    ],
)
def test_evidence(op, opts, expected):
    import io, json
    from office_tools import insights

    ctx = Upload(
        sample(
            [
                ["ID", "Day", "Amount", "Cost"],
                ["A", "2025-01-01", 10, 5],
                ["B", "2025-01-02", 100, 0],
                ["A", "2025-01-10", 20, 15],
            ]
        )
    )
    out = json.loads(
        insights.run(dict(file="test.xlsx", column="Amount", operation=op, export=True, where="ID = A", **opts), ctx)
    )
    assert out["preview"][0] == expected and out["scope"]["filtered_out"] == 1
    assert [r[0] for r in openpyxl.load_workbook(io.BytesIO(ctx.data))["Evidence"].values] == ["Source row", 2, 4]


def test_profile_missing_and_outlier():
    import json
    from office_tools import insights

    ctx = Upload(sample([["ID", "N"]] + [[i, n] for i, n in enumerate([1, 2, 3, 4, 100, None, "bad"])]))
    out = json.loads(insights.run(dict(file="test.xlsx", operation="profile", column="N"), ctx))
    assert out["outliers"] == [[6, "100"]] and out["scope"]["blank"] == out["scope"]["non_numeric"] == 1


@pytest.mark.parametrize("keys", [[1, 1], [2, 3], ["", 1]])
def test_lookup_refusal(keys):
    from office_tools import insights

    book = openpyxl.Workbook()
    book.active.append(["ID", "Amount"])
    book.active.append([1, 20])
    other = book.create_sheet("Names")
    other.append(["ID", "Name"])
    for k in keys:
        other.append([k, "A"])
    with pytest.raises(ValueError):
        insights.run(
            dict(
                file="test.xlsx",
                sheet="Sheet",
                lookup_sheet="Names",
                key="ID",
                operation="customers",
                group="Lookup.Name",
                column="Amount",
            ),
            Upload(binary(book)),
        )


def test_explicit_source_range():
    import json
    from office_tools import insights

    ctx = Upload(sample([["=1+2"], ["Outside", "Name", "Cost"], [None, "A", 5], [None, "B", 8], [None, "Total", 13]]))
    out = json.loads(
        insights.run(dict(operation="profile", file="test.xlsx", sheet="Sheet", column="Cost", range="B2:C4"), ctx)
    )
    assert out["scope"]["measure_range"] == "C3:C4" and dict(out["preview"])["Sum"] == "13"


def test_chart_roundtrip():
    from office_tools import charts, _xlsx as x
    import io

    raw = sample([["Day", "Amount", "Cost"], [1, 5, 2], [2, 6, 3]])
    ctx = Upload(raw)
    args = dict(
        file="test.xlsx",
        action="add",
        sheet="Sheet",
        range="A1:C3",
        kind="stacked",
        anchor="F2",
        title="Initial",
        x_title="Day",
        y_title="Cash",
        color="123456",
        labels=True,
    )
    assert "Preview" in charts.run(args, ctx) and ctx.data is None
    charts.run(dict(**args, save=True), ctx)
    first = ctx.data
    ctx = Upload(first)
    part = "xl/charts/chart1.xml"
    charts.run(
        dict(
            file="test.xlsx",
            action="style",
            part=part,
            title="Edited",
            legend="top",
            color="ABCDEF",
            x_title="Week",
            save=True,
        ),
        ctx,
    )
    pieces = x.package(ctx.data)
    assert b"ABCDEF" in pieces[part] and b"Edited" in pieces[part] and b"Week" in pieces[part]
    assert all(raw == pieces[k] for k, raw in x.package(first).items() if k != part)
    ctx = Upload(ctx.data)
    charts.run(dict(args, save=True, anchor="F20", kind="area"), ctx)
    ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
    assert len(ws._charts) == 2 and ws._charts[1].anchor._from.row == 19
    ctx = Upload(ctx.data)
    charts.run(
        dict(file="test.xlsx", action="rebuild", kind="line", part=part, range="A1:B3", sheet="Sheet", save=True), ctx
    )
    ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
    assert len(ws._charts) == 2 and type(ws._charts[0]).__name__ == "LineChart" and ws._charts[0].anchor._from.row == 1


def test_resize_chart():
    from office_tools import charts, _xlsx as x

    ctx = Upload(sample([["Time", "Sales"], ["a", 1], ["b", 2], ["c", 3]]))
    charts.run(
        dict(
            file="test.xlsx",
            action="add",
            kind="column",
            sheet="Sheet",
            range="A1:B3",
            title="Sales",
            anchor="F1",
            save=True,
            color="ABCDEF",
        ),
        ctx,
    )
    data = ctx.data
    ctx = Upload(data)
    part = "xl/charts/chart1.xml"
    args = dict(file="test.xlsx", part=part, action="resize", sheet="Sheet", save=True, last_row="4")
    charts.run(args, ctx)
    parts = x.package(ctx.data)
    assert (
        b"ABCDEF" in parts[part]
        and b"$A$2:$A$4" in parts[part]
        and b"$B$2:$B$4" in parts[part]
        and b"'Sheet'!B1<" in parts[part]
    )
    assert all(parts[k] == v for k, v in x.package(data).items() if k != part)
    with pytest.raises(ValueError):
        charts.run(dict(args, last_row="5"), ctx)


def test_copy_tools_via_api(make_server):
    import io, json

    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    registry = {t["name"]: t for t in s.get("/api/tools").json()["tools"]}
    raw = sample([["Day", "Amount"], ["Tue", 5], ["Wed", 10]])
    fid = s.post("/v1/files/extract", files={"file": ("demo.xlsx", raw)}, data={"keep": "true"}).json()["id"]
    for name, params in [
        ("preserve_workbook", dict(save=True, changes=[dict(kind="number", range="B2", value="7")])),
        ("table_insights", dict(operation="profile", column="Amount", export=True)),
        ("workbook_charts", dict(action="add", kind="area", range="A1:B3", anchor="D1", save=True)),
    ]:
        assert not registry[name]["enabled"]
        s.client.patch("/api/tools/" + name, json={"enabled": True}).raise_for_status()
        args = dict(file="demo.xlsx", sheet="Sheet", **params)
        res = s.chat("tool:" + name + " " + json.dumps(args), server_tools=[name], file_ids=[fid]).json()
        result = openpyxl.load_workbook(io.BytesIO(s.get(res["files"][0]["url"]).content))
        if name == "preserve_workbook":
            assert result.active["B2"].value == 7
        elif name == "table_insights":
            assert result["Evidence"]["D2"].value == 5
        else:
            assert len(result.active._charts) == 1 and result.active["B2"].value == 5
