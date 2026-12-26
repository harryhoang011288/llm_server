"""Select a spreadsheet operation and bind only user-specified query arguments."""
import re

from office_tools import _numbers
from . import office_comparisons, office_sorting
from .office_intent import LITERAL, mask_literals


def metadata(text, workbook):
    """Recognize descriptions of a table before considering export formats."""
    if re.search(r"\b(?:save|excel export|export (?:the|a|as|to)|create|edit|replace|change|update|filter|sort|rank|chart|"
                 r"lưu|xuất|tạo|sửa|thay|đổi|cập nhật|lọc|sắp xếp|xếp hạng|biểu đồ)\b", text):
        return
    if re.search(r"\b(?:data quality|column statistics|empty fields|blank fields|missing data|data types|"
                 r"columns? (?:have|with) gaps|unanswered cells|"
                 r"(?:nhỏ nhất|trung bình|lớn nhất).{0,60}(?:từng|mỗi) cột (?:số|dữ liệu)|"
                 r"(?:each|every|per) (?:numeric )?(?:column|field).{0,80}(?:blank|numeric|empty|numbers)|"
                 r"(?:mean|minimum|maximum|missing|blanks?).{0,75}(?:each|per) (?:numeric )?(?:column|field)|"
                 r"kiểu dữ liệu|cột nào (?:còn )?thiếu dữ liệu|(?:mỗi|từng) cột.{0,50}(?:thiếu|bỏ trống|ô trống)|"
                 r"(?:thiếu|ô (?:bỏ )?trống) (?:theo|từng|ở mỗi) cột|"
                 r"chất lượng dữ liệu|thống kê (?:cơ bản |mô tả )?(?:của |cho )?(?:từng |các |mỗi )?cột|"
                 r"trường .{0,25}bỏ trống)\b", text):
        return "data_profile"
    if workbook and re.search(
            r"\b(?:column (?:names|headings|titles)|field names|(?:how many|number of|bao nhiêu|mấy) tabs?|"
            r"tên (?:các )?trường|danh sách (?:tên )?các trang|cấu trúc .{0,80}trang tính|"
            r"(?:inventory|list) of (?:all |the )*(?:tabs|worksheets)|"
            r"tên (?:tất cả )?(?:các )?(?:tab|trang tính)|used range|vùng đã (?:sử dụng|dùng)|tên (?:các )?cột|tiêu đề .{0,40}tên trường)\b", text):
        return "excel_inspect"


def filtered_rows(has, create):
    """Calling the output 'Excel' does not make the source rows a blank workbook."""
    if create and has(office_comparisons.LEAVES_OUT):
        return True
    if has(r"filter|lọc|keep (?:just |only )?(?:the )?rows (?:where|with)|"
           r"(?:just|only) (?:the )?rows .{0,50}where|lưu riêng|chỉ giữ|"
           r"(?:lưu|xuất) (?:những |các )?(?:hàng|dòng|bản ghi|đơn hàng) (?:có|với|mà)"):
        return create or not has(r"show|view|display|what|why|explain|hiển thị|xem")
    # A new sheet with its own literal columns is not a subset of the source.
    if has(r"(?:rows|entries) with (?:the )?(?:headers|columns)"):
        return False
    return (create or has(r"keep|new (?:excel|workbook|spreadsheet)|(?:excel|bảng tính|xlsx) mới|"
                          r"(?:send back|return) (?:an? )?(?:xlsx|excel) copy|gửi lại .{0,50}bản (?:xlsx|excel)")) and has(
        r"(?:rows|records|entries|orders|items) (?:where|with|whose)|"
        r"(?:chỉ (?:gồm|chứa|lấy)|giữ lại) (?:những |các )?(?:hàng|dòng|bản ghi|đơn hàng)")


def in_reply(has):
    """Filtering and grouping produce new files, even without an explicit export step."""
    if has(r"no (?:new |output )?(?:files?|workbooks?)|không (?:cần )?(?:file|tệp|bảng tính)"):
        return True
    return has(r"(?:in|here in) (?:your |the |this )?(?:chat|answer|reply)|here only|"
               r"(?:paste|list|show|return|display) .{0,80}\bhere|"
               r"trong (?:câu trả lời|(?:khung |đoạn )?chat)|trả lời (?:ngay )?(?:tại|ở) đây") and not has(
                   r"save|export|download|lưu|xuất|tải xuống")


# Mask quoted data before scanning for operators. Keep offsets so values and headers
# are recovered verbatim, including mixed case, leading zeroes and punctuation.
_OPS = office_comparisons.patterns()
_COMPARISON = re.compile(
    r"(?<![\w·])(?P<column>\w+|·{2,})\s*(?:" + office_comparisons.groups(_OPS) +
    r")\s*[$€£]?\s*(?P<value>·{2,}|[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[\w-]+)(?![\w·]|[.,]\d)", re.I)
# _COMPARISON skips every amount it doesn't know, and a skipped filter means a result over all rows.
_AMOUNT = re.compile(
    r"(?<![\w·])(?P<column>\w+|·{2,})\s*(?P<op>" + "|".join(_OPS[k] for k in ("gte", "lte", "gt", "lt")) +
    r")\s*(?P<amount>(?P<sign>[$€£₫]?)\s*(?P<digits>[+-]?\d+(?:[.,]\d+)*)"
    r"(?P<scale>(?:k|m|bn|tr|\s*(?:nghìn|ngàn|triệu|tỷ|tỉ|thousand|million|billion))\b)?"
    r"(?P<dong>\s*(?:₫|(?:đ|vn[dđ]|đồng)\b))?)(?![\w·]|[.,]\d)", re.I)
_FILTER_CONTEXT = re.compile(
    r"\b(?:filter(?:ed)?|where|with|whose|keep|rows|records|lọc|có|chỉ (?:giữ|gồm|chứa)|dòng|hàng)\b", re.I)
_BAD_DECIMAL = re.compile("(?:" + "|".join(p for op, p in _OPS.items() if op != "contains") +
                          r")\s*[$€£]?\s*[+-]?\d+(?:\.\d+)?,\d{1,2}(?!\d)", re.I)
# "A report of up to 200 words" limits the text, not the rows.
_LENGTH = re.compile(r"\s+(?:words?|characters?|sentences?|paragraphs?|bullets?|bullet points?|pages?|slides?|"
                     r"từ|chữ|ký tự|câu|đoạn|gạch đầu dòng|trang)\b", re.I)
_NEGATED = re.compile(r"(?:\b(?:not|never|không|chưa|chẳng)|n['’]t)\s*$", re.I)
_UNSUPPORTED = re.compile(
    r"\b(?:(?:starts?|ends?|begins?) with|(?:bắt đầu|kết thúc) bằng|between .{1,60} and|từ \d+ đến)\b", re.I)
_PREDICATE_START = re.compile(
    r"\b(?:where|whose|with|có|column|cột|filter(?: (?:the )?(?:rows|records|orders|table|data))?"
    r"(?: by| for| to| out)?|lọc(?: (?:các |những )?(?:hàng|dòng|đơn hàng|dữ liệu))?(?: theo)?)\s+", re.I)
_NEXT_ACTION = re.compile(
    r"(?:then|sort|save|export|write|create|prepare|build|make|put|give|return|plot|chart|draw|rank|group|"
    r"sum|count|calculate|average|aggregate|rồi|sau đó|sắp xếp|lưu|xuất|viết|lập|tạo|đưa|trả về|vẽ|"
    r"xếp hạng|nhóm|tính|đếm)\b", re.I)
_AFTER_HEADER = re.compile(
    r"\s*(?:$|[.,:;!?()\[\]<>≤≥=]|(?:and|or|then|with|without|using|after|before|in|on|as|from|for|of|to|by|"
    r"per|where|when|whose|sorted|ascending|descending|asc|desc|highest|lowest|first|last|only|please|"
    r"và|rồi|sau|trước|khi|theo|cho|của|ở|tại|từ|trên|trong|thành|vào|ra|có|với|giảm|tăng|cao|thấp|"
    r"lớn|nhỏ|nhé|giúp)\b)", re.I)


def _header(value, choices):
    matches = [c for c in choices if c.casefold() == value.casefold()]
    if len(matches) != 1:
        raise ValueError("Please specify one exact column from the table.")
    return matches[0]


def _plain_amounts(masked):
    """Write 1.200.000, 100.000đ or $1,250 as plain digits at the same length, so that offsets stay aligned.
    100.000 alone stays as it is, because it is read like the numbers in the file."""
    def digits(m):
        text = m["digits"] + ("₫" if m["sign"] == "₫" or m["dong"] else "")
        if not _numbers.UNCLEAR.fullmatch(text):
            text = _numbers.plain(text, _numbers.typed(text, False))
        if m["scale"] or text is None:
            raise ValueError("Write the amount with all its digits, for example 5000000.")
        return m[0][:-len(m["amount"])] + text.ljust(len(m["amount"]))
    return _AMOUNT.sub(digits, masked)


# "... and remove the ones from North" behind a comparison. Without this, only the first half was done.
_TAKES_MORE_OUT = re.compile(rf"(?:\s*[,;]\s*|\s+)(?:(?:and|then|và|rồi|sau đó) ){{0,2}}(?:{office_comparisons.TAKES_OUT})\b"
                             r"(?! (?:(?:all|the|any|of|các|những|tất cả|dòng|hàng|phần|số) ){0,3}(?:rest|others?|remaining|everything else|còn lại|khác))", re.I)


def row_comparison(question, headers=()):
    """Extract a single literal filter. Numeric operators keep decimal precision as text."""
    masked = LITERAL.sub(lambda m: "·" * len(m[0]), question)
    # Keep offsets aligned with the original question for exact column and value binding.
    masked = re.sub(r"\btừ(?= [$€£₫+-]?\d[^\s·]*(?: (?:₫|đ|vn[dđ]|đồng|nghìn|ngàn|triệu|tỷ|tỉ))* trở lên\b)", "≥ ",
                    masked, flags=re.I)
    if _BAD_DECIMAL.search(masked):
        raise ValueError("Use a decimal point for the filter value.")
    if _FILTER_CONTEXT.search(masked) and _UNSUPPORTED.search(masked):
        raise ValueError("Specify one supported comparison for the filter.")
    masked = _plain_amounts(masked)
    clause = None
    for m in _COMPARISON.finditer(masked):
        op = next(k for k in _OPS if m[k])
        if op in ("eq", "ne", "contains") and m[op][0].isalpha() and not _FILTER_CONTEXT.search(masked[:m.start()]):
            continue
        if _LENGTH.match(masked, m.end()):
            continue
        if _NEGATED.search(masked, 0, m.start(op)):
            raise ValueError("Write the condition without a negation, for example at most 5.")
        name = question[slice(*m.span("column"))]
        value = masked[slice(*m.span("value"))]
        if value.startswith("·"):
            value = question[slice(*m.span("value"))]
        tail = masked[m.end():]
        if re.match(r"[%‰]|[-/]\d", tail):
            raise ValueError("Specify the exact stored value for this filter.")
        if LITERAL.fullmatch(value):
            value = value[1:-1]
        elif op in ("eq", "ne", "contains"):
            if not re.match(r"\s*(?:[,.!?;]|$|(?:and|or|in|into|as|then|from|to|rồi|và|hoặc|thành|nhé|trong)\b)",
                            masked[m.end():], re.I):
                raise ValueError("Put the whole value in quotation marks, for example \"Hà Nội\".")
        if op == "eq" and (suffix := re.match(r"\s+or (less|more|fewer)\b", tail, re.I)):
            op = "gte" if suffix[1].casefold() == "more" else "lte"
            tail = tail[suffix.end():]
        if op in ("lt", "lte", "gt", "gte"):
            if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", value):
                continue
            if re.match(r"\s+(?:\d|[%‰]|(?:thousand|million|billion|nghìn|ngàn|triệu|tỷ|phần trăm)\b)", tail, re.I):
                raise ValueError("Specify the exact numeric threshold.")
            value = value.replace(",", "")
        if clause or re.match(r"\s+(?:or|hoặc)\b", tail, re.I):
            raise ValueError("Use one comparison per query.")
        if _TAKES_MORE_OUT.match(tail):
            raise ValueError("Say in one sentence which rows to keep, for example the rows where Qty is over 5 and Zone is not North.")
        if join := re.match(r"\s+(?:and|và)\s+", tail, re.I):
            rest = tail[join.end():]
            if re.match(r"[<>!=·≤≥\d]|(?:under|over|below|above|trên|dưới)\b", rest, re.I) or (
                    op in ("eq", "ne", "contains") and not _NEXT_ACTION.match(rest)):
                raise ValueError("Use one comparison per query.")
        if office_comparisons.leaves_out(masked[:m.start()]):
            if op == "contains":
                raise ValueError("Please specify a supported positive condition.")
            op = {"eq": "ne", "ne": "eq", "lt": "gte", "lte": "gt", "gt": "lte", "gte": "lt"}[op]
        if LITERAL.fullmatch(name):
            name = name[1:-1]
        elif headers:
            # An unquoted multiword header can end in another header, e.g. Unit Price / Price.
            prefix = masked[:m.end("column")]
            names = [h for h in headers if re.search(r"(?<!\w)" + re.escape(h) + "$", prefix, re.I)]
            if names:
                name = max(names, key=len)
                # Never use the known suffix Price for an absent Unit Price.
                before = prefix[:-len(name)]
                cues = list(_PREDICATE_START.finditer(before))
                extra = before[cues[-1].end():].strip() if cues else ""
                if re.fullmatch(r"[\w -]+", extra) and extra.casefold() not in ("the", "a", "an"):
                    raise ValueError("Please specify the complete filter column.")
        clause = dict(column=_header(name, headers) if headers else name, operator=op, value=value)
    if not clause and re.search(r"\b(?:dòng|hàng) có\b.+\bsắp xếp\b", masked, re.I):
        raise ValueError("Specify the filter before sorting.")
    return clause


_SORT = re.compile(r"\b(?:sort(?:ed)? (?:the )?(?:[\w-]+ ){0,3}?by|alphabetically by|sắp xếp (?:[\w-]+ ){0,3}?theo) "
                   r"(?:(?:the )?column |cột )?", re.I)
_METRIC = re.compile(r"\b(?:total|sum|average|mean|min(?:imum)?|max(?:imum)?|tổng|cộng|trung bình|"
                     r"lớn nhất|nhỏ nhất) (?:of (?:the )?|của )?(?:column |cột )?", re.I)
_GROUP = re.compile(r"\b(?:group(?:ed)? (?:[\w-]+ ){0,4}?by|for each|per|nhóm theo|theo(?: từng| mỗi)?|"
                    r"cho (?:từng|mỗi)|by) (?:(?:the )?column |cột )?", re.I)


def named_column(question, headers, role):
    """Bind a complete, unique header only when preceded by a suitable cue."""
    masked = mask_literals(question)
    names = set()
    pattern = {"sort_by": _SORT, "group_by": _GROUP, "column": _METRIC}[role]
    for m in pattern.finditer(masked):
        tail = question[m.end():]
        if role == "group_by" and (_METRIC.match(tail) or re.search(r"\b(?:sort|sắp xếp) $", masked[:m.start()], re.I)):
            continue
        if quote := LITERAL.match(tail):
            name = quote[0][1:-1]
        else:
            possible = [h for h in headers if h and re.match(re.escape(h) + r"(?!\w)", tail, re.I)]
            if not possible:
                if (role == "sort_by" or re.match(r"(?:group(?:ed)? by|nhóm theo) ", m[0], re.I)
                        or re.search(r"\b(?:of|column|cột) $", m[0], re.I)):
                    raise ValueError("Please specify an existing column.")
                continue
            name = max(possible, key=len)
            if not _AFTER_HEADER.match(tail[len(name):]) and not office_sorting.follows(tail[len(name):]):
                raise ValueError("Please specify the complete column name.")
        names.add(_header(name, headers))
    if len(names) > 1:
        raise ValueError("Please specify one column for each query argument.")
    return next(iter(names), None)
