"""Source-labelled invoice extraction, reconciliation and a bounded Excel Gantt chart."""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import Field

from llmserver.office_mcp import tool
from . import _numbers
from ._mcp_files import FileId
from ._mcp_pdf import recognize_page
from ._mcp_reports import pdf
from ._mcp_review import sources
from ._mcp_tables import create, details, noted, put, require, save_book, table, usual
from .analyze_table import _date, _read_dates


def amount(value, currency="", thousands=None):
    """The exact number, or None for a person to check. 25.000 is 25 thousand in VND. In another currency
    `thousands` tells what its dot marks, or None if that is not known."""
    text = str(value).strip()
    if isinstance(value, str):
        if currency == "VND" or thousands or _numbers.dong(text):
            text = _numbers.plain(text + "₫", bool(thousands)) or text
        elif thousands is None and _numbers.UNCLEAR.fullmatch(text):
            return None
    if re.fullmatch(r"-?(?:\d{1,14}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,4})?", text):
        return Decimal(text.replace(",", ""))


def labelled(text, pattern):
    found = re.search(r"^[ \t]*(?:" + pattern + r")[ \t]*(?:[:=#][ \t]*|[ \t]+)([^\n]+)$", text, re.I | re.M)
    return found[1].strip()[:300] if found else ""


@tool(writes=True)
def invoice_extract(store, file_ids: Annotated[list[FileId], Field(min_length=1, max_length=10)],
                    filename: str = "Invoices.xlsx"):
    """Extract labelled invoice number, vendor, date, total and currency. One invoice per PDF. OCR textless pages."""
    rows = [["Invoice", "Vendor", "Date", "Total", "Currency", "Source", "Review"]]
    scanned = 0
    for f in sources(store, file_ids):
        pages = pdf(store, f["id"]).pages
        require(1 <= len(pages) <= 10, "Use invoices of up to 10 pages each.")
        notes, parts = [], []
        for n, page in enumerate(pages, 1):
            text = page.extract_text() or ""
            if not text.strip():
                scanned += 1
                require(scanned <= 5, "Use up to five scanned pages per batch.")
                result = recognize_page(store, f["id"], n)
                text = result["text"]
                notes.append(f"Verify OCR page {n}")
            parts.append(text)
        text = "\n".join(parts)
        key = labelled(text, r"invoice(?:\s+(?:number|no\.?|id)|(?=\s*[:=#]))|số hóa đơn")
        vendor = labelled(text, r"vendor|supplier|seller|nhà cung cấp")
        day = labelled(text, r"(?:invoice )?date|ngày")
        raw = labelled(text, r"grand total|amount due|total due|tổng cộng") or labelled(text, r"total")
        code = labelled(text, "currency").upper()
        currency = re.search(r"\b[A-Z]{3}\b|[$€£]", raw)
        if _numbers.dong(raw):
            code = "VND"
        elif currency:
            code = currency[0]
            raw = raw.replace(code, "").strip()
        money = amount(raw, code)
        for label, value in zip(rows[0], [key, vendor, day, money, code]):
            if value is None or value == "":
                notes.append("Check " + label)
        rows.append([key, vendor, day, str(money) if money is not None else raw, code, f["name"], ", ".join(notes)])
    review = sum(bool(row[-1]) for row in rows[1:])
    return {**create(store, rows, filename), "summary": f"{len(rows)-1} invoices, {review} flagged for review."}


def ledger(store, fid):
    headers, records = table(store, fid)
    records, left_out = details(headers, records)
    keys, amounts, currencies = (usual(headers, k) for k in ("reference", "amount", "currency"))
    require(len(keys) == len(amounts) == 1, "Use one Invoice or Receipt column (Số hóa đơn) and one Total or Amount "
            f"column (Số tiền). {store.get(fid)['name']} has {', '.join(headers)}.")
    key, value = keys[0], amounts[0]
    review = next((i for i, h in enumerate(headers) if h.casefold() == "review"), None)
    require(0 < len(records) <= 5000, "Use 1–5000 rows.")
    thousands, unclear = _numbers.Dots(headers, records).column(value)
    grouped = defaultdict(list)
    for row in records:
        code = str(row[key]).strip()
        require(row[key] is not None and code, "Every row needs a reference.")
        currency = str(row[currencies[0]] or "").strip().upper() if currencies else ""
        note = row[review] if review is not None else ""
        cell, money = row[value], amount(row[value], currency, thousands)
        if isinstance(cell, str) and money is not None and str(money) != cell.strip().replace(",", ""):
            cell = int(money) if money == int(money) else float(money)  # 25.000 ₫ is saved as the number 25000
        grouped[code].append((cell, money, currency, note))
    return grouped, [unclear, left_out]


@tool(writes=True)
def expense_reconcile(store, expense_file_id: FileId, payment_file_id: FileId, filename: str = "Reconciliation.xlsx"):
    """Match two tables by Invoice or Receipt ID. Report duplicate, unmatched, flagged and discrepant amounts."""
    require(expense_file_id != payment_file_id, "Choose two different files.")
    left, unclear = ledger(store, expense_file_id)
    right, unclear_too = ledger(store, payment_file_id)
    rows = [["Reference", "Expense", "Payment", "Expense currency", "Payment currency", "Status", "Difference"]]
    for key in dict.fromkeys([*left, *right]):
        a, b = left[key], right[key]
        x, spent, u, note = a[0] if a else (None, None, "", "")
        y, paid, v, warning = b[0] if b else (None, None, "", "")
        delta = None
        if len(a) > 1 or len(b) > 1:
            status = f"Duplicate ({len(a)} expenses, {len(b)} payments)"
        elif not a or not b:
            status = "Missing expense" if not a else "Missing payment"
        elif u != v:
            status = "Check currency"
        elif note or warning or spent is None or paid is None:
            status = "Review source"
        else:
            delta = paid-spent
            status = "Matched" if delta == 0 else "Amount mismatch"
        rows.append([key, x, y, u, v, status, str(delta) if delta is not None else None])
    count = sum(row[5] != "Matched" for row in rows[1:])
    return {**create(store, rows, filename), "summary": f"Checked {len(rows)-1} references. Flagged {count} for review.",
            **noted(*unclear, *unclear_too)}


@tool(writes=True)
def project_timeline(store, file_id: FileId, filename: str = "Timeline.xlsx"):
    """Create an Excel Gantt chart from the supplied project table with Task, Start, End and optional Owner columns."""
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill, Font
    from openpyxl.utils import get_column_letter
    headers, records = table(store, file_id)
    where = [usual(headers, k) for k in ("task", "owner", "start", "end")]
    require([len(w) for w in where] in ([1, 0, 1, 1], [1, 1, 1, 1]) and 1 <= len(records) <= 300,
            "Provide Task, Start, End and optionally Owner (Công việc, Bắt đầu, Kết thúc, Người phụ trách) for 1–300 tasks. "
            f"The file has {', '.join(headers)}.")
    records = [list(row) for row in records]
    unclear = [note for _, note in _read_dates(headers, records).values()]
    tasks = []
    for i, row in enumerate(records, 2):
        name, owner, start, end = (row[w[0]] if w else None for w in where)
        start, end = _date(start), _date(end)
        require(start and end, f"Use dates such as 2026-08-15 or 15/08/2026 on row {i}.")
        start, end = start.date(), end.date()
        require(name and start <= end, f"Check task or date order on row {i}.")
        tasks.append([name, owner, start, end, (end-start).days+1])
    first, last = min(t[2] for t in tasks), max(t[3] for t in tasks)
    monday = first-timedelta(days=first.weekday())
    weeks = (last-monday).days//7+1
    require(weeks <= 104, "Use a project spanning up to 104 weeks.")
    book = Workbook()
    ws = book.active
    ws.title = "Weekly timeline"
    ws.freeze_panes = "F2"
    put(ws, [["Task", "Owner", "Start", "End", "Days", *[monday+timedelta(weeks=i) for i in range(weeks)]], *tasks])
    for i, cell in enumerate(ws[1], 1):
        cell.fill = PatternFill("solid", fgColor="153957")
        cell.font = Font(bold=True, color="FFFFFF")
        ws.column_dimensions[get_column_letter(i)].width = 34 if i == 1 else 16
    for i, (_, _, a, b, _) in enumerate(tasks, 2):
        for w in range((a-monday).days//7, (b-monday).days//7+1):
            cell = ws.cell(i, w+6)
            cell.fill = PatternFill("solid", fgColor="ECB640" if a == b else "16857B")
            if a == b:
                cell.value = "Milestone"
    return {**save_book(store, book, filename), "summary": f"{len(tasks)} tasks over {weeks} weeks.", **noted(*unclear)}
