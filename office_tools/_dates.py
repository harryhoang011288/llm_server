"""Dates written as text. 5/1/2026 is 5 January in Vietnam and most countries, and May 1 in the United States."""
import calendar
import re
from datetime import date, datetime
from functools import cached_property

from ._numbers import VIETNAMESE

_DAY = (r"(?:(?P<year>\d{4})(?P<s1>[-/.])(?P<month>\d{1,2})(?P=s1)(?P<day>\d{1,2})"
        r"|(?P<first>\d{1,2})(?P<s2>[-/.])(?P<second>\d{1,2})(?P=s2)(?P<last>\d{4}))")
_WRITTEN = re.compile(_DAY + r"(?:(?:,? +|T)(?P<hour>\d{1,2}):(?P<minute>\d\d)(?::(?P<sec>\d\d)(?:\.\d{1,6})?)?(?: ?(?P<half>[AP])M)?Z?)?", re.I)
_INSIDE = re.compile(r"(?<![\w./-])" + _DAY + r"(?![\w/-]|\.\d)")


def _match(value):
    return _WRITTEN.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= 40 else None


def _read(m, day_first):
    if m["year"]:
        y, mo, d = m["year"], m["month"], m["day"]
    elif day_first is None:
        return None
    else:
        y, mo, d = m["last"], *((m["second"], m["first"]) if day_first else (m["first"], m["second"]))
    found = m.groupdict()
    hour = int(found.get("hour") or 0)
    if half := found.get("half"):
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + 12 * (half in "pP")
    try:
        return datetime(int(y), int(mo), int(d), hour, int(found.get("minute") or 0), int(found.get("sec") or 0))
    except ValueError:
        return None


def read(value, day_first=True):
    """The date in a cell as a datetime, None if there is none. `day_first`: True for 31/1/2026, False for 1/31/2026,
    None to read neither, because the column doesn't show which."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    m = _match(value)
    return _read(m, day_first) if m else None


def iso(text, day_first):
    """The text with each date in it written as 2026-01-31, so that it can be compared with a column."""
    def fixed(m):
        found = _read(m, day_first)
        return found.strftime("%Y-%m-%d") if found and not m["year"] else m[0]
    return _INSIDE.sub(fixed, text)


class Order:
    """Finds out per column whether the day comes before the month, as _numbers.Dots does for the dots in amounts."""

    def __init__(self, header, rows, vietnamese=False):
        self.header, self.rows, self.vietnamese = header, rows, vietnamese

    @staticmethod
    def _signs(values):
        """(a day comes first, a month comes first, a date that could be either)"""
        day = month = False
        either = None
        for m in map(_match, values):
            if m and m["first"]:
                first, second = int(m["first"]), int(m["second"])
                day, month = day or first > 12, month or second > 12
                if first != second and max(first, second) <= 12:
                    either = either or m
        return day, month, either

    @cached_property
    def _table(self):
        """The same signs in all the first rows, and whether there is Vietnamese text."""
        texts = [v for row in (self.header, *self.rows[:1000]) for v in row if isinstance(v, str)]
        day, month, _ = self._signs(texts)
        return day, month, any(map(VIETNAMESE.search, texts))

    def column(self, i):
        """(True if the day comes first, False if the month does, None if this column has both; and a note for the user
        if that is a guess)"""
        day, month, either = self._signs(row[i] for row in self.rows)
        if day or month:
            return None if day and month else day, ""
        if not either:
            return True, ""
        day, month, vietnamese = self._table
        if month and not day:
            return False, ""
        if day and not month or vietnamese or self.vietnamese:
            return True, ""
        name, d = " ".join(str(self.header[i]).split())[:60], _read(either, True)
        shown = either[0].split()[0].split("T")[0].rstrip(",")
        return True, (f'"{shown}" in {name} was read as {d.day} {calendar.month_name[d.month]} {d.year}. '
                      "If the month comes first, these dates are wrong")
