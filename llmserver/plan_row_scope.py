"""Parse a bounded table selection and projection independently of the metric."""
from dataclasses import dataclass
import re

_FILE = r"[\w.-]{1,96}\.(?:xlsx|xlsm|csv|tsv)"
_ID = r"[\w-]{1,48}"
_SOURCE = rf"(?:in|use|read|from|open|trong|mở|đọc|dùng) ({_FILE}),? (?:and |then |rồi )?"
_JOIN = (rf"(?:match|inner join|join|ghép) ({_FILE}) (?:to|with|với) ({_FILE}) "
         rf"(?:on (?:exact )?|theo (?:mã )?)({_ID})(?: trùng chính xác)?(?:,? (?:then |rồi )?(.+))?")
_FILTER = (rf"(?:keep (?:only )?(?:matched rows with )?|giữ |chỉ lấy (?:các cặp có )?|where )?"
           rf"({_ID})\s*(=|!=|<>)\s*({_ID})")
_EXCLUDE = rf"(?:exclude ({_ID}) from ({_ID})|loại ({_ID}) mang tên ({_ID}))"
_BY = (rf"(?:(?:evaluate|calculate|compute)(?: this metric)? (?:separately )?(?:for|by) (?:each |every )?|"
       rf"tính (?:riêng )?(?:chỉ tiêu sau )?cho từng |group by |nhóm theo )({_ID})")
_SHEET = r"(?:sheet|worksheet|trang(?: tính)?)"
_COMPARE = (rf"(?:compare|evaluate|calculate|tính riêng cho) {_SHEET} ({_ID}),? (?:then|and|và) "
            rf"(?:{_SHEET} )?({_ID})(?: independently| separately)?")
_ONE = (r"(?:omit|exclude|remove) (?:exactly )?one (?:record|row) at a time"
        r"(?:,? (?:then )?recompute (?:on the remaining records|each time))?|"
        r"(?:thử )?bỏ (?:đúng )?một dòng (?:rồi )?tính lại (?:trên phần còn lại )?cho từng lựa chọn")
_HIGH = ("highest", "largest", "maximum", "cao nhất", "lớn nhất")
_ORDER = r"(highest|lowest|largest|smallest|maximum|minimum|cao nhất|lớn nhất|thấp nhất|nhỏ nhất)"
_NUMBER = (r"(?:reply with|give|return|output) (?:only |just )?(?:the |a )?(?:result|number|total)(?: alone| only)?|number only|"
           r"chỉ (?:ghi|trả về) (?:kết quả bằng |một )?số")


def _match(pattern, text):
    return re.fullmatch(pattern, text, re.I)


@dataclass(frozen=True)
class Selection:
    files: tuple
    metric: str
    sheets: tuple = ()
    filters: tuple = ()
    join: str = ""
    group: str = ""
    omit: str = ""
    descending: bool = False
    keys: tuple = ()
    tie_break: bool = True


def _conditions(text):
    filters = []
    for part in re.split(r",? (?:then|and|rồi|và) ", text, flags=re.I):
        if m := _match(_FILTER, part):
            filters.append((m[1], "=" if m[2] == "=" else "!=", m[3]))
        elif m := _match(rf"keep (?:only )?({_ID}) rows in ({_ID})", part):
            filters.append((m[2], "=", m[1]))
        elif m := _match(_EXCLUDE, part):
            filters.append((m[2] or m[3], "!=", m[1] or m[4]))
        else:
            return ()
    return tuple(filters) if 1 <= len(filters) <= 4 else ()


def _ranking(column, ending):
    name = re.escape(column)
    for form in (rf"(?:return|give) only the {name} with the {_ORDER} (?:result|value)",
                 rf"chỉ ghi tên {name} có kết quả {_ORDER}"):
        match = _match(form + r"(?:[.,] (?:break ties (?:by name )?A to Z|"
                              r"nếu hòa,? lấy tên đứng trước theo A–Z))?", ending)
        if match:
            return match[1].casefold(), "." in ending or "," in ending


def _projection(text):
    """Bind JSON keys to counts and values by their requested roles."""
    for pattern in (
        rf"(?:give|return|reply with) only (?:a )?JSON(?: object)? with ({_ID}) for (?:the )?"
        rf"(?:retained pair count|match count|count) and ({_ID}) for (?:the )?(?:result|value)",
        rf"chỉ trả (?:một )?(?:đối tượng )?JSON, ({_ID}) là số cặp giữ lại và ({_ID}) là kết quả",
    ):
        if m := _match(pattern, text):
            return m.groups()


def _leave_out(text):
    for pattern in (
        rf"choose the {_ORDER} result, breaking ties by the first omitted code A to Z\. "
        rf"(?:reply only with|return only) JSON keys ({_ID}) \(removed ({_ID})\) and ({_ID}) \(result without it\)",
        rf"chọn kết quả {_ORDER}, nếu hòa lấy mã bị bỏ nhỏ nhất theo A–Z\. "
        rf"chỉ ghi JSON với ({_ID}) là mã ({_ID}) bị bỏ và ({_ID}) là kết quả sau khi bỏ",
        rf"return JSON with ({_ID}) for the removed ({_ID}) and ({_ID}) for the {_ORDER} result, ties by code A to Z",
    ):
        if m := _match(pattern, text):
            return m.groups() if text.lower().startswith(("choose", "chọn")) else (
                m[4], m[1], m[2], m[3])


def selection(text):
    """A named read precedes the metric. Any trailing instruction must bind to its projection."""
    if not 1 <= len(text) <= 1200 or "```" in text:
        return
    text = " ".join(text.split()).rstrip(".?!")
    # A compact aggregate may put the filter or grouping after the formula.
    compact = re.fullmatch(_SOURCE + r"((?:sum|total|tính tổng) [^!?;]{1,256}?) "
                           r"((?:where|group by|nhóm theo) [^.?!;]{1,160})[.;] (.+)", text, re.I)
    if compact:
        text = f"Use {compact[1]} {compact[3]}. {compact[2]}. {compact[4]}"
    parts = re.split(r"(?<=[.!?]) ", text)
    if len(parts) < 3:
        return
    lead = parts.pop(0).rstrip(".")
    join = _match(_JOIN, lead)
    if join:
        files = join[1], join[2]
        clause = join[4]
    else:
        source = re.match(_SOURCE, lead, re.I)
        if not source:
            return
        files = (source[1],)
        clause = lead[source.end():]
    continuation = r"(?:break ties|nếu hòa|reply only with JSON keys|return only JSON keys|chỉ ghi JSON với)"
    if len(parts) > 2 and re.match(continuation, parts[-1], re.I):
        parts[-2:] = [" ".join(parts[-2:])]
    ending = parts.pop()
    metric = " ".join(parts)
    if not metric or re.search(r"\.(?:csv|tsv|xls[mx])\b|\b(?:calculator|tool|web|export|máy tính|xuất)\b", metric, re.I):
        return
    if join:
        keys = _projection(ending)
        filters = _conditions(clause) if clause else ()
        if keys and keys[0] != keys[1] and (filters or not clause):
            return Selection(files, metric, join=join[3], keys=keys, filters=filters)
    elif m := _match(_BY, clause):
        rank = _ranking(m[1], ending)
        if rank:
            return Selection(files, metric, group=m[1], descending=rank[0] in _HIGH, tie_break=rank[1])
    elif m := _match(_COMPARE, clause):
        first, second = (re.escape(s) for s in m.groups())
        if m[1].casefold() != m[2].casefold() and _match(
                rf"(?:return|give) (?:just |only )?(?:the )?(?:signed change, )?{second} (?:minus|-) {first}|"
                rf"chỉ ghi một số bằng kết quả {second} trừ kết quả {first}, giữ dấu nếu âm", ending):
            return Selection(files, metric, sheets=m.groups())
    elif _match(_ONE, clause):
        if (choice := _leave_out(ending)) and choice[1] != choice[3]:
            return Selection(files, metric, omit=choice[2], keys=(choice[1], choice[3]),
                             descending=choice[0].casefold() in _HIGH)
    elif _match(_NUMBER, ending) and (filters := _conditions(clause)):
        return Selection(files, metric, filters=filters)
