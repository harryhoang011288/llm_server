"""Source-labelled invoice extraction, reconciliation and a bounded Excel Gantt chart."""
import re
import unicodedata
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import Field

from llmserver.office_base import require, tool
from llmserver.office_excel_language import fold
from . import _dates, _numbers
from ._fields import FileId
from ._mcp_pdf import recognize_page
from ._mcp_reports import pdf
from ._mcp_review import sources
from ._order import one_name
from ._tables import create, data_rows, noted, put, save_book, table


# The usual names of the columns in a plan, without accents. The first one that a table has counts.
_PLAN = {
    "task": ("task", "task name", "activity", "cong viec", "ten cong viec", "noi dung cong viec", "hang muc", "nhiem vu", "dau viec"),
    "owner": ("owner", "assignee", "assigned to", "responsible", "nguoi phu trach", "phu trach", "nguoi thuc hien",
              "nguoi chiu trach nhiem"),
    "start": ("start", "start date", "begin", "bat dau", "ngay bat dau", "tu ngay"),
    "end": ("end", "end date", "finish", "finish date", "ket thuc", "ngay ket thuc", "den ngay", "due", "due date", "deadline",
            "han chot", "han hoan thanh", "ngay hoan thanh", "han"),
}


def names(headers):
    """The headers to compare with usual names: 'Tổng tiền (VNĐ)' -> 'tong tien'"""
    plain = (re.sub(r"\([^()]*\)|\[[^][]*\]", " ", fold(unicodedata.normalize("NFC", h))) for h in headers)
    return [" ".join(name.split()).strip(" .:") for name in plain]


def amount(value, currency="", thousands=None):
    """The exact number, or None for a person to check. 25.000 is 25 thousand in VND. In another currency
    `thousands` tells what its dot marks, or None if that is not known."""
    text = str(value).strip()
    if isinstance(value, str):
        if re.fullmatch(r"-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}", _numbers.bare(text)):
            text = _numbers.plain(text, True) or text
        elif currency == "VND" or thousands or _numbers.dong(text):
            text = _numbers.plain(text + "₫", bool(thousands)) or text
        elif thousands is None and _numbers.UNCLEAR.fullmatch(text):
            return None
    if re.fullmatch(r"-?(?:\d{1,14}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,4})?", text):
        return Decimal(text.replace(",", ""))


def invoice_fields(text, notes):
    """Look up labels without accents, retaining the original values and signalling ambiguous fields."""
    text = unicodedata.normalize("NFC", text)
    words = fold(text)

    def labelled(label, pattern):
        matches = re.finditer(r"^[ \t]*(?:" + pattern + r")(?:[ \t]*[:=#][ \t]*|[ \t]+)([^\n]+)$", words, re.M)
        values = {text[m.start(1):m.end(1)].strip() for m in matches}
        if len(values) > 1:
            notes.append("Conflicting " + label)
            return ""
        return next(iter(values), "")[:300]

    key = labelled("Invoice", r"invoice(?: +(?:number|no\.?|id)|(?=[ \t]*[:=#]))|(?:so|ma) hoa don|so hd")
    vendor = labelled("Vendor", r"vendor|supplier|seller|nha cung cap|(?:ten )?(?:don vi|nguoi|ben) ban(?: hang)?")
    day = labelled("Date", r"(?:invoice )?date|ngay(?: (?:lap|xuat)(?: hoa don)?| hoa don|(?=[ \t]*[:=#]| +\d))")
    raw = labelled("Total", r"grand total|amount due|total due|tong (?:(?:cong )?(?:so )?tien thanh toan|cong)")
    if not raw and "Conflicting Total" not in notes:
        raw = labelled("Total", r"total|tong (?:so )?tien(?=[ \t]*[:=#]| +\d)")
    code = labelled("Currency", r"currency|(?:loai |don vi )?tien te").upper()
    if _numbers.dong(code):
        code = "VND"
    sign = re.search(r"\b[A-Z]{3}\b|[$€£]", raw)
    unit = "VND" if _numbers.dong(raw) else sign[0] if sign else ""
    if unit:
        if code and code != unit:
            notes.append("Conflicting Currency")
        if unit != "VND":
            raw = raw.replace(unit, "").strip()
        code = unit
    money = amount(raw, code)
    for label, value in zip(("Invoice", "Vendor", "Date", "Total", "Currency"), [key, vendor, day, money, code]):
        if value is None or value == "":
            notes.append("Check " + label)
    return [key, vendor, day, str(money) if money is not None else raw, code]


@tool(writes=True)
def invoice_extract(store, file_ids: Annotated[list[FileId], Field(min_length=1, max_length=10)],
                    filename: str = "Invoices.xlsx"):
    """Extract labelled invoice number, vendor, date, total and currency. One invoice per PDF, PNG or JPEG."""
    rows = [["Invoice", "Vendor", "Date", "Total", "Currency", "Source", "Review"]]
    scanned = 0
    for f in sources(store, file_ids):
        image = f["name"].lower().endswith((".png", ".jpg", ".jpeg"))
        pages = [None] if image else pdf(store, f["id"]).pages
        require(1 <= len(pages) <= 10, "Use invoices of up to 10 pages each.")
        notes, parts = [], []
        for n, page in enumerate(pages, 1):
            text = "" if page is None else page.extract_text() or ""
            if not text.strip():
                scanned += 1
                require(scanned <= 5, "Use up to five scanned pages per batch.")
                result = recognize_page(store, f["id"], n)
                text = result["text"]
                notes.append(f"Verify OCR page {n} ({result['language']})")
                if result["truncated"]:
                    notes.append("OCR text truncated")
            parts.append(text)
        fields = invoice_fields("\n".join(parts), notes)
        rows.append([*fields, f["name"], ", ".join(notes)])
    review = sum(bool(row[-1]) for row in rows[1:])
    return {**create(store, rows, filename), "summary": f"{len(rows)-1} invoices, {review} flagged for review."}


def ledger(store, fid, split_payments=False):
    headers, records, left_out = data_rows(store, fid)
    columns = names(headers)

    def column(options, label, optional=False):
        matches = [i for i, h in enumerate(columns) if h in options]
        if not matches and optional:
            return None
        require(len(matches) == 1, f"Use one {label} column. {store.get(fid)['name']} has {', '.join(headers)}.")
        return matches[0]

    key = column({"invoice", "invoice number", "invoice id", "receipt", "receipt id", "reference",
                  "so hoa don", "ma hoa don", "so hd", "ma bien lai", "so bien lai", "ma tham chieu"}, "Invoice or Receipt")
    value = column({"total", "amount", "paid", "payment", "so tien", "tong tien", "tong cong", "thanh toan",
                    "da thanh toan", "so tien thanh toan", "tong tien thanh toan"}, "Total or Amount")
    unit = column({"currency", "tien te", "loai tien", "loai tien te", "don vi tien te"}, "Currency", optional=True)
    review = column({"review", "kiem tra", "can kiem tra"}, "Review", optional=True)
    if split_payments:
        payment = column({"payment id", "transaction id", "ma thanh toan", "ma giao dich"}, "Payment ID or Transaction ID")
        ids = [str(row[payment]).strip().casefold() for row in records if row[payment] is not None]
        require(all(ids) and len(set(ids)) == len(records), "Split payments require unique, nonblank payment IDs.")
    require(0 < len(records) <= 5000, "Use 1–5000 rows.")
    thousands, unclear = _numbers.Dots(headers, records).column(value)
    grouped = defaultdict(list)
    for row in records:
        code = str(row[key]).strip()
        require(row[key] is not None and code, "Every row needs a reference.")
        currency = str(row[unit] or "").strip().upper() if unit is not None else ""
        if _numbers.dong(currency):
            currency = "VND"
        note = row[review] if review is not None else ""
        if currency and currency != "VND" and _numbers.dong(str(row[value])):
            note = "Check currency"
        cell, money = row[value], amount(row[value], currency, thousands)
        if isinstance(cell, str) and money is not None and str(money) != cell.strip().replace(",", ""):
            cell = int(money) if money == int(money) else str(money)  # Do not round through binary floating point.
        grouped[code].append((cell, money, currency, note))
    return grouped, ". ".join(filter(None, (unclear, left_out)))


def references(*ledgers):
    """[(a reference, its rows in each table)]. "inv-1 " is INV-1."""
    found = {}
    for n, grouped in enumerate(ledgers):
        for code, rows in grouped.items():
            entry = found.setdefault(one_name(code), [code, *([] for _ in ledgers)])
            entry[n + 1] += rows
    return found.values()


@tool(writes=True)
def expense_reconcile(store, expense_file_id: FileId, payment_file_id: FileId, filename: str = "Reconciliation.xlsx",
                      split_payments: bool = False):
    """Match expenses by invoice. Only sum split payments with unique transaction IDs and matching currencies."""
    require(expense_file_id != payment_file_id, "Choose two different files.")
    left, unclear = ledger(store, expense_file_id)
    right, unclear_too = ledger(store, payment_file_id, split_payments)
    rows = [["Reference", "Expense", "Payment", "Expense currency", "Payment currency", "Status", "Difference"]]
    if split_payments:
        rows[0].append("Payment count")
    for written, a, b in references(left, right):
        x, spent, u, note = a[0] if a else (None, None, "", "")
        y, paid, v, warning = b[0] if b else (None, None, "", "")
        delta = None
        if split_payments and len(b) > 1:
            # Never present a single instalment as the total for a failed match.
            if not v or any(unit != v for _, _, unit, _ in b):
                y, paid, v, warning = None, None, "", "Check currency"
            elif any(n is None or n <= 0 or flag for _, n, _, flag in b):
                y, paid, warning = None, None, "Review source"
            else:
                paid = sum(n for _, n, _, _ in b)
                y = str(paid)
        if len(a) > 1 or (len(b) > 1 and not split_payments):
            status = f"Duplicate ({len(a)} expenses, {len(b)} payments)"
        elif not a or not b:
            status = "Missing expense" if not a else "Missing payment"
        elif u != v or warning == "Check currency":
            status = "Check currency"
        elif note or warning or spent is None or paid is None:
            status = "Review source"
        else:
            delta = paid-spent
            status = "Matched" if delta == 0 else "Amount mismatch"
        rows.append([written, x, y, u, v, status, str(delta) if delta is not None else None])
        if split_payments:
            rows[-1].append(len(b))
    count = sum(row[5] != "Matched" for row in rows[1:])
    return {**create(store, rows, filename), "summary": f"Checked {len(rows)-1} references. Flagged {count} for review.",
            **noted(unclear, unclear_too)}


@tool(writes=True)
def project_timeline(store, file_id: FileId, filename: str = "Timeline.xlsx"):
    """Create an Excel Gantt chart from the supplied project table with Task, Start, End and optional Owner columns."""
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill, Font
    from openpyxl.utils import get_column_letter
    headers, records = table(store, file_id)
    columns = names(headers)
    where = {k: next((columns.index(name) for name in usual if name in columns), None) for k, usual in _PLAN.items()}
    order, notes = _dates.Order(headers, records), []
    require(None not in (where["task"], where["start"], where["end"]) and 1 <= len(records) <= 300,
            "Provide Task, Start, End and optionally Owner (Công việc, Bắt đầu, Kết thúc, Người phụ trách) for 1–300 tasks. "
            f"The file has {', '.join(headers)}.")
    first_day = {}
    for k in ("start", "end"):
        first_day[k], note = order.column(where[k])
        notes.append(note)
    tasks = []
    for i, values in enumerate(records, 2):
        row = {k: values[at] for k, at in where.items() if at is not None}
        start, end = (_dates.read(row[k], first_day[k]) for k in ("start", "end"))
        require(start and end, f"Check the dates on row {i}. Write them like 2026-01-31.")
        start, end = start.date(), end.date()
        require(row["task"] and start <= end, f"Check task or date order on row {i}.")
        tasks.append([row["task"], row.get("owner"), start, end, (end-start).days+1])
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
    return {**save_book(store, book, filename), "summary": f"{len(tasks)} tasks over {weeks} weeks.", **noted(*notes)}
