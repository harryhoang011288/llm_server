"""Shared English/Vietnamese intent checks for automatic Office actions."""
import re
from typing import NamedTuple

from . import office_scope


ANALYZE_ONLY = "analyze spreadsheet only"
LINK = re.compile(r'https?://[^\s<>"“”]+', re.I)
# Keep format hints without treating the stem of e.g. Draft.docx or Split.pdf
# as a verb. The host still resolves actual filenames from the original request.
_FILENAME = re.compile(r"\b[\w-]+\.(docx?|xlsx?|pptx?|csv|tsv|pdf|txt|md|rtf|json|log)\b")
# Treat examples and edit values as data. Apostrophes in don't and Tuesday's
# are not opening quotes. Keep offsets for callers slicing the original request.
LITERAL = re.compile(r'''"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|‘[^’]*’|\x60[^\x60]*\x60''')


def mask_literals(text):
    return LITERAL.sub(lambda match: " " * len(match[0]), text)


def request_parts(question):
    """Return history and the same current instruction for selection and binding."""
    def placeholder(match):
        # Preserve a sentence boundary just inside the closing quotation mark.
        value = match[0]
        return "·" * (len(value) - 1) + ("." if value[-2] in ".!?" else "·")

    masked = LINK.sub(lambda m: "·" * len(m[0]), LITERAL.sub(placeholder, question))
    # Keep a trailing restriction on editing from cancelling an explicit read.
    # Reject any other refusal in the ordinary action checks below.
    if len(question) <= 1800 and re.search(
            r"\b(?:without|don['’]t|do not|leave|keep|đừng|dung|không|khong|giữ|giu|khoan|chưa)\b", masked, re.I):
        from .office_excel_language import conversational, read_clause
        if (prefix := read_clause(question)) != question and conversational(question):
            question, masked = prefix, masked[:len(prefix)]
    # A withdrawal can be followed by a different, explicit task. Keep
    # canceled values and filenames out of both selection and binding.
    restart = replacement_start(masked)
    question, masked = question[restart:], masked[restart:]
    offset = office_scope.start(masked)
    # A short declaration can describe an approved number in the past
    # tense. Retain it only when the current edit explicitly adopts it.
    if offset and _DECLARED_NUMBER.fullmatch(masked[:offset]) and cell_edit(question):
        offset = 0
    end = offset + office_scope.request_end(masked[offset:])
    if end < len(question) and _DECLINED.search(masked[end:].lower()):
        return question[:offset], ""
    return question[:offset], question[offset:end]


def mentions_file(text, name):
    """Match the full filename so report.xlsx cannot stand in for old-report.xlsx."""
    return re.search(r"(?<![\w.-])" + re.escape(name.casefold()) + r"(?![\w-]|\.\w)", text.casefold())


def named_files(text, files):
    """Order sources by their first full match, ignoring substrings of other names."""
    matches = [(m.start(), f) for f in files if (m := mentions_file(text, f["name"]))]
    return [f for _, f in sorted(matches, key=lambda pair: pair[0])]


class CellEdit(NamedTuple):
    address: str
    value: str | int | float
    source_text: str


_CELL = re.compile(r"\b(?:cell|ô)\s+([a-z]{1,3}[1-9]\d*)\b(?!\s*:)", re.I)
# Allow a bare address only as the destination of an explicit assignment.
# Sheet names, filenames and the endpoints of a range are not destinations.
_ADDRESS = re.compile(r"(?<![\w.!:])([a-z]{1,3}[1-9]\d{0,6})\b(?!\s*:|\.\w)", re.I)
_ENTRY = re.compile(
    r"\b(?:enter|by entering|put|insert|write|type|paste|assign|save|"
    r"save a copy of (?:this|the) (?:workbook|spreadsheet) with|điền|nhập|gõ|ghi|dán|lưu)"
    r"(?:\s+(?:the|this|exact|following|literal|text|words?|phrase|value|verbatim|"
    r"giúp|mình|tôi|nguyên|văn|đúng|cụm|dòng|từ|chữ|nội dung|giá trị|tên(?: \w+){0,2})){0,6}"
    r"(?:\s+(?:[\w-]+ )?code|\s+mã(?: [\w-]+)?)?\s*:?\s*$", re.I)
_VALUE_PREFIX = re.compile(
    r"(?:=|\b(?:to(?: say(?: exactly)?)?|changed to|as|with|the (?:new )?value|thành|nội dung|giá trị|bằng|là))"
    r"(?: the text| văn bản| chữ| đúng câu)?\s*:?\s*$", re.I)


def introduces_value(prefix):
    """Use the assignment grammar even before a sheet qualifier is removed."""
    return _VALUE_PREFIX.search(prefix) or _ENTRY.search(prefix)


_INTEGER = r"(-?(?:0|[1-9]\d{0,14}))"
_NUMBER = r"(-?(?:0|[1-9]\d{0,14})(?:\.\d{1,14})?)"
_NUM_PREFIX = r"(?:(?:the )?(?:number|value|numeric value|số|giá trị|giá trị số) )?"
_NUMBER_BEFORE = re.compile(
    r"\b(?:enter|put|type|write|insert|paste|record|điền|nhập|ghi|gõ|dán) " + _NUM_PREFIX + _NUMBER +
    r" (?:in|into|at|as the (?:new )?value of|vào|tại) (?:just |only |the |đúng )*$", re.I)
_NUMBER_AFTER = re.compile(
    r"(?: (?:in|of|trong|của) (?:[\w.-]+\.xlsx|(?:the |this )?(?:[\w-]+ ){0,3}(?:workbook|spreadsheet)|"
    r"bảng tính(?: [\w-]+){0,4}?))? (?:to|with|read|=|thành|bằng|là) " + _NUM_PREFIX +
    _NUMBER + r"(?: as a number)?(?: (?:in|trong) (?:(?:file|tệp) )?[\w-]+\.xlsx)?"
    r"(?: in a copy of (?:this|the) workbook| trong (?:một )?bản sao của (?:sổ tính|bảng tính) này)?"
    r"(?: now| ngay| only)?(?: (?:and (?:save a copy|leave the rest alone)|"
    r"(?:rồi|và) lưu (?:một )?bản sao)(?: (?:for|cho) [\w -]{1,50})?)?"
    r"(?: giúp (?:mình|tôi))?(?: nhé| (?:được )?không)?[.!?]?\s*"
    r"(?:(?:(?:we|i)(?: will|['’]ll) review|(?:ngày mai )?(?:nhóm )?(?:mình|tôi) sẽ xem lại|"
    r"that(?: is|['’]s)|đây là) [^\d.!?]{1,100}[.!]?|"
    r"(?:keep everything else as it is|giữ nguyên (?:các|mọi) phần khác)[.!]?)?$",
    re.I)
_SET_CELL = re.compile(
    r"\b(?:set|change|replace|update|edit|correct|make|fill|overwrite|mark|revise|amend|give|assign|"
    r"(?:correct|update|change) the (?:revenue|price|balance|quantity|department name) in|"
    r"(?:sửa|đổi|cập nhật) (?:doanh thu|đơn giá|số dư|số lượng|tên phòng ban) (?:trong|ở|tại)|"
    r"rename|i (?:need|want) the (?:column )?(?:heading|header) in|"
    r"lưu (?:một )?bản sao .{1,70} với nội dung|thay|đổi|sửa|cập nhật|điền|nhập|ghi(?: đè)?|đặt|điều chỉnh)"
    r"\s+(?:(?:just|only|the|entry|in|at|note|figure|opening|amount|label|value|of|name|text|heading|header|"
    r"vào|trong|giá trị|của|nội dung|số|đầu kỳ|tại|ở|ghi chú|tên|tiêu đề) ){0,6}$", re.I)
_REFERENCE = re.compile(
    r"\b(?:enter|put|write|type|nhập|ghi|điền|gõ) (?:giúp (?:mình|tôi) )?"
    r"(?:that (?:number|figure|value)|(?:con số|số|giá trị) (?:đó|này)) "
    r"(?:in|into|vào|tại) (?:the )?$", re.I)
_DECLARED_NUMBER = re.compile(
    r"(?:" + _NUMBER + r" (?:is|là) [^\d.!?;]{1,90}|[^\d.!?;]{1,90} (?:is|là) " + _NUMBER +
    r"|[^\d.!?;]{1,90} (?:received|took|taking|delivered|nhận|giao) " + _NUMBER +
    r" (?:[^\W\d_]+(?: [^\W\d_]+){0,2}))[.!;]\s*"
    r"(?:(?:please|can you|could you|now|just|only|hãy|vui lòng|chỉ|bạn) )*", re.I)
_APPLY_NUMBER = re.compile(
    r"\s+(?:should (?:now )?(?:read|be)|(?:phải )?là) " + _NUMBER + r"[.!]\s+"
    r"(?:(?:please )?update the (?:workbook|spreadsheet)(?: accordingly)?|"
    r"(?:please )?fix that cell(?: for me)?(?: in the (?:file|workbook)(?: i attached)?)?|"
    r"(?:bạn |hãy )?cập nhật bảng tính(?: giúp (?:tôi|mình))?(?: nhé)?)[.!]?\s*", re.I)
_APPLY_VI = re.compile(
    r"\s+phải là (-?(?:0|[1-9]\d{0,14})(?:,\d{1,2})?)[.!]\s+(?:bạn |hãy )?chỉnh ô đó"
    r"(?: trong (?:tệp|file|bảng tính)(?: (?:mình|tôi) gửi kèm)?)?(?: giúp (?:tôi|mình))?(?: nhé)?[.!]?\s*", re.I)

_VI_CORRECTION = re.compile(
    r"(?:(?:bạn|hãy|vui lòng) )*(?:sửa theo lời dặn đó|áp dụng đính chính (?:đó|này))"
    r"(?: (?:trong|vào) (?:file excel|tệp excel|bảng tính))?(?: giúp (?:mình|tôi))?(?: nhé)?[.!?]?", re.I)


def _numeric_value(raw):
    # Keep identifiers and ambiguous formats out of numeric assignments.
    if len(raw.lstrip("-").replace(".", "")) <= 15:
        return float(raw) if "." in raw else int(raw)


def quoted_correction(history, current):
    """Accept only a single declarative cell value explicitly adopted by the user."""
    if not _VI_CORRECTION.fullmatch(current) and not re.fullmatch(
            r"(?:(?:please|can you|could you) )?(?:apply|make) (?:that|this) correction"
            r"(?: (?:in|to) (?:the|this) (?:workbook|spreadsheet|sheet))?[.!?]?|"
            r"(?:(?:bạn|hãy|vui lòng) )*(?:sửa|đổi) (?:lại )?ô đó(?: trong bảng tính)?"
            r" (?:theo lời (?:bạn|anh|chị) ấy|như trên|theo yêu cầu trên)(?: nhé)?[.!?]?", current, re.I):
        return None
    quotes = LITERAL.findall(history)
    if len(quotes) != 1 or re.search(r"\b[a-z]{1,3}\d+\b", mask_literals(history), re.I):
        return None
    value = re.fullmatch(r"(?:cell |ô )?([a-z]{1,3}[1-9]\d{0,6}) (?:should be|phải là|=) " +
                         _INTEGER + r"[.]?", quotes[0][1:-1], re.I)
    if value:
        return CellEdit(value[1].upper(), int(value[2]), current)


def cell_edit(question):
    """Resolve a literal and its destination together, in either word order."""
    instruction = mask_literals(question)
    cells = list(_CELL.finditer(instruction))
    if not cells:
        cells = list(_ADDRESS.finditer(instruction))
    if len(cells) != 1:
        return None
    cell = cells[0]
    prefix = " ".join(instruction[:cell.start()].split()) + " "
    setting = _SET_CELL.search(prefix)
    # Normalize the unquoted number word only for a direct numeric assignment.
    prefix = re.sub(r"\b(put|enter|type) (?:a )?zero (?=(?:in|into|at) (?:the )?$)", r"\1 0 ", prefix, flags=re.I)
    number = _NUMBER_BEFORE.search(prefix)
    if not number and setting:
        number = _NUMBER_AFTER.fullmatch(" " + " ".join(question[cell.end():].split()))
    # A declaration alone is not an edit. Require an explicit follow-up
    # asking to apply this value to the workbook.
    if not number:
        number = _APPLY_NUMBER.fullmatch(question[cell.end():])
    if number and (value := _numeric_value(number[1])) is not None:
        return CellEdit(cell[1].upper(), value, question)
    # Only an explicitly adopted Vietnamese quantity permits a short decimal comma.
    # Values with three digits after the separator still need clarification.
    if (amount := _APPLY_VI.fullmatch(question[cell.end():])) and (
            value := _numeric_value(amount[1].replace(",", "."))) is not None:
        return CellEdit(cell[1].upper(), value, question)
    if ref := _REFERENCE.search(prefix):
        # Adopt one explicit number from the immediately preceding assertion.
        # A date, a second number or a quoted statement makes it ambiguous.
        stated = _DECLARED_NUMBER.fullmatch(prefix[:ref.start()])
        if stated and not LITERAL.search(question) and not re.search(
                r"\b(?:or|if|was|old|previous|not|hoặc|nếu|cũ|không)\b", prefix, re.I):
            value = _numeric_value(stated[1] or stated[2] or stated[3])
            if value is not None:
                return CellEdit(cell[1].upper(), value, question)
    for literal in LITERAL.finditer(question):
        if literal.end() < cell.start():
            between = question[literal.end():cell.start()].strip()
            before = instruction[:literal.start()]
            # Excel notes are distinct from values. Never replace a cell to add a comment.
            note_as_value = re.search(r"\badd (?:the |a )?note\s+$", before, re.I) and re.search(
                r"\bas (?:its|the cell['’]s) value[.!]?$", question, re.I)
            if not (re.search(r"\bi (?:need|want)\s+$", before, re.I) and re.fullmatch(
                    r"entered in(?: the)?", between, re.I) or
                    (_ENTRY.search(before) or note_as_value) and re.fullmatch(
                        r"(?:as the (?:\w+ ){1,3})?(?:in(?:to)?|to|at|vào|tại)(?: the)?", between, re.I)):
                continue
        elif literal.start() > cell.end():
            between = question[cell.end():literal.start()].strip()
            if not setting or not _VALUE_PREFIX.fullmatch(between):
                continue
        else:
            continue
        # A value such as "Budget.xlsx" is never a reference to an attachment.
        return CellEdit(cell[1].upper(), literal[0][1:-1], question[:literal.start()] + " " + question[literal.end():])


_WITHDRAWAL = re.compile(
    r"(?:^|[.,;!?]\s+)(?:(?:actually|on second thought|no|please|wait|thôi|à|à khoan|nghĩ lại thì thôi|"
    r"i|we|vui lòng|bên mình|mình|tôi)[, ]+){0,3}"
    r"(?:cancel|withdraw|forget|drop|scratch that|skip (?:the(?! (?:records|data rows)\b)|both|it)|never mind|"
    r"bỏ (?:qua )?(?:yêu cầu|kế hoạch|ý định|đề nghị|việc|phần|biểu đồ|cả)|hủy|huỷ|rút lại|"
    r"khỏi (?:vẽ|tạo|sửa|đổi|làm|đọc|tóm tắt)|"
    r"(?:do not|don['’]t|no need to) (?:edit|write|change|modify|draw|update|create)|"
    r"(?:đừng|không cần) (?:sửa|ghi|thay|đổi|vẽ|tạo|chỉnh sửa|cập nhật))\b", re.I)
_NEXT_REQUEST = re.compile(
    r"(?:[.!?;,]\s+|\s+and\s+)(?=(?:(?:instead|now|just|please|only|thay vào đó|bây giờ|chỉ cần|chỉ|hãy|"
    r"vui lòng|bạn)[, ]+){0,4}(?:show|list|read|tell|give|check|verify|inspect|what|which|how many|convert|"
    r"replace|create|filter|set|put|enter|update|pull|paste|đọc|xem|cho|kiểm tra|đối chiếu|liệt kê|chuyển|trích|nén|"
    r"lấy|tạo|thay|tách|lọc|sửa|nhập|điền|tệp này có)\b)", re.I)


def replacement_start(masked):
    """Discard withdrawn requests, including their file references and literal values."""
    # A read followed by "don't change the file" retains the read. Let
    # action_text check that the preceding clause is actually read-only.
    note = _READ_ONLY.search(masked.lower())
    canceled = list(_WITHDRAWAL.finditer(masked, 0, note.start() if note else len(masked)))
    if not canceled:
        return 0
    start = canceled[-1].end()
    boundary = _NEXT_REQUEST.search(masked, start)
    if not boundary:
        return len(masked)
    # A conjunction can join two canceled steps. Only split a weak
    # boundary after a self-contained object or an explicit restart.
    if boundary[0].strip().lower() in ("and", ","):
        obj = masked[start:boundary.start()].strip()
        if re.search(r"\b(?:do not|don['’]t|no need to|đừng|không cần)\b", canceled[-1][0], re.I):
            return len(masked)
        if not (re.match(r"(?:instead|thay vào đó)\b", masked[boundary.end():], re.I) or
                re.fullmatch(r"(?:the |my )?(?:chart|plot|report)|"
                             r"(?:yêu cầu )?(?:vẽ )?biểu đồ(?: đi)?", obj, re.I)):
            return len(masked)
    if re.search(r"\b(?:if|unless|until|nếu|trừ khi|đến khi)\b", masked[start:boundary.start()], re.I):
        return len(masked)
    return boundary.end()


_READ_ONLY = re.compile(
    r"[,.; ]+\s*(?:please )?(?:without (?:changing|editing|saving|modifying|updating|writing to)|"
    r"(?:do not|don['’]t) (?:edit|modify|change|update|save)|"
    r"(?:đừng|không|không cần) (?:sửa|đổi|chỉnh sửa|thay đổi|cập nhật|lưu))"
    r"(?: (?:the|this|any|anything|file|original|workbook|spreadsheet|sheet|it|them|formulas?|tệp|gì|bảng tính|"
    r"các công thức đó|này|bản|gốc|nhé)){0,5}[.!]?$")

# A conditional instruction does not authorize an immediate edit.
_PENDING_APPROVAL = re.compile(
    r"\b(?:(?:if|unless|once|when|only after|after|until) (?:[\w'-]+ ){0,5}"
    r"(?:approve[sd]?|approval|confirm(?:s|ed|ation)?|authorize[sd]?|signs? off|permission|go.ahead)|"
    r"(?<!trước )(?<!truoc )(?:nếu|khi|sau khi|chỉ khi|neu|chi khi) (?:[\w-]+ ){0,5}"
    r"(?:duyệt|duyet|chấp thuận|chap thuan|xác nhận|xac nhan|đồng ý|dong y))\b")
# A final "không?" often makes a request polite. Require a negative construction
# or an action verb after không, rather than rejecting every occurrence.
_DECLINED = re.compile(
    r"\b(?:(?:leave|keep) (?:the |these |both |all |my |those )*(?:files?|attachments?|documents?|uploads?|them) "
    r"(?:closed|unopened|untouched)|without (?:opening|accessing|using|consulting) (?:any |the |these )?(?:files?|attachments?)|"
    r"(?:no[ -]?one|nobody) (?:should|may|can) (?:access|open|read|edit)|không ai được|chờ tin nhắn|"
    r"won['’]t(?! need )|will not(?! need )|not until|(?:chưa|không) (?:cần |được )?(?:mở|đụng (?:đến|vào)|chạm vào|dùng|xử lý) "
    r"(?:các |hai |cả hai )?(?:tệp|file|tài liệu)|để (?:các |hai )?(?:tệp|file) (?:đóng|yên))\b|"
    r"\b(?:take back (?:the|my|that) request|scratch that|forget (?:it|that|my request)|changed (?:my|our) mind|never mind|nevermind|not now|"
    r"ignore (?:that|the|my|our|this|previous)|please wait|do nothing|đừng làm gì|để sau|thôi[, ]+để nguyên|"
    r"à thôi|thôi[, ]+(?:mình|tôi) (?:đã )?(?:tìm thấy|tìm được|có đủ|xong)|"
    r"bỏ (?:qua )?(?:yêu cầu|kế hoạch|ý định|đề nghị|việc)|để nguyên (?:đi|thôi|nhé)|"
    r"bỏ (?:đi|qua) nhé|không làm nữa|no need for you to)\b|"
    r"\b(?:(?:do|did|would|should|must)(?: not|n['’]t)|never|no need to|(?:please|better|rather|you) not|avoid|refrain from|"
    r"cancel|call off|withdraw (?:my |the )?request|not ready to|hold off|put off|postpone|"
    r"(?:will|['’]ll) (?:let you know when to (?:start|proceed)|approve (?:it|this|that) later)|"
    r"sẽ (?:báo khi nào (?:bắt đầu|làm)|phê duyệt sau)|"
    r"wait (?:before|until|for)|skip (?:\w+ing|the)|not yet|"
    r"without (?:creating|making|writing|saving|editing|changing|updating|exporting)|"
    r"(?:(?<!nội )(?<!noi )dung|khong|chua|khoi) (?:can |duoc |voi |nen )?(?:sua|doi|chuyen|xuat|luu(?! gi ca)|them|chen|ghi|dien|tach|"
    r"loc|in dam|dinh dang|di chuyen|thay|gop|tao|cap nhat|doc|mo|kiem tra|phan tich|tinh tong)|"
    r"đừng|chớ|khoan|hoãn|tạm dừng|hẵng|hủy|huỷ|rút lại|chưa sẵn sàng|"
    r"(?:chờ|đợi) (?:tôi|mình|đến|cho|xác nhận|phê duyệt)|"
    r"(?:không|chưa) (?:cần|được|muốn|nên|bao giờ|phải|vội|tạo|lập|soạn|viết|ghi|lưu|xuất|"
    r"sửa|đổi|chỉnh sửa|điều chỉnh|thay|cập nhật|đặt|thêm|chèn|xóa|chuyển|dịch|tách|gộp|ghép|nén|"
    r"lọc|sắp xếp|vẽ|đọc|tìm|trích xuất|điền|tóm tắt|kiểm tra|che|ẩn|bôi đen|xếp hạng|liệt kê|nhập|gõ|dán|trích|làm))\b"
)
_GUIDANCE = re.compile(
    r"\b(?:how (?:do|can|to|would|should|could)|how-to|show me how|walk me through|teach me|tutorial|"
    r"instructions (?:for|to)|steps (?:to|for)|(?:which|what) (?:steps?|menu|button|option|command|(?:excel )?shortcut)|"
    r"thông thường khi|(?:is|are) .{1,60} the same (?:thing )?as|"
    r"(?:what|where) (?:in [\w -]{1,35} )?(?:do|should|can|would) i (?:click|select|press|go|choose)|"
    r"(?:only|just) (?:need|want) (?:the )?steps|"
    r"where (?:is|can i find) (?:the )?(?:menu|button|option)|what(?: is|['’]s) the difference between|"
    r"what (?:does|do) .{0,100}\bmean|why (?:do|does|is|are|should|would)|"
    r"(?<!khoảng )(?<!ngăn )(?<!phân )cách(?! nhau)|"
    r"(?<!tài liệu )(?<!sách )(?<!cuốn )(?<!bản )(?<!buổi )(?<!dịch )(?<!tờ )hướng dẫn|"
    r"làm sao|làm thế nào|lam sao|lam the nao|huong dan|chi (?:minh|toi) cach|cac buoc de|"
    r"giải thích|tại sao|vì sao|khác gì|khác nhau (?:ra sao|thế nào|như thế nào)|như thế nào|"
    r"bước nào|các bước để|(?:bấm|nhấn|chọn) (?:vào )?đâu|(?:phải |cần )?vào đâu để|"
    r"(?:menu|nút|lệnh|tùy chọn) nào|tùy chọn .{0,100}ở đâu|nghĩa là gì)\b"
)
_QUESTION = re.compile(
    r"^(?:(?:can|could|would) you )?(?:please )?(?:explain|describe how|what (?:is an?|happens if|if)|is it possible to|"
    r"what['’]s an?|(?:can|should|could) i(?! (?:get|have|see))|if i|nếu (?:tôi|mình)|(?:tôi|mình) nên|"
    r"có phải|is (?:the |this |my )?zip)\b"
)

# Match the scope of the request before the individual file operations. A past
# instruction or a description of the UI can contain a perfectly valid command.
_INACTIVE = re.compile(
    r"\b(?:changed (?:my|our) mind|on hold|disregard (?:it|that|the|my)|no (?:longer (?:any )?)?(?:need|reason) to|"
    r"no longer (?:want|need)|(?:do|does) (?:i|we|it) (?:need|want)|does it make sense|"
    r"leave (?!the rest alone).{0,50} (?:alone|untouched|as (?:it is|is))|"
    r"(?:i|we) (?:used to|was going to|were going to|asked \w+ to|(?:have )?already "
    r"(?:merged|changed|created|saved|added|updated|edited|translated|exported|wrote|written))|"
    r"khỏi (?:cần|phải|làm|nén|tạo|sửa|dịch|gộp|xuất|thêm|ghi|nhập)|cứ để nguyên|gác lại|"
    r"bỏ qua yêu cầu|đổi ý|đang cân nhắc|hỏi để biết|"
    r"(?:tôi|mình|chúng tôi) (?:đã|từng) (?:nhờ|yêu cầu|dịch|gộp|sửa|tạo|điền|thêm|nhập|gõ|dán|ghi)|"
    r"(?:từng|đã) (?:dặn|nhờ|yêu cầu)|(?:hôm qua|lần trước) (?:tôi|mình) nhờ)\b"
)
_EXPLANATION = re.compile(
    r"\b(?:if i(?! print\b)|would (?:i|we) need|what happens (?:if|when)|whether (?:it is|it['’]s) possible|"
    r"is there (?:a|an) (?:way|shortcut|limit)|"
    r"(?:what is|what['’]s) the (?:usual|typical|recommended)|what does .{0,80} do in|"
    r"were you able to|what should go into|(?:bị|được) (?:che|ẩn|bôi đen)|"
    r"có nên|có bắt buộc|có tác dụng gì|dùng (?:phần mềm|công cụ) (?:gì|nào)|"
    r"có thể chứa tối đa|có thể thay đổi không|thường .{0,60}(?:bao nhiêu|khi nào|lúc nào))\b"
)
_CHAT_ONLY = re.compile(
    r"\b(?:right |here )?in (?:this |the )?chat\b|"
    r"\b(?:trong (?:cuộc )?(?:trò chuyện|đoạn chat)(?: này)?|trả lời tại đây)\b"
)

# Advice, consequences and capability questions can contain a complete edit
# specification. They must also be tool-free in the unplanned fallback.
_ADVICE = re.compile(
    r"\b(?:tips? (?:on|for|to|about)|any tips|advice (?:on|for|about)|"
    r"(?:best|easiest|quickest|safest|simplest) (?:way|practice)s? (?:for|to)|"
    r"(?:is|would|will) it (?:be )?(?:more |a good )?(?:idea|safe|better|ok|possible|necessary|advisable|wise|polite|courteous|correct|right)|"
    r"^(?:will|would|could) (?:i(?! (?:get|see|have))|we|it|this|that|merging|splitting|changing|adding|editing|creating)\b|"
    r"(?:if|when) (?:we|i) (?:add|write|export|merge|filter|sort|change|make|edit)|"
    r"suggested (?:that )?(?:we|i)|(?:can|does) (?:ocr|excel|word|powerpoint|this app|the software)|"
    r"(?:does|would) it (?:cost|take|work)|(?:what|which) .{0,45}(?:should|could|would) (?:i|we)|"
    r"(?:what|how) (?:would|will|might) happen|what happens (?:to|when)|"
    r"(?:mẹo|bí quyết|kinh nghiệm|lời khuyên|lưu ý) (?:nào|gì|để|khi|về)|xin (?:mẹo|lời khuyên)|"
    r"(?:^liệu\b.{0,130}\b(?:có|không)|(?<!số )(?<!tài )(?<!dữ )liệu có)|"
    r"có (?:an toàn|mất (?:thêm )?phí|rủi ro|nên|ảnh hưởng|làm mất|lịch sự)|"
    r"what (?:are|is) .{0,65}used for|dùng để làm gì|nên (?:gồm|bao gồm|có)|"
    r"will the audience|khán giả có thấy|"
    r"có cần (?:phải |dùng )|(?:hợp lý|lịch sự) hơn|gợi ý (?:mình|tôi)|"
    r"^(?:khi (?:mình|tôi)|phần mềm .{0,40}có thể)\b.{0,130} không|"
    r"có ngăn .{0,80} không|"
    r"(?:mình|tôi) (?:muốn|cần) biết (?:cách|liệu)|(?:mình|tôi) nên|giả sử|"
    r"nếu .{0,140} thì\b.{0,100}\b(?:sao|có|không|hơn)|"
    r"^(?:if|suppose|imagine)\b.{0,150}\b(?:could|would|should|can|will|why|does|is|what|how))\b"
)


def _spreadsheet_request(text):
    """Distinguish limits on reply format and access from an instruction to stop."""
    if re.search(r"\b(?:headers?|field names|tên trường|tiêu đề)\b", text):
        text = re.sub(r"[.?!;]\s+(?:skip the (?:records|data rows)|không cần liệt kê các (?:dòng|lượt|bản ghi)"
                      r"(?: \w+){0,3})[.!]?$", "", text)
    text = re.sub(r"\bmô tả cấu trúc ([^.?!]{0,60}) bằng cách liệt kê\b", r"mô tả cấu trúc \1 liệt kê", text)
    text = re.sub(r"\b(cột nào [^?]{0,50}ô trống[^?]{0,25}\?) (?:tôi|mình) đang cân nhắc nên "
                  r"(?:làm sạch|xử lý) cột nào trước[.!]?$", r"\1", text)
    if not re.search(r"\b[a-z]{1,3}[1-9]\d{0,6}\b", text):
        return text
    # Here “đặt” modifies a reservation, not a destination cell. The
    # preservation clause applies to cells outside an explicit edit.
    text = re.sub(r"\bđặt (?=phòng\b)", "", text)
    text = re.sub(r"[.!;]\s+keep the rest of the (?:sheet|worksheet|workbook|spreadsheet) unchanged[.!]?$", "", text)
    text = re.sub(r" and leave everything else as it is[.!]?$", "", text)
    if re.match(r"^(?:(?:please|hãy|bạn|vui lòng) )*(?:save a copy|lưu (?:một )?bản sao)", text):
        text = re.sub(r"[.!;]\s+(?:leave the original alone|giữ nguyên bản gốc)[.!]?$", "", text)
    if re.match(r"^(?:please )?rename the (?:header|heading) in ", text):
        text = re.sub(r"[.!;]\s+leave the sheet name alone[.!]?$", "", text)
    # In a delegated edit, "bằng cách nhập" introduces the exact operation.
    # In "chỉ tôi cách nhập", the user is asking for instructions.
    if re.match(r"^(?:(?:bạn|hãy|vui lòng) )*(?:đánh dấu|cập nhật|sửa)\b", text):
        text = re.sub(r"\bbằng cách (?=(?:nhập|điền|cập nhật)\b)", "", text)
    text = re.sub(r"^hướng dẫn (?=trên (?:hộp|nhãn|bao bì)\b[^.!?]{1,80}[.!] hãy (?:điền|nhập)\b)", "văn bản ", text)
    text = re.sub(r"\b(?:has|have) (?:anyone|someone|they|we) (?:put|entered|typed|written)\b", "what is", text)
    text = re.sub(r"\b(?:đã )?có ai (?:điền|nhập|ghi)(?: gì)?\b", "có giá trị", text)
    text = re.sub(r"\b(?:phím|ký tự) tab để (?:tôi|mình) dán\b", "phím tab", text)
    text = re.sub(r"\bdán (?:nội dung|dữ liệu) (.{1,75}?) vào đây\b", r"hiển thị \1 vào đây", text)
    # Keep the guard if an edit, cancellation or non-reply destination is possible.
    if not re.search(r"\b(?:put|set|edit|change|update|create|enter|fill|replace|write|copy to|save|paste|"
                     r"sửa|tạo|đặt|đổi|dán|thay|nhập|gõ|điền|lưu|cập nhật)\b", text):
        text = re.sub(r"^(?:leave (?:the workbook as it is|them alone for now) and (?:just )?)(?=show|read)", "", text)
        text = re.sub(r"[.,;]\s*(?:leave the workbook as it is|cứ để nguyên (?:tệp excel|bảng tính)|đừng làm tròn)[.!]?$",
                      "", text)
        text = re.sub(r"[.?] nếu (?:có|vượt)(?: giá trị)?(?:,| thì) (?:ghi (?:luôn )?vào câu trả lời|"
                      r"trả lời\s*, còn lại thì ghi\s*|trích nguyên văn)(?: giúp (?:mình|tôi)| nhé)?[.!]?$", "?", text)
    return text


def action_text(text):
    """Return only the instruction in a normalized request, or '' to abstain."""
    history, current = request_parts(text)
    # Counts already provided in the chat and paper exercises don't
    # authorize an attachment lookup. Check before dropping the context.
    plain = mask_literals(text)
    if re.search(r"\b(?:general difference between|in general,? what|khác nhau thế nào về lý thuyết)\b", plain):
        return ""
    if _PENDING_APPROVAL.search(plain) or re.search(
            r"\b(?:remind me to|(?:nhắc|nhac) (?:tôi|mình|toi|minh) (?:nhớ|nho|kiểm tra|kiem tra|làm|lam))\b", plain):
        return ""
    if re.search(r"\b(?:formulas?|công thức|cong thuc)\b", plain) and re.search(
            r"\b(?:did you|have you|(?:bạn|ban) (?:đã|da)|cách (?:xem|kiểm tra)|cach (?:xem|kiem tra))\b", plain):
        return ""
    if re.search(r"\b(?:nên dùng|nen dung|nên nhập|nen nhap) (?:công thức|cong thuc) (?:nào|nao)\b", plain):
        return ""
    if re.search(r"^(?:please |hay |hãy |xin )?(?:dừng|đừng|huy (?:viec|yeu cau|lenh)|khong (?:can |duoc )?(?:mo|doc|xuat|luu|sua))\b", plain):
        return ""
    if re.search(r"\b(?:no file is involved|without (?:any )?file access|paper exercise|"
                 r"không liên quan đến tệp|chỉ (?:là )?bài tập giả định)\b", plain):
        return ""
    if re.search(r"\d", plain) and re.search(
            r"\b(?:did (?:i|we) (?:find|count)|(?:mình|tôi) (?:đã )?(?:tìm thấy|đếm được))\b", current) and (
            history or re.search(r"\b(?:i|we) counted\b", plain)):
        return ""
    # Never discard a refusal when separating a reported edit from a request.
    if history:
        background = mask_literals(LINK.sub(" ", history))
        # A previous intention to wait can be superseded by a new instruction.
        background = re.sub(r"\b(?:was going to wait until|định chờ đến)\b", " ", background)
        if _DECLINED.search(background):
            return ""
    if re.search(r"%|\b(?:formulas?|công thức|cong thuc|percent|phần trăm)\b", current):
        from .office_excel_router import read_exception
        from .office_excel_language import read_clause
        if read_exception(current) and not _INACTIVE.search(read_clause(plain)):
            return ANALYZE_ONLY
    text = current
    text = " ".join(mask_literals(LINK.sub(" ", text)).split())
    text = _FILENAME.sub(r".\1", text)
    if not re.search(r"\w", text):
        return ""
    text = _spreadsheet_request(text)
    # Keep noun phrases out of verb matching (e.g. sản xuất = production).
    text = re.sub(r"\b(?:sản xuất|lưu động|giữ nguyên cách viết|viết (?:hoa|thường)|đã được điền|ghi chép thủ công)\b", " ", text)
    # A data export can be the input to an inspection. Preserve any later
    # imperative to save the profile, but don't invent one from the source.
    text = re.sub(r"\b(?:data|csv|this|the|that|attached) export\b(?! (?:it|as|to|into)\b)", "data", text)
    text = re.sub(r"\b(?:tệp|file|dữ liệu) xuất(?: ra)?\b(?! (?:thành|sang|vào)\b)", "dữ liệu", text)
    text = re.sub(r"\btổng quan\b", "thống kê", text)
    text = re.sub(r"\bhow many pages (?:would|will) i need to print\b", "how many pages", text)
    # Drafting and summarizing never send mail.
    text = re.sub(r"\bwithout sending(?: (?:it|anything|an? e-?mail))?\b", "", text)
    # In a review request this describes missing information, not a postponed form edit.
    text = re.sub(r"\b(?:trường(?: giữ chỗ)?|chỗ trống|mục)(?: nào)?(?: trong (?:biểu )?mẫu)? chưa (?:được )?điền\b",
                  "chỗ trống", text)
    # "hướng dẫn" can modify a manual or a document being reviewed.
    text = re.sub(r"\b(tài liệu word|tệp word|sổ tay|bản pdf|pdf công khai|tờ|bản) hướng dẫn\b", r"\1", text)
    # Questions about a previous value must not repeat the assignment.
    text = re.sub(r"\bwhat did (?:i|we|you|he|she|they) (?:put|write|enter|insert|type|add)\b", "what is", text)
    text = re.sub(r"\bwhich (.{1,40}?) did (?:i|we|you|he|she|they) (?:put|write|enter|insert|type|add)\b",
                  r"which \1 is", text)
    text = re.sub(r"\bnếu có thì (?:ô đó )?ghi gì\b", "có nội dung gì", text)
    text = re.sub(r"\b(?:đã )?(?:ghi|nhập|viết) gì\b", "có nội dung gì", text)
    if _CELL.search(text) and re.search(r"\bđã (?:ghi|nhập|điền)\b.*\bchưa\b", text):
        text = re.sub(r"\bđã (?:ghi|nhập|điền)\b", "có", text)
    # An unselectable scan can motivate OCR. Keep any separate refusal intact.
    if re.search(r"\b(?:chạy|dùng|thực hiện) ocr\b", text):
        text = re.sub(r"\bkhông (?:bôi đen|chọn) được (?:chữ|văn bản)\b", "bản quét", text)
    # Check the entire request for cancellation before discarding context.
    if re.search(r"\b(?:without (?:exporting|creating|saving)|không (?:cần )?(?:xuất|tạo|lưu))\b", text):
        from .office_excel import NO_EXPORT, parse
        if not _DECLINED.search(NO_EXPORT.sub("", text.rstrip(".!?"))) and (
                plan := parse(current)) and plan[0] == "data_analyze":
            return "read spreadsheet"
    if _DECLINED.search(text) and (note := _READ_ONLY.search(text)):
        lookup = text[:note.start()]
        if (read_request(lookup) or "give me" in lookup or "hiển thị" in lookup or re.search(
                r"^(?:walk me through|explain|nếu vùng|giải thích)\b.*\b(?:formulas?|công thức)\b", lookup)) and re.search(
                r"\b[a-z]{1,3}[1-9]\d*\b", lookup) and not re.search(
                r"\b(?:create|export|save|write|change|edit|update|insert|put|set|enter|fill|"
                r"tạo|lưu|xuất|ghi|nhập|viết|điền|đổi|thay|đặt|sửa|chèn|cập nhật)\b", lookup):
            text = lookup
    if _DECLINED.search(text):
        return ""
    if re.search(r"%|\b(?:percent|phần trăm|phan tram|formula[s]?|công thức|cong thuc)\b", text):
        from .office_excel_language import conversational
        if (plan := conversational(current)) and plan[1]["analysis"]["kind"] in ("scenario", "formulas"):
            return text
    if _VI_CORRECTION.fullmatch(text):
        return "apply that correction" if quoted_correction(history, current) else ""
    # Explain a formula at a specific location only. General questions on
    # writing formulas remain in chat, including examples with cell addresses.
    if re.search(r"\b(?:walk me through|explain|giải thích|what does (?:the )?formula|công thức .{0,40} nghĩa là gì)\b", text):
        from .office_excel import parse
        if (plan := parse(current)) and plan[0] == "data_analyze":
            analysis = plan[1]["analysis"]
            if analysis.get("kind") == "formulas" and analysis.get("cell"):
                return text
    if re.search(r"\b(?:translate (?:the |this )?(?:phrase|sentence|quote)|dịch (?:câu|cụm từ))\b", text):
        return ""
    if ".xlsx" in text and not _INACTIVE.search(text) and not _DECLINED.search(plain):
        from .office_excel_router import workbook_question
        if workbook_question(text):
            return ANALYZE_ONLY
    text = office_scope.directive(text)
    if not text or _INACTIVE.search(text):
        return ""
    if read_request(text) or re.search(r"\btrích nguyên văn\b", text):
        text = re.sub(r"\b(?:that was used to|which was used to|đã dùng để)\b[^.,;!?]*", " ", text)
    if (_GUIDANCE.search(text) or _QUESTION.match(text) or _ADVICE.search(text)
            or re.match(r"^would (?:a|an|the)\b", text)
            or _EXPLANATION.search(text) or re.match(
                r"^(?:(?:will|would|is|are) .{0,100}\busually\b|(?:did|have) (?:i|you|we)\b)", text)):
        return ""
    if re.search(r"\b(?:template|theme|mẫu)\b", text) and re.search(
            r"^(?:does|did) .{0,70}\buse\b|\bcó dùng\b.{0,80}\bkhông\b", text):
        return ""
    # An IF formula is a literal argument, separate from a conditional instruction.
    if re.search(r"=\s*if\(", text):
        from .office_excel import parse
        if (plan := parse(current)) and plan[0] == "excel_batch" and plan[1]["changes"][0]["kind"] == "formula":
            text = re.sub(r"=if\(", "=function(", text)
    if (_CELL.search(text) or _ADDRESS.search(text)) and re.search(r"\b(?:if|unless|or|nếu|trừ khi|hoặc|hay là)\b", text):
        # A conditional or choice cannot be represented by a single literal write.
        if re.search(r"\b(?:set|update|change|enter|type|put|paste|write|insert|đổi|sửa|ghi|nhập|gõ|điền|dán)\b",
                     re.sub(r"chặn (?:luôn )?nếu ai nhập giá trị khác[.!]?$", "", text)):
            return ""
    if (_CHAT_ONLY.search(text) and re.search(r"\b(?:write|draft|translate|dịch|viết|soạn)\b", text)
            and not re.search(r"\.(?:docx|xlsx|pptx|pdf)\b|attached|đính kèm", text)):
        return ""
    # A definition is different from asking what a specific file contains.
    if re.search(r"\blà gì\b", text) and not re.search(
            r"\b(?:này|đính kèm|trong|tiêu đề|ô|tên tệp|kích thước|bao nhiêu tab|vùng đã dùng|tên các tab)\b", text):
        return ""
    return text


def cell_choice(text):
    """Ask for a destination when an otherwise unplanned edit names alternatives."""
    _, request = request_parts(text)
    request = mask_literals(request)
    if (_DECLINED.search(request) or _GUIDANCE.search(request) or _ADVICE.search(request)
            or not office_scope.directive(request)):
        return
    if not re.search(r"\b(?:put|enter|set|change|update|write|điền|nhập|ghi|đặt|đổi|sửa|cập nhật)\b", request):
        return
    if choice := re.search(r"\b[a-z]{1,3}[1-9]\d* (or|hay|hoặc) (?:cell |ô )?[a-z]{1,3}[1-9]\d*\b", request):
        if choice[1] == "or":
            return "Which cell should I use? Please confirm one destination address."
        return "Bạn muốn điền vào ô nào? Vui lòng xác nhận một địa chỉ ô."


def read_request(text):
    """Recognize information requests even if no single read operation wins."""
    return bool(re.search(
        r"\b(?:what|which|where|when|whose|how (?:many|much|large|big|long)|tell me|let me see|"
        r"show|read|quote|inspect|list|look inside|find|search|look for|check|display|summari[sz]e|"
        r"paste .{0,50} (?:here|characters)|chép .{0,40} ký tự|"
        r"bao nhiêu|mấy|nào|ở đâu|gì|đọc|xem|cho biết|cho (?:mình|tôi) biết|tìm|liệt kê|tóm tắt|kiểm tra)\b", text)
        or text.endswith("?"))


def protect_fallback(instruction, has_files):
    """Limit an unplanned local information request to read-only tools."""
    return has_files or read_request(instruction) or not office_scope.change_request(instruction)


_FILE_WORD = (r"(?:files?|word|excel|powerpoint|pdf|docx|xlsx|pptx|csv|documents?|reports?|presentations?|slides?|"
              r"spreadsheets?|workbooks?|downloads?|tệp|tập tin|tài liệu|báo cáo|bảng tính|bản trình chiếu|"
              r"bài thuyết trình)")
_FILE = re.compile(r"\b" + _FILE_WORD + r"\b")
# Refusing a file or an edit. "Don't make it too long" only says what goes into one.
_NO_FILE = re.compile(
    r"\b(?:do not|don['’]t|didn['’]t|never|no need to|without|not to|đừng|chớ|không|chưa cần|khoan)\s+(?:\w+\s+){0,3}?"
    r"(?:creat\w*|mak\w*|writ\w*|sav\w*|export\w*|generat\w*|edit\w*|chang\w*|updat\w*|set|want|need|send|"
    r"tạo|lập|soạn|viết|lưu|xuất|sửa|đổi|ghi|cập nhật|cần|muốn|gửi)\b"
    r"(?:(?:\s+(?:it|this|that|anything|nó|gì(?: cả)?))?\s*(?=[.,;!?]|$)|"
    r"(?:\s+[\w-]+){0,3}?(?:\s+(?:" + _FILE_WORD + r"|(?:cell|ô) [a-z]{1,3}\d+))+\b)|"
    r"\bno(?:\s+" + _FILE_WORD + r")+\b")
_CANCELLED = re.compile(r"\b(?:scratch that|never ?mind|forget (?:it|that)|changed my mind|cancel (?:it|that)|"
                        r"không làm nữa|thôi khỏi|bỏ qua yêu cầu)\W*$")
_HOW_TO = re.compile(r"(?:how(?! about)|why|explain|show me how|teach me|hướng dẫn|làm sao|làm thế nào|cách|tại sao|"
                     r"vì sao|giải thích)\b")
_THEN = re.compile(r"\b(?:then|and|also|sau đó|rồi|và)\b|[.;,!?]\s+")


def allow_writers(prompt):
    """Offer normal chat's file tools unless the user refuses a file, asks how to do it, or only looks something up."""
    if not prompt:
        return True  # too long to judge
    text = " ".join(mask_literals(LINK.sub(" ", prompt)).split())
    if _PENDING_APPROVAL.search(text) or office_scope.PREVIEW.search(text):
        return False
    if _CANCELLED.search(text):
        return False
    text = _NO_FILE.sub(" ", text).strip()
    if _HOW_TO.match(text) or office_scope._LOOKUP.match(text):
        # "Explain X and put it in a Word file" still asks for one.
        return any(office_scope._CHANGE.search(part) for part in _THEN.split(text)[1:])
    return bool(office_scope._CHANGE.search(text) or _FILE.search(text))


def selection_text(text):
    """Collapse polite wrappers only for matching, after masking data and checking for refusals."""
    text = re.sub(r"\b(tra|lấy|trích|chỉ|tìm|làm|đọc|viết|tạo|soạn|dịch|nhập|điền) giúp(?: mình| tôi)?\b", r"\1", text)
    text = re.sub(r"\bi(?:['’]d| would) like to see\b", "show", text)
    text = re.sub(r"\blook (?:it|them) up\b", "look up", text)
    text = re.sub(r"\btệp nào lưu trong\b", "tệp nào đã lưu trong", text)
    # Asking for a measurement is different from asking for a new workbook.
    text = re.sub(r"\bgive me (?=(?:(?:its|their|the) )?(?:names?|dimensions?|row count|column count)\b)",
                  "show ", text)
    return text
