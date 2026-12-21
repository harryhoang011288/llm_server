"""Generated workbook regression cases with independent expected records."""

import io
import zipfile
from types import SimpleNamespace
import openpyxl

from office_tools import analyze_table, inspection

COUNTS = dict(
    structure=50,
    formula_cache=80,
    regions=60,
    editing=100,
    formatting=60,
    audit=80,
    statistics=80,
    joins=60,
    vn_business=50,
    vn_locale=30,
    charts=60,
    malformed=40,
)


class Upload:
    def __init__(self, data):
        self.files = [SimpleNamespace(name="test.xlsx", read=lambda: data)]
        self.data = None

    def save_file(self, name, data, mime, *, preserve_existing):
        if not preserve_existing:
            raise AssertionError("No quota protection")
        self.data = data
        return dict(name=name)


def binary(book):
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def modify(data, path, replace):
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            raw = src.read(name)
            dst.writestr(name, replace(raw) if name == path else raw)
    return buf.getvalue()


def check(group, i, rng):
    book = openpyxl.Workbook()
    ws = book.active
    n = rng.randint(2, 99)
    if group == "structure":
        ws.title = f"Tháng {i}"
        ws.merge_cells("B1:D1")
        ws["B1"] = "Report"
        ws.row_dimensions[i + 3].hidden = True
        ws.column_dimensions["D"].hidden = True
        ws.cell(i + 3, 2, n)
        book.create_sheet("Settings").sheet_state = "hidden"
        a, b = inspection.inspect(binary(book))["sheets"]
        return (
            a["sheet"] == ws.title
            and a["merges"] == ["B1:D1"]
            and a["hidden_rows"] == [str(i + 3)]
            and a["hidden_columns"] == [["4", "4"]]
            and b["visibility"] == "hidden"
        )
    if group == "formula_cache":
        ws.append(["ID", "Amount"])
        ws.append(["001", n])
        ws.append(["002", f"={i}+1"])
        raw = binary(book)
        if i % 2:
            raw = modify(raw, "xl/worksheets/sheet1.xml", lambda s: s.replace(b"<v></v>", f"<v>{i + 1}</v>".encode()))
        out = analyze_table.run(dict(operation="total", column="Amount"), Upload(raw))
        return (
            ("stale" in out and f"**{n + i + 1}**" in out)
            if i % 2
            else ("INCOMPLETE" in out and "B3" in out and "**" not in out)
        )
    if group == "regions":
        ws.append(["Title"])
        start = i + 3
        for j, v in enumerate(["ID", "Amount"], 2):
            ws.cell(start, j, v)
            ws.cell(start + 1, j, "001" if j == 2 else n)
        ws.cell(start + 3, 2, "Total")
        ws.cell(start + 3, 3, n)
        raw = binary(book)
        area = f"B{start}:C{start + 1}"
        out = analyze_table.run(dict(operation="total", column="Amount", range=area), Upload(raw))
        return area in inspection.inspect(raw)["sheets"][0]["regions"] and f"**{n}**" in out
    if group in ("editing", "formatting"):
        from office_tools import preserve
        from openpyxl.styles import PatternFill

        ws["A1"] = n
        ws["B1"] = "=$A1*2"
        ws["A1"].fill = PatternFill("solid", fgColor=f"FF{i:06X}")
        ws.merge_cells("C1:E1")
        ws.freeze_panes = "A2"
        ws.column_dimensions["A"].width = 20 + i
        ws.row_dimensions[1].height = 25 + i
        ws.print_title_rows = "1:1"
        ws["D2"] = "unchanged"
        target = str(i + 3)
        src = binary(book)
        ctx = Upload(src)
        fmt = group == "formatting"
        preserve.run(
            dict(
                file="test.xlsx",
                sheet="Sheet",
                save=True,
                changes=[
                    dict(kind="style", source="A1", range="A" + target)
                    if fmt
                    else dict(kind="number", value=str(n + i), range="A" + target),
                    dict(kind="fill", source="B1", range="B" + target),
                ],
            ),
            ctx,
        )
        result = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
        if fmt:
            return (
                result["A" + target].fill.fgColor.rgb == f"FF{i:06X}"
                and result.freeze_panes == "A2"
                and result.column_dimensions["A"].width == 20 + i
                and result.row_dimensions[1].height == 25 + i
                and str(result.merged_cells) == "C1:E1"
                and result.print_title_rows == ws.print_title_rows
            )
        return (
            result["A" + target].value == n + i
            and result["B" + target].value == "=$A" + target + "*2"
            and result["B1"].value == "=$A1*2"
            and result["D2"].value == "unchanged"
        )
    if group == "audit":
        from office_tools import audit

        ws["A1"] = n
        ws["B1"] = f"=A1*{i + 1}"
        ws["B3"] = f"=A3*{i + 1}"
        ws["A3"] = n + i
        if i % 4 == 0:
            ws["B2"] = n
        if i % 4 == 1:
            ws["B2"] = "=A2+1"
        if i % 4 == 2:
            ws["C2"] = "=D2"
            ws["D2"] = "=C2"
        out = audit.review(binary(book), "Sheet")
        expected = [
            "possible hardcoded override",
            "inconsistent formula",
            "circular reference",
            "possible missing formula",
        ][i % 4]
        return any(v[1] == expected for v in out["findings"]) and out["details"][0]["decimal_check"] == str(n * (i + 1))
    if group in ("statistics", "joins", "vn_business"):
        from office_tools import insights
        import json

        ws.append(["ID", "Doanh thu", "Chi phí"])
        vn = group == "vn_business"
        for j in range(5):
            ws.append([str(j % 2).zfill(3), str(n + j) + ",50" if vn else n + j, j])
        args = dict(file="test.xlsx", sheet="Sheet", column="Doanh thu", operation="profile", decimal_comma=vn)
        if group == "joins":
            ref = book.create_sheet("Tên")
            ref.append(["ID", "Vùng"])
            ref.append(["000", "Bắc"])
            ref.append(["001", "Nam"])
            args.update(operation="margin", group="Lookup.Vùng", key="ID", lookup_sheet="Tên", compare="Chi phí")
        elif group == "statistics" and i % 2:
            args.update(operation="correlation", compare="Chi phí")
        out = json.loads(insights.run(args, Upload(binary(book))))
        if group == "joins":
            return out["preview"][0][:2] == ["Bắc", 3] and int(out["preview"][0][4]) == 3 * n
        metrics = dict(out["preview"])
        return (
            float(metrics["Pearson r"]) == 1
            if "Pearson r" in metrics
            else float(metrics["Median"]) == n + 2 + 0.5 * vn and float(metrics["Q3 inclusive"]) == n + 3 + 0.5 * vn
        )
    if group == "vn_locale":
        from office_tools import insights
        import json

        ws.append(["Tên", "Giá", "Ngày"])
        ws.append(["Cà phê", f"{n}.000,25", f"2025-{1 + i % 12:02d}-10"])
        ws.append(["Trà", "15,50", "2025-01-01"])
        args = dict(
            file="test.xlsx",
            sheet="Sheet",
            operation="trend",
            column="Giá",
            date="Ngày",
            where="Tên = Cà phê",
            decimal_comma=i % 2 == 0,
        )
        try:
            report = json.loads(insights.run(args, Upload(binary(book))))
        except ValueError as e:
            return i % 2 == 1 and "numeric input" in str(e)
        return i % 2 == 0 and report["preview"][0][:3] == [f"2025-{1 + i % 12:02d}", 1, str(n * 1000) + ".25"]
    if group == "charts":
        from office_tools import charts
        import json

        ws.title = "Bán hàng"
        ws.append(["Day", "Amount", "Size"])
        ws.append([1, n, 2])
        ws.append([2, n + i, 3])
        kind = charts.KINDS[i % len(charts.KINDS)]
        area = "A1:C3" if kind == "bubble" else "A1:B3"
        ctx = Upload(binary(book))
        title = "Report " + str(i)
        out = json.loads(
            charts.run(
                dict(
                    file="test.xlsx",
                    sheet=ws.title,
                    range=area,
                    title=title,
                    action="add",
                    kind=kind,
                    anchor="E" + str(i + 1),
                    save=True,
                ),
                ctx,
            )
        )
        result = openpyxl.load_workbook(io.BytesIO(ctx.data)).active
        return (
            len(result._charts) == 1
            and result._charts[0].anchor._from.row == i
            and title in out["chart"]["titles"]
            and result["B3"].value == n + i
            and any("$B$2:$B$3" in s for s in out["chart"]["sources"])
        )
    if group == "malformed":
        from office_tools import charts

        ws.append(["X", "Y"])
        ws.append([1, n])
        ctx = Upload(binary(book))
        args = dict(file="test.xlsx", sheet="Sheet", range="A1:B2", action="add", kind="area", anchor="D1", save=True)
        if i % 4 == 0:
            args["range"] = "A1:B" + str(i + 5)
        elif i % 4 == 1:
            args["color"] = str(i) + "bad!"
        elif i % 4 == 2:
            args["anchor"] = f"A{i + 1}:B{i + 2}"
        else:
            ctx = Upload(modify(binary(book), "xl/worksheets/sheet1.xml", lambda s: b"<!DOCTYPE sheet>" + s))
        try:
            charts.run(args, ctx)
        except ValueError:
            return ctx.data is None
        return False
    raise ValueError(group)
