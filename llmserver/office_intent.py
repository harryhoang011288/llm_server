"""Shared English/Vietnamese intent checks for automatic Office actions."""
import re
from typing import NamedTuple


LINK = re.compile(r'https?://[^\s<>"“”]+', re.I)
# Keep format hints without treating the stem of e.g. Draft.docx or Split.pdf
# as a verb. The host still resolves actual filenames from the original request.
_FILENAME = re.compile(r"\b[\w-]+\.(docx?|xlsx?|pptx?|csv|tsv|pdf|txt|md|rtf|json|log)\b")
# Treat examples and edit values as data. Apostrophes in don't and Tuesday's
# are not opening quotes. Keep offsets for callers slicing the original request.
LITERAL = re.compile(r'''"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|‘[^’]*’|\x60[^\x60]*\x60''')


def mask_literals(text):
    return LITERAL.sub(lambda match: " " * len(match[0]), text)


class CellEdit(NamedTuple):
    address: str
    value: str | int
    source_text: str


_CELL = re.compile(r"\b(?:cell|ô)\s+([a-z]{1,3}[1-9]\d*)\b(?!\s*:)", re.I)
_ENTRY = re.compile(
    r"\b(?:enter|put|insert|write|type|paste|điền|nhập|gõ|ghi|dán)"
    r"(?:\s+(?:the|this|exact|following|literal|text|words?|phrase|value|verbatim|"
    r"giúp|mình|tôi|nguyên|văn|đúng|cụm|từ|chữ|nội dung|giá trị)){0,6}\s*:?\s*$", re.I)
_INTEGER = r"(-?(?:0|[1-9]\d{0,14}))"
_NUMBER_BEFORE = re.compile(
    r"\b(?:enter|put|type|write|điền|nhập|ghi|gõ) (?:the )?(?:number|số) " + _INTEGER +
    r" (?:in|into|vào|tại) (?:the )?$", re.I)
_NUMBER_AFTER = re.compile(
    r" (?:to|with|thành|bằng) (?:the )?(?:number|số) " + _INTEGER + r"[.!]?\s*$", re.I)
_SET_CELL = re.compile(r"\b(?:set|change|update|edit|fill|đổi|sửa|cập nhật|điền|nhập|ghi)\s+(?:(?:the|in|vào) )?$", re.I)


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
    r"(?<!khoảng )cách|(?<!tài liệu )(?<!sách )(?<!cuốn )(?<!bản )(?<!buổi )(?<!dịch )hướng dẫn|làm sao|làm thế nào|"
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
    r"\b(?:if i|what happens (?:if|when)|whether (?:it is|it['’]s) possible|is there (?:a|an) (?:way|shortcut|limit)|"
    r"(?:what is|what['’]s) the (?:usual|typical|recommended)|what does .{0,80} do in|"
    r"were you able to|what should go into|(?:bị|được) (?:che|ẩn|bôi đen)|"
    r"có nên|có bắt buộc|có tác dụng gì|dùng (?:phần mềm|công cụ) (?:gì|nào)|"
    r"có thể chứa tối đa|có thể thay đổi không|thường .{0,60}(?:bao nhiêu|khi nào|lúc nào))\b"
)
_CHAT_ONLY = re.compile(
    r"\b(?:right |here )?in (?:this |the )?chat\b|"
    r"\b(?:trong (?:cuộc )?(?:trò chuyện|đoạn chat)(?: này)?|trả lời tại đây)\b"
)


def action_text(text):
    """Return only the instruction in a normalized request, or '' to abstain."""
    text = " ".join(mask_literals(LINK.sub(" ", text)).split())
    text = _FILENAME.sub(r".\1", text)
    if not re.search(r"\w", text):
        return ""
    # Drafting and summarizing never send mail.
    text = re.sub(r"\bwithout sending(?: (?:it|anything|an? e-?mail))?\b", "", text)
    # In a review request this describes missing information, not a postponed form edit.
    text = re.sub(r"\b(?:chỗ trống|mục|trường(?: giữ chỗ)?) chưa điền\b", "chỗ trống", text)
    # An unselectable scan can motivate OCR. Keep any separate refusal intact.
    if re.search(r"\b(?:chạy|dùng|thực hiện) ocr\b", text):
        text = re.sub(r"\bkhông (?:bôi đen|chọn) được (?:chữ|văn bản)\b", "bản quét", text)
    if (_DECLINED.search(text) or _GUIDANCE.search(text) or _QUESTION.match(text) or _INACTIVE.search(text)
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


def selection_text(text):
    """Collapse polite wrappers only for matching, after masking data and checking for refusals."""
    text = re.sub(r"\b(tra|lấy|trích|chỉ|tìm|làm|đọc|viết|tạo|soạn|dịch|nhập|điền) giúp(?: mình| tôi)?\b", r"\1", text)
    text = re.sub(r"\bi(?:['’]d| would) like to see\b", "show", text)
    text = re.sub(r"\blook (?:it|them) up\b", "look up", text)
    return text
