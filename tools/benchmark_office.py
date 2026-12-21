"""Check exports without inference. Optional --port probes model selection separately on a test instance."""

import argparse
import csv
import datetime
import io
import json
import random
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import openpyxl

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import workbook_cases
from llmserver.tool_files import FileStore
from llmserver.tool_registry import ToolRegistry
from office_tools.spreadsheets import compare, transform
from office_tools.reports import merge, pivot, validate
from office_tools import workbook, dashboard

COUNTS = dict(
    filter_sort=40,
    cleaning=40,
    comparison=50,
    reconciliation=30,
    formats=30,
    vietnamese=30,
    integrity=30,
    large=20,
    invalid=20,
    permissions=20,
    merge=30,
    balances=30,
    pivot=30,
    validation=30,
    edits=24,
    dashboards=20,
    finance=18,
    templates=8,
)


if COUNTS.keys() & workbook_cases.COUNTS.keys():
    raise ValueError("Duplicate benchmark group")
COUNTS.update(workbook_cases.COUNTS)


class Export:
    def __init__(self, *texts):
        self.files = [
            SimpleNamespace(name=name, read=lambda s=s: s.encode()) for name, s in zip(("old.csv", "new.csv"), texts)
        ]
        self.data = None

    def save_file(self, name, data, mime, **kwargs):
        self.data = data
        return {"name": name}

    def rows(self, title="Results"):
        book = openpyxl.load_workbook(io.BytesIO(self.data), read_only=True)
        try:
            sheet = book[title]
            if title in ("Issues", "Merged"):
                # Streamed XLSX files omit trailing blank cells and have no cached dimensions.
                sheet.calculate_dimension(force=True)
            return list(sheet.values)[1:]
        finally:
            book.close()


def evaluate(group, i, rng, store, registry):
    values = rng.sample(range(1, 1000), 75)
    source = "ID,Value\n" + "".join(f"{j:04},{x}\n" for j, x in enumerate(values))
    if group == "filter_sort":
        cutoff = rng.randrange(50, 960)
        ctx = Export(source)
        transform(dict(where=f"Value > {cutoff}", sort_by="Value", descending=bool(i % 2), numeric_sort=True), ctx)
        expected = sorted(
            ((f"{j:04}", str(x)) for j, x in enumerate(values) if x > cutoff),
            key=lambda row: int(row[1]),
            reverse=bool(i % 2),
        )
        return ctx.rows() == expected
    if group == "cleaning":
        ctx = Export(source + f"{i:04},9999\n,\n")
        transform(dict(unique_by=["ID"], drop_empty=True, columns=["Value", "ID"]), ctx)
        return ctx.rows() == [(str(x), f"{j:04}") for j, x in enumerate(values)]
    if group == "comparison":
        other = f"Value,ID\n0,{i:04}\n7,Extra\n"
        ctx = Export(source, other)
        compare(dict(before="old.csv", after="new.csv", keys=["ID"]), ctx)
        return (
            ctx.rows("Added") == [("Extra", "7")]
            and ctx.rows("Changes") == [(f"{i:04}", "Value", str(values[i]), "0")]
            and ctx.rows("Removed") == [(f"{j:04}", str(x)) for j, x in enumerate(values) if j != i]
        )
    if group == "reconciliation":
        invoice = f"VN-{i:04}"
        ctx = Export(
            f"ID,VND\n{invoice},{values[0]}\n{invoice},{values[1]}\nx,100\n",
            f"ID,VND\n{invoice},{values[0]}\nx,{100 + i + 1}\n",
        )
        compare(dict(before="old.csv", after="new.csv", keys=["ID"]), ctx)
        return ctx.rows("Duplicates") == [
            (side, invoice, str(values[j])) for side, j in [("Before", 0), ("Before", 1), ("After", 0)]
        ] and ctx.rows("Changes") == [("x", "VND", "100", str(101 + i))]
    if group == "formats":
        d = datetime.datetime(2024, 2, 1) + datetime.timedelta(days=i)
        ctx = Export(f"Date;EUR\n{d:%d/%m/%Y};1.{values[0]:03},25\n")
        transform(dict(dates=["Date"], date_format="%d/%m/%Y", numbers=["EUR"], decimal_comma=True), ctx)
        return ctx.rows() == [(d, 1000 + values[0] + 0.25)]
    if group == "vietnamese":
        city = ["Hà Nội", "Cần Thơ", "Đà Nẵng", "Huế", "Hải Phòng"][i % 5]
        ctx = Export(f"Mã,Tỉnh\n{i:06},{city}\n000099,Hạ Long\n")
        transform(dict(where="Tỉnh = " + city, columns=["Tỉnh", "Mã"]), ctx)
        return ctx.rows() == [(city, f"{i:06}")]
    if group == "integrity":
        ctx = Export(f'Name,ID\n"=SUM(A{i + 1})",00{i}\n"line\nbreak",000\n')
        transform({}, ctx)
        return ctx.rows() == [(f"=SUM(A{i + 1})", f"00{i}"), ("line\nbreak", "000")]
    if group == "large":
        n = 100_000 if i == 19 else 5000 + i * 500
        ctx = Export("ID,Amount\n" + "".join(f"{j},{n - j}\n" for j in range(n)))
        transform(dict(format="csv"), ctx)
        rows = csv.reader(io.StringIO(ctx.data.decode("utf-8-sig")))
        return (
            next(rows) == ["ID", "Amount"]
            and all(next(rows) == [str(j), str(n - j)] for j in range(n))
            and next(rows, None) is None
        )
    if group == "invalid":
        ctx = Export([f"ID,ID\n{i},2", f"X,Y\n={i}+1,a", f"X,Y\na,{i},b", f",Y\n{i},b"][i % 4])
        try:
            transform(dict(format="csv"), ctx)
        except ValueError:
            return ctx.data is None
        return False
    if group == "permissions":
        owner = f"user{i}"
        allowed = ["compare_tables" if i % 2 else "transform_table"]
        member = {"role": "member", "limits": {"tools": allowed}}
        meta = store.save(owner, "book.csv", source.encode(), kind="upload" if i % 2 else "made")
        return (
            store.get(owner, meta["id"]) is not None
            and not store.get(f"user{i + 1}", meta["id"])
            and [t.name for t in registry.for_user(member)] == allowed
        )
    if group == "merge":
        mode = ["inner", "left", "full", "append"][i % 4]
        split = 1 + i
        sources = [{"file": "old.csv"}, {"file": "new.csv"}]
        first = [(f"{j:04}", str(v)) for j, v in enumerate(values)]
        if mode == "append":
            ctx = Export(source, "Value,ID\n" + "".join(f"{v},{k}\n" for k, v in first[:split]))
            merge(dict(mode=mode, sources=sources), ctx)
            return ctx.rows("Merged") == first + first[:split]
        second = {k: str(int(v) + 1) for k, v in first[split:]}
        second["New"] = "8"
        ctx = Export(source, "ID,Next\n" + "".join(f"{k},{v}\n" for k, v in second.items()))
        merge(dict(mode=mode, keys=["ID"], sources=sources), ctx)
        expected = [(k, v, second.get(k)) for k, v in first if k in second or mode != "inner"]
        if mode == "full":
            expected.append(("New", None, "8"))
        return ctx.rows("Merged") == expected
    if group == "balances":
        delta = i - 15
        limit = i % 7
        new = values[0] + delta
        ctx = Export(source, f"ID,Value\n0000,{new}\n")
        compare(dict(before="old.csv", after="new.csv", keys=["ID"], amounts=["Value"], tolerance=str(limit)), ctx)
        return (
            ctx.rows("Balances") == [("Value", sum(values), new, new - sum(values), limit)]
            and len(ctx.rows("Changes")) == int(abs(delta) > limit)
            and len(ctx.rows("Variances")) == int(delta != 0)
        )
    if group == "pivot":
        n = i + 2
        ctx = Export(
            "Area,Team,Period,Sales\n" + "".join(f"A{j % n},T{j % 3},Q{j % 2},{v}\n" for j, v in enumerate(values))
        )
        pivot(dict(rows=["Area", "Team"], across="Period", function="sum", value="Sales"), ctx)
        rows = ctx.rows("Pivot")
        totals = {r[1]: r[-1] for r in rows if r[0] == "Subtotal"}
        return totals == {f"A{j}": sum(values[j::n]) for j in range(n)} and rows[-1] == (
            "Grand total",
            None,
            None,
            sum(values[::2]),
            sum(values[1::2]),
            sum(values),
        )
    if group == "validation":
        ctx = Export(
            "Mã,Net,Tax,Total\n"
            + "".join(f"{j:04},{v},1,{v + 1 + (j == i)}\n" for j, v in enumerate(values))
            + "0000,,1,3\n"
        )
        validate(dict(keys=["Mã"], total=dict(column="Total", parts=["Net", "Tax"])), ctx)
        return ctx.rows("Issues") == [
            (i + 2, "Total", "Incorrect total", values[i] + 1, str(values[i] + 2)),
            (77, "Net", "Missing", None, None),
            (77, "Mã", "Duplicate of row 2", None, None),
        ]
    if group == "edits":
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(["Mã", "Amount"])
        for j, v in enumerate(values):
            sheet.append([f"{j:04}", v])
        buf = io.BytesIO()
        book.save(buf)
        ctx = Export()
        ctx.files = [SimpleNamespace(name="in.xlsx", read=buf.getvalue)]
        func = ["SUM", "AVERAGE", "MAX", "MIN"][i % 4]
        workbook.run(
            dict(
                file="in.xlsx",
                sheet="Sheet",
                updates=[dict(cell=f"A{i + 2}", type="text", value="=text")],
                formulas=[dict(cell="B77", function=func, range="B2:B76")],
                styles=[dict(range="A1:B1", style="header")],
            ),
            ctx,
        )
        ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
        return (
            ws[f"A{i + 2}"].data_type == "s"
            and ws[f"A{i + 2}"].value == "=text"
            and ws["A1"].font.bold
            and ws["B77"].value == f"={func}(B2:B76)"
            and [c.value for c in ws["B"][1:76]] == values
        )
    if group == "dashboards":
        kind = ["bar", "line", "pie", "scatter", "combo"][i % 5]
        ctx = Export("Code,Value,Cost\n" + "".join(f"{j},{v},{j + 1}\n" for j, v in enumerate(values)))
        dashboard.dashboard(
            dict(category="Code", chart=kind, values=["Value", "Cost"] if kind == "combo" else ["Value"]), ctx
        )
        wb = openpyxl.load_workbook(io.BytesIO(ctx.data))
        plot = wb.active._charts[0]
        return (
            wb.active["A5"].value == sum(values)
            and [row[1] for row in ctx.rows("Summary")] == values
            and len(plot._charts) == (2 if kind == "combo" else 1)
        )
    if group == "finance":
        rev, cost, budget, received, paid = values[:5]
        ctx = Export(f"Month,R,C,B,I,O\nJan,{rev},{cost},{budget},{received},{paid}\nFeb,{2 * rev},0,0,0,0\n")
        dashboard.dashboard(
            dict(category="Month", finance=dict(revenue="R", cost="C", budget="B", cash_in="I", cash_out="O")), ctx
        )
        jan, feb = ctx.rows("Summary")
        return (
            jan[6] == rev - cost
            and abs(jan[7] - (rev - cost) / rev) < 1e-12
            and jan[8] is None
            and jan[9] == rev - budget
            and jan[10] == received - paid
            and feb[8] == 1
        )
    if group == "templates":
        kind = ["invoice", "inventory", "attendance", "expenses"][i // 2]
        ctx = Export()
        dashboard.template(dict(kind=kind, language="vi" if i % 2 else "en"), ctx)
        ws = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
        return (
            ws.freeze_panes == "A6"
            and ws["A5"].value == dashboard.TEMPLATES[kind][i % 2][0]
            and (
                ws["F55"].value == '=IF(COUNT(C55:E55)=3,C55+D55-E55,"")'
                if kind == "inventory"
                else ws["D56"].value == "=SUM(D6:D55)"
            )
        )
    return workbook_cases.check(group,i,rng)


def probes(client, registry):
    specs = [registry.tools[k].spec() for k in ("transform_table", "compare_tables", "analyze_table", "make_file")]
    expanded = specs + [registry.tools[k].spec() for k in ("merge_tables", "pivot_table", "validate_table")]
    editors = expanded + [registry.tools["edit_workbook"].spec()]
    business = editors + [registry.tools[k].spec() for k in ("excel_dashboard", "excel_template")]
    for i in range(88):
        vi, diff = i % 2, (i // 2) % 2
        expected = "compare_tables" if diff else "transform_table"
        if i >= 72:
            if i % 4 < 2:
                expected = "excel_dashboard"
                q = (
                    f"Tạo biểu đồ doanh thu theo tháng từ A{i}.csv."
                    if vi
                    else f"Create an Excel sales dashboard by month from A{i}.csv."
                )
            else:
                expected = "excel_template"
                q = (
                    "Tạo mẫu Excel " + ["hóa đơn", "tồn kho", "chấm công", "chi phí"][(i - 72) // 4]
                    if vi
                    else "Create a blank Excel template for "
                    + ["invoices", "inventory", "attendance", "expenses"][(i - 72) // 4]
                )
        elif i >= 64:
            expected = "edit_workbook"
            q = (
                f"Thêm công thức SUM vào ô B{i} của Sheet1 trong Sales.xlsx."
                if vi
                else f"Format B2:B{i} as currency on Sheet1 in Sales.xlsx and save a copy."
            )
        elif i >= 40:
            tasks = [
                (
                    "merge_tables",
                    f"Append A{i}.csv and B{i}.csv into one Excel file.",
                    f"Gộp các dòng A{i}.csv và B{i}.csv vào một tệp Excel.",
                ),
                (
                    "pivot_table",
                    f"Export a sales pivot by city and month from A{i}.csv with subtotals.",
                    f"Xuất bảng chéo doanh thu theo thành phố và tháng từ A{i}.csv kèm tổng phụ.",
                ),
                (
                    "validate_table",
                    f"Report duplicate IDs and missing values in A{i}.csv.",
                    f"Báo cáo ID trùng và dữ liệu thiếu trong A{i}.csv.",
                ),
                (
                    "compare_tables",
                    f"Reconcile A{i}.csv and B{i}.csv by ID with Amount tolerance 0.01.",
                    f"Đối chiếu A{i}.csv và B{i}.csv theo ID với sai số Amount là 0.01.",
                ),
            ]
            expected, en, vn = tasks[((i - 40) // 2) % 4]
            q = vn if vi else en
        elif diff:
            q = (
                f"Đối chiếu A{i}.csv và B{i}.csv theo mã ID, xuất Excel."
                if vi
                else f"Reconcile A{i}.csv against B{i}.csv using ID and export the differences to Excel."
            )
        else:
            q = (
                f"Lọc A{i}.csv theo Amount > {i + 1} và xuất Excel."
                if vi
                else f"Export all rows with Amount > {i + 1} from A{i}.csv to Excel."
            )
        response = client.post(
            "/v1/chat/completions",
            json=dict(
                messages=[dict(role="user", content=q)],
                tools=specs if i < 40 else expanded if i < 64 else editors if i < 72 else business,
                temperature=0,
                max_tokens=160,
                chat_template_kwargs={"enable_thinking": False},
            ),
        )
        if response.status_code == 502 and response.json().get("error", {}).get("type") == "invalid_tool_call":
            yield dict(question=q, expected=expected, called=[], selected=False, rejected=True)
            continue
        response.raise_for_status()
        calls = response.json()["choices"][0]["message"].get("tool_calls") or []
        names = [call["function"]["name"] for call in calls]
        yield dict(question=q, expected=expected, called=names, selected=names == [expected])


def run(seed, port=None):
    start = time.monotonic()
    counts = Counter()
    errors = []
    registry = ToolRegistry(None, None)
    for tool in ("transform_table", "compare_tables"):
        registry.set_enabled(tool, True)
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as folder:
        store = FileStore(folder)
        for group, count in COUNTS.items():
            for i in range(count):
                try:
                    if evaluate(group, i, rng, store, registry):
                        counts[group] += 1
                    else:
                        errors.append([group, i, "mismatch"])
                except Exception as exc:
                    errors.append([group, i, str(exc)])
    report = dict(
        seed=seed,
        expected=COUNTS,
        passed=dict(counts),
        errors=errors,
        seconds=round(time.monotonic() - start, 3),
        model=None,
        probes=[],
    )
    if port:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=180, trust_env=False) as client:
            report["model"] = client.get("/health").raise_for_status().json()["model"]
            if report["model"] == "echo":
                raise ValueError("Use a real instruction model")
            report["probes"] = list(probes(client, registry))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=816)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    result = run(args.seed, args.port)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Deterministic:", sum(result["passed"].values()), "/", sum(COUNTS.values()))
    if args.port:
        print("Model selection:", sum(p["selected"] for p in result["probes"]), "/", len(result["probes"]))
    else:
        print("Model selection not run (requires --port)")
    raise SystemExit(bool(result["errors"]))
