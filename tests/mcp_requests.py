"""Requests for the /mcp tools as people type them, in English and Vietnamese, with the sample files they are about.

Each request holds: "tune" (may be read while changing the tools) or "held" (kept aside for scores), the English and
the Vietnamese words, the files, the Office operations that fit, a check of the finished call and one right call.
"@Sales.xlsx" stands for that file's ID. tests/test_office_catalog.py runs the right calls;
tools/benchmark_mcp.py asks a real model."""
import io
import json


# ---------------------------------------------------------- sample files

def xlsx(**sheets):
    from openpyxl import Workbook
    book, data = Workbook(), io.BytesIO()
    book.remove(book.active)
    for name, rows in sheets.items():
        ws = book.create_sheet(name)
        for row in rows:
            ws.append(row)
    book.save(data)
    return data.getvalue()


def docx(*lines):
    from docx import Document
    doc, data = Document(), io.BytesIO()
    for line in lines:
        doc.add_paragraph(line)
    doc.save(data)
    return data.getvalue()


def pdf(*pages, table=None, form=()):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen.canvas import Canvas
    data = io.BytesIO()
    canvas = Canvas(data, pagesize=A4)
    for number, lines in enumerate(pages, 1):
        for i, line in enumerate(lines):
            canvas.drawString(72, 760 - 20*i, line)
        if table and number == table[0]:
            canvas.grid([72, 172, 272], [700 - 20*i for i in range(len(table[1]) + 1)])
            for r, row in enumerate(table[1]):
                for c, value in enumerate(row):
                    canvas.drawString(78 + 100*c, 686 - 20*r, value)
        for i, name in enumerate(form):
            canvas.drawString(72, 700 - 40*i, name)
            canvas.acroForm.textfield(name=name, x=150, y=690 - 40*i, width=200, height=20)
        canvas.showPage()
    canvas.save()
    return data.getvalue()


def pptx(title, *slides, empty=False):
    from pptx import Presentation
    deck, data = Presentation(), io.BytesIO()
    for head, body in slides:
        slide = deck.slides.add_slide(deck.slide_layouts[1 if body else 5])
        slide.shapes.title.text = head
        if body:
            slide.placeholders[1].text = body
    deck.save(data)
    return data.getvalue()


def png():
    from PIL import Image
    data = io.BytesIO()
    Image.new("RGB", (400, 200), "white").save(data, "PNG")
    return data.getvalue()


def lines(*rows):
    return ("\n".join(rows) + "\n").encode()


def build():
    phone = "Phone 0901234567."
    contract = ("Contract", "The client pays 500 USD on 1 May 2026. The client signs first.",
                "Payment is due in 30 days. A late payment has a penalty of 2 percent.", "Notice period: 30 days.")
    return {
        "Sales.xlsx": xlsx(
            Sales=[["Date", "Customer", "City", "Revenue", "Cost", "Status"], ["03/02/2026", "An", "Hanoi", 900, 300, "Paid"],
                   ["15/01/2026", "Binh", "Hue", 1500, 700, "Unpaid"], [None]*6, ["03/02/2026", "An", "Hanoi", 900, 300, "Paid"],
                   ["20/12/2025", "Chi", "Da Nang", 1200, 200, "Unpaid"]],
            Plan=[["Item", "Amount"], ["Desks", 1200], ["Lamps", 300]]),
        "Orders.csv": lines("Order,Region,Units,Price", "O-1,North,12,90", "O-2,South,40,250", "O-3,North,3,70", "O-4,East,25,60", "O-5,North,8,120"),
        "Expenses.csv": lines("Invoice,Amount", "A1,100", "A2,250", "A3,75"),
        "Payments.csv": lines("Invoice,Amount", "A1,100", "A2,240", "A3,75"),
        "People.csv": lines("Name,City,Email", "Lan,Hue,lan@example.org", "Minh,Hanoi,"),
        "Guests.csv": lines("Name,City", "Lan,Hue", "Minh,Hanoi"),
        "Cities.csv": lines("City,Province", "Hue,Thua Thien", "Hanoi,Hanoi"),
        "Tasks.csv": lines("Task,Start,End,Owner", "Plan,2026-01-05,2026-01-16,An", "Build,2026-01-19,2026-02-27,Binh"),
        "Contract.docx": docx(*contract),
        "Contract_v2.docx": docx(contract[0], contract[1].replace("500", "600"), *contract[2:]),
        "Letter.docx": docx("Dear {{Name}},", "We look forward to seeing you in {{City}}."),
        "Summary.docx": docx("Summary", "East: 120", "West: 95"),
        "Totals.xlsx": xlsx(Totals=[["Region", "Total"], ["East", 120], ["West", 90]]),
        "Report.pdf": pdf(*[[f"Page {n}. {phone}", "Quarterly report."] for n in range(1, 7)],
                          table=(3, [["Item", "Amount"], ["Pens", "20"], ["Desks", "300"]])),
        "Invoice.pdf": pdf(["Invoice Number: INV-7", "Vendor: Acme", "Date: 2026-03-01", "Total: 120.00", "Currency: USD"]),
        "Invoice2.pdf": pdf(["Invoice Number: INV-8", "Vendor: Birch", "Date: 2026-03-04", "Total: 80.00", "Currency: USD"]),
        "Form.pdf": pdf(["Registration form"], form=("Name", "City")),
        "Scan.pdf": pdf([]),
        "Deck.pptx": pptx("Deck", ("Topic 1", "Point 1"), ("Topic 2", "Point 2"), ("Topic 3", "Point 3"), ("Topic 4", "")),
        "Brand.pptx": pptx("Brand", ("Brand", "Sample")),
        "Chart.png": png(),
        "Notes.txt": lines("Weekly meeting 2026-02-03", "Attendees: An, Binh", "Decision: approve the budget.",
                           "Action: Binh sends the plan by 2026-02-10.", "Open question: who books the room?"),
        "Thread.txt": lines("From: An <an@example.org>", "To: Binh <binh@example.org>", "Subject: Launch", "Date: Mon, 2 Feb 2026 09:00", "",
                            "Can we launch on Friday?", "", "From: Binh <binh@example.org>", "To: An <an@example.org>", "Subject: Re: Launch",
                            "Date: Mon, 2 Feb 2026 10:00", "", "Yes. We agreed to launch on Friday. I will tell sales."),
    }


# What an app already knows about each table, so that one call can be complete.
TABLES = {"Sales.xlsx": "sheet Sales: Date, Customer, City, Revenue, Cost, Status in columns A-F, rows 2-6; sheet Plan: Item, Amount in columns A-B, rows 2-3",
          "Totals.xlsx": "sheet Totals: Region, Total", "Orders.csv": "Order, Region, Units, Price", "Expenses.csv": "Invoice, Amount",
          "Payments.csv": "Invoice, Amount", "People.csv": "Name, City, Email", "Guests.csv": "Name, City", "Cities.csv": "City, Province",
          "Tasks.csv": "Task, Start, End, Owner", "Form.pdf": "form fields Name, City"}


def listing(store, wanted):
    """The files as an app would name them to the model. "bare" leaves out what is in the tables."""
    if wanted == "none":
        return ""
    ids = {m["name"]: m["id"] for m in store.files.list("u")}
    bare, names = wanted.startswith("bare "), wanted.removeprefix("bare ").split()
    return "My files:\n" + "\n".join(f"- {n}, file_id {ids[n]}" + (f" ({TABLES[n]})" if n in TABLES and not bare else "")
                                     for n in names) + "\n\n"


# ---------------------------------------------------------- checks

class Call:
    """A finished call, as the checks below see it."""

    def __init__(self, op, args, data, store):
        self.op, self.args, self.data, self.store = op, args, data, store

    def name(self, fid):
        try:
            return self.store.get(fid)["name"]
        except Exception:
            return fid

    @staticmethod
    def same(got, want):
        if isinstance(want, str) and isinstance(got, str):
            return got.strip().casefold() == want.casefold()
        return got == want

    def raw(self):
        return open(self.store.get(self.data["file_id"])["path"], "rb").read()

    def book(self):
        from openpyxl import load_workbook
        return load_workbook(io.BytesIO(self.raw()))

    def sheet(self, name=None):
        book = self.book()
        return book[name] if name else book.worksheets[0]

    def cell(self, ref, sheet=None):
        return self.sheet(sheet)[ref].value

    def column(self, i, sheet=None):
        if "file_id" in self.data and self.data.get("kind") == "made":
            return [r[i] for r in list(self.sheet(sheet).values)[1:] if any(v is not None for v in r)]
        return [r[i] if isinstance(r, list) else r for r in self.data["rows"]]

    def filled(self, ref, sheet):
        fill = self.sheet(sheet)[ref].fill
        return fill.fill_type == "solid" and fill.fgColor.rgb not in ("00000000", "FFFFFFFF")

    def hidden(self, letter, sheet):
        return self.sheet(sheet).column_dimensions[letter].hidden

    def format(self, ref, sheet):
        return self.sheet(sheet)[ref].number_format

    def bold(self, ref, sheet):
        return self.sheet(sheet)[ref].font.bold

    def frozen(self, sheet):
        return self.sheet(sheet).freeze_panes is not None

    def text(self):
        name, raw = self.data["name"], self.raw()
        if name.endswith(".docx"):
            from docx import Document
            doc = Document(io.BytesIO(raw))
            return "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
        return raw.decode("utf-8", "replace")

    def has(self, value, saved=False):
        if saved:
            return any(self.like(v, value) for ws in self.book() for row in ws.values for v in row)
        if isinstance(value, str):
            return value.casefold() in json.dumps(self.data, ensure_ascii=False).casefold()
        return any(self.like(v, value) for v in self.leaves(self.data))

    @staticmethod
    def like(got, want):
        try:
            return abs(float(got) - float(want)) < 0.01
        except (TypeError, ValueError):
            return isinstance(want, str) and isinstance(got, str) and want.casefold() in got.casefold()

    def leaves(self, v):
        if isinstance(v, dict):
            for x in v.values():
                yield from self.leaves(x)
        elif isinstance(v, list):
            for x in v:
                yield from self.leaves(x)
        elif not isinstance(v, bool):
            yield v


URL = "https://example.org/"


def num(value):
    return lambda c: c.has(value)


def args(**want):
    return lambda c: all(c.same(c.args.get(k), v) for k, v in want.items())


def cell(ref, value, sheet=None):
    return lambda c: c.cell(ref, sheet) == value


def text(*parts):
    return lambda c: all(p.casefold() in c.text().casefold() for p in parts)


def rows(*want, column=0):
    """The saved or returned rows, by one column, in any order."""
    return lambda c: sorted(map(str, c.column(column))) == sorted(map(str, want))


def ordered(*want, column=0):
    return lambda c: list(map(str, c.column(column)))[:len(want)] == list(map(str, want))


def both(*checks):
    return lambda c: all(check(c) for check in checks)


def files(*names, key="file_ids", order=False):
    def check(c):
        got = [c.name(f) for f in c.args.get(key) or []]
        return got == list(names) if order else sorted(got) == sorted(names)
    return check


STATS = {"data_analyze", "data_aggregate", "data_filter"}
SAVE = {"data_filter", "data_aggregate"}
EDIT = {"excel_batch"}
ORDER = {"excel_batch", "data_filter"}

REQUESTS = [
    # ---- tables
    ("tune", "What is the total revenue in Sales.xlsx?", "Tổng doanh thu (Revenue) trong Sales.xlsx là bao nhiêu?", "Sales.xlsx", STATS, num(4500),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "Revenue"})),
    ("tune", "What's the average cost in the Sales sheet?", "Chi phí (Cost) trung bình trên trang Sales là bao nhiêu?", "Sales.xlsx", STATS, num(375),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "mean", "column": "Cost"})),
    ("tune", "Total revenue for each city, highest first", "Tính tổng Revenue theo từng City, cao nhất trước", "Sales.xlsx", STATS, both(num(1800), num(1500), num(1200)),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "Revenue", "group_by": "City", "sort_by": "Revenue", "descending": True})),
    ("tune", "How much did each customer spend in total (Revenue)?", "Mỗi khách hàng (Customer) đã chi tổng cộng bao nhiêu Revenue?", "Sales.xlsx", STATS, both(num(1800), num(1500), num(1200)),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "revenue", "group_by": "Customer"})),
    ("tune", "Save the Unpaid rows to a new Excel file", "Lưu các dòng có Status là Unpaid ra file Excel mới", "Sales.xlsx", SAVE, rows("Binh", "Chi", column=1),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "where": "Status = Unpaid"})),
    ("tune", "Save only the orders with more than 20 units from Orders.csv as an Excel file", "Chỉ lưu các đơn có Units trên 20 trong Orders.csv thành file Excel", "Orders.csv", SAVE, rows("O-2", "O-4"),
     ("query_table", {"file_id": "@Orders.csv", "where": "Units > 20", "save_as": "x"})),
    ("tune", "How many different customers are there in Sales.xlsx?", "Trong Sales.xlsx có bao nhiêu khách hàng khác nhau?", "Sales.xlsx", {"data_analyze"}, num(3),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "distinct", "column": "Customer"})),
    ("tune", "How many orders in Orders.csv came from the North region?", "Orders.csv có bao nhiêu đơn thuộc vùng North?", "Orders.csv", STATS, num(3),
     ("query_table", {"file_id": "@Orders.csv", "calculate": "count", "column": "Order", "where": "Region = North"})),
    ("tune", "Show me the 2 orders with the highest price in Orders.csv", "Cho xem 2 đơn có Price cao nhất trong Orders.csv", "Orders.csv", STATS, ordered("O-2", "O-5"),
     ("query_table", {"file_id": "@Orders.csv", "sort_by": "Price", "descending": True, "limit": 2})),
    ("tune", "Sort Orders.csv by Units, smallest first, and save it as Excel", "Sắp xếp Orders.csv theo Units từ nhỏ đến lớn rồi lưu thành Excel", "Orders.csv", {"data_filter"}, ordered("O-3", "O-5", "O-1", "O-4", "O-2"),
     ("query_table", {"file_id": "@Orders.csv", "sort_by": "Units"})),
    ("tune", "Compare Expenses.csv with Payments.csv by invoice. What doesn't match?", "Đối chiếu Expenses.csv với Payments.csv theo số hóa đơn (Invoice), chỗ nào không khớp?", "Expenses.csv Payments.csv", {"expense_reconcile", "data_filter"}, lambda c: c.has("A2") or c.has("A2", saved=True),
     ("compare_files", {"file_id": "@Expenses.csv", "other_file_id": "@Payments.csv", "key": "Invoice", "amount": "Amount"})),
    ("tune", "Join People.csv and Cities.csv on City into one Excel file", "Nối People.csv và Cities.csv theo cột City thành một file Excel", "People.csv Cities.csv", {"data_filter"}, lambda c: c.has("Thua Thien", saved=True) and c.has("Lan", saved=True),
     ("combine_files", {"file_ids": ["@People.csv", "@Cities.csv"], "into": "excel", "key": "City"})),
    ("tune", "How many values are missing in each column of People.csv?", "Mỗi cột trong People.csv thiếu bao nhiêu giá trị?", "People.csv", {"data_profile", "data_analyze"}, num(1),
     ("query_table", {"file_id": "@People.csv", "calculate": "missing"})),
    ("tune", "Which customers appear more than once in Sales.xlsx?", "Khách hàng nào xuất hiện nhiều hơn một lần trong Sales.xlsx?", "Sales.xlsx", STATS, num("An"),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "duplicates", "column": "Customer"})),
    ("tune", "If every revenue in Sales.xlsx went up by 10%, what would the total be?", "Nếu mọi Revenue trong Sales.xlsx tăng 10% thì tổng là bao nhiêu?", "Sales.xlsx", {"data_analyze"}, num(4950),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "Revenue", "percent_change": 10})),
    ("tune", "Make an Excel table of total Revenue per City with one column per Status", "Tạo bảng Excel tổng Revenue theo City, mỗi Status một cột", "Sales.xlsx", {"data_filter"}, lambda c: c.args.get("query", {}).get("kind") == "pivot",
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "Revenue", "group_by": "City", "across": "Status"})),
    ("tune", "Make a chart image of Units by Order from Orders.csv, titled Units per order", "Vẽ ảnh biểu đồ Units theo Order từ Orders.csv, tiêu đề Số lượng theo đơn", "Orders.csv", {"chart_create"}, args(label_column="Order", value_column="Units"),
     ("create_chart", {"file_id": "@Orders.csv", "title": "x", "label_column": "Order", "value_column": "Units"})),
    ("tune", "Draw a bar chart picture of Amount for each Item on the Plan sheet", "Vẽ biểu đồ cột (ảnh) Amount theo từng Item trên trang Plan", "Sales.xlsx", {"chart_create"}, args(label_column="Item", value_column="Amount", sheet="Plan"),
     ("create_chart", {"file_id": "@Sales.xlsx", "title": "x", "label_column": "Item", "value_column": "Amount", "sheet": "Plan"})),
    # ---- workbook edits
    ("tune", "Set cell D2 on the Sales sheet to 950", "Đặt ô D2 trên trang Sales thành 950", "Sales.xlsx", EDIT | {"excel_write"}, cell("D2", 950, "Sales"),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cell": "D2", "value": 950})),
    ("tune", "Put Done in cell F3 of the Sales sheet", "Ghi Done vào ô F3 của trang Sales", "Sales.xlsx", EDIT | {"excel_write"}, cell("F3", "Done", "Sales"),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cell": "F3", "value": "Done"})),
    ("tune", "Delete the empty rows from the Sales sheet", "Xóa các dòng trống trong trang Sales", "Sales.xlsx", EDIT, cell("B4", "An", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "remove_empty_rows"})),
    ("tune", "Remove the duplicate rows on the Sales sheet", "Bỏ các dòng bị trùng trong trang Sales", "Sales.xlsx", EDIT, lambda c: [str(v) for v in c.column(1, "Sales")].count("An") == 1,
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "remove_duplicate_rows"})),
    ("tune", "Highlight every revenue over 1000 in red on the Sales sheet", "Tô đỏ các ô Revenue lớn hơn 1000 trên trang Sales", "Sales.xlsx", EDIT, lambda c: c.filled("D3", "Sales") and not c.filled("D2", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "highlight", "where": "Revenue > 1000", "color": "red"})),
    ("tune", "Colour the Unpaid cells in the Status column yellow (Sales sheet)", "Tô vàng các ô Unpaid trong cột Status (trang Sales)", "Sales.xlsx", EDIT, lambda c: c.filled("F3", "Sales") and not c.filled("F2", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "highlight", "where": "Status = Unpaid", "color": "yellow"})),
    ("tune", "Sort the Sales sheet by revenue, largest first", "Sắp xếp trang Sales theo Revenue giảm dần", "Sales.xlsx", ORDER, lambda c: [v for v in c.column(3) if v][:2] == [1500, 1200],
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "sort", "column": "Revenue", "descending": True})),
    ("tune", "Add a row to the Plan sheet: Chairs, 400", "Thêm một dòng vào trang Plan: Chairs, 400", "Sales.xlsx", EDIT | {"excel_write"}, lambda c: (c.cell("A4", "Plan"), c.cell("B4", "Plan")) == ("Chairs", 400),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Plan", "rows": [["Chairs", 400]]})),
    ("tune", "Add a Profit column to the Sales sheet: Revenue minus Cost", "Thêm cột Profit vào trang Sales, bằng Revenue trừ Cost", "Sales.xlsx", EDIT, cell("G1", "Profit", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "add_column", "name": "Profit", "calculation": "Revenue - Cost"})),
    ("tune", "Hide the Cost column on the Sales sheet", "Ẩn cột Cost trên trang Sales", "Sales.xlsx", EDIT, lambda c: c.hidden("E", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "hide_columns", "column": "Cost"})),
    ("tune", "Rename the Plan sheet to Budget", "Đổi tên trang Plan thành Budget", "Sales.xlsx", EDIT, cell("A1", "Item", "Budget"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Plan", "action": "rename_sheet", "name": "Budget"})),
    ("tune", "Show the Revenue column on the Sales sheet as US dollars", "Cho cột Revenue trên trang Sales hiển thị kiểu đô la Mỹ", "Sales.xlsx", EDIT, lambda c: "$" in c.format("D3", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "format", "column": "Revenue", "number_format": "usd"})),
    ("tune", "Make the first row of the Sales sheet bold and freeze it", "In đậm và cố định dòng đầu của trang Sales", "Sales.xlsx", EDIT, lambda c: c.bold("A1", "Sales") and c.frozen("Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "freeze_header", "bold": True})),
    ("tune", "Replace every Hanoi with Ha Noi on the Sales sheet", "Thay mọi Hanoi thành Ha Noi trong trang Sales", "Sales.xlsx", EDIT, both(cell("C2", "Ha Noi", "Sales"), cell("C5", "Ha Noi", "Sales")),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "replace_text", "find": "Hanoi", "replace_with": "Ha Noi"})),
    ("tune", "Put a formula in G2 on the Sales sheet that adds D2 and E2", "Đặt công thức cộng D2 và E2 vào ô G2 của trang Sales", "Sales.xlsx", EDIT, cell("G2", "=D2+E2", "Sales"),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cell": "G2", "formula": "=D2+E2"})),
    ("tune", "Write a SUM formula for D2:D3 in cell D8 of the Sales sheet", "Viết công thức SUM cho D2:D3 vào ô D8 của trang Sales", "Sales.xlsx", EDIT, cell("D8", "=SUM(D2:D3)", "Sales"),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cell": "D8", "formula": "SUM(D2:D3)"})),
    # ---- reading
    ("tune", "What sheets and columns does Sales.xlsx have?", "Sales.xlsx có những trang và cột nào?", "bare Sales.xlsx", {"excel_inspect"}, num("Plan"),
     ("read_file", {"file_id": "@Sales.xlsx"})),
    ("tune", "How many pages does Report.pdf have?", "Report.pdf có bao nhiêu trang?", "Report.pdf", {"pdf_inspect", "pdf_read"}, num(6),
     ("read_file", {"file_id": "@Report.pdf"})),
    ("tune", "What's in cells A1:C3 of the Sales sheet?", "Các ô A1:C3 của trang Sales có gì?", "Sales.xlsx", {"excel_read"}, both(num("Customer"), num("Hue")),
     ("read_file", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cells": "A1:C3"})),
    ("tune", "Read cell E4 on the Sales sheet and the cells around it, D3 to F5", "Đọc các ô D3 đến F5 trên trang Sales", "Sales.xlsx", {"excel_read"}, both(num("Unpaid"), num(700)),
     ("read_file", {"file_id": "@Sales.xlsx", "sheet": "Sales", "cells": "D3:F5"})),
    ("tune", "Read Contract.docx", "Đọc Contract.docx giúp mình", "Contract.docx", {"word_read"}, num("late payment"),
     ("read_file", {"file_id": "@Contract.docx"})),
    ("tune", "Show me what Notes.txt says", "Cho mình xem nội dung Notes.txt", "Notes.txt", {"file_read_text"}, num("Decision"),
     ("read_file", {"file_id": "@Notes.txt"})),
    ("tune", "What does page 4 of Report.pdf say?", "Trang 4 của Report.pdf viết gì?", "Report.pdf", {"pdf_read"}, num("Page 4"),
     ("read_file", {"file_id": "@Report.pdf", "page": 4})),
    ("tune", "What is on slide 2 of Deck.pptx?", "Slide 2 của Deck.pptx có gì?", "Deck.pptx", {"ppt_read"}, num("Topic 2"),
     ("read_file", {"file_id": "@Deck.pptx", "page": 2})),
    ("tune", "Scan.pdf is a scan. Read page 1", "Scan.pdf là bản scan, đọc trang 1 giúp mình", "Scan.pdf", {"pdf_ocr"}, lambda c: c.args.get("page_number", 1) == 1,
     ("read_file", {"file_id": "@Scan.pdf", "page": 1, "scanned": True})),
    ("tune", "Which files do I have?", "Mình đang có những file nào?", "none", {"file_list"}, lambda c: c.data["files"] and c.args["offset"] == 0,
     ("find_files", {})),
    ("tune", "Find my files with report in the name", "Tìm các file của mình có chữ report trong tên", "none", {"file_search"}, both(num("Report.pdf"), args(query="report")),
     ("find_files", {"query": "report"})),
    ("tune", "How big is Report.pdf?", "Report.pdf nặng bao nhiêu?", "Report.pdf", {"file_info", "file_search", "file_list"}, num("Report.pdf"),
     ("find_files", {"query": "Report.pdf"})),
    ("tune", "Do Contract.docx and Notes.txt say anything about \"late payment\"?", "Contract.docx và Notes.txt có nhắc tới \"late payment\" không?", "Contract.docx Notes.txt", {"office_search_content"}, both(num("Contract.docx"), files("Contract.docx", "Notes.txt")),
     ("search_content", {"file_ids": ["@Contract.docx", "@Notes.txt"], "query": "late payment"})),
    ("tune", "Search Notes.txt, Contract.docx and Report.pdf for the word budget", "Tìm chữ budget trong Notes.txt, Contract.docx và Report.pdf", "Notes.txt Contract.docx Report.pdf", {"office_search_content"}, both(num("Notes.txt"), args(query="budget")),
     ("search_content", {"file_ids": ["@Notes.txt", "@Contract.docx", "@Report.pdf"], "query": "budget"})),
    ("tune", "Get the Invoice Number and Total from Invoice.pdf", "Lấy Invoice Number và Total từ Invoice.pdf", "Invoice.pdf", {"office_extract_fields"}, num("INV-7"),
     ("extract_fields", {"file_ids": ["@Invoice.pdf"], "fields": ["Invoice Number", "Total"]})),
    ("tune", "Put the invoice details of Invoice.pdf and Invoice2.pdf in an Excel list", "Đưa thông tin hóa đơn của Invoice.pdf và Invoice2.pdf vào một bảng Excel", "Invoice.pdf Invoice2.pdf", {"invoice_extract"}, files("Invoice.pdf", "Invoice2.pdf"),
     ("extract_fields", {"file_ids": ["@Invoice.pdf", "@Invoice2.pdf"]})),
    # ---- new files
    ("tune", "Create an Excel file with the columns Name and Age and two rows: An 30, Binh 25", "Tạo file Excel có cột Name và Age với hai dòng: An 30, Binh 25", "none", {"excel_create"}, both(cell("A1", "Name"), lambda c: str(c.cell("B3")) == "25"),
     ("create_file", {"type": "excel", "rows": [["Name", "Age"], ["An", 30], ["Binh", 25]]})),
    ("tune", "Make a spreadsheet of these prices: Pen 2, Book 5, Bag 20", "Làm bảng tính Excel giá các món: Pen 2, Book 5, Bag 20", "none", {"excel_create"}, lambda c: c.has("Bag", saved=True) and c.has(20, saved=True),
     ("create_file", {"type": "excel", "rows": [["Item", "Price"], ["Pen", 2], ["Book", 5], ["Bag", 20]]})),
    ("tune", "Write a Word document titled Office rules with two rules: be on time, keep the kitchen clean", "Viết file Word tiêu đề Nội quy văn phòng với hai quy định: đi làm đúng giờ, giữ bếp sạch sẽ", "none", {"word_create"}, lambda c: len(c.text()) > 30,
     ("create_file", {"type": "word", "title": "Office rules", "content": "Be on time.\nKeep the kitchen clean."})),
    ("tune", "Create a short Word memo titled Holiday closing: the office is closed on 2 September", "Soạn thông báo Word ngắn tiêu đề Nghỉ lễ: văn phòng đóng cửa ngày 2/9", "none", {"word_create"}, lambda c: "2" in c.text() and len(c.text()) > 20,
     ("create_file", {"type": "word", "title": "Holiday closing", "content": "The office is closed on 2 September."})),
    ("tune", "Create a PowerPoint about onboarding with three slides: Welcome, Tools, First week", "Tạo PowerPoint về đón nhân viên mới với ba slide: Chào mừng, Công cụ, Tuần đầu", "none", {"ppt_create"}, lambda c: c.data["slide_count"] in (3, 4),
     ("create_file", {"type": "powerpoint", "title": "Onboarding", "content": "## Welcome\n- hi\n## Tools\n- x\n## First week\n- y"})),
    ("tune", "Make slides titled Q3 review with one slide about Sales and one about Hiring", "Làm slide tiêu đề Tổng kết Q3, một slide về Bán hàng và một slide về Tuyển dụng", "none", {"ppt_create"}, lambda c: c.data["slide_count"] == 3,
     ("create_file", {"type": "powerpoint", "title": "Q3 review", "content": "## Sales\n- hi\n## Hiring\n- x"})),
    ("tune", "Draft an email to the team, subject Office closed Friday, saying we are closed this Friday", "Soạn email cho cả nhóm, tiêu đề Nghỉ thứ Sáu, báo thứ Sáu này công ty nghỉ", "none", {"email_draft"}, lambda c: len(c.args["body"]) > 15,
     ("create_file", {"type": "email", "title": "Office closed Friday", "content": "We are closed this Friday."})),
    ("tune", "Write a management briefing in Word from Notes.txt and Totals.xlsx", "Viết báo cáo tóm tắt cho ban giám đốc từ Notes.txt và Totals.xlsx", "Notes.txt Totals.xlsx", {"executive_report"}, files("Notes.txt", "Totals.xlsx"),
     ("summarize_files", {"file_ids": ["@Notes.txt", "@Totals.xlsx"], "as": "briefing"})),
    # ---- Word
    ("tune", "Replace client with customer everywhere in Contract.docx", "Thay client thành customer trong toàn bộ Contract.docx", "Contract.docx", {"word_find_replace"}, lambda c: "customer pays" in c.text() and "client pays" not in c.text(),
     ("edit_word", {"file_id": "@Contract.docx", "find": "client", "replace_with": "customer"})),
    ("tune", "Change 30 days to 45 days everywhere in Contract.docx", "Đổi 30 days thành 45 days ở mọi chỗ trong Contract.docx", "Contract.docx", {"word_find_replace"}, text("45 days"),
     ("edit_word", {"file_id": "@Contract.docx", "find": "30 days", "replace_with": "45 days"})),
    ("tune", "Add a comment to paragraph 2 of Contract.docx: check the amount", "Thêm nhận xét vào đoạn 2 của Contract.docx: kiểm tra số tiền", "Contract.docx", {"word_add_comments"}, args(paragraph=2),
     ("edit_word", {"file_id": "@Contract.docx", "paragraph": 2, "comment": "check the amount"})),
    ("tune", "Change paragraph 1 of Contract.docx to Service agreement", "Sửa đoạn 1 của Contract.docx thành Service agreement", "Contract.docx", {"word_edit"}, text("Service agreement"),
     ("edit_word", {"file_id": "@Contract.docx", "paragraph": 1, "text": "Service agreement"})),
    ("tune", "Fill Letter.docx with Name An and City Hue", "Điền Letter.docx với Name là An và City là Hue", "Letter.docx", {"word_apply_template"}, text("Dear An", "in Hue"),
     ("fill_template", {"file_id": "@Letter.docx", "values": {"Name": "An", "City": "Hue"}})),
    ("tune", "Make one letter for each person in Guests.csv using Letter.docx", "Tạo mỗi người trong Guests.csv một lá thư theo mẫu Letter.docx", "Letter.docx Guests.csv", {"word_mail_merge"}, lambda c: c.name(c.args["file_id"]) == "Letter.docx",
     ("fill_template", {"file_id": "@Letter.docx", "table_file_id": "@Guests.csv"})),
    ("tune", "What changed between Contract.docx and Contract_v2.docx?", "Contract.docx và Contract_v2.docx khác nhau chỗ nào?", "Contract.docx Contract_v2.docx", {"word_compare"}, num("600"),
     ("compare_files", {"file_id": "@Contract.docx", "other_file_id": "@Contract_v2.docx"})),
    ("tune", "Check the figures in Summary.docx against Totals.xlsx", "Kiểm tra số liệu trong Summary.docx so với Totals.xlsx", "Summary.docx Totals.xlsx", {"office_check_numbers"}, lambda c: c.name(c.args["file_id"]) == "Summary.docx",
     ("compare_files", {"file_id": "@Summary.docx", "other_file_id": "@Totals.xlsx"})),
    ("tune", "Point out the risky clauses in Contract.docx", "Chỉ ra các điều khoản rủi ro trong Contract.docx", "Contract.docx", {"contract_review"}, lambda c: True,
     ("review_document", {"file_id": "@Contract.docx", "look_for": "contract_risks"})),
    ("tune", "Check Letter.docx for placeholders that are still empty", "Kiểm tra Letter.docx còn chỗ trống {{...}} nào chưa điền không", "Letter.docx", {"office_check_document"}, num("Name"),
     ("review_document", {"file_id": "@Letter.docx", "look_for": "unfinished"})),
    ("tune", "Convert Contract.docx to PDF", "Chuyển Contract.docx sang PDF", "Contract.docx", {"file_convert"}, lambda c: c.data["name"].endswith(".pdf"),
     ("convert_file", {"file_id": "@Contract.docx", "to": "pdf"})),
    ("tune", "Save the text of Report.pdf as a plain text file", "Lưu phần chữ của Report.pdf thành file txt", "Report.pdf", {"file_convert"}, lambda c: c.data["name"].endswith(".txt"),
     ("convert_file", {"file_id": "@Report.pdf", "to": "txt"})),
    ("tune", "Translate Contract.docx into Vietnamese as a new document", "Dịch Contract.docx sang tiếng Việt thành file mới", "Contract.docx", {"document_translate"}, lambda c: c.args["language"].casefold() in ("vietnamese", "vi", "tiếng việt"),
     ("translate_document", {"file_id": "@Contract.docx", "language": "Vietnamese"})),
    ("tune", "I need Deck.pptx in French", "Mình cần Deck.pptx bằng tiếng Pháp", "Deck.pptx", {"document_translate"}, lambda c: c.args["language"].casefold() in ("french", "fr", "tiếng pháp", "français"),
     ("translate_document", {"file_id": "@Deck.pptx", "language": "French"})),
    # ---- PDF
    ("tune", "Merge Report.pdf and Invoice.pdf into one PDF", "Ghép Report.pdf và Invoice.pdf thành một file PDF", "Report.pdf Invoice.pdf", {"pdf_merge"}, files("Report.pdf", "Invoice.pdf", order=True),
     ("combine_files", {"file_ids": ["@Report.pdf", "@Invoice.pdf"], "into": "pdf"})),
    ("tune", "Join Invoice2.pdf and then Invoice.pdf into a single PDF", "Nối Invoice2.pdf rồi đến Invoice.pdf thành một PDF", "Invoice.pdf Invoice2.pdf", {"pdf_merge"}, files("Invoice2.pdf", "Invoice.pdf", order=True),
     ("combine_files", {"file_ids": ["@Invoice2.pdf", "@Invoice.pdf"], "into": "pdf"})),
    ("tune", "Take pages 2 to 4 out of Report.pdf", "Tách trang 2 đến 4 của Report.pdf", "Report.pdf", {"pdf_split"}, args(pages=[2, 3, 4]),
     ("edit_pdf", {"file_id": "@Report.pdf", "keep_pages": [2, 3, 4]})),
    ("tune", "Save only page 5 of Report.pdf as its own file", "Chỉ lưu trang 5 của Report.pdf thành file riêng", "Report.pdf", {"pdf_split"}, args(pages=[5]),
     ("edit_pdf", {"file_id": "@Report.pdf", "keep_pages": [5]})),
    ("tune", "Black out 0901234567 in Report.pdf", "Che số 0901234567 trong Report.pdf", "Report.pdf", {"pdf_redact"}, args(terms=["0901234567"]),
     ("edit_pdf", {"file_id": "@Report.pdf", "black_out": ["0901234567"]})),
    ("tune", "Hide the name Acme and the number INV-7 in Invoice.pdf", "Che tên Acme và số INV-7 trong Invoice.pdf", "Invoice.pdf", {"pdf_redact"}, lambda c: sorted(c.args["terms"]) == ["Acme", "INV-7"],
     ("edit_pdf", {"file_id": "@Invoice.pdf", "black_out": ["Acme", "INV-7"]})),
    ("tune", "Get the table on page 3 of Report.pdf into Excel", "Lấy bảng ở trang 3 của Report.pdf ra Excel", "Report.pdf", {"pdf_extract_tables"}, args(page_number=3),
     ("convert_file", {"file_id": "@Report.pdf", "to": "excel", "page": 3})),
    ("tune", "I need the table from Report.pdf, page 3, as a spreadsheet", "Mình cần bảng trong Report.pdf, trang 3, ở dạng Excel", "Report.pdf", {"pdf_extract_tables"}, args(page_number=3),
     ("convert_file", {"file_id": "@Report.pdf", "to": "excel", "page": 3})),
    ("tune", "Fill in Form.pdf: Name is An, City is Hue", "Điền Form.pdf: Name là An, City là Hue", "Form.pdf", {"pdf_fill_form"}, args(fields={"Name": "An", "City": "Hue"}),
     ("fill_template", {"file_id": "@Form.pdf", "values": {"Name": "An", "City": "Hue"}})),
    ("tune", "Complete the PDF form Form.pdf with City Dublin", "Điền City là Dublin vào mẫu Form.pdf", "Form.pdf", {"pdf_fill_form"}, args(fields={"City": "Dublin"}),
     ("fill_template", {"file_id": "@Form.pdf", "values": {"City": "Dublin"}})),
    # ---- slides
    ("tune", "Change the title of slide 2 in Deck.pptx to Results", "Đổi tiêu đề slide 2 trong Deck.pptx thành Results", "Deck.pptx", {"ppt_edit_slide"}, args(slide=2, title="Results"),
     ("edit_slides", {"file_id": "@Deck.pptx", "slide": 2, "title": "Results"})),
    ("tune", "Set the text of slide 3 in Deck.pptx to Budget approved", "Sửa nội dung slide 3 trong Deck.pptx thành Budget approved", "Deck.pptx", {"ppt_edit_slide"}, args(slide=3, body="Budget approved"),
     ("edit_slides", {"file_id": "@Deck.pptx", "slide": 3, "text": "Budget approved"})),
    ("tune", "Add speaker notes to slide 3 of Deck.pptx: thank the team", "Thêm ghi chú cho slide 3 của Deck.pptx: cảm ơn cả nhóm", "Deck.pptx", {"ppt_speaker_notes"}, args(slide=3),
     ("edit_slides", {"file_id": "@Deck.pptx", "slide": 3, "notes": "thank the team"})),
    ("tune", "Put Chart.png on slide 4 of Deck.pptx", "Chèn Chart.png vào slide 4 của Deck.pptx", "Deck.pptx Chart.png", {"ppt_insert_chart"}, args(slide=4),
     ("edit_slides", {"file_id": "@Deck.pptx", "slide": 4, "chart_file_id": "@Chart.png"})),
    ("tune", "Use the design of Brand.pptx for Deck.pptx", "Dùng mẫu thiết kế của Brand.pptx cho Deck.pptx", "Deck.pptx Brand.pptx", {"ppt_apply_template"}, lambda c: c.name(c.args["file_id"]) == "Deck.pptx",
     ("edit_slides", {"file_id": "@Deck.pptx", "template_file_id": "@Brand.pptx"})),
    # ---- packaging and office work
    ("tune", "Zip Contract.docx and Report.pdf", "Nén Contract.docx và Report.pdf lại", "Contract.docx Report.pdf", {"office_package_files"}, files("Contract.docx", "Report.pdf"),
     ("combine_files", {"file_ids": ["@Contract.docx", "@Report.pdf"], "into": "zip"})),
    ("tune", "Put Sales.xlsx, Deck.pptx and Notes.txt in one archive called Handover.zip", "Gói Sales.xlsx, Deck.pptx và Notes.txt vào một file Handover.zip", "Sales.xlsx Deck.pptx Notes.txt", {"office_package_files"}, both(files("Sales.xlsx", "Deck.pptx", "Notes.txt"), lambda c: "Handover" in c.args["filename"]),
     ("combine_files", {"file_ids": ["@Sales.xlsx", "@Deck.pptx", "@Notes.txt"], "into": "zip", "save_as": "Handover.zip"})),
    ("tune", "Turn Notes.txt into meeting minutes", "Chuyển Notes.txt thành biên bản họp", "Notes.txt", {"meeting_minutes"}, lambda c: True,
     ("summarize_files", {"file_ids": ["@Notes.txt"], "as": "minutes"})),
    ("tune", "List the action items from Notes.txt in Excel", "Liệt kê các việc cần làm trong Notes.txt ra Excel", "Notes.txt", {"extract_action_items"}, lambda c: True,
     ("summarize_files", {"file_ids": ["@Notes.txt"], "as": "action_items"})),
    ("tune", "Summarize the email thread in Thread.txt", "Tóm tắt chuỗi email trong Thread.txt", "Thread.txt", {"email_summarize_thread"}, lambda c: True,
     ("summarize_files", {"file_ids": ["@Thread.txt"], "as": "email_summary"})),
    ("tune", "Make a Gantt chart in Excel from Tasks.csv", "Tạo biểu đồ Gantt trong Excel từ Tasks.csv", "Tasks.csv", {"project_timeline"}, lambda c: True,
     ("create_chart", {"file_id": "@Tasks.csv", "chart_type": "gantt"})),
    # ---- web (not fetched: the check reads the operation's arguments)
    ("tune", "Research electric bus subsidies on the web", "Tìm hiểu trên web về trợ giá xe buýt điện", "none", {"web_research"}, lambda c: "bus" in c.args["query"].casefold() or "buýt" in c.args["query"].casefold(),
     ("web_research", {"query": "electric bus subsidies"})),
    ("tune", "Find news about coffee prices from the last 7 days", "Tìm tin tức về giá cà phê trong 7 ngày qua", "none", {"web_search_news"}, args(days=7),
     ("web_research", {"query": "coffee prices", "days": 7})),
    ("tune", "Search eia.gov for electricity demand, published after 2026-01-01", "Tìm trên eia.gov về electricity demand, đăng sau ngày 2026-01-01", "none", {"web_search_advanced"}, args(domain="eia.gov", after="2026-01-01"),
     ("web_research", {"query": "electricity demand", "domain": "eia.gov", "after": "2026-01-01"})),
    ("tune", "Find PDF manuals about heat pumps on the web", "Tìm trên web các tài liệu PDF hướng dẫn về heat pump", "none", {"web_search_documents", "web_search_advanced"}, lambda c: c.op == "web_search_documents" or c.args.get("file_type") == "pdf",
     ("web_research", {"query": "heat pump manual", "file_type": "pdf"})),
    ("tune", f"Get the Price and Warranty from {URL}p1", f"Lấy Price và Warranty từ {URL}p1", "none", {"web_extract_data"}, args(urls=[URL + "p1"], fields=["Price", "Warranty"]),
     ("check_web_pages", {"urls": [URL + "p1"], "fields": ["Price", "Warranty"]})),
    ("tune", f"Compare the Price on {URL}p1 and {URL}p2", f"So sánh Price trên {URL}p1 và {URL}p2", "none", {"web_compare_sources", "web_extract_data"}, args(urls=[URL + "p1", URL + "p2"]),
     ("check_web_pages", {"urls": [URL + "p1", URL + "p2"], "fields": ["Price"]})),
    ("tune", f"Save the table on {URL}rates to Excel", f"Lưu bảng trên trang {URL}rates ra Excel", "none", {"web_extract_table"}, args(url=URL + "rates"),
     ("save_web_pages", {"urls": [URL + "rates"], "save": "table"})),
    ("tune", f"Does {URL}about really say \"Founded in 1998\"?", f"Trang {URL}about có đúng là viết \"Founded in 1998\" không?", "none", {"web_verify_claims"}, args(claims=["Founded in 1998"]),
     ("check_web_pages", {"urls": [URL + "about"], "statements": ["Founded in 1998"]})),
    ("tune", f"Has {URL}terms changed since the last check?", f"Trang {URL}terms có thay đổi gì so với lần kiểm tra trước không?", "none", {"web_monitor_changes"}, args(url=URL + "terms"),
     ("check_web_pages", {"urls": [URL + "terms"]})),
    ("tune", f"Save {URL}a and {URL}b as a source list in Excel", f"Lưu {URL}a và {URL}b thành danh sách nguồn trong Excel", "none", {"web_save_sources"}, args(urls=[URL + "a", URL + "b"]),
     ("save_web_pages", {"urls": [URL + "a", URL + "b"], "save": "sources"})),
    # ---- written after the wording of the tools was settled
    ("held", "What was our biggest cost on the Sales sheet?", "Cost lớn nhất trên trang Sales là bao nhiêu?", "Sales.xlsx", STATS, num(700),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "max", "column": "Cost"})),
    ("held", "Add up Units per Region in Orders.csv", "Cộng Units theo từng Region trong Orders.csv", "Orders.csv", STATS, both(num(23), num(40), num(25)),
     ("query_table", {"file_id": "@Orders.csv", "calculate": "sum", "column": "Units", "group_by": "Region"})),
    ("held", "Sum the revenue of the paid rows only", "Tính tổng Revenue của riêng các dòng Paid", "Sales.xlsx", STATS, num(1800),
     ("query_table", {"file_id": "@Sales.xlsx", "sheet": "Sales", "calculate": "sum", "column": "Revenue", "where": "Status = Paid"})),
    ("held", "Which orders from the North cost more than 80? Price is in Orders.csv", "Những đơn nào ở North có Price trên 80 trong Orders.csv?", "Orders.csv", SAVE, rows("O-1", "O-5"),
     ("query_table", {"file_id": "@Orders.csv", "where": "Region = North and Price > 80"})),
    ("held", "Who in People.csv has no email address?", "Ai trong People.csv chưa có Email?", "People.csv", SAVE, rows("Minh"),
     ("query_table", {"file_id": "@People.csv", "where": "Email is blank"})),
    ("held", "Give me the three cheapest orders in Orders.csv by price", "Lấy ba đơn có Price thấp nhất trong Orders.csv", "Orders.csv", STATS, ordered("O-4", "O-3", "O-1"),
     ("query_table", {"file_id": "@Orders.csv", "sort_by": "Price", "limit": 3})),
    ("held", "Put the rows of Payments.csv under those of Expenses.csv in one Excel table", "Ghép các dòng của Payments.csv xuống dưới Expenses.csv thành một bảng Excel", "Expenses.csv Payments.csv", {"data_filter"},
     lambda c: c.args.get("query", {}).get("kind") == "consolidate",
     ("combine_files", {"file_ids": ["@Expenses.csv", "@Payments.csv"], "into": "excel"})),
    ("held", "Change B3 on the Plan sheet to 350", "Sửa ô B3 của trang Plan thành 350", "Sales.xlsx", EDIT | {"excel_write"}, cell("B3", 350, "Plan"),
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Plan", "cell": "B3", "value": 350})),
    ("held", "Append Printers 800 and Phones 150 to the Plan sheet", "Thêm hai dòng Printers 800 và Phones 150 vào cuối trang Plan", "Sales.xlsx", EDIT | {"excel_write"},
     lambda c: [r[:2] for r in c.sheet("Plan").values][3:5] == [("Printers", 800), ("Phones", 150)],
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Plan", "rows": [["Printers", 800], ["Phones", 150]]})),
    ("held", "In B4 on the Plan sheet, calculate the total of B2 to B3 with a formula", "Ở ô B4 trang Plan, dùng công thức tính tổng B2 đến B3", "Sales.xlsx", EDIT | {"excel_write"},
     lambda c: str(c.cell("B4", "Plan")).replace(" ", "").upper() == "=SUM(B2:B3)",
     ("write_cells", {"file_id": "@Sales.xlsx", "sheet": "Plan", "cell": "B4", "formula": "=SUM(B2:B3)"})),
    ("held", "Mark every Cost below 500 green on the Sales sheet", "Đánh dấu xanh lá các ô Cost dưới 500 trên trang Sales", "Sales.xlsx", EDIT, lambda c: c.filled("E2", "Sales") and not c.filled("E3", "Sales"),
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "highlight", "where": "Cost < 500", "color": "green"})),
    ("held", "Order the Plan sheet by amount, smallest first", "Xếp trang Plan theo Amount tăng dần", "Sales.xlsx", ORDER, lambda c: [v for v in c.column(1, "Plan" if c.op == "excel_batch" else None)] == [300, 1200],
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Plan", "action": "sort", "column": "Amount"})),
    ("held", "Format the Amount column on the Plan sheet as whole numbers in bold", "Định dạng cột Amount trên trang Plan thành số nguyên, in đậm", "Sales.xlsx", EDIT, lambda c: c.bold("B2", "Plan") and c.format("B2", "Plan") != "General",
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Plan", "action": "format", "column": "Amount", "number_format": "number", "bold": True})),
    ("held", "Turn Unpaid into Open wherever it appears on the Sales sheet", "Đổi hết chữ Unpaid thành Open trên trang Sales", "Sales.xlsx", EDIT, lambda c: c.cell("F3", "Sales") == "Open" and c.cell("F2", "Sales") == "Paid",
     ("edit_sheet", {"file_id": "@Sales.xlsx", "sheet": "Sales", "action": "replace_text", "find": "Unpaid", "replace_with": "Open"})),
    ("held", "Open Thread.txt and show me the text", "Mở Thread.txt cho mình xem nội dung", "Thread.txt", {"file_read_text"}, num("launch on Friday"),
     ("read_file", {"file_id": "@Thread.txt"})),
    ("held", "Show page 2 of Report.pdf", "Cho xem trang 2 của Report.pdf", "Report.pdf", {"pdf_read"}, num("Page 2."),
     ("read_file", {"file_id": "@Report.pdf", "page": 2})),
    ("held", "Where do Contract.docx and Contract_v2.docx mention a penalty?", "Contract.docx và Contract_v2.docx nhắc đến chữ penalty ở đâu?", "Contract.docx Contract_v2.docx", {"office_search_content"}, files("Contract.docx", "Contract_v2.docx"),
     ("search_content", {"file_ids": ["@Contract.docx", "@Contract_v2.docx"], "query": "penalty"})),
    ("held", "What are the Vendor and Date on Invoice2.pdf?", "Vendor và Date trên Invoice2.pdf là gì?", "Invoice2.pdf", {"office_extract_fields", "pdf_read"}, num("Birch"),
     ("extract_fields", {"file_ids": ["@Invoice2.pdf"], "fields": ["Vendor", "Date"]})),
    ("held", "Create an Excel sheet listing Monday 8, Tuesday 6 and Wednesday 7 as Day and Hours", "Tạo file Excel gồm Day và Hours: Monday 8, Tuesday 6, Wednesday 7", "none", {"excel_create"}, cell("B4", 7),
     ("create_file", {"type": "excel", "rows": [["Day", "Hours"], ["Monday", 8], ["Tuesday", 6], ["Wednesday", 7]]})),
    ("held", "Write a Word document titled Parking rules saying that visitors park behind the building", "Viết tài liệu Word tiêu đề Parking rules, nói rằng khách đỗ xe phía sau tòa nhà", "none", {"word_create"}, text("Parking rules"),
     ("create_file", {"type": "word", "title": "Parking rules", "content": "Visitors park behind the building."})),
    ("held", "Prepare an email draft with the subject New address saying that we moved to Oak Street", "Soạn email nháp chủ đề New address báo rằng chúng tôi đã chuyển đến Oak Street", "none", {"email_draft"}, args(subject="New address"),
     ("create_file", {"type": "email", "title": "New address", "content": "We moved to Oak Street."})),
    ("held", "Swap the word penalty for fee in all of Contract.docx", "Thay chữ penalty bằng fee trong cả Contract.docx", "Contract.docx", {"word_find_replace"}, text("has a fee of"),
     ("edit_word", {"file_id": "@Contract.docx", "find": "penalty", "replace_with": "fee"})),
    ("held", "Leave the comment Ask the lawyer on paragraph 3 of Contract.docx", "Ghi nhận xét Ask the lawyer ở đoạn 3 của Contract.docx", "Contract.docx", {"word_add_comments"}, args(paragraph=3, comment="Ask the lawyer"),
     ("edit_word", {"file_id": "@Contract.docx", "paragraph": 3, "comment": "Ask the lawyer"})),
    ("held", "Use Letter.docx to write to Lan in Hue: put in Name and City", "Dùng Letter.docx viết cho Lan ở Hue: điền Name và City", "Letter.docx", {"word_apply_template"}, text("Dear Lan", "in Hue"),
     ("fill_template", {"file_id": "@Letter.docx", "values": {"Name": "Lan", "City": "Hue"}})),
    ("held", "Which amounts differ between Expenses.csv and Payments.csv? Invoice identifies a row", "Số tiền nào khác nhau giữa Expenses.csv và Payments.csv? Mỗi dòng nhận biết bằng Invoice", "Expenses.csv Payments.csv", {"expense_reconcile", "data_filter"}, lambda c: c.has("A2") or c.has("A2", saved=True),
     ("compare_files", {"file_id": "@Expenses.csv", "other_file_id": "@Payments.csv", "key": "Invoice", "amount": "Amount"})),
    ("held", "Make a PDF version of Letter.docx", "Tạo bản PDF của Letter.docx", "Letter.docx", {"file_convert"}, args(target="pdf"),
     ("convert_file", {"file_id": "@Letter.docx", "to": "pdf"})),
    ("held", "Pull pages 1 and 6 out of Report.pdf into a new PDF", "Tách trang 1 và 6 của Report.pdf ra một PDF mới", "Report.pdf", {"pdf_split"}, args(pages=[1, 6]),
     ("edit_pdf", {"file_id": "@Report.pdf", "keep_pages": [1, 6]})),
    ("held", "Cover up the vendor name Birch in Invoice2.pdf", "Che tên nhà cung cấp Birch trong Invoice2.pdf", "Invoice2.pdf", {"pdf_redact"}, args(terms=["Birch"]),
     ("edit_pdf", {"file_id": "@Invoice2.pdf", "black_out": ["Birch"]})),
    ("held", "Write the notes Pause here for questions under slide 1 of Deck.pptx", "Thêm ghi chú người nói Pause here for questions cho slide 1 của Deck.pptx", "Deck.pptx", {"ppt_speaker_notes"}, args(slide=1, notes="Pause here for questions"),
     ("edit_slides", {"file_id": "@Deck.pptx", "slide": 1, "notes": "Pause here for questions"})),
    ("held", "Put Invoice.pdf and Invoice2.pdf together in a zip file", "Cho Invoice.pdf và Invoice2.pdf vào một file zip", "Invoice.pdf Invoice2.pdf", {"office_package_files"}, files("Invoice.pdf", "Invoice2.pdf"),
     ("combine_files", {"file_ids": ["@Invoice.pdf", "@Invoice2.pdf"], "into": "zip"})),
    ("held", "Search the web for how solar panels are recycled", "Tìm trên web cách tái chế tấm pin mặt trời", "none", {"web_research", "web_search_advanced"}, lambda c: True,
     ("web_research", {"query": "solar panel recycling"})),
    ("held", f"Read the Phone and Address on {URL}contact", f"Đọc Phone và Address trên {URL}contact", "none", {"web_extract_data"}, args(urls=[URL + "contact"], fields=["Phone", "Address"]),
     ("check_web_pages", {"urls": [URL + "contact"], "fields": ["Phone", "Address"]})),
]
