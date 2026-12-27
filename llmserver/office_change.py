"""Reads one change of an attached workbook from a request: "Change the status of D003 to Cancelled", "Thêm cột VAT bằng 10% của Số tiền",
"Delete the Date column", "Rename the column Amount to Total". The row, the column and the value are looked up in the table itself. A small model names another cell, or none."""
import re
import unicodedata

from office_tools import _numbers
from .grounding import unaccented
from .office_asked import _folded, _words
from .office_intent import LITERAL
from .office_values import LONGEST, one_of, sheets

_CHANGE = r"(?:please\s+|hãy\s+|giúp\s+(?:mình|tôi|em)\s+)?(?:change|set|update|make|mark|switch|correct|đổi|sửa(?:\s+lại)?|cập\s+nhật|đặt|chuyển|đánh\s+dấu|chỉnh(?:\s+lại)?|ghi)"
_TO = r"(?:to|as|into|=|thành|sang|là|bằng)"
_WHERE = r"(?:where|for|of|in|when|của|cho|ở|khi|với)"
_IS = r"(?:is|=|là|bằng)"
_TAIL = (r"(?:\s*[,.;]?\s*(?:(?:and|then|và|rồi)\s+)?(?:save|export|download|lưu|xuất|tải)(?:\s+(?:it|the\s+file|lại|file|tệp|mới|xuống|về|giúp|ra))*(?:\s+(?:as|to|in|into|ra|thành|vào)\s+(?:an?\s+|the\s+)?(?:new\s+|same\s+)?(?:excel|xlsx|file|workbook|copy|tệp)"
         r"(?:\s+(?:file|excel|mới))*)?)?(?:\s*,?\s*(?:please|giúp\s+(?:mình|tôi|em)|nhé|nha|ạ|với))*\s*[.!]?\s*$")
_SHARE = (r"(?:(?P<n>\d{1,3}(?:[.,]\d{1,2})?)\s*%\s*(?:of\s+(?:the\s+)?|của\s+(?:cột\s+)?|[x×*]\s*)?(?P<h>NAMES)|"
          r"(?P<h2>NAMES)\s*(?:[x×*]|times|multiplied\s+by|nhân(?:\s+với)?)\s*(?P<n2>\d{1,6}(?:[.,]\d{1,2})?)\s*(?P<of2>%)?)")
# "Add a Notes column" is an empty one. "Add a Profit column" isn't, so an empty one has to be asked for.
_NOTES = re.compile(r"(?:notes?|comments?|remarks?|signatures?|ghi\s+chú|chú\s+thích|nhận\s+xét|chữ\s+ký)", re.I)
_BLANK = r"(?:empty|blank|trống|rỗng)"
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
    return _new_column(request, header, rows) or _fewer_columns(request, header) or _new_title(request, header, rows) or _one_cell(request, header, rows)


def _done(told, change):
    return told, ("excel_batch", dict(sheet="", changes=[change]), ())


def _new_column(request, header, rows):
    names = one_of(header)
    add = r"(?:please\s+)?(?:add|insert|create|thêm|tạo|chèn)\s+(?:an?\s+|một\s+)?"
    empty = re.fullmatch(rf"{add}(?:(?:new|(?P<e>{_BLANK}))\s+)*(?:(?:column|cột)(?:\s+(?:mới|(?P<e2>{_BLANK})))*(?:\s+(?:called|named|tên(?:\s+là)?))?\s+(?P<name>[^%,;=]{{1,40}}?)|(?P<name2>[^%,;=]{{1,40}}?)\s+column)"
                         rf"(?P<e3>\s*,?\s*(?:and\s+leave\s+it\s+|để\s+|còn\s+)?{_BLANK})?{_TAIL}", request, re.I)
    if empty and (name := (empty["name"] or empty["name2"]).strip(" \"'“”")) and _folded(name) not in map(_folded, header) and not re.match(r"(?:after|before|between|next|to|at|in|on|for|with|sau|trước|giữa|vào|bên|cạnh|ở|cho)\s", name, re.I) and (
            empty["e"] or empty["e2"] or empty["e3"] or _NOTES.fullmatch(name)):
        return _done("", dict(kind="add_column", name=name))
    m = re.fullmatch(rf"{add}(?:new\s+)?(?:(?:column|cột)(?:\s+mới)?(?:\s+(?:called|named|tên(?:\s+là)?))?\s+(?P<name>[^%]{{1,40}}?)|(?P<name2>[^%]{{1,40}}?)\s+column)"
                     rf"\s*(?:,\s*)?(?:(?:that|which)\s+(?:is|has|shows|equals)|equal(?:s|\s+to)|with|as|at|is|=|bằng|là|tính\s+bằng|gồm|:)\s*(?:the\s+)?{_SHARE.replace('NAMES', names)}{_TAIL}", request, re.I)
    if not m:
        return None
    name, source, n = (m["name"] or m["name2"]).strip(" \"'“”"), next(h for h in header if _folded(h) == _folded(m["h"] or m["h2"])), m["n"] or m["n2"]
    percent = m["n"] or m["of2"]
    share = round(float(n.replace(",", ".")) / (100 if percent else 1), 6)
    if name.casefold() in ("", "a", "an", "the", "new", "một") or not share or _folded(name) in map(_folded, header):
        return None
    return _done(f"The column {name} holds {f'{n}% of {source}' if percent else f'{source} times {n}'}.", dict(kind="add_column", name=name, left=source, operator="*", right=share))


def _fewer_columns(request, header):
    """Columns that go, or all that stay. The 4B hid the columns that should have stayed."""
    say = unaccented if request.isascii() else str
    titles = {_folded(say(h)): h for h in header}
    if len(titles) != len(header):
        return None
    one = rf"(?<!\w)[\"'“”‘’]?(?:{one_of(map(say, header))}|(?-i:[A-Z]{{1,2}}))(?!\w)[\"'“”‘’]?"       # or a letter, as in "column B"
    named = rf"{one}(?:\s*(?:,|;|&|\+)?\s*(?:(?:and|và)\s+)?(?:(?:the|column|cột)\s+)?{one})*"
    these = rf"(?:(?:the|these|các|những)\s+)*(?:(?:columns?|cột)\s+(?P<a>{named})|(?P<b>{named})\s+columns?)"
    ask = r"(?:(?:please|can\s+you|could\s+you|hãy|vui\s+lòng|giúp\s+(?:mình|tôi|em)|cho\s+(?:mình|tôi|em))\s+)*"
    goes = r"(?:delete|remove|drop|erase|get\s+rid\s+of|take\s+out|leave\s+out|(?:xóa|xoá|loại)(?:\s+bỏ)?|bỏ)(?:\s+(?:đi|hẳn|hết))?\s+"
    others = r"(?:all\s+(?:the\s+)?(?:other\s+)?columns|every\s+(?:other\s+)?column|(?:(?:tất\s+cả|mọi|các)\s+)*cột)\s+(?:but|except(?:\s+for)?|other\s+than|trừ|ngoại\s+trừ|ngoài)\s+"
    stays = r"(?:(?:keep|leave|save|export)\s+(?:only|just)|only\s+(?:keep|leave|save|export)|chỉ\s+(?:giữ|để|lấy|xuất|lưu)(?:\s+lại)?)\s+"
    tail = r"(?:\s+(?:to|in|into|as|ra|sang|thành|vào)\s+(?:an?\s+|the\s+|một\s+)?(?:new\s+)?(?:excel|xlsx|file|tệp)(?:\s+(?:file|excel|mới))*)?" + _TAIL.replace("please|", "please|đi|")
    out = re.fullmatch(say(ask + goes + these + tail), request, re.I)
    m = out or re.fullmatch(say(f"{ask}(?:{goes}{others}(?:(?:the|columns?|cột)\\s+)*(?P<c>{named})(?:\\s+columns?)?|{stays}{these}){tail}"), request, re.I)
    if not m:
        return None
    found = [titles.get(_folded(name := " ".join(h.strip("\"'“”‘’").split())), name) for h in re.findall(one, next(filter(None, m.groupdict().values())), re.I)]
    gone = found if out else [h for h in header if h not in found] if {*found} <= {*header} else []
    return _done("", dict(kind="remove_columns", columns=gone)) if gone and len(gone) < len(header) else None


def _new_title(request, header, rows):
    """Another name for a column. The 4B gave it to the sheet."""
    say = unaccented if request.isascii() else str
    titles = {_folded(say(h)): h for h in header}
    title = r"(?:(?:column|header|heading|title|name|cột|tiêu\s+đề|tên)\s+(?:(?:of|for|của)\s+)?(?:the\s+)?)"
    m = re.fullmatch(say(rf"(?:please\s+|hãy\s+|giúp\s+(?:mình|tôi|em)\s+)?(?:(?P<sure>rename|retitle)|change|(?:đổi|sửa|đặt)(?:\s+lại)?(?:\s+tên)?)\s+(?:the\s+)?(?P<said>{title}*)(?:the\s+)?[\"'“‘]?(?P<h>{one_of(map(say, header))})[\"'”’]?"
                         rf"(?P<said2>(?:\s+(?:column|header|heading|title|name))*)\s+{_TO}\s+(?P<new>[^,;\n]{{1,60}}?){_TAIL}"), request, re.I)
    if len(titles) != len(header) or not m or not (m["sure"] or re.search(say("column|head|cột|tiêu"), m["said"] + m["said2"], re.I)):      # "the customer name" may be one of them
        return None
    old, new = titles[_folded(" ".join(m["h"].split()))], m["new"].strip(" \"'“”‘’")
    if not new or _folded(new) in map(_folded, header) or any(c == old for row in rows for c in row) or re.search(r"\s(?:and|và|rồi|then)\s", new):
        return None
    return _done(f"Renamed the column {old} to {new}.", dict(kind="replace", old=old, new=new))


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
