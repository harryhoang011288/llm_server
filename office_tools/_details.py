"""Which rows of a table are data. Adding a "Tổng cộng" row to the rows it sums up counts everything twice."""
import re
import unicodedata
from decimal import Decimal
from math import isclose

from . import _xlsx

_BLANK = (None, "")
_NO_RESULT = (_xlsx.UNKNOWN, _xlsx.ERROR)
_QUICK = re.compile(r"t[oổ]|c[oộ]|sum", re.I)  # most cells are no label at all
# A row that starts with one of these is a total ...
_TOTAL = r"(?:grand |overall |sub[ -]?)?totals?|tổng(?: cộng| số)?|cộng|tong (?:cong|so)"
_SURE = re.compile(rf"(?:{_TOTAL})(?: ?[/|-] ?(?:{_TOTAL}))*")
# ... and one that starts or ends like these can be one ("Tổng tháng 1", "North Total"): its numbers show it.
_MAYBE = re.compile(r"(?:(?:sub[ -]?)?totals?|sum|tổng|tong|cộng|cong)\b|.*\b(?:(?:sub[ -]?)?total|tổng(?: cộng)?)$")


def _label(text):
    """'TỔNG CỘNG (VNĐ):' -> 'tổng cộng'"""
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", unicodedata.normalize("NFC", text).casefold())
    return " ".join(text.split()).strip(" :.*-–")


def names_total(value):
    return isinstance(value, str) and bool(_MAYBE.match(_label(value)))


def asked(value, totals):
    """Whether a filter value is the label of one of these total rows, so that the row itself is wanted."""
    return names_total(value) and any(_label(value) in _label(name) for name, _ in totals)


def _find(rows):
    """{row number: (its label, whether the label is enough)}"""
    found = {}
    for i, row in enumerate(rows):
        first = True
        for v in row:
            if v in _BLANK:
                continue
            if isinstance(v, str) and len(v) < 100 and _QUICK.search(v):
                text = _label(v)
                sure = bool(_SURE.fullmatch(text))
                if sure or first and _MAYBE.match(text):
                    found[i] = v, sure and first
                    break
            first = False
    return found


def split(rows, read):
    """(the data rows, [(label, {column: number})] of the total rows). `read(column, value)`: a cell's number or None.

    Without a clear label, a row is only a total if one of its numbers is the sum of rows above it or of all others.
    Rows without any number below the last total are notes and signatures, not data."""
    def numbers(row):
        return {i: float(n) for i, v in enumerate(row) if v not in _BLANK and (n := read(i, v)) is not None}

    marks = _find(rows)
    end = next((i for i in reversed(range(len(rows))) if len(rows) - i > 20 or numbers(rows[i])), 0)
    if end > 1 and end not in marks:  # a sum below the table without any label
        filled = sum(v not in _BLANK for v in rows[end])
        if filled == len(numbers(rows[end])) and filled < sum(v not in _BLANK for v in rows[end - 1]):
            marks[end] = "", False
    if not marks:
        return rows, []
    marked = {i: numbers(rows[i]) for i in marks}
    columns = sorted({c for own in marked.values() for c in own})

    sums, count = dict.fromkeys(columns, 0.0), 0
    starts = [(0, dict(sums))]  # where a group of rows begins: the first row and the one after each total
    data, totals, unproven = [], {}, []
    for i, row in enumerate(rows):
        own = marked.get(i)
        if own or i in marks and any(v in _NO_RESULT for v in row):
            label, sure = marks[i]
            above = next((_label(str(v)) for v in data[-1] if v not in _BLANK), "") if data else ""
            if sure or any(n and isclose(n, sums[c] - before[c], rel_tol=1e-4)
                           and (count - at > 1 or count - at == 1 and above and above in _label(label))
                           for at, before in (*reversed(starts[-100:]), starts[0]) for c, n in own.items()):
                totals[i] = own
                starts.append((count, dict(sums)))
                continue
            unproven.append((i, len(data)))
        for c in columns:
            if c < len(row) and row[c] not in _BLANK and (n := read(c, row[c])) is not None:
                sums[c] += float(n)
        count += 1
        data.append(row)
    for i, at in unproven:  # a total above the rows it sums up
        if count > 2 and any(n and isclose(n, sums[c] - n, rel_tol=1e-4) for c, n in marked[i].items()):
            totals[i] = marked[i]
            data[at] = None
    if end in totals:
        data = data[:len(data) - (len(rows) - 1 - end)]
    data = [row for row in data if row is not None]
    if not data:
        return rows, []
    return data, [(" ".join(marks[i][0].split())[:60], totals[i]) for i in sorted(totals)]


def note(totals, header):
    """What `split` left out, for the user."""
    if not totals:
        return ""
    names = [f'"{name}"' for name, _ in totals if name]
    own = ", ".join(f"{' '.join(str(header[c]).split())[:40]} {int(n) if n == int(n) else n:,}"
                    for c, n in list(totals[-1][1].items())[:4])
    if len(totals) == 1:
        return (f"Left out the total row {names[0] if names else 'at the end'}{own and f' ({own})'}, "
                "so nothing is counted twice")
    more = ", …" if len(names) > 3 else ""
    return (f"Left out {len(totals)} total rows ({', '.join(names[:3])}{more}), so nothing is counted twice" +
            (own and f". The last one says {own}"))


# ------------------------------------------------------------------ the total row of a new table

# Nobody adds up these numbers, nor a price next to the amounts it led to.
_ALONE = re.compile(r"\b(?:year|age|id|code|no|phone|rate|average|avg|balance)\b|\b(?:năm|mã|stt|sđt|tuổi)\b|điện thoại|"
                    r"tỷ lệ|trung bình|số dư")
_PRICE = re.compile(r"\bprice\b|đơn giá|^giá\b")
_AMOUNT = re.compile(r"\b(?:total|amount)\b|thành tiền|tổng")
_MINUS = re.compile(r"\b(?:discount|refund|deposit|less|paid)\b|giảm giá|chiết khấu|đặt cọc|tạm ứng|đã (?:trả|thanh toán)")
_VIETNAMESE = re.compile("[ăđơưạ-ỹ]", re.I)


def own_total(rows, read):
    """(the numbers of the data rows, the number of the last row if it is their total, else None)"""
    data = {id(row) for row in split(rows, read)[0]}
    own = None
    for i in reversed(range(len(rows))):
        numbers = any(read(c, v) is not None for c, v in enumerate(rows[i]) if v not in _BLANK)
        if numbers and id(rows[i]) in data:
            break
        if numbers or names_total(next((v for v in rows[i] if v not in _BLANK), "")):
            own = i
            break
    return [i for i, row in enumerate(rows) if id(row) in data and i != own], own


def sums(header, rows, read, add):
    """The total row of a new table: (its place in the rows, its label if it has to be added, {column: (rows to add up,
    rows to take away, result) or None for no number}), or None without one.

    Models add up in their heads, and the total they write is often a bit off. So a number close to the sum becomes
    the real one. Another number is no sum: an average, or the rows contain subtotals. `add`: make a total row if the
    table has none."""
    data, own = own_total(rows, read)
    width = max(map(len, rows), default=0)

    def number(i, c):
        v = rows[i][c] if c < len(rows[i]) else None
        return None if v in _BLANK else read(c, v)

    written = {} if own is None else {c: n for c in range(1, width) if (n := number(own, c)) is not None}
    if not written and not add:
        return None
    names = [_label(str(v or "")) for v in header] + [""] * width
    amounts = any(map(_AMOUNT.search, names))
    found = {}
    for c in written or range(1, width):
        numbers = {i: Decimal(str(n)) for i in data if (n := number(i, c)) is not None}
        if not numbers or len(numbers) * 2 < sum(c < len(rows[i]) and rows[i][c] not in _BLANK for i in data):
            continue
        everything, less = sum(numbers.values()), []
        if written:
            minus = [i for i, n in numbers.items()
                     if n > 0 and _MINUS.search(_label(" ".join(v for v in rows[i] if isinstance(v, str))))]
            wanted = Decimal(str(written[c]))
            total, less = min([(everything, []), (everything - 2 * sum(numbers[i] for i in minus), minus)],
                              key=lambda option: abs(option[0] - wanted))
            if abs(total - wanted) > abs(total) * Decimal("0.3"):
                if not wanted:
                    found[c] = None
                continue
            everything = total
        elif _ALONE.search(names[c]) or amounts and _PRICE.search(names[c]) and not _AMOUNT.search(names[c]):
            continue
        found[c] = [i for i in data if i not in less], less, float(everything)
    if not any(found.values()):
        return None
    text = " ".join(str(v) for row in [header, *rows] for v in row if isinstance(v, str))
    label = None if own is not None else "Tổng cộng" if _VIETNAMESE.search(text) else "Total"
    return len(rows) if own is None else own, label, found


def formula(column, rows, less):
    """=SUM(B2:B4,B6:B9)-B5 for the rows 2 to 4 and 6 to 9 without row 5"""
    spans = []
    for r in rows:
        if spans and spans[-1][1] == r - 1:
            spans[-1][1] = r
        else:
            spans.append([r, r])
    return "=SUM(" + ",".join(f"{column}{a}:{column}{b}" for a, b in spans) + ")" + "".join(f"-{column}{r}" for r in less)


def put_sums(ws, first, found):
    """Write what `sums` found. `first`: the row of the first data row in the sheet. Returns {cell: its result}."""
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    place, label, columns = found
    results = {}
    if label:
        ws.cell(first + place, 1, label)
    for c, parts in columns.items():
        cell = ws.cell(first + place, c + 1)
        cell.value = None
        if parts:
            add, less, result = parts
            cell.value = formula(get_column_letter(c + 1), [first + i for i in add], [first + i for i in less])
            results[cell.coordinate] = result
    for cell in ws[first + place]:
        cell.font = Font(bold=True)
    return results
