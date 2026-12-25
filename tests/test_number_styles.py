"""25.000 is 25 thousand in Vietnam and 25 in English. No tool may turn one into the other without saying so."""
from io import BytesIO
from types import SimpleNamespace

from conftest import FAKE_ENGINE
import pytest
from openpyxl import Workbook, load_workbook

from llmserver.builtin_tools import calculate
from llmserver.office_inputs import preview_headers
from llmserver.office_mcp import artifact_reply, execute, operations
from llmserver.office_verify import Pending
from llmserver.tool_files import FileStore
from office_tools import _numbers, analyze_table, make_file, spreadsheets, workbook
from office_tools._mcp_files import Store
from office_tools._mcp_finance import amount
from test_office_chat import CHAT
from test_office_mcp import upload
from workflow_examples import pdf

BIG, SMALL = "1,000 times too big", "1,000 times too small"


class Context:
    def __init__(self, **files):
        self.files = [SimpleNamespace(name=k, read=lambda v=v: v) for k, v in files.items()]
        self.user_text, self.data = "", None

    def save_file(self, name, data, mime, **options):
        self.data = data
        return {"name": name}


class Files(dict):
    """The files of one account, for the Office steps."""

    def get(self, fid):
        return {"id": fid, "name": fid, "size": len(self[fid])}

    def read(self, fid, extensions):
        assert fid.rsplit(".", 1)[-1] in extensions
        return self[fid]


def step(files, name, raw=False, **params):
    """(result, saved rows) of an Office step, with its own check of the saved file."""
    pending = Pending(files)
    result = operations()[name].func(params, pending)
    _, ext, data = pending.output
    return result, [list(r) for r in load_workbook(BytesIO(data)).active.values] if ext == "xlsx" and not raw else data


def tsv(header, *rows):
    return "\n".join("\t".join(row) for row in (header, *rows)).encode()


@pytest.mark.parametrize("header,texts,numbers,note", [
    # đồng has no smaller unit
    ("Amount", ["25.000 ₫", "18.500 ₫"], [25000, 18500], ""),
    ("Amount", ["25.000đ", "₫18.500", "-5.000 đ", "(7.500 ₫)"], [25000, 18500, -5000, -7500], ""),
    ("Amount", ["25.000 VND", "18.500\u00a0VNĐ", "5.000 đồng", "VND 7.500"], [25000, 18500, 5000, 7500], ""),
    ("Amount", ["25,000 ₫", "18.500 ₫"], [25000, 18500], ""),
    ("Price (VND)", ["25.435", "18.120"], [25435, 18120], ""),
    # the column itself shows what its dots mark
    ("Amount", ["25.000", "1.200.000"], [25000, 1200000], ""),
    ("Amount", ["25.435", "12,5"], [25435, 12.5], ""),
    ("Weight", ["0.125", "12.345"], [0.125, 12.345], ""),
    ("Weight", ["12.5", "25.000"], [12.5, 25], ""),
    ("Rate", ["12.345%", "25.000%"], [0.12345, 0.25], ""),
    ("Total", ["1,234.50", "12.345"], [1234.5, 12.345], ""),
    # nothing shows it for sure: Vietnamese text and round amounts settle it together, one alone is a guess
    ("Giá", ["25.000", "18.500"], [25000, 18500], ""),
    ("Giá", ["25.435", "18.120"], [25435, 18120], BIG),
    ("Amount", ["25.000", "18.500"], [25000, 18500], BIG),
    ("Doanh thu (tỷ đồng)", ["1.250", "12.345"], [1250, 12345], BIG),
    ("Seconds", ["58.123", "59.456"], [58.123, 59.456], SMALL),
])
def test_dots(header, texts, numbers, note):
    data = tsv(["Name", header], *([f"n{i}", text] for i, text in enumerate(texts)))
    table = analyze_table.load_table(Context(**{"a.tsv": data}))
    assert [row[1] for row in table.rows] == pytest.approx(numbers)
    out = analyze_table.run({"operation": "total", "column": header}, Context(**{"a.tsv": data}))
    assert analyze_table._fmt(sum(numbers)) in out
    assert [t for t in (BIG, SMALL) if t in out] == ([note] if note else [])


def test_the_rest_of_the_table_shows_the_style():
    english = [["10.000", "1,234.50"], ["20.000", "2,500.00"]]
    dots = _numbers.Dots(["Quantity", "Amount"], english)
    assert dots.column(0)[0] is False and SMALL in dots.column(0)[1] and dots.column(1) == (False, "")
    german = [["1.234", "12,5"], ["2.345", "3,2"]]
    assert _numbers.Dots(["Preis", "Menge"], german).column(0)[0] is True
    # decimals in a file separated by semicolons
    out = analyze_table.run({"operation": "total", "column": "Kg"}, Context(**{"a.csv": b"Item;Kg\nA;0.500\nB;1.250\n"}))
    assert "**1.75**" in out and "times too" not in out


def test_filter_numbers_are_read_like_the_column():
    table = Context(**{"a.tsv": tsv(["Shop", "Amount"], ["A", "25.000"], ["B", "1.200.000"], ["C", "99.000"])})
    book = Workbook()
    for row in (["Shop", "Amount"], ["A", 25000], ["B", 1200000], ["C", 99000]):
        book.active.append(row)
    raw = BytesIO()
    book.save(raw)
    for ctx in (table, Context(**{"a.xlsx": raw.getvalue()})):
        for limit in ("100.000", "100.000 ₫", "100,000", "100000", "99999,5"):
            out = analyze_table.run({"operation": "total", "function": "count", "where": f"Amount > {limit}"}, ctx)
            assert "**1**" in out, limit
    assert BIG in analyze_table.run({"operation": "rows", "where": "Amount > 100.000"}, ctx)  # plain numbers don't show it
    rates = Context(**{"r.csv": b"Pair,Rate\nA,1.0850\nB,1.2500\n"})
    assert "**1**" in analyze_table.run({"operation": "total", "function": "count", "where": "Rate > 1.125"}, rates)


def test_made_workbook_holds_the_amounts():
    def made(content):
        ctx = Context()
        text = make_file.run({"format": "xlsx", "title": "T", "content": content, "totals": True}, ctx)
        return text, load_workbook(BytesIO(ctx.data)).active

    text, ws = made("| Món | Giá (₫) |\n|---|---|\n| Cà phê | 25.000 |\n| Bánh mì | 18.500 |\n| Tiệc | 1.500.000 |")
    assert [c.value for c in ws["B"][1:]] == [25000, 18500, 1500000, "=SUM(B2:B4)"] and "times too" not in text
    assert ws["B2"].number_format == "#,##0"
    text, ws = made("| Item | Price |\n|---|---|\n| Tea | 25.000 đ |\n| Bread | 18.500 VND |\n| Rice | 1.234,50 ₫ |")
    assert [ws["B2"].value, ws["B3"].value] == [25000, 18500]
    text, ws = made("| Item | Price |\n|---|---|\n| Tea | 25.000 |\n| Bread | 18.500 |")
    assert [ws["B2"].value, ws["B3"].value] == [25000, 18500] and BIG in text
    text, ws = made("| Run | Seconds | Share |\n|---|---|---|\n| 1 | 58.123 | 0.125 |\n| 2 | 59.456 | 12.5% |")
    assert [ws["B2"].value, ws["C2"].value, ws["C3"].value] == [58.123, 0.125, 0.125] and "times too" not in text


@pytest.mark.parametrize("texts", [["192.168.100.200", "10.0.0.5"], ["090.123.456", "091.234.567"], ["001.203.004.567"]])
def test_addresses_and_ids_stay_text(texts):
    """An IP address, a phone number and an ID can have three digits after each dot too."""
    data = tsv(["Name", "Value"], *([f"n{i}", text] for i, text in enumerate(texts)))
    assert [row[1] for row in analyze_table.load_table(Context(**{"a.tsv": data})).rows] == texts
    ctx = Context()
    make_file.run({"format": "xlsx", "title": "T", "content": "| Name | Value |\n|---|---|\n" +
                   "\n".join(f"| n{i} | {text} |" for i, text in enumerate(texts))}, ctx)
    assert [c.value for c in load_workbook(BytesIO(ctx.data)).active["B"][1:]] == texts


def test_office_steps_add_up_amounts():
    sales = tsv(["Khu vực", "Doanh thu"], ["Bắc", "25.000 ₫"], ["Nam", "1.200.000 ₫"], ["Bắc", "18.500 ₫"])
    files = Files({"sales.tsv": sales, "plain.tsv": tsv(["Region", "Amount"], ["N", "25.000"], ["S", "120.000"], ["N", "18.500"])})
    result, saved = step(files, "data_aggregate", file_id="sales.tsv", group_by="Khu vực", column="Doanh thu")
    assert result["rows"] == [["Nam", 1200000], ["Bắc", 43500]] == saved[1:] and "note" not in result
    result, saved = step(files, "data_aggregate", file_id="plain.tsv", group_by="Region", column="Amount",
                         filter={"column": "Amount", "operator": "lt", "value": "100.000"})
    assert result["rows"] == [["N", 43500]] and result["note"].count(BIG) == 1
    result, saved = step(files, "data_filter", file_id="sales.tsv", column="Doanh thu", operation="gt", value="20.000",
                         sort_by="Doanh thu", sort="desc")
    assert [r[1] for r in saved[1:]] == ["1.200.000 ₫", "25.000 ₫"]  # the cells stay as they were
    result, _ = step(files, "chart_create", file_id="plain.tsv", title="Sales")
    assert BIG in result["note"]
    profile = operations()["data_profile"].func({"file_id": "sales.tsv"}, Pending(files))
    assert [c["numeric"] for c in profile["columns"]] == [0, 3]


def test_table_answers_read_amounts():
    """Answers without a file: "What is the total of Price?" said 120 for 45.000, 50.000 and 25.000."""
    rows = [["A", "North", "45.000", "45.000 ₫"], ["B", "South", "50.000", "50.000 ₫"], ["C", "North", "25.000", "1.250.000 ₫"]]
    files = Files({"items.tsv": tsv(["Item", "Region", "Price", "Fee"], *rows)})

    def ask(kind, column, **options):
        return operations()["data_analyze"].func(dict(file_id="items.tsv", analysis=dict(kind=kind, column=column, **options)),
                                                 Pending(files))

    total = ask("sum", "Price")
    assert total["value"] == 120000 and "note" not in total  # the ₫ column shows how this table writes numbers
    assert ask("sum", "Fee")["value"] == 1345000 and ask("max", "Fee")["value"] == 1250000
    assert ask("sum", "Price", group_by=["Region"])["rows"] == [["North", 70000], ["South", 50000]]
    assert ask("profile", "Price")["rows"] == [["Price", 0, 3, 3, 25000, 50000, 40000, 45000]]
    assert ask("percentage", "Price", total_column="Fee")["value"] == pytest.approx(100 * 120000 / 1345000)
    for limit in ("30.000", "30000", "30.000 ₫"):
        found = ask("count", "Item", filters=[dict(column="Price", operator="gt", value=limit, type="number")])
        assert found["value"] == 2, limit
    files["items.tsv"] = tsv(["Item", "Price"], ["A", "25.000"], ["B", "18.500"])
    unclear = ask("sum", "Price")
    assert unclear["value"] == 43500 and BIG in unclear["note"]
    files["items.tsv"] = tsv(["Item", "Seconds"], ["A", "58.123"], ["B", "59.456"])
    assert ask("sum", "Seconds")["value"] == pytest.approx(117.579) and SMALL in ask("sum", "Seconds")["note"]
    assert ask("sum", "Seconds", locale="vi")["value"] == 117579 and "note" not in ask("sum", "Seconds", locale="en")
    assert "note" not in ask("count", "Seconds")


def test_table_exports_read_amounts():
    files = Files({"items.tsv": tsv(["Item", "Region", "Price"], ["A", "N", "45.000"], ["B", "S", "1.250.000"], ["C", "N", "9.500"]),
                   "payments.tsv": tsv(["Item", "Paid"], ["A", "45,000 ₫"], ["B", "1.250.000"], ["C", "9.000"])})
    _, saved = step(files, "data_filter", file_id="items.tsv", query=dict(kind="aggregate", group_by=["Region"], column="Price"))
    assert saved[1:] == [["N", 54500], ["S", 1250000]]
    _, saved = step(files, "data_filter", file_id="items.tsv", query=dict(kind="filter", sort_by="Price", sort="desc"))
    assert [r[2] for r in saved[1:]] == ["1.250.000", "45.000", "9.500"]  # sorted as numbers, saved as they were
    _, saved = step(files, "data_filter", file_id="items.tsv", other_file_id="payments.tsv",
                    query=dict(kind="reconcile", key="Item", column="Price", other_column="Paid"))
    assert [r[1:] for r in saved[1:]] == [["Matched", 45000, 45000, 0], ["Matched", 1250000, 1250000, 0],
                                          ["Mismatch", 9500, 9000, 500]]


def xlsx(*rows):
    book, raw = Workbook(), BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(raw)
    return raw.getvalue()


def test_projections_read_amounts():
    """"If Price rose 10%, what would the total be?" and saving that answer to a file."""
    files = Files({"items.tsv": tsv(["Item", "Price", "Cost"], ["A", "45.000", "30.000 ₫"], ["B", "50.000", "9.500 ₫"]),
                   "range.xlsx": xlsx(["45.000", "12.5"], ["50.000", "7.25"])})

    def ask(name, **options):
        return operations()["data_analyze"].func(dict(file_id=name, analysis=dict(kind="scenario", percent=10, **options)),
                                                 Pending(files))

    result = ask("items.tsv", column="Price", cost_column="Cost")
    assert (result["current_total"], result["projected_total"]) == (55500, 65000) and BIG in result["note"]
    result = ask("range.xlsx", range="A1:B2")
    assert result["current_total"] == 95019.75 and result["projected_total"] == 104521.725 and BIG in result["note"]
    assert result["rows"][:2] == [["A1", 45000, 49500], ["B1", 12.5, 13.75]]
    for analysis, value in ((dict(kind="scenario", percent=10, range="A1:A2"), 104500),
                            (dict(kind="range", range="A1:A2", statistics=["sum"]), 95000)):
        result, saved = step(files, "data_filter", file_id="range.xlsx", query=dict(kind="result", analysis=analysis))
        assert value in saved[1] and BIG in result["note"] and ".." not in result["note"]


def test_cell_ranges_read_amounts():
    files = Files({"range.xlsx": xlsx(["45.000", 1.5, "12.5"], ["50.000", 2.5, "7.25"])})

    def ask(area, *statistics):
        return operations()["data_analyze"].func(dict(file_id="range.xlsx", analysis=dict(
            kind="range", range=area, statistics=list(statistics))), Pending(files))

    result = ask("A1:A2", "sum", "max", "distinct", "unique")
    assert result["statistics"] == dict(sum=95000, max=50000, distinct=2, unique=[["45.000"], ["50.000"]])
    assert BIG in result["note"]
    assert ask("A1:C2", "sum")["statistics"]["sum"] == 95023.75  # each column has its own style
    assert "note" not in ask("B1:C2", "sum")


@pytest.mark.parametrize("prompt", ["What is the total of Price?", "Tổng của cột Price là bao nhiêu?"])
def test_chat_answers_with_the_amounts(make_server, prompt):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    ids = [upload(s, "prices.csv", data) for data in (b"Item,Price\nA,45.000\nB,50.000\nC,25.000\n",
                                                      b"Item,Price\nA,45.000\nB,1.250.000\n")]
    text, _ = s.stream(prompt, office_file_ids=ids[:1], **CHAT)
    assert text.startswith("Total (Price): **120,000**") and '"45.000" in Price was read as 45,000.' in text and "times too big." in text
    text, _ = s.stream(prompt, office_file_ids=ids[1:], **CHAT)
    assert text == "Total (Price): **1,295,000**"


def test_management_report_adds_up_amounts():
    from docx import Document
    files = Files({"sales.tsv": tsv(["Region", "Amount"], ["N", "25.000"], ["S", "18.500"])})
    _, raw = step(files, "executive_report", file_ids=["sales.tsv"])
    text = "\n".join(p.text for p in Document(BytesIO(raw)).paragraphs)
    assert "Amount total — 43,500" in text and BIG in text


def test_invoices_and_payments_in_dong():
    assert amount("25.000", "VND") == amount("25,000 ₫") == amount("25.000", "USD", thousands=True) == 25000
    assert amount("25.000", "USD") is None and amount("25.00", "USD") == amount(25.0) == 25
    assert amount(25.125, "VND") == amount("25.125", "KWD", thousands=False)  # a real number, not text
    bills = Files({f"bill-{n}.pdf": pdf([f"Invoice: {n}", "Vendor: An", "Date: 2026-01-05", f"Total: {total}"])
                   for n, total in (("A1", "250.000 VND"), ("A2", "VND 1,500,000"), ("A3", "18.500"))})
    result, saved = step(bills, "invoice_extract", file_ids=list(bills))
    assert [r[3:5] for r in saved[1:]] == [["250000", "VND"], ["1500000", "VND"], ["18.500", None]]
    assert [r[6] for r in saved[1:]] == [None, None, "Check Total, Check Currency"]
    tables = Files({"bills.csv": b"Invoice,Total\nA1,25.000\nA2,1.200.000\nA3,18.500\n",
                    "payments.csv": "Invoice,Amount\nA1,25000\nA2,\"1.200.000 ₫\"\nA3,18000\n".encode()})
    result, saved = step(tables, "expense_reconcile", expense_file_id="bills.csv", payment_file_id="payments.csv")
    assert [r[5:] for r in saved[1:]] == [["Matched", "0"], ["Matched", "0"], ["Amount mismatch", "-500"]]


@pytest.mark.parametrize("sign", ";\t|")
def test_office_steps_split_a_csv_file_at_its_own_sign(sign, tmp_path):
    """Excel writes ";" between the cells of a CSV file where numbers have a decimal comma."""
    def table(*rows):
        return "\n".join(sign.join(r) for r in rows).encode()

    files = Files({"weights.csv": table(["Vùng", "Kg"], ["Bắc", "1.234,5"], ["Nam", "0,25"], ["Bắc", "2"]),
                   "exact.csv": table(["Region", "Kg"], ["N", "18.550"], ["S", "25.125"])})
    _, saved = step(files, "data_aggregate", file_id="weights.csv", group_by="Vùng", column="Kg", operation="sum")
    assert saved[1:3] == [["Bắc", 1236.5], ["Nam", 0.25]]
    store = Store(FileStore(str(tmp_path)), "owner")
    store.cache_tables = True
    fid = store.files.save("owner", "exact.csv", files["exact.csv"], kind="upload")["id"]
    for _ in range(2):  # the second time from memory
        result = execute(operations()["data_analyze"], dict(file_id=fid, analysis=dict(kind="sum", column="Kg")), store)
        assert ("43675" in str(result)) == (sign == ";"), result  # only that sign shows what a dot means
    assert preview_headers(dict(name="weights.csv", preview=files["weights.csv"].decode() + "\nTâ"), "") == ["Vùng", "Kg"]


@pytest.mark.parametrize("amounts", [("25.000 ₫", "-1.200.000 ₫"), ("1.234,50", "0,25"), ("45.000", "18.500"), (25000.5, -3)])
def test_a_chart_of_amounts_passes_its_own_check(amounts):
    step(Files({"prices.xlsx": xlsx(["Item", "Price"], *zip("AB", amounts))}), "chart_create", file_id="prices.xlsx", title="Prices")


@pytest.mark.parametrize("report,amounts,wrong", [
    ("Bắc: 25.000 ₫\nNam: 1.200.000 ₫", ("25.000 ₫", "1.200.000 ₫"), []),
    ("Bắc: 25.000 ₫\nNam: 1.200.000 ₫", (25000, 1200000), []),
    ("Bắc: 25.000 ₫\nNam: 1.200.000 ₫", (25000, 1300000), ["Nam"]),
    ("Bắc: -1.234,50\nNam: 0,25", ("-1.234,50", "0,25"), []),
    ("Bắc: 1,234.50\nNam: 25.000", (1234.5, 25), []),
    ("Bắc: 1,234.50\nNam: 25.000", (1234.5, 26), ["Nam"]),
])
def test_figures_of_a_report_are_read_as_written(report, amounts, wrong):
    files = Files({"Report.txt": report.encode(), "Totals.xlsx": xlsx(["Region", "Total"], *zip(("Bắc", "Nam"), amounts))})
    result = operations()["office_check_numbers"].func(dict(file_id="Report.txt", data_file_id="Totals.xlsx"), files)
    assert [c["label"] for c in result["checks"] if not c["match"]] == wrong
    assert (result["checked"], result["mismatches"]) == (2, len(wrong))


def test_a_comma_file_stays_one():
    for text in ("A;B,C\n1;2,3\n", "Name,Tags\nAn,x;y\nBo,x;y;z\n", "A,B\n1,\"x\r;y\"\n", "Name\nAn;Bo\n", "A,B\n1,2,3\n4;5\n", ""):
        assert _numbers.separator(text) == ",", text


def test_note_reaches_the_user():
    data = {"file_id": "abcdefgh1", "url": "/api/files/abcdefgh1", "kind": "made", "columns": ["A", "B"], "rows": [["N", 1]],
            "note": "\"25.000\" in <b>B</b>\n# x was read as 25,000."}
    lines = artifact_reply("query_data", data).splitlines()
    assert '    "25.000" in <b>B</b> # x was read as 25,000.' in lines  # indented: shown as plain text


def test_table_tools_ask_for_the_decimal_sign():
    ctx = Context(**{"a.csv": b"City,Shop,Amount\nHue,A,25.000\nHanoi,B,18.500\n"})
    calls = [(spreadsheets.transform, dict(group_by=["City"], sum=["Amount"])),
             (spreadsheets.transform, dict(where="Amount > 20.000"))]
    from office_tools import dashboard, insights, reports
    calls += [(reports.pivot, dict(rows=["City"], across="Shop", function="sum", value="Amount")),
              (reports.validate, dict(numbers=["Amount"])),
              (dashboard.dashboard, dict(category="City", values=["Amount"], title="T")),
              (insights.run, dict(file="a.csv", operation="profile", column="Amount"))]
    for tool, args in calls:
        with pytest.raises(ValueError, match="decimal_comma to true if it means"):
            tool(args, ctx)
    spreadsheets.transform(dict(numbers=["Amount"], decimal_comma=True), ctx)
    assert [c.value for c in load_workbook(BytesIO(ctx.data)).active["C"]] == ["Amount", 25000, 18500]
    spreadsheets.transform(dict(numbers=["Amount"], decimal_comma=False), ctx)
    assert [c.value for c in load_workbook(BytesIO(ctx.data)).active["C"]] == ["Amount", 25, 18.5]
    assert workbook.numeric("1.125") == "1.125"
    with pytest.raises(ValueError, match="Write 25000 or 25"):
        workbook.numeric("25.000")


@pytest.mark.parametrize("expr,hint", [("25.000 + 18.500", "write 25000 if"), ("2.500*4", "write 2500 if"),
                                       ("1.500.000 + 1", "without dots: 1500000")])
def test_calculator_refuses_unclear_dots(expr, hint):
    with pytest.raises(ValueError, match=hint):
        calculate(expr)
    assert calculate("3.125*2") == "6.25" and calculate("1234.500*2") == "2469"


def test_model_is_offered_the_amounts():
    from llmserver import tool_schema
    from llmserver.tools import Tool
    data = tsv(["Khu vực", "Số lượng", "Doanh thu"], ["Bắc", "5", "1.200.000"], ["Nam", "7", "2.500.000"])
    ctx = SimpleNamespace(files=[SimpleNamespace(name="a.tsv", size=len(data), read=lambda: data)])
    tool = Tool("analyze_table", analyze_table.DESCRIPTION, analyze_table.PARAMETERS, analyze_table.run, source="built-in")

    def fields(tool, text):
        messages = [{"role": "user", "content": text}]
        scope = tool_schema.analysis_scope(messages, ctx)
        return tool_schema.server_spec(tool, messages, ctx, scope)["function"]["parameters"]["properties"], scope

    assert fields(tool, "Tổng doanh thu là bao nhiêu?")[0]["column"]["enum"] == ["Doanh thu"]
    assert "Doanh thu" in fields(tool, "Tính tổng")[1].question
    from llmserver.builtin_tools import builtin_tools
    calculator = next(t for t in builtin_tools() if t.name == "calculator")
    calculator.source = "built-in"
    assert fields(calculator, "Tính 25.000 × 3")[0]["expression"]["description"].endswith(": 25000 * 3")
    assert fields(calculator, "Calculate 3.125 × 2")[0]["expression"]["description"].endswith(": 3.125 * 2")
