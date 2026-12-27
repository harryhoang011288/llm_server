"""Resolve read-only spreadsheet requests using user text and bounded attachment metadata."""
from dataclasses import dataclass, field
import re

from .tool_routing import _latest, _EXPORT, _EXPLAIN

_ANALYSIS = re.compile(r"\b(sum|total|average|count|top \d+|group by|tổng|trung bình|đếm|nhóm theo)\b")
_FOLLOW = re.compile(r"\b(same|previous|as before|instead of|vẫn|giữ|vừa chọn|như trước|thay cho|đó)\b")
_MULTIPLE = re.compile(r"\b(both|each|all|every|cả hai|từng|tất cả|mỗi)\s+(?:the )?(?:files?|workbooks?|tệp|bảng tính)\b")
_DISCOVER = re.compile(r"\b(inspect|list sheets|cấu trúc|other than|ngoại trừ)\b")
_RANGE = re.compile(r"(?<!\w)\$?([a-z]{1,3})\$?([1-9]\d{0,6})\s*:\s*\$?([a-z]{1,3})\$?([1-9]\d{0,6})(?!\w)")
_IGNORE = re.compile(r"\b(?:ignore|exclude|bỏ qua|không dùng)\s+[^.;\n]*?\.(?:xlsx|xlsm|csv|tsv)\b")
DELIMITED = (".csv", ".tsv")


def mentioned(names, text):
    """Prefer the longest whole identifier, including filenames with punctuation."""
    hits = []
    for name in sorted(names, key=len, reverse=True):
        key = " ".join(name.casefold().split())
        if not key:
            continue
        text, count = re.subn(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", " ", text)
        if count:
            hits.append(name)
    return hits


def sheet_mentions(sheets, text):
    """An ordinary word in 'sum the sales amount' need not refer to a sheet named Sales."""
    matches = []
    for name in mentioned(sheets, text):
        key = " ".join(name.casefold().split())
        prefix = (r"(?:\b(?:sheets?|worksheets?|tabs?|trang(?: tính)?|on|from|in|trên|trong|ở|tại|cho|từ)"
                  r"\b\s*[:=]?\s*|[\x22'\x60])")
        if (not key.isalpha() or re.search(prefix + re.escape(key) + r"(?![\w-])", text)
                or re.search(r"(?<![\w-])" + re.escape(key) + r"(?:!|\s+(?:sheet|worksheet|tab)\b)", text)):
            matches.append(name)
    return matches


def _without_names(text, names):
    for name in sorted(names, key=len, reverse=True):
        key = " ".join(name.casefold().split())
        text = re.sub(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", " ", text)
    return text


def clarification_context(messages):
    """Rejoin short replies to server clarification questions, using only user text."""
    if not messages or messages[-1].get("role") != "user":
        return messages
    index = len(messages) - 1
    parts = [_latest(messages)]
    while index >= 2 and len(parts) <= 3 and 0 < len(parts[-1]) <= 120:
        question = messages[index-1]
        body = question.get("content")
        if (question.get("role") != "assistant" or not isinstance(body, str)
                or not re.fullmatch(r"(?:Which (?:file|sheet|column) should I use|Bạn muốn dùng (?:tệp|trang tính|cột) nào) \(.+\)\?", body)
                or messages[index-2].get("role") != "user"):
            break
        reply = parts[-1].strip(" .?!'\"")
        if not any(reply == item.casefold() for item in body.split(" (", 1)[1][:-2].split(", ")):
            break
        if body.startswith(("Which sheet", "Bạn muốn dùng trang tính")):
            parts[-1] = "sheet " + reply
        index -= 2
        parts.append(_latest(messages[:index+1]))
    if len(parts) > 1 and _ANALYSIS.search(parts[-1]):
        return [*messages[:-1], {"role": "user", "content": " ".join(reversed(parts))}]
    return messages


def _question(text, kind, names):
    vi = bool(re.search(r"\b(tính|tổng|trang|tệp|trong|trên|cột|tiền|giữ|vẫn)\b", text))
    label = {"file": "tệp", "sheet": "trang tính", "column": "cột"}[kind] if vi else kind
    # Metadata is data. Never emit raw markup from a filename or header.
    choices = [n for n in names if n.isprintable() and len(n) <= 80 and not re.search(r"[<>|\x60\[\]]", n)]
    suffix = ", ".join(choices[:12])
    if len(choices) > 12:
        suffix += ", …"
    prompt = f"Bạn muốn dùng {label} nào" if vi else f"Which {label} should I use"
    return prompt + (" (" + suffix + ")" if suffix else "") + "?"


def _previous_request(messages):
    """A one-word choice can finish a prior file/sheet/column clarification."""
    for i in range(len(messages) - 2, -1, -1):
        if messages[i].get("role") == "user":
            return _latest(clarification_context(messages[:i+1]))
    return ""


@dataclass
class Scope:
    question: str = ""
    choices: dict = field(default_factory=dict)
    required: set = field(default_factory=set)
    ranges: list = field(default_factory=list)
    header_hint: bool = False
    headers: list = field(default_factory=list)


def resolve(messages, files, metadata):
    text = _latest(messages)
    if (not files or not _ANALYSIS.search(text) or _EXPLAIN.search(text) or _EXPORT.search(text)
            or not messages or messages[-1].get("role") != "user"):
        return None

    scope = Scope()
    scope.ranges = [f"{a}{b}:{c}{d}".upper() for a, b, c, d in _RANGE.findall(text)]
    scope.header_hint = bool(re.search(r"\b(header rows?|multi[- ]row|dòng tiêu đề|hàng tiêu đề)\b", text))
    prior = _previous_request(messages) if _FOLLOW.search(text) else ""
    names = [f.name for f in files]
    if len({n.casefold() for n in names}) != len(names):
        return Scope(question=_question(text, "file", names))
    current = _IGNORE.sub("", text)
    chosen = mentioned(names, current)
    if len(chosen) > 1 and re.search(r"\b(or|hoặc)\b", current) and not _MULTIPLE.search(text):
        return Scope(question=_question(text, "file", chosen))
    if not chosen and not _MULTIPLE.search(text) and prior and not re.search(r"\.(xlsx|xlsm|csv|tsv)\b", text):
        earlier = mentioned(names, _IGNORE.sub("", prior))
        if len(earlier) == 1:
            chosen = earlier
    if not chosen and len(files) > 1 and not _MULTIPLE.search(text):
        return Scope(question=_question(text, "file", names))
    targets = [f for f in files if not chosen or f.name in chosen]
    current = _without_names(current, names)
    prior = _without_names(prior, names)
    scope.choices["file"] = [f.name for f in targets]
    if len(files) > 1 or chosen:
        scope.required.add("file")
    worksheet = re.search(r"\b(?:(?:on|in|from) (?:the )?(?:sheet|worksheet)|(?:trên|trong|từ) trang tính) "
                          r"[\"'\x60]?\w", current)
    if (scope.ranges or worksheet) and all(f.name.casefold().endswith(DELIMITED) for f in targets):
        # Removing an explicit worksheet or range would silently change the request.
        scope.question = (
            "Bạn có thể tải tệp Excel gốc lên để chọn trang tính hoặc vùng ô, hay chỉ rõ các dòng cần dùng không?"
            if re.search(r"\b(tính|tổng|đếm|trung bình|vùng|trong)\b", text)
            else "Could you upload the original Excel file for that sheet or range, or specify which rows to use?"
        )
        return scope

    if len(targets) > 4 or any(not 0 < getattr(f, "size", 0) <= 512_000 for f in targets):
        return scope
    sheets_by_file, headers, measures = [], [], []
    for f in targets:
        try:
            sheets, columns, numeric = metadata(f, current, prior)
        except Exception:
            # The analyzer reports malformed or expired originals at dispatch.
            return scope
        sheets_by_file.append(sheets)
        headers.append(columns)
        measures.append(numeric)

    sheets = list(dict.fromkeys(s for group in sheets_by_file for s in group))
    discovery = bool(_DISCOVER.search(text))
    selected = sheet_mentions(sheets, current)
    if len(selected) > 1 and re.search(r"\b(or|hoặc)\b", current) and not discovery:
        return Scope(question=_question(text, "sheet", selected))
    if not selected and prior and not discovery:
        previous = sheet_mentions(sheets, prior)
        if len(previous) == 1:
            selected = previous
    multiple = any(len(group) > 1 for group in sheets_by_file)
    if multiple and not selected and not discovery and not re.search(
            r"\b(all|each|both|every|tất cả|mỗi|cả hai)\s+(sheets?|worksheets?|trang)\b", text):
        return Scope(question=_question(text, "sheet", sheets))
    if sheets:
        scope.choices["sheet"] = sheets if discovery else selected or sheets
        if multiple or selected:
            scope.required.add("sheet")
    if discovery or scope.header_hint or not headers[0] or not all(h == headers[0] for h in headers):
        return scope

    columns = scope.headers = headers[0]
    if scope.ranges:
        # An arbitrary rectangle may have its own header, so don't constrain the schema.
        return scope
    scope.choices["column"] = columns
    # A reference to the previous measure is not a second requested measure.
    request = re.split(r"\b(?:instead of|thay cho|thay vì)\b", current, maxsplit=1)[0]
    request = _without_names(request, selected)
    numeric = measures[0] if all(m == measures[0] for m in measures) else []
    if re.search(r"\b(sum|total|average|tổng|trung bình)\b", text):
        referenced = mentioned(numeric, request)
        if len(referenced) == 1:
            scope.choices["measure"] = referenced
        elif len(referenced) > 1 and re.search(r"\b(or|hoặc)\b", request):
            return Scope(question=_question(text, "column", referenced))
        elif (len(numeric) > 1 and not referenced and not mentioned(columns, request)
              and not re.search(r"\b(all columns|each column|mọi cột|từng cột)\b", text)):
            return Scope(question=_question(text, "column", numeric))
    return scope
