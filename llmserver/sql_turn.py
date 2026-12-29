"""SQL mode evidence, export intent and reusing the measure of a monthly total in the next question."""
import calendar
import datetime as dt
import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Optional

from . import state as shared
from .office_intent import allow_writers, mask_literals
from .sql_server import QueryTimeout, folded
from .tool_contract import arguments
from .tool_routing import _EXPORT, _latest

TOOL = "query_database"
FILE = re.compile(r"\b(?:excel|xlsx|workbook|spreadsheet|file|tệp|bảng tính)\b")
MAKE = re.compile(r"\b(?:make|create|give me|send|generate|provide|to|into|as|ra|tạo|làm|gửi|cho tôi)\b")
EXPORT_ROWS = re.compile(r"(?:please )?(?:export|xuất)\b.{1,500}\b(?:to|as|into|ra|sang) (?:an? |một )?(?:file |tệp )?(?:excel|xlsx)(?: file| workbook)?[.!]?")
MULTIPLE = re.compile(r"[;?]|\b(?:then|if|when|and|or|before|after|unless|without|never|not|preview|và|sau|khi|nếu|hoặc|rồi|không|đừng)\b")
RANK = re.compile(r"\b(?:top|highest|largest|lowest|smallest|limit|đầu tiên|cuối cùng|cao nhất|thấp nhất|lớn nhất|nhỏ nhất)\b")
LIMIT = re.compile(r"\b(?:top|first|last|limit|export|save|xuất)\s+(?:the )?(\d{1,5})\b|\b(\d{1,5})\s+(?:rows?|largest|smallest|highest|lowest|dòng)\b")
COMPLEX = re.compile(r"\b(?:versus|vs|compare|difference|change|growth|percent|ratio|then|why|"
                     r"so sanh|chenh lech|tang truong|phan tram|ty le|tai sao)\b|%")
BREAKDOWN = re.compile(r"\b(?:each|per|by|breakdown|theo|tung)\b")
MONTHS = {m.casefold(): i for i, m in enumerate(calendar.month_name) if i}
MONTH = re.compile(r"(?:and |what about |how about |con )?(?:thang (\d{1,2})|([a-z]+))(?: thi sao)?[ ?.!]*")
DATE = re.compile(r"(?i)(?:^|(?<= and ))([\w.]+|\[[\w.]+\])\s*(?:=\s*'?(\d{4}-\d\d)'?|>=\s*'?(\d{4}-\d\d)-01'?\s+and\s+\1\s*<\s*'?(\d{4}-\d\d)-01'?)(?= and |$)")


@dataclass(frozen=True)
class Answer:
    """A value or table ready for display, separate from the notes for the model."""
    text: str
    repeat: Optional[dict] = None
    grouped: bool = False


def vietnamese(typed):
    """Whether somebody writes in Vietnamese, and not in English about Nguyễn Văn An."""
    from office_tools import _numbers  # Minimal server installations start without the optional tools.
    last = (typed.strip().splitlines() or [""])[-1]
    return bool(_numbers.VIETNAMESE.search(typed) or re.search(r"\btháng\b", last, re.I)) and not re.search(r"\b(?:the|what|which|who|when|how|show|is|are|was|did|and|of|for|by|from|with)\b", last, re.I)


def wants_file(text):
    """Only an explicit file request in the current turn can enable the SQL writer."""
    text = mask_literals(text.casefold())
    return bool(text and allow_writers(text) and (_EXPORT.search(text) or FILE.search(text) and MAKE.search(text)))


def export_limit(text, args, default):
    """Limit an explicitly ranked export separately from the chat preview."""
    if match := LIMIT.search(mask_literals(text)):
        return int(match[1] or match[2])
    if args["operation"] == "top" or RANK.search(text):
        return default
    return None


def requested(calls, schema, text):
    """A single explicit export of filtered rows needs no preview and second model round."""
    if len(calls) != 1:
        return combined(calls, schema)
    fn = calls[0]["function"]
    if (fn["name"] != TOOL or not schema or "excel" not in schema["properties"] or not EXPORT_ROWS.fullmatch(text)
            or MULTIPLE.search(text) or COMPLEX.search(folded(text)) or BREAKDOWN.search(folded(text)) or not wants_file(text)):
        return calls
    try:
        args = arguments(fn.get("arguments"), schema)
    except ValueError:
        return calls
    if args["operation"] != "rows" or not args.get("where", "").strip() or "excel" in args:
        return calls
    return [{**calls[0], "function": {**fn, "arguments": json.dumps({**args, "excel": True}, ensure_ascii=False)}}]


def combined(calls, schema):
    """SUM already returns COUNT_BIG(*) for the very same rows. Never combine different scopes or counts of a column."""
    if len(calls) != 2 or not schema or any(c["function"]["name"] != TOOL for c in calls):
        return calls
    try:
        pair = [arguments(c["function"].get("arguments"), schema) for c in calls]
    except ValueError:
        return calls
    for i, count in enumerate(pair):
        total = pair[1 - i]
        if (count.get("function") == "count" and total.get("function") == "sum" and total.get("operation") == "total"
                and count.keys() <= {"operation", "table", "function", "where"} and total.keys() <= count.keys() | {"column"}
                and all(count.get(k) == total.get(k) for k in ("operation", "table", "where"))):
            return [calls[1 - i]]
    return calls


def monthly(args, source, conditions):
    """Only a single, typed date filter can be changed without guessing which date was meant."""
    match = DATE.search(args["where"])
    if not match:
        return
    dates = [i for i, _, _ in conditions if source.fields[i].column.kind == "date"]
    if dates and dates == [dates[0]] * (1 if match[2] else 2) and source.header[dates[0]].casefold() == match[1].strip('[]').casefold():
        return args


def shifted(args, month):
    """Only replace a complete calendar month. Preserve other predicates, including the year of the requested month."""
    where = args["where"]
    matches = list(DATE.finditer(where))
    if len(matches) != 1:
        return
    m = matches[0]
    start = m[2] or m[3]
    if m[3]:
        try:
            following = dt.date.fromisoformat(start + "-01") + dt.timedelta(days=32)
        except (ValueError, OverflowError):
            return
        if following.strftime("%Y-%m") != m[4]:
            return
    return {**args, "where": where[:m.start()] + f"{m[1]} = {start[:4]}-{month:02}" + where[m.end():]}


class SqlTurn:
    """A successful read in this reply is required even if a prior reply already included a number."""

    def __init__(self, ctx, messages):
        self.ctx, self.messages, self.db = ctx, messages, shared.DATABASE
        self.settings = getattr(self.db, "settings", None)
        self.text = _latest(messages)
        plain = folded(self.text)
        self.simple = bool(plain and not COMPLEX.search(plain))
        self.breakdown = bool(BREAKDOWN.search(plain))
        self.vi = vietnamese(self.text)
        self.attempted = self.verified = self.timed_out = False
        self.direct = None
        self.count = 0

    def key(self, messages):
        # Keep a digest of this account's conversation, never the messages or a database result.
        turns = [(m["role"], m.get("content")) for m in messages if m["role"] in ("user", "assistant")]
        return hashlib.sha256(json.dumps([self.ctx._user_id, turns], sort_keys=True).encode()).digest()

    def remember(self, answer, args):
        if not args or not self.ctx._user_id or not self.db or len(args["where"]) > 1000 or not shifted(args, 1):
            return
        key = self.key([*self.messages, {"role": "assistant", "content": answer}])
        with self.db.lock:
            if self.settings is self.db.settings:
                recent = self.db.monthly
                if len(recent) >= 128:
                    recent.pop(next(iter(recent)))
                recent[key] = time.monotonic() + 600, args

    def followup(self):
        if (not self.ctx._user_id or not self.db or len(self.messages) < 3 or self.messages[-2]["role"] != "assistant"
                or self.messages[-1]["role"] != "user"):
            return
        m = MONTH.fullmatch(folded(self.text))
        if not m:
            return
        month = int(m[1]) if m[1] else MONTHS.get(m[2], 0)
        if 1 <= month <= 12:
            key = self.key(self.messages[:-1])
            with self.db.lock:
                expires, args = self.db.monthly.get(key, (0, None))
            if expires > time.monotonic():
                return shifted(args, month)

    def record(self, success, answer, error, exported):
        self.attempted = True
        self.timed_out = isinstance(error, (QueryTimeout, TimeoutError))
        self.verified = success
        self.direct = None
        if success and answer and self.simple and (not self.count or exported):
            if exported or (answer.grouped == self.breakdown and not wants_file(self.text)):
                self.direct = answer
        self.count += int(success)

    def failure(self):
        if not self.attempted:
            return ("Chế độ SQL chỉ đọc dữ liệu từ các bảng đã chọn. Hãy tắt chế độ SQL để hỏi về chủ đề khác." if self.vi else
                    "SQL mode is read-only. I can only answer questions about the selected tables. For other topics, turn off SQL mode.")
        if self.timed_out:
            return ("Truy vấn SQL đã hết thời gian. Vui lòng thử lại hoặc chọn khoảng thời gian ngắn hơn." if self.vi else
                    "The SQL query timed out. Please retry or choose a shorter period.")
        if self.vi:
            return "Tôi chưa xác minh được kết quả từ SQL Server. Vui lòng cho biết bảng, cột và điều kiện cần tra cứu."
        return "I couldn't verify an answer from the selected SQL Server tables. Please specify the table, measure and filters."
