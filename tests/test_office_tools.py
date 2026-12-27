"""Office tools: make_file (Word/Excel/PowerPoint), analyze_table (attached Excel/CSV),
convert_units / convert_currency, and the file store behind them (attachments kept for tools,
files tools make, downloads only for their owner)."""
import asyncio
import datetime as dt
import importlib.util
import io
import json
import math
import random
import re
import time
from pathlib import Path

import pytest

from conftest import FAKE_ENGINE, SERVER, set_password
from llmserver import extract, raw_files

OFFICE = Path(SERVER).parent / "office_tools"


def load(name):
    spec = importlib.util.spec_from_file_location("office_" + name, OFFICE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def mf():
    return load("make_file")


@pytest.fixture(scope="module")
def at():
    return load("analyze_table")


@pytest.fixture(scope="module")
def cv():
    return load("convert")


class Saver:
    def __init__(self):
        self.saved = {}

    def save_file(self, name, data, mime):
        self.saved[name] = (data, mime)
        return {"name": name}


REPORT = """# Quarterly report

Sales grew **12%** in Q3, led by the *North* region.

## Highlights
- New customers: 48
- Churn down to 2%
    - Mostly small accounts
1. Hire two reps
2. Open Da Nang office

## Numbers by region

| Region | Q2 | Q3 | Share |
|---|---|---|---|
| North | 1,200 | 1,450 | 20.5% |
| South | $980.50 | 1010 | 3% |
| Note | =HYPERLINK("http://evil.example") | -5 | |

Notes: mention the hiring plan
"""


# ---------------------------------------------------------------- make_file

def test_make_docx(mf):
    import docx
    s = Saver()
    out = mf.run({"format": "word", "title": "Quarterly report", "content": REPORT, "file_name": "Q3: final/v2"}, s)
    assert "Saved Q3 final v2.docx" in out and "download button" in out
    data, mime = s.saved["Q3 final v2.docx"]
    assert mime.endswith("wordprocessingml.document")
    d = docx.Document(io.BytesIO(data))
    styles = [(p.style.name, p.text) for p in d.paragraphs if p.text]
    assert styles[0] == ("Title", "Quarterly report")  # the H1 that repeats the title becomes the title
    assert ("Heading 2", "Highlights") in styles and ("List Number", "Hire two reps") in styles
    assert ("List Bullet 2", "Mostly small accounts") in styles
    bold = [r.text for p in d.paragraphs for r in p.runs if r.bold]
    assert "12%" in bold
    assert [c.text for c in d.tables[0].rows[0].cells] == ["Region", "Q2", "Q3", "Share"]


NUMBERED = """## Shopping
1. Milk
2. Bread

## Steps
1. Open the app
   - on the phone
2. Sign in

   Use your own password.
3. Save

The contract goes on:

5. Payment
   1. By card
   2. By transfer
6. Delivery
   1. By post

The same number for every item, as Markdown allows:

1. one
1. two
"""


def test_numbered_lists_start_at_their_own_number(mf):
    """They counted on from the list before: "Open the app" was number 3."""
    import docx
    from pptx import Presentation
    want = [("Milk", 1), ("Bread", 2), ("Open the app", 1), ("Sign in", 2), ("Save", 3), ("Payment", 5), ("By card", 1),
            ("By transfer", 2), ("Delivery", 6), ("By post", 1), ("one", 1), ("two", 2)]
    s = Saver()
    for fmt in ("docx", "pptx"):
        mf.run({"format": fmt, "title": "Lists", "content": NUMBERED}, s)
    d = docx.Document(io.BytesIO(s.saved["Lists.docx"][0]))
    shown, counts, lists = [], {}, d.part.numbering_part.element
    for p in d.paragraphs:  # count as Word does: one count per list, from its start number
        if p.style.name.startswith("List Number"):
            own = p._p.pPr.numPr if p._p.pPr.numPr is not None else p.style.element.pPr.numPr
            starts = [level.startOverride.val for level in lists.num_having_numId(own.numId.val).lvlOverride_lst]
            counts[own.numId.val] = counts.get(own.numId.val, (starts or [1])[0] - 1) + 1
            shown.append((p.text, counts[own.numId.val]))
    assert shown == want
    slides = Presentation(io.BytesIO(s.saved["Lists.pptx"][0])).slides
    lines = [p.text for sl in slides for sh in sl.placeholders for p in sh.text_frame.paragraphs]
    assert [x for x in lines if re.match(r"\d", x)] == [f"{n}. {text}" for text, n in want]


def test_make_xlsx_values_not_formulas(mf):
    import openpyxl
    s = Saver()
    mf.run({"format": "xlsx", "title": "Report", "content": REPORT, "totals": True}, s)
    wb = openpyxl.load_workbook(io.BytesIO(s.saved["Report.xlsx"][0]))
    ws = wb["Numbers by region"]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    assert rows[0] == ["Region", "Q2", "Q3", "Share"]
    assert rows[1][1:3] == [1200, 1450] and abs(rows[1][3] - 0.205) < 1e-9
    assert rows[2][1] == 980.5 and rows[2][2] == 1010
    # text that looks like a formula stays text
    assert ws["B4"].value.startswith("=HYPERLINK") and ws["B4"].data_type == "s"
    # the Total row is the only formula: numbers columns only, not the percent column
    assert rows[4][0] == "Total" and rows[4][2] == "=SUM(C2:C4)" and rows[4][3] is None
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:D4"
    # CSV text without a Markdown table works too
    s2 = Saver()
    mf.run({"format": "xlsx", "content": "name,amount\nAn,10\nBinh,\"1,500\""}, s2)
    ws = openpyxl.load_workbook(io.BytesIO(s2.saved["document.xlsx"][0])).active
    assert [c.value for c in ws["B"]] == ["amount", 10, 1500]
    # a cell with several lines or a rare line break stays one cell; characters Office files can't hold go
    s3 = Saver()
    mf.run({"format": "xlsx", "content": 'name,address\nAn,"12 High St\nHanoi"\n\nBinh,5 Low St\u2028Hue\x0c'}, s3)
    ws = openpyxl.load_workbook(io.BytesIO(s3.saved["document.xlsx"][0])).active
    assert [c.value for c in ws["B"]] == ["address", "12 High St\nHanoi", "5 Low St\u2028Hue"]


def test_make_pptx(mf):
    from pptx import Presentation
    s = Saver()
    md = REPORT + "\n## Slide 4: Many points\n" + "\n".join(f"- point {i}" for i in range(20))
    mf.run({"format": "pptx", "title": "Quarterly report", "content": md}, s)
    p = Presentation(io.BytesIO(s.saved["Quarterly report.pptx"][0]))
    titles = [sl.shapes.title.text for sl in p.slides]
    assert titles[0] == "Quarterly report"
    assert "Highlights" in titles and "Numbers by region" in titles
    assert titles.count("Many points") == 1 and "Many points (cont.)" in titles  # 20 bullets -> 2 slides
    table_slide = p.slides[titles.index("Numbers by region")]
    assert any(sh.has_table for sh in table_slide.shapes)
    assert table_slide.notes_slide.notes_text_frame.text == "mention the hiring plan"


LETTER = """**Người làm đơn:** [Tên của bạn]  
Chức vụ: Kế toán

# ĐƠN XIN NGHỈ PHÉP

Địa chỉ: 12 Lê Lợi<br>Quận 1

The quarterly report shows that sales in the north grew by twelve percent,
while the south declined slightly because of the storm in September and had
to close two shops.

Ngày ____ tháng ____ năm ____
*(Ký tên)*
"""


def test_word_keeps_the_lines_of_a_letter(mf):
    """Addresses and signatures were joined to one long line. The chat page shows them line by line."""
    import docx
    s = Saver()
    mf.run({"format": "docx", "title": "Đơn xin nghỉ phép", "content": LETTER}, s)
    mf.run({"format": "docx", "title": "Cover Letter - ABC", "content": "# Cover Letter\n\nDear Ana,"}, s)
    texts = [p.text for p in docx.Document(io.BytesIO(s.saved["Đơn xin nghỉ phép.docx"][0])).paragraphs]
    assert texts == ["Người làm đơn: [Tên của bạn]\nChức vụ: Kế toán", "ĐƠN XIN NGHỈ PHÉP", "Địa chỉ: 12 Lê Lợi\nQuận 1",
                     "The quarterly report shows that sales in the north grew by twelve percent, while the south declined "
                     "slightly because of the storm in September and had to close two shops.",
                     "Ngày ____ tháng ____ năm ____\n(Ký tên)"]
    # one title, although the model gave the letter two
    letter = docx.Document(io.BytesIO(s.saved["Cover Letter - ABC.docx"][0])).paragraphs
    assert [(p.style.name, p.text) for p in letter] == [("Title", "Cover Letter"), ("Normal", "Dear Ana,")]


@pytest.mark.parametrize("text, runs", [
    ("***both*** and **bold *too***", [("both", "bi"), (" and ", ""), ("bold ", "b"), ("too", "bi")]),
    ("_so_ in file_name_here", [("so", "i"), (" in file_name_here", "")]),
    ("**[Site](https://x.vn/a_(b))**", [("Site", "b"), (" (https://x.vn/a_(b))", "b")]),
    ("**60*120*75 cm**", [("60*120*75 cm", "b")]), ("60*120*75 cm", [("60*120*75 cm", "")]),
    ("Name: ____ Date: ____", [("Name: ____ Date: ____", "")]),
    ("5 \\* 3 = \\$15, C:\\Users, \\\\server\\share", [("5 * 3 = $15, C:\\Users, \\\\server\\share", "")]),
    ("`a\\*b*c*` <br/>x", [("a\\*b*c*", "c"), ("\nx", "")]), ("****", [("****", "")]), ("", [("", "")]),
])
def test_marks_in_a_text(mf, text, runs):
    assert [(t, "b" * b + "i" * i + "c" * c) for t, b, i, c in mf.inline_runs(text)] == runs


def test_marks_in_a_long_text_are_read_quickly(mf):
    start = time.monotonic()
    for text in ("*x ", "**x *y ", "_x ", "[x", "[x](b(", "<br", " ", "*a **b** ", "\\*"):
        mf.inline_runs(text * 30_000)
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("spaces", [2, 3, 4])
def test_nested_lists_keep_their_levels(mf, spaces):
    """With two spaces per level, the third level became the second."""
    text = "\n".join(" " * spaces * depth + f"- {depth}" for depth in (0, 1, 2, 1, 0, 1))
    assert [(b[1], b[2]) for b in mf.parse_markdown(f"Points:\n{text}\n\n## Lập trình C#")[1:-1]] == [
        (0, "0"), (1, "1"), (2, "2"), (1, "1"), (0, "0"), (1, "1")]
    assert mf.parse_markdown("## Lập trình C#")[0][2] == "Lập trình C#" and mf.parse_markdown("# A ##")[0][2] == "A"


def sheet(mf, content, **args):
    import openpyxl
    s = Saver()
    mf.run({"format": "xlsx", "title": "T", "content": content, **args}, s)
    return openpyxl.load_workbook(io.BytesIO(s.saved["T.xlsx"][0])).active


@pytest.mark.parametrize("rows, column, formulas", [
    # the model's own total, which can be wrong, and one it left empty
    ("| Thuê nhà | 5.000.000đ |\n| Ăn uống | 3.500.000đ |\n| **Tổng cộng** | **8.000.000đ** |",
     ["Thuê nhà", "Ăn uống", "Tổng cộng"], {"B4": "=SUM(B2:B3)"}),
    ("| Thuê nhà | 5.000.000đ |\n| Ăn uống | 3.500.000đ |\n| Tổng | |",
     ["Thuê nhà", "Ăn uống", "Tổng"], {"B4": "=SUM(B2:B3)"}),
    # sums in between
    ("| A | $10 |\n| B | $20 |\n| Subtotal | $30 |\n| C | $5 |\n| D | $6 |",
     ["A", "B", "Subtotal", "C", "D", "Total"], {"B7": "=SUM(B2:B3,B5:B6)"}),
    ("| A | $10 |\n| B | €20 |", ["A", "B"], {}),  # dollars and euros don't add up
])
def test_a_total_row_is_not_added_up(mf, rows, column, formulas):
    ws = sheet(mf, "| Item | Price |\n|---|---|\n" + rows, totals=True)
    assert [c.value for c in ws["A"]] == ["Item", *column]
    assert {c.coordinate: c.value for r in ws for c in r if c.data_type == "f"} == formulas
    total = bool(formulas)
    assert ws.cell(ws.max_row, 1).font.bold is total and ws.auto_filter.ref == f"A1:B{ws.max_row - total}"


def test_excel_shows_currencies_and_lines(mf):
    ws = sheet(mf, "| Item | Dollar | Euro | Dong |\n|---|---|---|---|\n| 16GB<br>512GB | $1,250 | 30 € | 25.000đ |\n"
                   "| B | -$40 | €7.50 | 1.200.000 VND |", totals=True)
    assert ws["A2"].value == "16GB\n512GB" and ws["A2"].alignment.wrap_text and ws.column_dimensions["A"].width < 10
    assert [c.value for c in ws[3]] == ["B", -40, 7.5, 1200000]
    assert [c.number_format for c in ws[2][1:]] == ['"$"#,##0.00', '#,##0 "€"', '#,##0 "₫"']
    assert ws["B4"].number_format == '"$"#,##0.00' and ws["D4"].value == "=SUM(D2:D3)"


def test_slides_hold_their_text(mf):
    """PowerPoint shows a text that is too long for its box below the slide's edge until somebody edits it."""
    from pptx import Presentation
    long = "Our customers are office workers and students within two kilometers who need a quiet place to work, " * 2
    plan = "A plan for the first six months of the new coffee shop in the city center"
    md = ("# Business plan\n\n## Market\n" + "\n".join(f"- {i} {long}" for i in range(9)) + "\n**Speaker notes:** slowly\n"
          f"and clearly\n\n## {plan}\n### First\n1. Rent\n2. Hire\n\n## Costs\n| Item | Why | Sum |\n|---|---|---|\n" +
          f"| x | {long} | $5<br>a month |\n" * 9 + "\n## Questions\n")
    s = Saver()
    mf.run({"format": "pptx", "title": "Coffee shop", "content": md}, s)
    slides = list(Presentation(io.BytesIO(s.saved["Coffee shop.pptx"][0])).slides)
    titles = [sl.shapes.title.text for sl in slides]
    assert [t for t in titles if "(cont.)" not in t] == ["Coffee shop", "Market", plan, "Costs", "Questions"]
    assert slides[0].placeholders[1].text == "Business plan"  # not an empty slide of its own
    lines = [p for sl in slides[1:] for sh in sl.placeholders if sh.shape_id != sl.shapes.title.shape_id
             for p in sh.text_frame.paragraphs]
    assert [p.text[:1] for p in lines] == [*map(str, range(9)), "F", "1", "2"]
    assert [bool(p._p.xpath(".//a:buNone")) for p in lines] == [False] * 9 + [True] * 3  # no bullet before a number
    assert lines[-1].runs[0].font.size.pt == 24 and lines[0].runs[0].font.size.pt < 20
    assert slides[1].notes_slide.notes_text_frame.text == "slowly\nand clearly"
    assert len(slides[-1].placeholders) == 1  # a title without an empty box below it
    tables = [sh.table for sl in slides for sh in sl.shapes if sh.has_table]
    assert len(tables) > 1 and sum(len(t.rows) - 1 for t in tables) == 9 and tables[-1].cell(1, 2).text == "$5\va month"
    for shape in (sh for sl in slides for sh in sl.shapes if sh.has_text_frame and sh.text_frame.text):
        paragraphs = shape.text_frame.paragraphs
        size = max((r.font.size.pt for p in paragraphs for r in p.runs if r.font.size), default=32)
        letters = 72 * shape.width.inches / (0.44 * size)
        assert sum(math.ceil(len(p.text) / letters) for p in paragraphs) * 1.2 * size <= 72 * shape.height.inches


def test_make_file_errors(mf):
    with pytest.raises(ValueError):
        mf.run({"format": "pdf", "content": "x"}, Saver())
    with pytest.raises(ValueError):
        mf.run({"format": "docx", "content": "  "}, Saver())
    with pytest.raises(ValueError, match="no table found"):
        mf.build_xlsx("", "")
    with pytest.raises(RuntimeError):  # a server without file downloads
        mf.run({"format": "docx", "content": "hi"}, object())
    assert mf.file_name("../../etc/passwd", "", "docx") == "etc passwd.docx"
    assert mf.file_name("Báo cáo tháng 12", "", "xlsx") == "Báo cáo tháng 12.xlsx"


# ---------------------------------------------------------------- analyze_table

@pytest.fixture(scope="module")
def sales():
    import openpyxl
    random.seed(7)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Monthly sales"])
    ws.append([])
    ws.append(["Date", "Region", "Product", "Units", "Amount (USD)"])
    rows = []
    for i in range(240):
        r = (dt.date(2026, 1, 1) + dt.timedelta(days=i), random.choice(["North", "South", "Central"]),
             random.choice(["A", "B"]), random.randint(1, 20), round(random.uniform(10, 900), 2))
        ws.append(list(r))
        rows.append(r)
    wb.create_sheet("Notes").append(["n"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), rows


class Files:
    def __init__(self, *files, text=""):
        self.files = [{"name": n, "data": d} for n, d in files]
        self.user_text = text


def test_analyze_totals_groups_filters(at, sales):
    data, rows = sales
    c = Files(("sales.xlsx", data))
    out = at.run({"operation": "total", "column": "amount", "where": "Region = North and Units >= 10"}, c)
    want = sum(r[4] for r in rows if r[1] == "North" and r[3] >= 10)
    assert f"**{want:,.2f}**" in out and "exact" in out
    out = at.run({"operation": "group", "column": "Amount", "by": "Date", "period": "month"}, c)
    jan = sum(r[4] for r in rows if r[0].month == 1)
    assert f"| 2026-01 | {jan:,.2f} | 31 |" in out
    out = at.run({"operation": "group", "column": "Units", "by": "Region", "across": "Product"}, c)
    north = [r for r in rows if r[1] == "North"]
    assert f"| North | {sum(r[3] for r in north if r[2] == 'A'):,} | {sum(r[3] for r in north if r[2] == 'B'):,} | " \
           f"{sum(r[3] for r in north):,} |" in out
    out = at.run({"operation": "top", "column": "Amount", "limit": 2, "columns": ["Date", "Amount"]}, c)
    best = max(rows, key=lambda r: r[4])
    assert f"| {best[0]} | {best[4]:,.2f} |" in out
    out = at.run({"operation": "rows", "where": "Date >= 2026-08 and Region in North, South", "limit": 5}, c)
    n = sum(1 for r in rows if r[0] >= dt.date(2026, 8, 1) and r[1] in ("North", "South"))
    assert f"{n:,} match" in out
    out = at.run({"operation": "total", "function": "count", "where": "Product = b"}, c)
    assert f"**{sum(1 for r in rows if r[2] == 'B')}**" in out
    out = at.run({"operation": "describe"}, c)
    assert "| Date | date |" in out and "| Units | number |" in out and "other sheets: Notes" in out


def test_analyze_errors_and_text_fallback(at, sales):
    data, rows = sales
    c = Files(("sales.xlsx", data))
    with pytest.raises(ValueError, match="columns are: Date, Region"):
        at.run({"operation": "total", "column": "Revenue"}, c)
    with pytest.raises(ValueError, match="'or' isn't supported"):
        at.run({"operation": "total", "column": "Units", "where": "Region = North or Product = A"}, c)
    either = at.run({"operation": "total", "column": "Units", "where": "Region = North or Region = South"}, c)      # two values of one column
    assert either.split("**")[1] == at.run({"operation": "total", "column": "Units", "where": "Region in North, South"}, c).split("**")[1]
    with pytest.raises(ValueError, match="no Excel or CSV file is attached"):
        at.run({"operation": "describe"}, Files(text="hello"))
    # what the web client puts in the chat when the server can't keep files
    text = ('<file name="sales.xlsx">\n## Sheet: Sales\nDate\tRegion\tProduct\tUnits\tAmount (USD)\n' +
            "\n".join(f"{d} 00:00:00\t{r}\t{p}\t{u}\t{a}" for d, r, p, u, a in rows) +
            "\n... (more rows not included)\n</file>")
    out = at.run({"operation": "group", "column": "Amount", "by": "Region"}, Files(text="sum it\n" + text))
    south = sum(r[4] for r in rows if r[1] == "South")
    assert f"| South | {south:,.2f} |" in out and "only the first 5,000 rows" in out


def test_analyze_refuses_zip_bombs(at, sales):
    import zipfile
    data, _ = sales
    buf = io.BytesIO(data)
    with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z, z.open("xl/pad.bin", "w", force_zip64=True) as f:
        for _ in range((raw_files.MAX_UNZIPPED_BYTES >> 20) + 1):
            f.write(b"\0" * (1 << 20))
    with pytest.raises(ValueError, match="unpacks to more than 200 MB"):
        at.run({"operation": "describe"}, Files(("bomb.xlsx", buf.getvalue())))


def test_analyze_preview_text_fallback(at):
    # the original expired: only the server's first-rows preview is in the chat; results say so
    csv_text = "Region,Units\n" + "\n".join(f"{'North' if i % 2 else 'South'},{i}" for i in range(1, 121))
    preview = extract.table_preview("u.csv", csv_text)
    assert preview.endswith("attached: use the analyze_table tool for totals, averages, counts, filters and other exact answers.)")
    out = at.run({"operation": "total", "column": "Units"}, Files(text=f'<file name="u.csv">\n{preview}\n</file>'))
    assert f"{sum(range(1, 51)):,}" in out and "no longer kept" in out
    xl = "## Sheet: S\nRegion\tUnits\n" + "\n".join(f"North\t{i}" for i in range(1, 121))
    out = at.run({"operation": "total", "column": "Units"},
                 Files(text=f'<file name="u.xlsx">\n{extract.table_preview("u.xlsx", xl)}\n</file>'))
    assert f"{sum(range(1, 51)):,}" in out and "no longer kept" in out
    assert extract.table_preview("short.csv", "a,b\n1,2") == "" and extract.table_preview("a.txt", xl) == ""


def test_analyze_number_styles(at):
    cases = [("a.csv", "Name;Dept;Salary\nAn;IT;1.200\nBinh;HR;900\nChi;IT;1.500,50\n", "3,600.50"),
             ("b.csv", 'Name,Dept,Salary\nAn,IT,"1,200"\nBinh,HR,900\nChi,IT,1500.5\n', "3,600.50"),
             ("c.tsv", "Ten\tLuong\nAn\t12.500.000\nBinh\t9.800.000 đ\n", "22,300,000"),
             ("d.csv", "Item,Price\nX,2.5\nY,3.75\n", "6.25")]
    for name, text, want in cases:
        col = text.split("\n")[0].replace("\t", ",").replace(";", ",").split(",")[-1]
        out = at.run({"operation": "total", "column": col}, Files((name, text.encode())))
        assert f"**{want}**" in out, (name, out)


@pytest.mark.parametrize("note", ["left\u2028right", "left\u2029right", "left\x85right", "left\x0bright", '"left\r\nright"'],
                         ids=["U+2028", "U+2029", "U+0085", "vertical tab", "two lines in quotes"])
def test_analyze_keeps_rows_whole(at, note):
    """Only the file's own line ends start a row. The rest of a split row was counted as another region's."""
    data = f"Region,Note,Amount\r\nNorth,first,10\r\nSouth,{note},2000\r\nNorth,last,30\r\n".encode()
    out = at.run({"operation": "group", "column": "Amount", "by": "Region"}, Files(("s.csv", data)))
    assert "| South | 2,000 | 1 |" in out and "| North | 40 | 2 |" in out and "no number" not in out
    assert re.search(r"left\sright", at.run({"operation": "rows"}, Files(("s.csv", data))))


def test_analyze_filters_never_miscount(at):
    c = Files(("s.csv", ("Region,Date,Amount,Amount in stock,Origin\n"
                         "N,2026-03-14 09:00,$100,1,made in China\nN,2026-03-15 10:30,-$40,9,USA\n"
                         "S,2026-03-16,,7,USA\nS,2026-03-17,5000,n/a,USA\n"
                         "S,2026-03-18,900,8,USA\nS,2026-03-19,800,8,USA\n").encode()))
    n = lambda where: int(re.search(r"\*\*(\d+)\*\*", at.run({"operation": "total", "function": "count",
                                                               "where": where}, c)).group(1))
    assert n("Amount < 1000") == 4                      # not the empty cell
    assert n("Date <= 2026-03-15") == 2 and n("Date > 2026-03-15") == 4   # the whole day
    assert n("Date = 2026-3-15") == 1 and n("Date >= 2026-03") == 6 and n("Date > 2026-03") == 0
    assert n("Date < 2026-03-15 10:30") == 1 and n("Date != 2026-03-15") == 5
    assert n("Amount in stock > 5") == 4 and n("Origin = made in China") == 1
    assert n("Region not in N") == 4 and n("Amount is empty") == 1 and n("Amount >= $900") == 2
    for bad in ("Date > 3/14/2026", "Date = 3/14/2026", "Date >= yesterday"):
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            n(bad)
    with pytest.raises(ValueError, match="holds numbers"):
        n("Amount > lots")
    out = at.run({"operation": "group", "column": "Amount", "by": "Region"}, c)
    assert "| N | 60 | 2 |" in out and "1 rows had no number in Amount" in out


def test_analyze_reads_old_text_encodings(at):
    for text in ("Name,Units\nCafé,5\n", "Name,Units\nCafés,5\n"):   # an odd and an even number of bytes
        for enc in ("cp1252", "utf-8", "utf-16"):
            out = at.run({"operation": "rows"}, Files(("a.csv", text.encode(enc))))
            assert text.split("\n")[1].split(",")[0] in out, (text, enc)
    assert at._num("1\u202f234") == 1234 and at._num("-€1.234,50", True) == -1234.5 and at._num("5 %") == 0.05


def test_make_xlsx_keeps_codes_as_text(mf):
    for text in ("0901234567", "007", "+84901234567", "+84 901 234 567", "12345678901234567", "2024 2025",
                 "555 123 4567", "--5", "-"):
        assert mf.cell_value(text) == (text, "@text")
    for text, want in (("-$40", -40), ("$-40", -40), ("($1,200.50)", -1200.5), ("0", 0), ("0.5", 0.5), ("+5", 5),
                       ("1 234 567", 1234567), ("40 ₫", 40), ("-5%", -0.05), ("\u22127", -7)):
        assert mf.cell_value(text)[0] == want, text


# ---------------------------------------------------------------- convert

def test_convert_units(cv):
    u = lambda v, a, b: cv.convert_units({"value": v, "from_unit": a, "to_unit": b}, None)
    assert u(100, "km", "mile") == "100 km = 62.13712 mile"
    assert u(37, "°C", "°F") == "37 °C = 98.6 °F"
    assert u(1200, "sq ft", "m2") == "1,200 sq ft = 111.4836 m2"
    assert u(6.5, "L/100km", "mpg").startswith("6.5 L/100km = 36.18")
    assert u(1, "GB", "MB") == "1 GB = 1,000 MB" and u(1, "gb", "mb") == "1 gb = 1,000 mb"
    assert u(800, "Mb", "MB") == "800 Mb = 100 MB" and u(100, "Mbps", "MBps") == "100 Mbps = 12.5 MBps"
    assert u(80, "Mb/s", "MB/s") == "80 Mb/s = 10 MB/s"
    with pytest.raises(ValueError, match="different things"):
        u(5, "km", "kg")
    with pytest.raises(ValueError, match="unknown unit"):
        u(5, "blorp", "kg")
    for amount, source, target, result in ((3, "kg·m²/s²", "J", "3"), (9, "square foot", "sq ft", "9"), (1, "km^2", "m²", "1,000,000"),
                                           (1, "(km/h)^2", "(m/h)^2", "1,000,000"), (1, "meters cubed", "L", "1,000"),
                                           (4, "1/s", "s^-1", "4"), (2, "V/Hz^(1/2)", "mV/Hz**0.5", "2,000")):
        assert u(amount, source, target).startswith(f"{amount} {source} = {result}"), source


@pytest.mark.parametrize("unit", ["m^2^2", "m^12", "3^3", "3··3", "(m^2)^2 (m^2)^2", "m squared cubed", "m squared2 squared",
                                  "° cubed2²", "square m^2", "3*,*3", "m" * 101])
def test_convert_units_takes_only_the_powers_of_units(cv, unit):
    with pytest.raises(ValueError, match="unclear unit"):
        cv.convert_units({"value": 1, "from_unit": unit, "to_unit": "m"}, None)


def test_convert_currency_cached(cv):
    class R:
        status_code = 200

        def __init__(self, d):
            self.d = d

        def json(self):
            return self.d

    class Ctx:
        calls = []

        def fetch(self, url, **k):
            self.calls.append(url)
            if "er-api" in url:
                raise OSError("down")  # the first feed is down: the second one is used
            return R({"date": "2026-12-20", "usd": {"vnd": 26250.5, "eur": 0.91}})

    cv._rates.clear()
    c = Ctx()
    out = cv.convert_currency({"amount": 250, "from_currency": "usd", "to_currency": "dong"}, c)
    assert out.startswith("250 USD = 6,562,625 VND") and "2026-12-20" in out and "margin" in out
    cv.convert_currency({"amount": 1, "from_currency": "USD", "to_currency": "EUR"}, c)
    assert len(c.calls) == 2  # one failed feed + one good one; the second question used the cache
    with pytest.raises(ValueError, match="3-letter"):
        cv.convert_currency({"amount": 1, "from_currency": "dollarz", "to_currency": "EUR"}, c)
    # no feed answers: the model is told not to guess
    cv._rates.clear()

    class Down:
        def fetch(self, url, **k):
            raise OSError("no network")
    with pytest.raises(RuntimeError, match="Don't give a rate"):
        cv.convert_currency({"amount": 1, "from_currency": "USD", "to_currency": "EUR"}, Down())


# ---------------------------------------------------------------- file store

def test_file_store(tmp_path):
    spec = importlib.util.spec_from_file_location("llm_server_files_mod", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    st = mod.FileStore(str(tmp_path / "files"), keep_days=7, quota_mb=1)
    a = st.save(1, "../x/Report.docx", b"abc", "application/x", "made")
    assert a["name"] == "Report.docx" and st.get(1, a["id"])["size"] == 3
    assert st.get(2, a["id"]) is None and st.get(1, "../../etc") is None  # someone else's / not an id
    big = st.save(1, "big.bin", b"x" * 700_000)
    st.save(1, "big2.bin", b"y" * 700_000)  # over 1 MB: the oldest files go
    assert [m["name"] for m in st.list(1)] == ["big2.bin"] and st.get(1, big["id"]) is None
    assert st.delete(1, st.list(1)[0]["id"]) and st.list(1) == []
    old = st.save(1, "old.txt", b"o")
    meta_path = Path(old["path"][:-4] + ".json")
    meta = json.loads(meta_path.read_text())
    meta["created"] = time.time() - 8 * 86400
    meta_path.write_text(json.dumps(meta))
    assert st.get(1, old["id"]) is None
    st.purge()
    assert not Path(old["path"]).exists()


def test_expired_files_go_while_the_server_runs(tmp_path, monkeypatch):
    """Only a start deleted them, and a server can run for months."""
    from llmserver import state as shared
    from llmserver.accounts import Accounts, Auth
    from llmserver.api import build_app
    from llmserver.backends import EchoBackend
    from llmserver.stats import Stats
    from llmserver.tool_files import FileStore
    monkeypatch.setattr("llmserver.api.TIDY_SECONDS", .02)
    files = FileStore(str(tmp_path / "files"), keep_days=1)
    monkeypatch.setattr(shared, "FILES", files)
    old, new = (files.save("maria", name, b"x") for name in ("old.txt", "new.txt"))
    meta = Path(old["path"]).with_suffix(".json")
    meta.write_text(json.dumps({**json.loads(meta.read_text()), "created": time.time() - 2 * 86400}))
    app = build_app(EchoBackend(), None, 1, 4, auth=Auth(None, None, None, Accounts(str(tmp_path / "accounts.db"))),
                    stats=Stats(str(tmp_path / "stats.db")))

    async def run():
        async with app.router.lifespan_context(app):
            end = time.monotonic() + 5
            while meta.exists() and time.monotonic() < end:
                await asyncio.sleep(.01)

    asyncio.run(run())
    assert not meta.exists() and not Path(old["path"]).exists() and files.get("maria", new["id"])


# ---------------------------------------------------------------- server end to end

def test_files_through_the_server(make_server, sales):
    data, rows = sales
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    # the web client keeps the original of an attachment
    r = s.post("/v1/files/extract", files={"file": ("sales.xlsx", data)}, data={"keep": "true"})
    j = r.json()
    assert r.status_code == 200 and j["id"] and "## Sheet: Sales" in j["text"]
    # the model gets the first rows of a big sheet; analyze_table reads the whole kept file
    lines = j["preview"].split("\n")
    assert lines[0] == "## Sheet: Sales" and len([x for x in lines if x.startswith("2026-")]) == 49
    assert "191 more rows not shown here" in j["preview"] and j["preview"].endswith("## Sheet: Notes\nn")
    assert j["preview_tokens"] < j["tokens_estimate"] / 3
    assert "preview" not in s.post("/v1/files/extract", files={"file": ("sales.xlsx", data)}).json()  # not kept
    assert "id" not in s.post("/v1/files/extract", files={"file": ("a.txt", b"hi")}).json()  # not kept by default
    # The workbook has Sales and Notes. Clarify before asking the engine to guess.
    reply = s.chat("Sum Units where Region = South", server_tools=["analyze_table"], file_ids=[j["id"]])
    question = reply.json()["choices"][0]["message"]["content"]
    assert "Sales" in question and "Notes" in question and question.endswith("?")
    assert not s.engine_requests()
    args = json.dumps({"operation": "total", "sheet": "Sales", "column": "Units", "where": "Region = South"})
    s.chat(f"tool:analyze_table {args}", server_tools=["analyze_table"], file_ids=[j["id"], "nope"])
    want = sum(r[3] for r in rows if r[1] == "South")
    assert f"**{want:,}**" in s.engine_requests()[-1]["tool_text"]
    # a tool makes a file; the event and the reply list it; only its owner can download it
    args = json.dumps({"format": "docx", "title": "Memo", "content": "# Memo\\n\\nHello **team**."})
    _, events = s.stream(f"tool:make_file {args}", server_tools=["make_file"])
    done = [e["search"] for e in events if e.get("search", {}).get("status") == "done"]
    f = done[0]["files"][0]
    assert f["name"] == "Memo.docx" and f["url"] == f"/api/files/{f['id']}"
    assert "download button" in s.engine_requests()[-1]["tool_text"]
    d = s.get(f["url"])
    assert d.status_code == 200 and d.content[:2] == b"PK"
    assert "attachment" in d.headers["content-disposition"] and d.headers["x-content-type-options"] == "nosniff"
    assert d.headers["content-type"].endswith("wordprocessingml.document")
    j2 = s.chat(f"tool:make_file {args}", server_tools=["make_file"]).json()
    assert j2["files"][0]["name"] == "Memo.docx"
    mine = s.get("/api/files").json()
    assert {x["kind"] for x in mine["files"]} == {"upload", "made"} and mine["keep_days"] == 7
    # members: another account can't see, download or use these files
    set_password(s, "admin-pass-12")
    s.post("/api/users", json={"username": "ana", "password": "ana-password-1"})
    m = s.login("ana", "ana-password-1")
    assert m.get(f["url"]).status_code == 404 and m.get("/api/files").json()["files"] == []
    args = json.dumps({"operation": "describe"})
    s.chat(f"tool:analyze_table {args}", client=m, server_tools=["analyze_table"], file_ids=[j["id"]])
    assert "no Excel or CSV file is attached" in s.engine_requests()[-1]["tool_text"]
    assert s.remote().get(f["url"]).status_code in (401, 403)
    assert m.delete(f"/api/files/{f['id']}").status_code == 404
    assert s.client.delete(f"/api/files/{f['id']}").status_code == 200 and s.get(f["url"]).status_code == 404
    # folder layout: under the data folder, one folder per user (no user names in paths)
    files_dir = Path(s.config).parent / "files"
    assert files_dir.is_dir() and all(len(p.name) == 16 for p in files_dir.iterdir())
