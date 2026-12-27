"""Numbers written as text. In Vietnam and much of Europe 25.000 is 25 thousand, in English it is 25 with decimals."""
import csv
import io
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from functools import cached_property
from itertools import islice

# An amount in đồng has no decimals (the currency has no smaller unit) ...
_DONG = re.compile(r"₫|(?<![^\W\d_])(?:đ|vn[dđ]|đồng)(?![^\W\d_])", re.I)
# ... but one in "triệu đồng" (millions) can have them.
_SCALE = re.compile(r"\b(?:nghìn|ngàn|triệu|tỷ|tỉ|thousand|million|billion)\b", re.I)
# Letters only Vietnamese has (or their combining marks), and common words without them.
VIETNAMESE = re.compile("[đơư\u0309\u031b\u0323\u1ea0-\u1ef9]|\\b(?:VND|giá|ngày|doanh thu|chi phí)\\b", re.I)
_SIGNS = "$€£¥₫₩₹"
_SIGNED = re.compile(rf"([-+])\s*(?=[{_SIGNS}])")
_WORD = re.compile(r"^(?:vn[dđ]|đ)\s*(?=[-+\d])|(?<=\d)\s*(?:vn[dđ]|đồng|đ)$", re.I)
_USD = re.compile(r"^usd\s*(?=[-+\d])|(?<=\d)\s*usd$", re.I)
_PRICED = re.compile(rf"[-+(]*\s*([{_SIGNS}]|usd|vn[dđ]|đ)?\s*[-+]?\d[\d.,\s]*([{_SIGNS}]|usd|vn[dđ]|đồng|đ)?\)?", re.I)
_GROUPS = re.compile(r"[-+]?\d{1,3}(?:[.,]\d{3})+")
# Not amounts: a phone number or ID that starts with 0 (090.123.456), an IP address (192.168.100.200).
_CODE = r"0\d{0,2}(?:\.\d{3}){2,}|(?:\d\d?|1\d\d|2[0-5]\d)(?:\.(?:1\d\d|2[0-5]\d)){3}"
_KIND = re.compile(rf"(?!(?:{_CODE})$)" + r"""[-+]?(?:
    (?P<comma>\d{1,3}(?:\.\d{3}){2,}(?:,\d+)?|\d{1,3}(?:\.\d{3})+,\d+|\d+,\d\d?(?:\s*%)?)      # 1.200.000 1.234,5 12,5
    |(?P<unclear>[1-9]\d{0,2}\.\d{3})                                                         # 25.000
    |(?P<point>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+(?:\s*%)?|\d{1,3}(?:,\d{3}){2,})                 # 12.5 0.125 1,234.50
    )""", re.X)
UNCLEAR = re.compile(r"[-+]?[1-9]\d{0,2}\.\d{3}")
ENGLISH = re.compile(r"[-+]?(?:\d{1,3}(?:[,\s]\d{3})+|\d+)(?:\.\d+)?")
SWAP = str.maketrans(".,", ",.")


# How a translation can write a small number. "Thứ 2" is Monday. "Năm" alone is mostly a year.
_SAID = {1: "one|first|january|jan|sunday|một|nhất|giêng", 2: "two|both|second|twice|february|feb|monday|hai|nhì", 3: "three|third|march|mar|tuesday|ba", 4: "four|fourth|april|apr|wednesday|bốn|tư",
         5: "five|fifth|may|thursday|tháng năm|thứ năm", 6: "six|sixth|june|jun|friday|sáu", 7: "seven|seventh|july|jul|saturday|bảy", 8: "eight|eighth|august|aug|tám",
         9: "nine|ninth|september|sept?|chín", 10: "ten|tenth|october|oct|mười", 11: "eleven|eleventh|november|nov|mười một", 12: "twelve|twelfth|december|dec|mười hai|chạp"}
_NAMED = re.compile(r"(?<!\w)(?:tháng|thứ|quý|month)\s+0?(\d\d?)(?!\w)|\d[/.-]0?(\d\d?)[/.-]\d", re.I)       # in French, say, a word that isn't above


def kept(text, translation):
    """Whether a translation has the numbers of the text: "ngày 5 tháng 3" is also "March 5"."""
    was, now = (Counter(n.lstrip("0") or "0" for n in re.findall(r"\d+", re.sub(r"(?<=\d)[.,\s](?=\d{3}(?!\d))", "", t))) for t in (text, translation))
    here, there = ({str(n) for n, words in _SAID.items() if re.search(rf"(?<!\w)(?:{words})(?!\w)", t, re.I)} for t in (text, translation))
    return set(was - now) <= there | {n for pair in _NAMED.findall(text) for n in pair if n} and set(now - was) <= here


def dong(text):
    return bool(_DONG.search(text))


def currency_of(value):
    """The sign of the currency that an amount is written with, "" if it has none."""
    if not isinstance(value, str) or value[:1].isdigit() and value[-1:].isdigit():
        return ""  # nothing but a number, as most cells
    m = _PRICED.fullmatch(value.strip())
    mark = (m[1] or m[2] or "").casefold() if m else ""
    return "₫" if mark and dong(mark) else "$" if mark == "usd" else mark


def bare(text):
    """'-$40' -> '-40', '25.000 VND' -> '25.000': without its currency, keeping a minus in front of it."""
    text = text.strip().replace("\u2212", "-")
    sign = _SIGNED.match(text)
    t = (text[sign.end():] if sign else text).strip(_SIGNS + " ")
    if t[:1].isalpha() or t[-1:].isalpha():
        t = _WORD.sub("", t)
    t = t.strip()
    return sign[1] + t if sign else t


def english(text, thousands=False):
    """The number in English style: '25.000 ₫' -> '25,000', and '1.234,5' -> '1,234.5' if dots mark thousands."""
    t = bare(text)
    if t != text and _GROUPS.fullmatch(t) and dong(text):
        return t.replace(".", ",")
    return t.translate(SWAP) if thousands and not (t.count(".") > 1 and re.fullmatch(_CODE, t)) else t


def plain(text, thousands=False):
    """'25.000 ₫' -> '25000', '1,234.5' -> '1234.5'. None if it isn't a number."""
    t = english(text, thousands)
    return re.sub(r"[,\s]", "", t) if ENGLISH.fullmatch(t) else None


def typed(text, thousands):
    """Whether dots mark thousands in a number from a request. 100.000 is read like the file (`thousands`),
    but 1,000 is a thousand and 12.5 a decimal in any file."""
    t = bare(text).rstrip("% ")
    return thousands if UNCLEAR.fullmatch(t) else not ENGLISH.fullmatch(t)


def separator(text):
    """What separates the cells of a CSV file: the sign that gives its first rows the same number of columns, and the
    most. Excel writes ";" where numbers have a decimal comma."""
    text = text[:20000].rpartition("\n")[0] or text  # without a line that is cut off

    def columns(sign):
        try:
            widths = {len(row) for row in islice(csv.reader(io.StringIO(text), delimiter=sign), 20) if row}
        except csv.Error:
            return 0
        return widths.pop() if len(widths) == 1 and widths != {1} else 0
    return max(",;\t|", key=columns)


class Header(list):
    """The names of a table's columns. `likely`: see Dots. `formats`: how Excel shows the numbers of each column.
    `note`: what of the sheet was left out."""
    likely, formats, note = False, (), ""


class Dots:
    """Finds out per column whether dots mark thousands. `likely`: the answer for a file that doesn't show it.
    `vietnamese`: the request is in Vietnamese, which settles 25.000 in a file without English amounts."""

    def __init__(self, header, rows, likely=False, vietnamese=False):
        self.header, self.rows, self.likely = header, rows, likely or getattr(header, "likely", False)
        self.vietnamese = vietnamese

    @cached_property
    def _table(self):
        """(numbers like 1.200.000 or 12,5, numbers like 1,234.50, Vietnamese text) in the table's first rows."""
        texts = [v for row in (self.header, *self.rows[:1000]) for v in row if isinstance(v, str)]
        kinds = [m for m in map(_KIND.fullmatch, map(bare, texts)) if m]
        return (any(m["comma"] for m in kinds), any("," in (m["point"] or "") for m in kinds),
                any(map(VIETNAMESE.search, texts)))

    def column(self, i, *more):
        """(True if dots mark thousands, a note for the user if that is a guess, None if nothing needed it).
        `more` is text to read like this column, such as the number in a filter. The note also tells of two currencies."""
        thousands, note = self._style(i, more)
        found = list(dict.fromkeys(c for row in self.rows if (c := currency_of(row[i]))))
        if len(found) > 1:
            mixed = f'{self._name(i)} has amounts in {" and ".join(found)}. They were not converted'
            note = f"{note}. {mixed}" if note else mixed
        return thousands, note

    def values(self, i):
        return (row[i] for row in self.rows)

    def _name(self, i):
        return " ".join(str(self.header[i]).split())[:60]

    def _style(self, i, more):
        first = point = None
        currency, hundreds = False, True
        for v in (*(row[i] for row in self.rows), *more):
            m = isinstance(v, str) and (_KIND.fullmatch(v) or _KIND.fullmatch(bare(parts(v)[0])))
            if not m:
                continue
            if m["comma"]:
                return True, ""
            if m["point"]:
                point = True
            else:
                first = first or m[0]
                hundreds = hundreds and m[0].endswith("00")
                currency = currency or dong(v)
        if point:
            return False, ""
        if not first:
            return self.likely, None
        name = self._name(i)
        if self.likely or currency or (dong(name) and not _SCALE.search(name)):
            return True, ""
        comma, english_style, vietnamese = self._table
        if self.vietnamese and not english_style:
            return True, ""
        signs = comma + vietnamese + hundreds  # of dots that mark thousands: two settle it, one is a guess
        if signs and not english_style:
            return True, "" if signs > 1 else (f'"{first}" in {name} was read as {first.replace(".", ",")}. '
                                               "If the dot marks decimals, these numbers are 1,000 times too big")
        return False, "" if english_style and not signs else (
            f'"{first}" in {name} was read as {first.split(".")[0]} with decimals. '
            "If the dot marks thousands, these numbers are 1,000 times too small")


def parts(text):
    """('1,200', True, False) of '(1,200)': an amount without its brackets, percent sign or USD, whether it is negative,
    and whether it is a percentage."""
    text = text.replace("\u00a0", " ").strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1].strip()
    percent = text.endswith("%")
    return _USD.sub("", text[:-1] if percent else text, count=1).strip(), negative, percent


def unclear_percent(values, limit):
    """Whether cells like 12% would be compared with a limit like 5, which can mean 5% or 500%."""
    return "%" not in str(limit) and bool(number(limit)) and any(isinstance(v, str) and parts(v)[2] for v in values)


def number(value, thousands=False):
    """The value of a cell as a Decimal, None if it isn't a number: 1,200 or $900, 12% as 0.12 and (40) as -40.
    `thousands`: dots mark thousands in this column, as in 1.234,56."""
    negative = percent = False
    if isinstance(value, str):
        text, negative, percent = parts(value)
        plainly = plain(text, thousands)
        if plainly is None and (thousands or dong(value) or negative or percent):
            return None
        value = text if plainly is None else plainly  # Decimal also knows 1e3
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    if n.is_finite() and -100 <= n.adjusted() <= 100:
        n = n / 100 if percent else n
        return -n if negative else n
