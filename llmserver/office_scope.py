"""Separate prior events and proposed edits from the user's current request.

The caller masks quoted data before matching. Offsets are retained so argument
binding can use the same part of the original message, including its literals.
"""
import re


# A sentence can begin with a source description, a report of someone else's
# instructions, or a change planned for later. Keep an actual request after it.
_HISTORY = re.compile(
    r"\b(?:already|previously|yesterday|last (?:week|night|month)|earlier|used to|"
    r"(?:was|were|been) (?:asked|told|supposed) to|asked (?:us|me|you|them) to|"
    r"(?:changed|updated|edited|merged|split|added|inserted|filled|wrote|saved|typed|entered|"
    r"replaced|renamed|redacted|converted|exported|translated|combined|created|deleted|"
    r"requested|suggested|said|asked|says?)|(?:i|we|they|she|he) (?:put|set)|"
    r"đã|vừa|mới đây|hôm qua|lúc trước|trước đây|lần trước|tuần trước|"
    r"nãy|lúc nãy|dặn|nhờ tôi|bảo mình|nhắn|yêu cầu (?:tôi|mình)|viên bảo|có ghi|ghi rằng|có câu|nói rằng|"
    r"để lại nhận xét|nói về|sáng nay|chiều nay|tối qua|đề xuất|hôm nay .{0,40} xong|"
    r"(?:xuất|gộp|điền|tách|sửa) .{1,40} xong|"
    r"(?:mình|tôi) .{1,80} rồi|still waiting|decided to|was about to)\b", re.I)
_FUTURE = re.compile(
    r"\b(?:(?:i|we|they|he|she) (?:might|may|will|plan to|intend to|want to|was going to|"
    r"were going to|am thinking (?:of|about)|are considering)|(?:i|we)['’]ll|"
    r"tomorrow|someday|later on|in the future|thinking (?:about|of)|considering|preparing to|"
    r"sau này|mai này|lát nữa|ngày mai|tuần sau|sẽ|dự (?:định|tính)|định (?:sửa|đổi|gộp|tạo|thêm|tách|nén)|"
    r"đang (?:tính|định|cân nhắc)|sắp dịch|nếu (?:mình|tôi)|before i|trước khi (?:mình|tôi))\b", re.I)
_DIRECT = re.compile(
    r"^(?:(?:now|then|giờ|bây giờ|giờ thì)[, ]+)?(?:please|(?:can|could|will|would) you|"
    r"i (?:need|want|would like) you to|hãy|vui lòng|nhờ (?:bạn|anh|chị)|bạn (?:có thể|hãy)|"
    r"create|make|generate|prepare|draft|write|save|convert|export|build|edit|merge|split|"
    r"update|change|set|put|fill|add|insert|replace|translate|send|use|give|turn|"
    r"show|read|what|which|how many|where|check|list|find|tell|summari[sz]e|compare|verify|xác minh|đối chiếu|"
    r"tạo|lập|soạn|viết|sửa|đổi|cập nhật|gộp|tách|thêm|chèn|dịch|chuyển|điền|đặt|thay|nhập|gõ|dán|"
    r"cho (?:tôi|mình)|đọc|xem|tìm|liệt kê|kiểm tra|tóm tắt|so sánh|trích)\b", re.I)
_BOUNDARY = re.compile(
    r"[.!?;]\s+|[,–—]\s+(?=(?:but|now|just|please|can you|could you|what|how many|which|"
    r"show|read|tell|check|nhưng|còn|giờ|bây giờ|hãy|vui lòng|bạn|cho|xem|đọc|"
    r"tôi (?:chỉ|muốn|cần)|mình (?:chỉ|muốn|cần)|các ô)\b)|"
    r"\s+(?=(?:but now|nhưng giờ|bây giờ)\b)", re.I)
_TRANSITION = re.compile(r"^(?:(?:but|now|instead|nhưng|còn|bây giờ|giờ thì|giờ)[, ]+)+", re.I)


def start(masked):
    """Locate the current instruction without splitting a requested sequence."""
    at = 0
    for boundary in _BOUNDARY.finditer(masked):
        prefix = masked[at:boundary.start()].strip()
        if (_DIRECT.match(prefix) or boundary[0].startswith("?") or _REQUEST.search(prefix)
                or (re.search(r"\b(?:put|enter|paste|write|nhập|điền|gõ|dán)\b.{0,60}\b[a-z]{1,3}\d+\b", prefix, re.I)
                    and not _HISTORY_EDIT.search(prefix))
                or not (_HISTORY.search(prefix) or _FUTURE.search(prefix))):
            break
        at = boundary.end()
    if at and (transition := _TRANSITION.match(masked[at:])):
        at += transition.end()
    return at


# Standalone intentions and advice do not delegate the action to the assistant.
_DISCUSSION = re.compile(
    r"^(?:(?:do you think |would you (?:recommend|suggest) (?:that )?)?(?:i|we) should|"
    r"if we|can (?:a|an)|should (?:we|i)|would you (?:recommend|suggest)|would it|is it (?:worth|better)|"
    r"(?:bạn|anh|chị) (?:có )?(?:nghĩ|thấy)|theo (?:bạn|anh|chị)|mình có nên|"
    r"(?:mình|tôi) (?:chỉ )?(?:muốn hỏi|xin ý kiến))\b|"
    r"\b(?:what (?:could|might) go wrong|keyboard shortcut|(?:we['’]re|we are) all set|"
    r"will .{0,90} (?:normally|usually)|(?:bình thường|thông thường) hàm|"
    r"có (?:khôi phục|giữ lại|làm mất|ảnh hưởng|làm thay đổi) được .{0,100} không|"
    r"no need for (?:you|us) to|offered to|taking care of it|quyết định để .{0,60} làm|"
    r"asking about (?:the )?terminology|phím tắt nào|"
    r"trường hợp nào nên|(?:khi nào|bao giờ) nên|chỉ để tham khảo|chỉ muốn biết .{0,80} không)\b|"
    r"\b(?:any (?:downsides?|risks?|objections?|suggestions?)|(?:pros and cons|risks|effects) of|"
    r"would (?:that|this|it) (?:be|affect|change)|what (?:if|about)|"
    r"(?:just|only) (?:asking|considering|discussing|looking for advice)|"
    r"(?:i|we) (?:might|may|plan to|intend to|am considering|are considering|am thinking (?:of|about))\b|"
    r"keep .{0,65}(?:unchanged|as is)|leave .{0,65} as it is|"
    r"(?:chỉ|đơn thuần) (?:cần |muốn |xin )?(?:tư vấn|hỏi|tham khảo|thảo luận)|"
    r"(?:có |liệu có )?(?:bất tiện|rủi ro|hợp lý|ổn|khả thi|đáng lo) (?:gì |nào )?không|"
    r"(?:cứ |vẫn )?giữ nguyên (?:bản|tệp|file|tài liệu|bảng tính|mọi thứ).{0,35}(?:nhé|thôi|đã|$)|"
    r"(?:tôi|mình|chúng tôi) (?:dự định|đang cân nhắc|đang tính|đang định|có ý định))\b")
_REPORT = re.compile(
    r"\b(?:(?:was|were|been) (?:told|asked|instructed) to|asked (?:me|us|you|them) to|"
    r"(?:told|instructed) (?:me|us|you) to|"
    r"(?:the|this|that) (?:message|email|note|instruction|request|comment|example) (?:reads?|says?|said)|"
    r"(?:nhờ|yêu cầu|bảo|dặn) (?:tôi|mình|em|chúng tôi))\b")
_HISTORY_EDIT = re.compile(
    r"\b(?:(?:đã|vừa|mới|từng) (?:được |bị )?(?:sửa(?: đổi)?|đổi|thay thế|viết(?: lại)?|ghi|"
    r"điền|chèn|gộp|tách|thêm|xóa|ghép|đặt|nhập|cập nhật|nén|chuyển|tạo|dịch|xuất|lọc)|"
    r"(?:gộp|ghép|tách|điền|sửa|chèn|thêm|nén|đổi) (?:xong|sẵn)|"
    r"(?<!should )(?<!can )(?<!could )(?:i|we|they|she|he) (?:already |just |previously )?"
    r"(?:put|set|split|cut|wrote|added|entered|changed)|"
    r"(?:already|previously) (?:put|set|split|merged|filled|added|changed)|"
    r"(?:was|were|been) (?:split|set|put|filled|edited|updated|merged))\b")
_READ = re.compile(
    r"\b(?:what|which|where|whose|how (?:many|long|big)|show|tell me|remind me|read|quote|"
    r"check|look up|list|find|current (?:value|text|contents?)|"
    r"đọc|xem|cho (?:tôi|mình) biết|kiểm tra|trích|bao nhiêu|mấy|gì|nào|ở đâu)\b")
_REQUEST = re.compile(
    r"\b(?:please|(?:can|could|would|will) you|now (?:i|we) (?:need|want)|"
    r"hãy|vui lòng|bạn có thể|giúp (?:tôi|mình)|cho (?:tôi|mình) (?:xem|biết))\b")
_PERSONAL = re.compile(
    r"[.;!?]\s+(?:(?:i|we)(?:['’]ll| will)|(?:nhóm |chúng )?(?:tôi|mình) sẽ|"
    r"(?:phần .{0,40} )?để (?:tôi|mình) tự làm)\b", re.I)


def lookup_end(masked):
    """Exclude a personal follow-up from both selection and the lookup's arguments."""
    if _LOOKUP.match(masked.lower()):
        match = _PERSONAL.search(masked)
        if match and not _REQUEST.search(masked[match.end():]):
            return match.start() + 1
    return len(masked)


def directive(text):
    """Remove non-operative edit language while retaining requested objects."""
    # Quoted material has been masked. A note cited after a request cannot
    # replace that request or supply a second instruction.
    text = re.sub(r"[.;]\s+(?:the|this|that) (?:message|note|comment) (?:reads?|says?|said)\s*[.!]?$", "", text)
    # In Vietnamese, xuất hiện means "appear" and đề xuất means "suggest".
    # Neither is an instruction to export a new file.
    text = re.sub(r"\bđề xuất\b", "gợi ý", text)
    if _DISCUSSION.search(text) or _REPORT.search(text):
        return ""
    if _FUTURE.search(text) and _CHANGE.search(text) and not (
            _DIRECT.match(text) or _REQUEST.search(text) or _READ.search(text) or
            re.search(r"\b(?:trước khi|before)\b", text) and _CHANGE.search(text)):
        return ""
    if _HISTORY_EDIT.search(text):
        text = _HISTORY_EDIT.sub(" ", text)
        if not (_READ.search(text) or _DIRECT.match(text) or _REQUEST.search(text) or _CHANGE.search(text)):
            return ""
    # These modifiers name the subject of the source, not another output.
    text = re.sub(r"\b(?:sửa (?:nhà|xe|bếp)|tổng kết|đã được điền|điền sẵn)\b", " ", text)
    text = re.sub(r"\b(?:về việc|about(?: how to)?) (?:sửa|đổi|thêm|chèn|tạo|xuất|gộp|tách|"
                  r"edit|change|add|insert|create|export|merge|split)\b", " ", text)
    return " ".join(text.split())


def change_request(text):
    """Require an instruction before allowing general file tools as fallback."""
    return bool(_CHANGE.search(text) and not _LOOKUP.match(text))


# A topical noun or target alone is insufficient evidence for a mutation.
_CHANGE = re.compile(
    r"\b(?:make|draft|generate|build|produce|create|edit|update|rewrite|translate|change|convert|"
    r"insert|replace|add|set|assign|put|enter|write|save|export|package|zip|compress|"
    r"apply|attach|leave|fill|merge|split|remove|redact|extract|"
    r"thay|tạo|lập|soạn|chuyển|xuất(?! hiện)|lưu|chèn|ghi|viết|sửa|đổi|thêm|đặt|"
    r"điền|dịch|nén|gộp|ghép|tách|lọc|vẽ|cập nhật|áp dụng|bôi đen)\b")
_EDIT_CUES = {
    "word_edit": r"edit|update|rewrite|change|set|replace|sửa|viết lại|đổi|cập nhật",
    "word_add_comments": r"add|insert|leave|attach|thêm|để lại|chèn",
    "word_find_replace": r"replace|swap|change|thay",
    "word_mail_merge": r"mail merge|merge|create|generate|make|prepare|trộn|tạo|soạn|produce",
    "word_apply_template": r"fill|populate|apply|điền|áp dụng|create|make|tạo",
    "excel_write": r"set|change|update|edit|correct|(?:apply|make) (?:that|this) correction|"
                   r"enter|put|insert|write|type|paste|fill|"
                   r"điền|nhập|gõ|ghi|dán|sửa|đổi|cập nhật|đặt",
    "pdf_fill_form": r"fill|complete|populate|set|điền",
    "pdf_merge": r"merge|combine|join|concatenate|gộp|ghép|nối",
    "pdf_split": r"split|separate|extract|tách",
    "pdf_redact": r"redact|mask|black out|che|bôi đen|ẩn",
    "ppt_edit_slide": r"edit|rename|retitle|set|change|update|make|use|give|sửa|đổi",
    "ppt_speaker_notes": r"add|set|write|update|replace|insert|put|change|thêm|chèn|viết|đặt|cập nhật|ghi vào|đổi|thay",
    "ppt_insert_chart": r"insert|add|place|put|chèn|thêm|đặt",
    "ppt_apply_template": r"apply|use|áp dụng|dùng",
}
_EDIT_CUES = {name: re.compile(r"\b(?:" + pattern + r")\b") for name, pattern in _EDIT_CUES.items()}
_LOOKUP = re.compile(
    r"^(?:(?:please|can you|could you|would you|bạn|hãy|vui lòng|giúp tôi|giúp mình) )*"
    r"(?:what|which|where|how many|read|quote|remind me|tell me|show me|"
    r"đọc|xem|cho (?:tôi|mình) (?:xem|biết)|trích nguyên văn)\b")
_NEXT = re.compile(r"\b(?:then|and|also|afterwards|sau đó|rồi|và|tiếp theo)\b|[.;]\s+")


_LINK_WORDS = "about|for|on|in|into|to|as|that|which|with|using|from|by|and|về|cho|của|để|bằng|trong|thành|vào|và"
_MAKE = "write|create|generate|build|make|give me|draft|compose|prepare|viết|tạo|lập|soạn"


def request_for(english, vietnamese="(?!)", verbs=_MAKE):
    """Match a request for the thing itself, "write a function", but not "write a report about functions"."""
    return (r"(?:" + verbs + r")\s+(?:(?:for|cho|giúp) (?:me|us|tôi|mình|em)\s+)?"
            r"(?:(?!(?:" + _LINK_WORDS + r"|of)\b)[\w'’+#-]+,?\s+){0,6}?"
            # In English a following noun would be the actual object, as in "a formula sheet".
            r"(?:(?:" + english + r")(?=\s+(?:" + _LINK_WORDS + r")\b|\s*(?:[.,;:!?(]|$))|(?:" + vietnamese + r")\b)")


# A new file is what gets written, or where it goes. "A poem about slides" is neither.
_FILE_TYPES = (r"(?:word|excel|powerpoint|docx?|xlsx|pptx?|pdf|spreadsheets?|workbooks?|documents?|presentations?|slides?|"
               r"decks?|files?|reports?|tệp|tài liệu|văn bản|bảng tính|báo cáo|bài thuyết trình|bản trình chiếu)")
NEW_FILE = (r"(?:in|as|into|to|bằng|thành|sang|ra|vào|trong) (?:(?:an?|one|new|microsoft|một) )*" + _FILE_TYPES + "|" +
            request_for("(?!)", _FILE_TYPES, _MAKE + "|produce|save|export|put together|làm|xuất|lưu"))
# Code is an answer, even when it works with Excel or email.
_CODE = re.compile(r"\b" + request_for(
    r"(?:functions?|scripts?|code|macros?|regex|regular expressions?|formulas?|quer(?:y|ies)|unit tests?|components?|"
    r"snippets?|docstrings?|shortcuts?|apps?|websites?|plugins?|program(?= that| which))",
    r"hàm|macro|công thức(?! nấu| làm| món)|đoạn mã|mã nguồn|truy vấn|phím tắt"))
# These put the user's words in a place they name, as in "write the code X12 in cell B2".
_PLACED = {"excel_write", "word_edit", "word_add_comments", "word_find_replace", "word_apply_template",
           "pdf_fill_form", "ppt_edit_slide", "ppt_speaker_notes"}


def permits_edits(text, writes):
    """Check every edit against the active clause, including edits in chains."""
    if not writes:
        return True
    if _CODE.search(text) and not writes & _PLACED:
        return False
    # The subject of a lookup can contain a complete edit instruction. Only
    # an independent following request can authorize an edit in this case.
    if _LOOKUP.match(text) and not (
            writes == {"web_monitor_changes"} or
            writes <= {"data_aggregate", "chart_create"} and re.search(
                r"\b(?:rank|highest|lowest|top|xếp hạng|cao nhất|thấp nhất)\b", text)
            or "invoice_extract" in writes and re.search(r"\binto (?:a |an )?(?:spreadsheet|excel)\b", text)):
        parts = _NEXT.split(text, maxsplit=1)
        if len(parts) == 1:
            return False
        text = parts[1]
    return all(_EDIT_CUES[name].search(text) for name in writes if name in _EDIT_CUES)
