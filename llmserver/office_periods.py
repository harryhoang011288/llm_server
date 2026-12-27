"""Reads the days that a request names, in English or Vietnamese: "after 30 June 2026", "in March", "tháng 7 trở đi", "quý 1/2026"."""
import datetime as dt
import re

from .grounding import unaccented

_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december".split("|")
_MONTH = "(?:" + "|".join(_MONTHS) + r"|(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?)"
_NTH = ["first|1st", "second|2nd", "third|3rd", "fourth|4th"]
_YEAR = r"(?:19|20)\d\d"
_OF_YEAR = rf"(?:\s*(?:,|of|in|năm|[/-])?\s*(?P<{{0}}y>{_YEAR})(?![\w/-]))?"
# One day, month, quarter or year. {0} tells the two ends of a range apart.
_WHEN = (rf"(?:(?P<{{0}}iso>{_YEAR}-\d\d?(?:-\d\d?)?)(?![\w/-])"
         rf"|(?:ngày\s+)?(?P<{{0}}d1>\d\d?)(?P<{{0}}s>[/.-])(?P<{{0}}m1>\d\d?)(?P={{0}}s)(?P<{{0}}y1>{_YEAR})(?![\w/-]|\.\d)"
         rf"|(?:tháng\s+)?(?P<{{0}}m2>\d\d?)[/-](?P<{{0}}y2>{_YEAR})(?![\w/-])"
         rf"|ngày\s+(?P<{{0}}d3>\d\d?)/(?P<{{0}}m3>\d\d?)(?![\w/-])"
         rf"|(?:ngày\s+|mùng\s+)?(?P<{{0}}d4>\d\d?)\s+tháng\s+(?P<{{0}}m4>\d\d?)(?!\w){_OF_YEAR.replace('{0}', '{0}a')}"
         rf"|tháng\s+(?P<{{0}}m5>\d\d?)(?!\w){_OF_YEAR.replace('{0}', '{0}b')}"
         rf"|(?P<{{0}}d6>\d\d?)(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<{{0}}m6>{_MONTH})(?!\w){_OF_YEAR.replace('{0}', '{0}c')}"
         rf"|(?P<{{0}}m7>{_MONTH})\s+(?:the\s+)?(?P<{{0}}d7>\d\d?)(?:st|nd|rd|th)?(?!\w){_OF_YEAR.replace('{0}', '{0}d')}"
         rf"|(?P<{{0}}m8>{_MONTH})(?!\w){_OF_YEAR.replace('{0}', '{0}e')}"
         rf"|(?:quý|quarter|q)\s*(?P<{{0}}q1>[1-4]|iv|i{{{{1,3}}}})(?!\w){_OF_YEAR.replace('{0}', '{0}f')}"
         rf"|(?P<{{0}}q2>{'|'.join(_NTH)})\s+quarter(?!\w){_OF_YEAR.replace('{0}', '{0}g')}"
         rf"|(?P<{{0}}h1>first|second|1st|2nd)\s+(?:half|(?:six|6)\s+months)(?:\s+of\s+the\s+year|(?!\s+of\s+(?!{_YEAR})))(?!\w){_OF_YEAR.replace('{0}', '{0}h')}"
         rf"|(?:nửa|(?:6|sáu)\s+tháng)\s+(?P<{{0}}h2>đầu|cuối|sau)(?:\s+(?:của\s+)?năm(?!\s+(?:nay|ngoái|trước|sau)))?(?!\w|\s+(?:tháng|quý|tuần|năm))\s*(?P<{{0}}iy>{_YEAR})?(?![\w/-])"
         rf"|(?:năm\s+|(?:the\s+)?year\s+)?(?P<{{0}}y3>{_YEAR})(?![\w/.,-]*\d)(?!\w)"
         r"|(?P<{0}rel>(?:this|last)\s+(?:week|month|quarter|year)|today|yesterday|hôm\s+(?:nay|qua)|(?:tuần|tháng|quý|năm)\s+(?:này|trước)|năm\s+(?:nay|ngoái)))")
# What stands in front of it, and behind it. The first that fits counts.
_FRONT = [("after", r"(?:any\s*time\s+)?after|later\s+than|sau(?:\s+(?:khi\s+)?hết)?"), ("since", r"since|starting(?:\s+(?:from|in|on))?|on\s+or\s+after|kể\s+từ|từ|không\s+trước"),
          ("before", r"(?:any\s*time\s+)?before|earlier\s+than|prior\s+to|trước"), ("until", r"until|till|up\s+to|through|no\s+later\s+than|on\s+or\s+before|đến(?:\s+hết)?|tới|không\s+sau"),
          ("in", r"in|on|during|of|from|for|dated|within|trong|vào|của|ngày")]
_BACK = [("since", r"trở\s+(?:đi|lại(?:\s+đây)?)|về\s+sau|onwards?|and\s+(?:later|after)|or\s+later"), ("until", r"trở\s+về\s+trước|về\s+trước|and\s+(?:earlier|before)|or\s+earlier")]
_ONE = (rf"(?<![\w.,/-])(?:(?:{'|'.join(f'(?P<{k}>{w})' for k, w in _FRONT)})\s+(?:the\s+)?)?{_WHEN.format('a')}(?:\s+(?:{'|'.join(f'(?P<{k}_>{w})' for k, w in _BACK)}))?")
_TWO = (rf"(?<![\w.,/-])(?:(?:between|from|từ|trong\s+khoảng(?:\s+từ)?)\s+(?:the\s+)?)?{_WHEN.format('a')}\s*(?:(?P<and>and|or|và|hoặc)|to|until|till|through|đến(?:\s+hết)?|tới|-|–)\s*"
        rf"(?:the\s+)?{_WHEN.format('b')}")
_BOTH = {plainly: [re.compile(unaccented(p) if plainly else p, re.I) for p in (_TWO, _ONE)] for plainly in (False, True)}      # for a request without any accent


def _start(year, month, more=0):
    month += more - 1
    return dt.date(year + month // 12, month % 12 + 1, 1)


def _span(m, end, year, day_first, today):
    """(first day, the day after the last one) of one end of a match, or None. `year`: for a day or a month without one."""
    found = {k[1:]: v for k, v in m.groupdict().items() if v and k[0] == end and k[1:]}
    try:
        if relative := found.get("rel"):
            word = unaccented(" ".join(relative.casefold().split()))
            back = bool(re.search("last|yesterday|qua(?!r)|truoc|ngoai", word))
            if re.search("day|hom", word):
                day = today - dt.timedelta(days=back)
                return day, day + dt.timedelta(days=1)
            if re.search("week|tuan", word):
                day = today - dt.timedelta(days=today.weekday() + 7 * back)
                return day, day + dt.timedelta(days=7)
            months = 1 if re.search("month|thang", word) else 3 if re.search("quarter|quy", word) else 12
            first = (today.month - 1) // months * months + 1
            return _start(today.year, first, -months * back), _start(today.year, first, months - months * back)
        if iso := found.get("iso"):
            y, mo, *d = map(int, iso.split("-"))
            dt.date(y, mo, 1)       # 2026-15 is a number of something else
            return (dt.date(y, mo, d[0]), dt.date(y, mo, d[0]) + dt.timedelta(days=1)) if d else (_start(y, mo), _start(y, mo, 1))
        if "y3" in found:
            return dt.date(int(found["y3"]), 1, 1), dt.date(int(found["y3"]) + 1, 1, 1)
        year = next((int(v) for k, v in found.items() if re.fullmatch(r"[a-i]y|y[12]", k)), year)
        if not year:
            return None
        quarter = found.get("q1") or found.get("q2")
        if quarter:
            text = quarter.casefold()
            n = int(text) if text.isdigit() else ["i", "ii", "iii", "iv"].index(text) + 1 if "q1" in found else next(i for i, w in enumerate(_NTH, 1) if text in w.split("|"))
            return _start(year, 3 * n - 2), _start(year, 3 * n + 1)
        if half := found.get("h1") or found.get("h2"):
            first = 1 if half.casefold() in ("first", "1st", "đầu", "dau") else 7
            return _start(year, first), _start(year, first, 6)
        month = next(v for k, v in found.items() if re.fullmatch(r"m\d", k)).rstrip(".")
        month = int(month) if month.isdigit() else next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month.casefold()[:3]))
        day = next((int(v) for k, v in found.items() if re.fullmatch(r"d\d", k)), None)
        if day is None:
            return _start(year, month), _start(year, month, 1)
        if "d1" in found and max(day, month) <= 12 and day != month and day_first is None:
            return None
        if "d1" in found and (month > 12 or day <= 12 and day_first is False):
            day, month = month, day
        return dt.date(year, month, day), dt.date(year, month, day) + dt.timedelta(days=1)
    except (ValueError, StopIteration):
        return None


def replaced(text, year, day_first, today, take):
    """The text with take(match, first day, the day after the last one) in place of each time that it names. Open ends are None, and both
    are if nobody can tell: a month without its year, or 5/6/2026 that may be in May. `day_first`: True, False, or None if unknown."""
    def two(m):
        listed = re.match(r"between\b", m[0], re.I) is None and m["and"]
        last = _span(m, "b", year, day_first, today)
        first = _span(m, "a", last[0].year if last else year, day_first, today)
        if not first or not last or first[0] >= last[1] or listed and first[1] != last[0]:      # June and August leaves July out
            return take(m, None, None)
        return take(m, first[0], last[1])

    def one(m):
        how = next((k.rstrip("_") for k in ("since_", "until_", "after", "since", "before", "until", "in") if m[k]), None)
        word = m["am7"] or m["am8"]
        if how is None and (m["ay3"] and not re.match("năm|nam|the|year", m[0], re.I) or word and word.islower() and len(word) <= 5 and not re.search(r"\d", m[0])):
            return m[0]     # "2026" alone, or "the orders that may be late"
        span = _span(m, "a", year, day_first, today)
        if not span:
            return take(m, None, None)
        day = span[1] - span[0] == dt.timedelta(days=1)
        if how == "in" and day and re.match(r"from\b", m[0], re.I) and not m["arel"]:
            return take(m, None, None)      # "from 1 July" is that day, or since then
        return take(m, *{"after": (span[1], None), "since": (span[0], None), "before": (None, span[0]), "until": (None, span[1])}.get(how, span))
    ranges, single = _BOTH[text.isascii()]
    return single.sub(one, ranges.sub(two, text))
