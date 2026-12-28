"""Bind simple read-only spreadsheet plans to user instructions and bounded attachment metadata."""
from dataclasses import dataclass, field
from decimal import Decimal
import math
import re

from .planning import request_text
from .plan_rows import row_plan
from .quality import plain_turn
from .tool_schema import _metadata


# The only non-default instructions a numeric answer can safely satisfy are
# compatible data-source, clarification and formatting directives.
_DIRECTIVE = re.compile(
    r"use (?:only )?(?:the )?(?:attached|uploaded) (?:files?|spreadsheets?|tables?)(?: and tools)?(?: for data)?|"
    r"(?:do not|never) (?:guess|invent)(?: missing (?:choices|data|values))?|"
    r"if (?:a request is )?(?:ambiguous|unclear),? ask (?:one |a )?(?:clarifying )?question"
    r"(?: naming (?:both |the )?(?:alternatives|options))?(?: before (?:calling|using) (?:any )?tools?)?|"
    r"for totals? (?:give|return|output) (?:just|only) (?:the )?numbers?(?: without separators)?|"
    r"(?:for lists? )?separate values with commas")
_NAME = r"\w[\w-]{0,63}"
_SUM = rf"(?:sum|total|(?:tính )?tổng) (?:of )?(?:the )?(?:column |cột )?(?P<value>{_NAME})(?: column)?"
_FILTER = rf"(?: (?:for|where|(?:chỉ )?cho|với) (?P<field>{_NAME})\s*=\s*(?P<key>{_NAME}))?"
_LOOKUP = re.compile(rf"(?:what is (?:the )?|cho biết )(?P<value>{_NAME}) (?:for|của) (?P<key>{_NAME}) "
                     rf"(?:in|from|trong) (?P<file>[\w.-]+\.(?:csv|tsv))[.?!]?", re.I)
_GROUP = re.compile(rf"(?:group by|nhóm theo) (?P<field>{_NAME}) {_SUM} "
                    rf"(?:give |return |chỉ trả (?:hai số )?)?(?P<keys>{_NAME}(?:(?: then | rồi ){_NAME}){{1,7}})"
                    r"(?: (?:totals|numbers) only)?", re.I)
_TOP = re.compile(rf"(?:give (?:the )?|cho )?top (?P<n>[1-9]\d?) (?P<field>{_NAME}) (?:by|theo) (?P<value>{_NAME})"
                  r"(?: highest first| cao nhất trước)?(?: (?P=field)s? only| chỉ trả (?P=field))?", re.I)
_RANGE = re.compile(_SUM + r" (?:only within |chỉ trong |in )?(?:range |vùng )?(?P<area>a1:[a-z]{1,3}\d{1,7})"
                    r"(?: including headers?| gồm (?:tiêu đề|header))", re.I)
_PREP = r"(?:in|on|from|of|trong|của|ở|trên|từ|cho|tại)"
_FOLLOW = re.compile(r"(?:use (?:that |the )?same file and sheet|vẫn tệp và trang đó|giữ file và sheet vừa chọn) "
                     + _SUM + rf" (?:instead of|thay cho) (?P<old>{_NAME})", re.I)


def _compatible(messages):
    if plain_turn(messages):
        return True
    if (len(messages) != 2 or messages[0]["role"] != "system"
            or not isinstance(messages[0].get("content"), str)):
        return False
    text = " ".join(messages[0]["content"].casefold().split())
    return len(text) < 600 and all(_DIRECTIVE.fullmatch(c) for c in text.rstrip(".").split(". "))


def _number(n):
    """Use the tool's value rather than parsing a rounded or formatted display."""
    if n is not None and math.isfinite(n) and abs(n) < 10**15:
        # Suppress a rounding artifact such as 0.1 + 0.2 without dropping significant cents.
        rounded = float(format(n, ".15g"))
        if abs(n - rounded) <= min(math.ulp(n), 1e-12):
            n = rounded
        return format(Decimal(str(n)).normalize(), "f") if n else "0"


@dataclass
class TablePlan:
    calls: list
    groups: tuple = ()
    results: list = field(default_factory=list)

    def answer(self):
        """Render only complete typed results in the order the person requested."""
        if len(self.results) != len(self.calls):
            return None
        answers = []
        for args, result in zip(self.calls, self.results):
            op = args["operation"]
            if getattr(result, "arguments", None) != args:
                return None
            values = result.values
            if op == "group":
                lookup = {key.casefold(): value for key, value in values}
                if len(lookup) != len(values):
                    return None
                answers.extend(_number(lookup.get(key.casefold())) for key in self.groups)
            elif op == "top":
                if len(values) != args["limit"] or any(not re.fullmatch(_NAME, v) for v in values):
                    return None
                answers.extend(values)
            else:
                answers.append(_number(values))
        if all(answers):
            return ",".join(answers)


def _lookup(match, files):
    """A single-row lookup requires an unambiguous key and one matching row."""
    targets = [f for f in files if f.name.casefold() == match["file"].casefold()]
    if len(targets) != 1 or not 0 < getattr(targets[0], "size", 0) <= 512_000:
        return
    f = targets[0]
    try:
        _, columns, numeric = _metadata(f)
    except Exception:
        return
    if (len(columns) != 2 or len({c.casefold() for c in columns}) != 2 or len(numeric) != 1
            or numeric[0] not in columns or numeric[0].casefold() != match["value"].casefold()):
        return
    key, = set(columns) - set(numeric)
    if re.fullmatch(_NAME, key):
        return TablePlan([dict(operation="rows", file=f.name, columns=numeric, where=f"{key} = {match['key']}", limit=2)])


def _bind(text, names, sheet, required):
    """Remove only the selected location phrases. Unexpected qualifiers must block dispatch."""
    requested = []
    if any(not re.fullmatch(r"[\w.-]{1,120}\.(?:xlsx|xlsm|csv|tsv)", n, re.I) for n in names):
        return None, []
    file = r"(?:\b(?:only use|use only|chỉ dùng|" + _PREP + r") )?\b(" + "|".join(map(re.escape, names)) + r")(?![\w-])"
    originals = {n.casefold(): n for n in names}

    def take(m):
        requested.append(originals.get(m[1].casefold(), ""))
        return " "

    text = re.sub(file, take, text, flags=re.I)
    if sheet and "sheet" in required:
        if not re.fullmatch(_NAME, sheet):
            return None, []
        prefix = rf"(?:{_PREP} )?(?:sheet |worksheet |trang )?"
        text, count = re.subn(rf"\b{prefix}{re.escape(sheet)}(?![\w-])", " ", text, flags=re.I)
        if count != 1:
            return None, []
    if not requested and len(names) == 1 and "file" not in required:
        requested = names
    if sorted(requested) != sorted(names):
        return None, []
    text = re.sub(r"[,.?!:](?!\w)", " ", text)
    return " ".join(text.split()), requested


def table_plan(messages, files, scope):
    """Return a plan, a clarification, or None when interpretation needs the writer."""
    if not files or not messages or messages[-1]["role"] != "user" or not isinstance(messages[-1].get("content"), str):
        return
    typed = request_text(messages)
    raw = messages[-1]["content"].strip()
    if typed != raw and not (raw.startswith("<file ") and raw.rpartition("</file>")[2].strip() == typed):
        return
    text = " ".join(typed.split())
    if _compatible(messages) and (plan := row_plan(text, files, scope)):
        return plan
    if not 1 <= len(text) <= 600:
        return
    if match := _LOOKUP.fullmatch(text):
        return _lookup(match, files) if _compatible(messages) else None
    if not scope or scope.question or scope.header_hint or not scope.headers:
        return
    names = scope.choices.get("file", [])
    sheets = scope.choices.get("sheet", [])
    if not 1 <= len(names) <= 2 or len(sheets) > 1:
        return
    sheet = sheets[0] if sheets else None
    if sheet and any(not name.casefold().endswith((".xlsx", ".xlsm")) for name in names):
        return
    by_name = {c.casefold(): c for c in scope.headers}
    if len(by_name) != len(scope.headers):
        return
    args = dict(sheet=sheet) if sheet else {}
    groups = ()
    follow = _FOLLOW.fullmatch(" ".join(re.sub(r"[,.](?!\w)", " ", text).split()))
    if follow:
        if (len(names) != 1 or not sheet or follow["old"].casefold() not in by_name
                or len(messages) < 3 or messages[-3]["role"] != "user"
                or messages[-2]["role"] != "assistant" or not _compatible([*messages[:-3], messages[-1]])):
            return
        prior = messages[-3].get("content")
        if not isinstance(prior, str):
            return
        prior = prior.rpartition("</file>")[2].strip() if prior.startswith("<file ") else prior.strip()
        if not re.fullmatch(rf"(?:use|dùng) {re.escape(names[0])},? (?:sheet|trang) {re.escape(sheet)},? "
                            rf"(?:column|cột) {re.escape(follow['old'])}"
                            r"(?: for (?:my |the )?(?:next )?(?:request|question))?[.]?", prior, re.I):
            return
        match = follow
    else:
        if not _compatible(messages):
            return
        ignores = re.compile(r"\b(?:ignore|exclude|bỏ qua|không dùng) ([\w.-]+\.(?:xlsx|xlsm|csv|tsv))\b", re.I)
        if {f.casefold() for f in ignores.findall(text)} & {n.casefold() for n in names}:
            return
        text = ignores.sub("", text)
        text, names = _bind(text, names, sheet, scope.required)
        if not text:
            return
        if len(names) == 2:
            match = re.fullmatch(_SUM + r"(?: separately| riêng)? (?:and|và) (?:return |trả )?"
                                 r"(?:(?:(?:both|two) )?totals in (?:this|that) order|hai số theo thứ tự đó)", text, re.I)
            if not match:
                return
        elif match := _GROUP.fullmatch(text):
            by = by_name.get(match["field"].casefold())
            if not by:
                return
            groups = tuple(re.split(r" then | rồi ", match["keys"], flags=re.I))
            if len(set(k.casefold() for k in groups)) != len(groups):
                return
            args.update(operation="group", by=by)
        elif match := _TOP.fullmatch(text):
            key = match["field"].casefold()
            field = by_name.get(key) or by_name.get(key.removesuffix("s"))
            if not field:
                return
            args.update(operation="top", columns=[field], limit=int(match["n"]))
        elif match := _RANGE.fullmatch(text):
            if not sheet or scope.ranges != [match["area"].upper()]:
                return
            args.update(range=scope.ranges[0])
        elif match := re.fullmatch(_SUM + _FILTER, text, re.I):
            if match["field"]:
                field = by_name.get(match["field"].casefold())
                if not field:
                    return
                args.update(where=f"{field} = {match['key']}")
        else:
            return
    column = by_name.get(match["value"].casefold())
    if not column:
        return (f"Không tìm thấy cột {match['value']}. Bạn muốn dùng cột nào?" if "tổng" in text.casefold()
                else f"I could not find the column {match['value']}. Which column should I use?")
    if "measure" in scope.choices and column not in scope.choices["measure"]:
        return
    args.setdefault("operation", "total")
    return TablePlan([dict(file=name, column=column, **args) for name in names], groups)
