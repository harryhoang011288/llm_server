"""Shared English/Vietnamese intent checks for automatic Office actions."""
import re


LINK = re.compile(r'https?://[^\s<>"“”]+', re.I)
# Keep format hints without treating the stem of e.g. Draft.docx or Split.pdf
# as a verb. The host still resolves actual filenames from the original request.
_FILENAME = re.compile(r"\b[\w-]+\.(docx?|xlsx?|pptx?|csv|tsv|pdf|txt|md|rtf|json|log)\b")
# Treat examples and edit values as data. Apostrophes in don't and Tuesday's
# are not opening quotes. Keep offsets for callers slicing the original request.
LITERAL = re.compile(r'''"[^"]*"|“[^”]*”|(?<!\w)'[^']*'(?!\w)|‘[^’]*’|\x60[^\x60]*\x60''')


def mask_literals(text):
    return LITERAL.sub(lambda match: " " * len(match[0]), text)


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
    r"lọc|sắp xếp|vẽ|đọc|tìm|trích xuất|điền|tóm tắt|kiểm tra|che|bôi đen|nén|xếp hạng|liệt kê))\b"
)
_GUIDANCE = re.compile(
    r"\b(?:how (?:do|can|to|would|should|could)|how-to|show me how|walk me through|teach me|tutorial|"
    r"instructions (?:for|to)|steps (?:to|for)|(?:which|what) (?:steps?|menu|button|option|command)|"
    r"(?:what|where) (?:do|should|can|would) i (?:click|select|press|go|choose)|"
    r"where (?:is|can i find) (?:the )?(?:menu|button|option)|what(?: is|['’]s) the difference between|"
    r"what (?:does|do) .{0,100}\bmean|why (?:do|does|is|are|should|would)|"
    r"(?<!khoảng )cách|(?<!tài liệu )(?<!sách )(?<!bản )(?<!buổi )hướng dẫn|làm sao|làm thế nào|"
    r"giải thích|tại sao|vì sao|khác gì|khác nhau (?:ra sao|thế nào|như thế nào)|như thế nào|"
    r"bước nào|các bước để|(?:bấm|nhấn|chọn) (?:vào )?đâu|(?:phải |cần )?vào đâu để|"
    r"(?:menu|nút|lệnh|tùy chọn) nào|tùy chọn .{0,100}ở đâu|nghĩa là gì)\b"
)
_QUESTION = re.compile(
    r"^(?:(?:can|could|would) you )?(?:please )?(?:explain|describe how|what (?:is an?|happens if|if)|is it possible to|"
    r"what['’]s an?|(?:can|should|could) i(?! (?:get|have|see))|if i|nếu (?:tôi|mình)|(?:tôi|mình) nên|"
    r"có phải|is (?:the |this |my )?zip)\b"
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
    text = re.sub(r"\b(?:chỗ trống|mục|trường) chưa điền\b", "chỗ trống", text)
    if _DECLINED.search(text) or _GUIDANCE.search(text) or _QUESTION.match(text):
        return ""
    # A definition is different from asking what a specific file contains.
    if re.search(r"\blà gì\b", text) and not re.search(
            r"\b(?:này|đính kèm|trong|tiêu đề|ô|tên tệp|kích thước)\b", text):
        return ""
    return text
