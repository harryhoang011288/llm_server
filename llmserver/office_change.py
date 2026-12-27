"""Reads one change of an attached workbook from a request: "Change the status of D003 to Cancelled", "Thêm cột VAT bằng 10% của Số tiền".
The row, the column and the value are looked up in the table itself. A small model names another cell, or none."""
import re
import unicodedata

from office_tools import _numbers
from .office_asked import _folded, _words
from .office_intent import LITERAL
from .office_values import LONGEST, one_of, sheets

_CHANGE = r"(?:please\s+|hãy\s+|giúp\s+(?:mình|tôi|em)\s+)?(?:change|set|update|make|mark|switch|correct|đổi|sửa(?:\s+lại)?|cập\s+nhật|đặt|chuyển|đánh\s+dấu|chỉnh(?:\s+lại)?|ghi)"
_TO = r"(?:to|as|into|=|thành|sang|là|bằng)"
_WHERE = r"(?:where|for|of|in|when|của|cho|ở|khi|với)"
_IS = r"(?:is|=|là|bằng)"
_TAIL = (r"(?:\s*[,.;]?\s*(?:(?:and|then|và|rồi)\s+)?(?:save|export|download|lưu|xuất|tải)(?:\s+(?:it|the\s+file|lại|file|tệp|xuống|về|giúp|ra))*(?:\s+(?:as|to|in|into|ra|thành|vào)\s+(?:an?\s+|the\s+)?(?:new\s+|same\s+)?(?:excel|xlsx|file|workbook|copy|tệp)"
         r"(?:\s+(?:file|excel|mới))*)?)?(?:\s*,?\s*(?:please|giúp\s+(?:mình|tôi|em)|nhé|nha|ạ|với))*\s*[.!]?\s*$")
_SHARE = (r"(?:(?P<n>\d{1,3}(?:[.,]\d{1,2})?)\s*%\s*(?:of\s+(?:the\s+)?|của\s+(?:cột\s+)?|[x×*]\s*)?(?P<h>NAMES)|"
          r"(?P<h2>NAMES)\s*(?:[x×*]|times|multiplied\s+by|nhân(?:\s+với)?)\s*(?P<n2>\d{1,6}(?:[.,]\d{1,2})?)\s*(?P<of2>%)?)")
_SCALED = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:(nghìn|ngàn|k|thousand)|(triệu|tr|million)|(tỷ|tỉ|billion))", re.I)


def _table(tables):
    found = [sheet for name, body in tables if name.casefold().endswith(".xlsx") for sheet in sheets(name, body)]
    if len(tables) != 1 or len(found) != 1:
        return [], []
    header = next((row for row in found[0][:5] if len(row) > 1 and all(row)), [])
    return header, found[0][found[0].index(header)+1:] if header else []


def _value(text, column, dots):
    """What to write into a column that holds these texts, or None if nobody can tell."""
    text = text.strip().strip("\"'“”‘’").strip()
    if not text or len(text) > LONGEST:
        return None
    if column and all(_numbers.ENGLISH.fullmatch(c) for c in column):
        if m := _SCALED.fullmatch(text):
            return int(round(float(m[1].replace(",", ".")) * 1000 ** (1 if m[2] else 2 if m[3] else 3)))
        plain = _numbers.plain(text, dots) or ""
        return (float(plain) if "." in plain else int(plain)) if re.fullmatch(r"-?\d{1,15}(?:\.\d{1,6})?", plain) else None
    if any(re.search(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}", c) for c in column) or re.search(r"[;\n]|\s(?:and|và|then|rồi)\s", text):
        return None
    return next((c for c in column if _folded(c) == _folded(text)), text)       # "cancelled" is Cancelled


def step(request, tables):
    """(what to tell, the step) for such a request, and None for any other."""
    header, rows = _table(tables)
    request = " ".join(unicodedata.normalize("NFC", request).split())
    if not header or len({_folded(h) for h in header}) != len(header):
        return None
    return _new_column(request, header, rows) or _one_cell(request, header, rows)


def _done(told, change):
    return told, ("excel_batch", dict(sheet="", changes=[change]), ())


def _new_column(request, header, rows):
    names = one_of(header)
    m = re.fullmatch(rf"(?:please\s+)?(?:add|insert|create|thêm|tạo|chèn)\s+(?:an?\s+|một\s+)?(?:new\s+)?(?:(?:column|cột)(?:\s+mới)?(?:\s+(?:called|named|tên(?:\s+là)?))?\s+(?P<name>[^%]{{1,40}}?)|(?P<name2>[^%]{{1,40}}?)\s+column)"
                     rf"\s*(?:,\s*)?(?:(?:that|which)\s+(?:is|has|shows|equals)|equal(?:s|\s+to)|with|as|at|is|=|bằng|là|tính\s+bằng|gồm|:)\s*(?:the\s+)?{_SHARE.replace('NAMES', names)}{_TAIL}", request, re.I)
    if not m:
        return None
    name, source, n = (m["name"] or m["name2"]).strip(" \"'“”"), next(h for h in header if _folded(h) == _folded(m["h"] or m["h2"])), m["n"] or m["n2"]
    percent = m["n"] or m["of2"]
    share = round(float(n.replace(",", ".")) / (100 if percent else 1), 6)
    if not name or not share or _folded(name) in map(_folded, header):
        return None
    return _done(f"Added the column {name} with {f'{n}% of {source}' if percent else f'{source} times {n}'} in each row.", dict(kind="add_column", name=name, left=source, operator="*", right=share))


def _one_cell(request, header, rows):
    names = one_of(header)
    m = (re.fullmatch(rf"{_CHANGE}\s+(?P<what>.+?)(?:\s+(?:from|từ)\s+(?P<old>[^,;]{{1,60}}?))?\s*(?<!\w){_TO}(?!\w)\s*(?P<new>\S.*?){_TAIL}", request, re.I),
         re.fullmatch(rf"{_CHANGE}\s+(?:the\s+)?(?P<h>{names})\s*(?<!\w){_TO}(?!\w)\s*(?P<new>\S.*?)\s+(?P<what>{_WHERE}\s+.+?){_TAIL}", request, re.I))
    for m in filter(None, reversed(m)):
        what = _folded(LITERAL.sub(lambda q: q[0][1:-1], m["what"]))
        # The row: a value that stands in it alone.
        found = {}
        for i, h in enumerate(header):
            for n, row in enumerate(rows):
                if i < len(row) and 1 < len(row[i]) <= LONGEST and re.search(rf"(?<![\w-]){re.escape(_folded(row[i]))}(?![\w-])", what):
                    found.setdefault((_folded(row[i]), i), []).append(n)
        longest = [k for k in found if not any(k[0] != o[0] and k[0] in o[0] for o in found)]
        if len(longest) != 1 or len(found[longest[0]]) != 1:
            continue
        (key, at), = longest
        left = re.sub(rf"(?<![\w-]){re.escape(key)}(?![\w-])", " ", what, count=1)
        targets = [h for h in header if re.search(rf"(?<!\w){re.escape(_folded(h))}(?!\w)", left)]
        targets = [h for h in targets if not any(h != o and _folded(h) in _folded(o) for o in targets)]
        if "h" in m.groupdict():
            targets = [h for h in targets if h == header[at]]        # "where Code is D003"
            left, goal = re.sub(rf"(?<!\w)(?:{one_of(map(_folded, targets))})(?!\w)(?:\s+{_IS}(?!\w))?", " ", left) if targets else left, next(h for h in header if _folded(h) == _folded(" ".join(m["h"].split())))
        else:
            targets = [h for h in targets if h != header[at]] or targets
            if len(targets) > 1:
                continue
            goal = targets[0] if targets else None
            left = re.sub(rf"(?<!\w)(?:{one_of([_folded(h) for h in (goal, header[at]) if h])})(?!\w)", " ", left)
            if not goal:        # "mark D003 as Cancelled", where only one column has that word
                homes = [h for i, h in enumerate(header) if any(i < len(r) and _folded(r[i]) == _folded(m["new"].strip(" \"'“”")) for r in rows)]
                goal = homes[0] if len(homes) == 1 else None
        if not goal or goal == header[at] or re.sub(rf"(?<!\w){_WHERE}(?!\w)", " ", _words(False).filler.sub(" ", left)).strip():
            continue
        column = header.index(goal)
        value = _value(m["new"], [r[column] for r in rows if column < len(r) and r[column]], bool(_numbers.VIETNAMESE.search(request)))
        written = rows[found[longest[0]][0]][at]
        now = rows[found[longest[0]][0]][column:column + 1]
        if value is None or m.groupdict().get("old") and _folded(m["old"].strip(" \"'“”")) != _folded("".join(now)):
            continue
        number = re.fullmatch(r"[1-9]\d{0,14}", written) and all(re.fullmatch(r"\d+", r[at]) for r in rows if at < len(r) and r[at])
        return _done(f"Changed {goal} of {written} to {value}.", dict(kind="update_by_key", key=header[at], value=int(written) if number else written, values={goal: value}))
