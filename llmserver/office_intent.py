"""Shared English/Vietnamese intent checks for automatic Office actions."""
import re
from typing import NamedTuple

from . import office_scope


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
    offset = office_scope.start(masked)
    end = offset + office_scope.lookup_end(masked[offset:])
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
    value: str | int
    source_text: str


_CELL = re.compile(r"\b(?:cell|ô)\s+([a-z]{1,3}[1-9]\d*)\b(?!\s*:)", re.I)
_ENTRY = re.compile(
    r"\b(?:enter|put|insert|write|type|paste|điền|nhập|gõ|ghi|dán)"
    r"(?:\s+(?:the|this|exact|following|literal|text|words?|phrase|value|verbatim|"
    r"giúp|mình|tôi|nguyên|văn|đúng|cụm|dòng|từ|chữ|nội dung|giá trị)){0,6}"
    r"(?:\s+(?:[\w-]+ )?code|\s+mã(?: [\w-]+)?)?\s*:?\s*$", re.I)
_INTEGER = r"(-?(?:0|[1-9]\d{0,14}))"
_NUMBER_BEFORE = re.compile(
    r"\b(?:enter|put|type|write|điền|nhập|ghi|gõ) (?:the )?(?:number|số) " + _INTEGER +
    r" (?:in|into|vào|tại) (?:the )?$", re.I)
_NUMBER_AFTER = re.compile(
    r"(?: (?:in|of|trong|của) [\w.-]+\.xlsx)? (?:to|with|thành|bằng|là) (?:(?:the )?(?:number|số) )?"
    + _INTEGER + r"(?: now| ngay)?(?: giúp (?:mình|tôi))?(?: nhé)?[.!]?\s*"
    r"(?:(?:(?:we|i)(?: will|['’]ll) review|(?:ngày mai )?(?:nhóm )?(?:mình|tôi) sẽ xem lại) [^.!?]{1,100}[.!]?)?$",
    re.I)
_SET_CELL = re.compile(r"\b(?:set|change|update|edit|fill|đổi|sửa|cập nhật|điền|nhập|ghi|đặt(?: giá trị)?)"
                       r"\s+(?:(?:the|in|vào) )?$", re.I)


def quoted_correction(history, current):
    """Accept only a single declarative cell value explicitly adopted by the user."""
    if not re.fullmatch(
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
    if len(cells) != 1:
        return None
    cell = cells[0]
    setting = _SET_CELL.search(instruction[:cell.start()])
    number = _NUMBER_BEFORE.search(instruction[:cell.start()])
    if not number and setting:
        number = _NUMBER_AFTER.match(question[cell.end():])
    if number:
        return CellEdit(cell[1].upper(), int(number[1]), question)
    for literal in LITERAL.finditer(question):
        if literal.end() < cell.start():
            between = question[literal.end():cell.start()].strip()
            if not re.fullmatch(r"(?:in(?:to)?|to|vào|tại)(?: the)?", between, re.I):
                continue
            if not _ENTRY.search(instruction[:literal.start()]):
                continue
        elif literal.start() > cell.end():
            between = question[cell.end():literal.start()].strip()
            if not setting or not re.fullmatch(r"(?:to|as|with|=|thành|nội dung|giá trị|bằng)\s*:?", between, re.I):
                continue
        else:
            continue
        # A value such as "Budget.xlsx" is never a reference to an attachment.
        return CellEdit(cell[1].upper(), literal[0][1:-1], question[:literal.start()] + " " + question[literal.end():])


# A final "không?" often makes a request polite. Require a negative construction
# or an action verb after không, rather than rejecting every occurrence.
_DECLINED = re.compile(
    r"\b(?:take back (?:the|my|that) request|scratch that|forget (?:it|that|my request)|changed (?:my|our) mind|never mind|nevermind|not now|"
    r"ignore (?:that|the|my|our|this|previous)|please wait|để sau|thôi[, ]+để nguyên|"
    r"à thôi|bỏ qua yêu cầu|để nguyên (?:đi|thôi|nhé)|bỏ (?:đi|qua) nhé|không làm nữa|no need for you to)\b|"
    r"\b(?:(?:do|did|would|should|must)(?: not|n['’]t)|never|no need to|(?:please|better|rather|you) not|avoid|refrain from|"
    r"cancel|call off|withdraw (?:my |the )?request|not ready to|hold off|put off|postpone|"
    r"wait (?:before|until|for)|skip (?:\w+ing|the)|not yet|"
    r"without (?:creating|making|writing|saving|editing|changing|updating|exporting)|"
    r"đừng|chớ|khoan|hoãn|tạm dừng|hẵng|hủy|huỷ|rút lại|chưa sẵn sàng|"
    r"(?:chờ|đợi) (?:tôi|mình|đến|cho|xác nhận|phê duyệt)|"
    r"(?:không|chưa) (?:cần|được|muốn|nên|bao giờ|phải|vội|tạo|lập|soạn|viết|ghi|lưu|xuất|"
    r"sửa|đổi|chỉnh sửa|thay|cập nhật|đặt|thêm|chèn|xóa|chuyển|dịch|tách|gộp|ghép|nén|"
    r"lọc|sắp xếp|vẽ|đọc|tìm|trích xuất|điền|tóm tắt|kiểm tra|che|ẩn|bôi đen|xếp hạng|liệt kê|nhập|gõ|dán|trích|làm))\b"
)
_GUIDANCE = re.compile(
    r"\b(?:how (?:do|can|to|would|should|could)|how-to|show me how|walk me through|teach me|tutorial|"
    r"instructions (?:for|to)|steps (?:to|for)|(?:which|what) (?:steps?|menu|button|option|command)|"
    r"(?:what|where) (?:in [\w -]{1,35} )?(?:do|should|can|would) i (?:click|select|press|go|choose)|"
    r"(?:only|just) (?:need|want) (?:the )?steps|"
    r"where (?:is|can i find) (?:the )?(?:menu|button|option)|what(?: is|['’]s) the difference between|"
    r"what (?:does|do) .{0,100}\bmean|why (?:do|does|is|are|should|would)|"
    r"(?<!khoảng )cách|(?<!tài liệu )(?<!sách )(?<!cuốn )(?<!bản )(?<!buổi )(?<!dịch )(?<!tờ )hướng dẫn|"
    r"làm sao|làm thế nào|"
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
    r"leave .{0,50} (?:alone|untouched|as (?:it is|is))|"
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
    r"(?:is|would|will) it (?:be )?(?:more |a good )?(?:idea|safe|better|ok|possible|necessary|advisable|wise|polite|courteous)|"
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


def action_text(text):
    """Return only the instruction in a normalized request, or '' to abstain."""
    history, current = request_parts(text)
    # Never discard a refusal when separating a reported edit from a request.
    if history:
        background = mask_literals(LINK.sub(" ", history))
        # A previous intention to wait can be superseded by a new instruction.
        background = re.sub(r"\b(?:was going to wait until|định chờ đến)\b", " ", background)
        if _DECLINED.search(background):
            return ""
    text = current
    text = " ".join(mask_literals(LINK.sub(" ", text)).split())
    text = _FILENAME.sub(r".\1", text)
    if not re.search(r"\w", text):
        return ""
    # Keep noun phrases out of verb matching (e.g. sản xuất = production).
    text = re.sub(r"\b(?:sản xuất|lưu động|giữ nguyên cách viết|đã được điền)\b", " ", text)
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
    text = re.sub(r"\bwhat did (?:i|we|you) (?:put|write|enter|insert|type|add)\b", "what is", text)
    text = re.sub(r"\b(?:đã )?(?:ghi|nhập|viết) gì\b", "có nội dung gì", text)
    if _CELL.search(text) and re.search(r"\bđã (?:ghi|nhập|điền)\b.*\bchưa\b", text):
        text = re.sub(r"\bđã (?:ghi|nhập|điền)\b", "có", text)
    # An unselectable scan can motivate OCR. Keep any separate refusal intact.
    if re.search(r"\b(?:chạy|dùng|thực hiện) ocr\b", text):
        text = re.sub(r"\bkhông (?:bôi đen|chọn) được (?:chữ|văn bản)\b", "bản quét", text)
    # Check the entire request for cancellation before discarding context.
    if _DECLINED.search(text):
        return ""
    if re.search(r"\b(?:translate (?:the |this )?(?:phrase|sentence|quote)|dịch (?:câu|cụm từ))\b", text):
        return ""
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
    if _CELL.search(text) and re.search(r"\b(?:if|unless|or|nếu|trừ khi|hoặc|hay là)\b", text):
        # A conditional or choice cannot be represented by a single literal write.
        if re.search(r"\b(?:set|update|change|enter|type|put|paste|write|insert|đổi|sửa|ghi|nhập|gõ|điền|dán)\b", text):
            return ""
    if (_CHAT_ONLY.search(text) and re.search(r"\b(?:write|draft|translate|dịch|viết|soạn)\b", text)
            and not re.search(r"\.(?:docx|xlsx|pptx|pdf)\b|attached|đính kèm", text)):
        return ""
    # A definition is different from asking what a specific file contains.
    if re.search(r"\blà gì\b", text) and not re.search(
            r"\b(?:này|đính kèm|trong|tiêu đề|ô|tên tệp|kích thước)\b", text):
        return ""
    return text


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
