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
    r"(?:changed|updated|edited|merged|split|added|inserted|filled|wrote|saved|typed|entered|copied|"
    r"replaced|renamed|redacted|converted|exported|translated|combined|created|deleted|"
    r"requested|suggested|said|asked|says?)|(?:i|we|they|she|he) (?:put|set|did)|"
    r"đã|vừa(?! tải lên\b)|mới đây|hôm qua|lúc trước|trước đây|lần trước|tuần trước|"
    r"nãy|lúc nãy|dặn|nhờ tôi|bảo mình|nhắn|yêu cầu (?:tôi|mình)|viên bảo|có ghi|ghi rằng|có câu|nói rằng|"
    r"để lại nhận xét|nói về|sáng nay|chiều nay|tối qua|đề xuất|hôm nay .{0,40} xong|"
    r"(?:xuất|gộp|điền|tách|sửa) .{1,40} xong|"
    r"(?:mình|tôi) .{1,80} rồi|still waiting|decided to|was about to)\b", re.I)
# The subject may be a person, a team or a department in either language.
# A named subject followed by "will" differs from the request "will you ...".
_ASSIGNED = re.compile(
    r"\b(?:will(?! you\b)|won['’]t|(?:is|are|am|i['’]m|we['’]re|they['’]re) (?:going|planning|scheduled|supposed) to|"
    r"(?:plan|intention|proposal) is to|talked about|considering whether to|"
    r"(?:plans?|intends?|offered|volunteered|wants|decided|needs|has) to|(?:i|we|they|he|she)['’]ll|"
    r"(?:i|we|they) have to|discussed whether to|"
    r"(?:is|are|am) (?:drafting|editing|writing|rewriting|merging|reconciling|updating|translating)|"
    r"(?:responsible for|in charge of) (?:writing|editing|drafting|merging)|sẽ|"
    r"(?<!người )phụ trách (?:viết|soạn|sửa|gộp|dịch)|dự định|dự kiến|đang xem xét|"
    r"(?:định|sắp) (?:thay|sửa|đổi|tạo|làm|viết|soạn|gộp|trộn|nhập|điền|đặt|cập nhật|điều chỉnh|xuất|nén|dịch)|"
    r"đang (?:viết|sửa|soạn|dịch|cập nhật|điều chỉnh)|(?:tôi|mình) tự|"
    r"not (?:making|creating|preparing|editing|writing|merging|drafting))\b", re.I)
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
    r"update|change|set|put|fill|add|insert|replace|translate|send|use|give|turn|run|reconcile|"
    r"show|read|what|which|how many|where|check|list|find|tell|summari[sz]e|compare|verify|xác minh|đối chiếu|"
    r"tạo|lập|soạn|viết|sửa|đổi|cập nhật|gộp|tách|thêm|chèn|dịch|chuyển|điền|đặt|thay|nhập|gõ|dán|trộn|"
    r"cho (?:tôi|mình)|đọc|xem|tìm|liệt kê|kiểm tra|tóm tắt|so sánh|trích)\b", re.I)
_BOUNDARY = re.compile(
    r"[.!?;]\s+|[,–—]\s+(?=(?:but|now|just|please|can you|could you|what|how many|how much|which|"
    r"show|read|tell|check|export|draft|write|create|set|translate|summari[sz]e|"
    r"nhưng|còn|giờ|bây giờ|hãy|vui lòng|bạn|cho|xem|đọc|tóm tắt|soạn|xuất|"
    r"tôi (?:chỉ|muốn|cần)|mình (?:chỉ|muốn|cần)|các ô)\b)|"
    r"\s+(?=(?:but now|nhưng giờ|bây giờ)\b)", re.I)
_TRANSITION = re.compile(r"^(?:(?:but|now|instead|nhưng|còn|bây giờ|giờ thì|giờ)[, ]+)+", re.I)


def start(masked):
    """Locate the current instruction without splitting a requested sequence."""
    at = 0
    for boundary in _BOUNDARY.finditer(masked):
        prefix = masked[at:boundary.start()].strip()
        if (re.search(r"\b(?:kiểm tra (?:giúp )?(?:các )?công thức|đặt định dạng có điều kiện)\b", prefix, re.I)
                or _DIRECT.match(prefix) or boundary[0].startswith("?") or _REQUEST.search(prefix)
                or re.search(r"\b(?:before i sign|trước khi (?:tôi|mình) ký)\b", prefix, re.I)
                or (re.search(r"\b(?:put|enter|paste|write|nhập|điền|gõ|dán)\b.{0,60}\b[a-z]{1,3}\d+\b", prefix, re.I)
                    and not (_HISTORY_EDIT.search(prefix) or _ASSIGNED.search(prefix)))
                or not (_HISTORY.search(prefix) or _FUTURE.search(prefix) or _ASSIGNED.search(prefix))):
            break
        at = boundary.end()
    if at and (transition := _TRANSITION.match(masked[at:])):
        at += transition.end()
    return at


# Standalone intentions and advice do not delegate the action to the assistant.
_DISCUSSION = re.compile(
    r"^(?:(?:do you think |would you (?:recommend|suggest) (?:that )?)?(?:i|we) should|"
    r"if we|can (?:a|an)|should (?:we|i)|would you (?:recommend|suggest)|would it|is it (?:worth|better)|"
    r"(?:bạn|anh|chị) (?:có )?(?:nghĩ|thấy(?! .{0,60}\bnào trong (?:hai |các )?ô\b))|"
    r"theo (?:bạn|anh|chị)|mình có nên|"
    r"(?:mình|tôi) (?:chỉ )?(?:muốn hỏi|xin ý kiến))\b|"
    r"^(?:do(?:es)? .{0,70} (?:support|allow|mean|require|work with)|"
    r"(?:mail merge|trộn thư) (?:is|has|was|means|requires|là|có|cần|được)|"
    r"(?:the |a |this )?draft e-?mail (?:is|was|has)|should .{1,50} (?:be|have)|nên .{1,50} khi nào|"
    r"(?:can|could|would) you (?:help me )?understand|(?:i|we) (?:want|need) (?:a |an )?(?:quick )?explanation)\b|"
    r"\b(?:(?:can|could|would) you (?:please )?explain|explain (?:what|how|the (?:concept|meaning))|"
    r"(?:know|understand) what .{1,45} (?:means?|does|is)(?:[.?!]|$)|(?:we|i) (?:haven['’]t|have not) decided|"
    r"not (?:yet )?decided|(?:mình|tôi|nhóm|vẫn) chưa (?:chốt|quyết định)|chỉ (?:cần|muốn) (?:biết cách|hiểu|hỏi)|"
    r"what (?:could|might) go wrong|keyboard shortcut|(?:we['’]re|we are) all set|"
    r"will .{0,90} (?:normally|usually)|(?:bình thường|thông thường) hàm|"
    r"có (?:khôi phục|giữ lại|làm mất|ảnh hưởng|làm thay đổi) được .{0,100} không|"
    r"no need for (?:you|us) to|offered to|taking care of it|quyết định để .{0,60} làm|"
    r"leave the (?:sheet|file|workbook) to (?:her|him|them)|"
    r"asking about (?:the )?terminology|phím tắt nào|"
    r"trường hợp nào nên|(?:khi nào|bao giờ|thì) nên|nên .{1,80} hay |chỉ để tham khảo|chỉ muốn biết .{0,80} không)\b|"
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
    r"(?:told|instructed) (?:me|us|you|them|him|her) to|"
    r"(?:the|this|that|my|our) (?:message|email|note|instruction|request|comment|example)s? (?:reads?|says?|said)|"
    r"(?:được|bị) (?:yêu cầu|bảo|dặn|nhờ)|"
    r"(?:nhờ|yêu cầu|bảo|dặn) (?:tôi|mình|em|chúng tôi))\b")
_HISTORY_EDIT = re.compile(
    r"\b(?:(?:đã|vừa|mới|từng) (?:được |bị )?(?:sửa(?: đổi)?|đổi|thay thế|viết(?: lại)?|ghi|"
    r"điền|chèn|gộp|tách|thêm|xóa|ghép|đặt|nhập|cập nhật|điều chỉnh|nén|chuyển|tạo|dịch|xuất|lọc)|"
    r"(?:gộp|ghép|tách|điền|sửa|chèn|thêm|nén|đổi) (?:xong|sẵn)|"
    r"(?<!should )(?<!can )(?<!could )(?:i|we|they|she|he) (?:already |just |previously )?"
    r"(?:put|set|split|cut|wrote|added|entered|changed)|"
    r"(?:already|previously) (?:put|set|split|merged|filled|added|changed)|"
    r"(?:was|were|been) (?:split|set|put|filled|edited|updated|merged))\b")
# "Put" and "set" have identical present and past forms. A subject before
# the verb can be a named person. Keep direct instructions and polite forms.
_REPORTED_CELL = re.compile(
    r"\b(?!(?:please|kindly|you|just|only|to|now|today|then|also|instead|and|next|simply|finally|directly)\b)"
    r"[^\W\d_]+ (?:put|set)\b(?=.{0,100}\b[a-z]{1,3}[1-9]\d*\b)")
_READ = re.compile(
    r"\b(?:what|which|where|whose|how (?:many|long|big)|show|tell me|remind me|read|quote|"
    r"check|look up|list|find|current (?:value|text|contents?)|"
    r"đọc|xem|cho (?:tôi|mình) biết|kiểm tra|trích|bao nhiêu|mấy|gì|nào|ở đâu)\b")
_REQUEST = re.compile(
    r"\b(?:please|(?:can|could|would|will) you|now (?:i|we) (?:need|want)|"
    r"hãy|vui lòng|bạn có thể|giúp (?:tôi|mình)|cho (?:tôi|mình) (?:xem|biết))\b")
_FOLLOW_UP = re.compile(r"[.;!?]\s+|,\s+(?:and |but |còn |nhưng )?|\s+(?:and|but|còn|nhưng)\s+", re.I)


def request_end(masked):
    """Keep a delegated action separate from a follow-up assigned to someone else."""
    if assigned := _ASSIGNED.search(masked):
        boundary = max(_FOLLOW_UP.finditer(masked, 0, assigned.start()), key=lambda m: m.start(), default=None)
        if boundary:
            tail = masked[boundary.end():]
            if not (_DIRECT.match(tail) or _REQUEST.search(tail) or _BOUNDARY.search(tail)):
                return boundary.start() + int(boundary[0][0] in ".;!?")
    return len(masked)


def directive(text):
    """Remove non-operative edit language while retaining requested objects."""
    # Quoted material has been masked. A note cited after a request cannot
    # replace that request or supply a second instruction.
    text = re.sub(r"[.;]\s+(?:the|this|that) (?:message|note|comment) (?:reads?|says?|said)\s*[.!]?$", "", text)
    # In Vietnamese, xuất hiện means "appear" and đề xuất means "suggest".
    # Neither is an instruction to export a new file.
    if re.search(r"\b(?:suggested|proposed|(?<!bản )đề xuất)\b", text) and not (
            _DIRECT.match(text) or _REQUEST.search(text) or _READ.search(text)):
        return ""
    text = re.sub(r"\bđề xuất\b", "gợi ý", text)
    if _DISCUSSION.search(text) or _REPORT.search(text):
        return ""
    if (assigned := _ASSIGNED.search(text)) and not (_DIRECT.match(text) or _REQUEST.search(text)) and re.match(
            r" (?:list|read|inspect|liệt kê|xem|đọc)\b", text[assigned.end():]):
        return ""
    if "put " in text or "set " in text:
        text = _REPORTED_CELL.sub(" ", text)
    # A future commitment is not permission to carry out the described work.
    if (_ASSIGNED.search(text) or re.search(r"\b(?:yesterday|hôm qua|tối qua|tuần trước)\b", text)) and not (
            _DIRECT.match(text) or _REQUEST.search(text) or _READ.search(text)):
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
    text = re.sub(r"\b(?:sửa (?:nhà|xe|bếp)|tổng kết|đã được điền|điền sẵn|bản sửa đổi|khi xuất pdf)\b", " ", text)
    text = re.sub(r"\b(?:về việc|about(?: how to)?) (?:sửa|đổi|thêm|chèn|tạo|xuất|gộp|tách|"
                  r"edit|change|add|insert|create|export|merge|split)\b", " ", text)
    return " ".join(text.split())


PREVIEW = re.compile(r"\b(?:preview(?:ing)?|dry[ -]run|simulate|simulation|mô phỏng|mo phong|xem trước|xem truoc|bản xem thử)\b")


def change_request(text):
    """Require an instruction before allowing general file tools as fallback."""
    if PREVIEW.search(text):
        return False
    if re.search(r"\b(?:mail merge|trộn thư)\b", text) and not _EDIT_CUES["word_mail_merge"].search(text):
        return False
    return bool(_CHANGE.search(text) and not _LOOKUP.match(text) and not _ASSIGNED.search(text))


# A topical noun or target alone is insufficient evidence for a mutation.
_CHANGE = re.compile(
    r"\b(?:make|draft|generate|build|produce|create|edit|update|rewrite|translate|change|convert|"
    r"insert|replace|add|set|assign|put|enter|write|save|export|package|zip|compress|"
    r"apply|attach|leave|fill|merge|split|remove|redact|extract|"
    r"thay|tạo|lập|soạn|chuyển|xuất(?! hiện)|lưu|chèn|ghi|viết|sửa|đổi|thêm|đặt|"
    r"điền|dịch|nén|gộp|ghép|tách|lọc|vẽ|cập nhật|áp dụng|bôi đen)\b")
_CREATE = (r"make|create|generate|prepare|produce|turn|build|write|draft|export|save|give me|"
           r"put|include|insert|need|want|tạo|lập|soạn|viết|xuất(?! hiện)|lưu|làm|đưa|chèn|chuyển")
_EDIT_CUES = {
    "word_create": _CREATE,
    "excel_create": _CREATE + r"|(?:start|set up) (?:a )?(?:new|fresh)",
    "ppt_create": _CREATE + r"|use|dùng",
    "executive_report": _CREATE,
    "meeting_minutes": _CREATE + r"|compile|record",
    "project_timeline": _CREATE + r"|draw|vẽ",
    "chart_create": _CREATE + r"|draw|chart|graph|plot|visuali[sz]e|vẽ|biểu đồ|đồ thị",
    "data_aggregate": r"aggregate|rank|ranking|highest|lowest|top|bottom|group(?:ed)? by|sum|total|add up|average|count|"
                      r"nhóm theo|xếp hạng|cao nhất|thấp nhất|tổng|cộng|trung bình|đếm|"
                      r"(?:calculate|compute|export|save|tính|xuất|lưu) .{0,60}(?:mean|maximum|minimum|lớn nhất|nhỏ nhất)",
    "data_filter": r"send back a filtered copy|pull out .{1,80} (?:and )?save|"
                   r"pull (?:the )?rows|excel (?:extract|download|export)|export .{0,90} to (?:a |an )?(?:second|new|separate)|"
                   r"tách .{0,30}dòng|tải xuống bảng excel|xuất ra excel|xuat|luu|loc|chi gom|chi lay|i need a (?:new |separate )?\.?xlsx file with (?:only|just)|"
                   r"(?:tôi|mình) cần một tệp \.?xlsx (?:riêng |mới )?chỉ gồm|filter|sort|arrange .{0,80}alphabetically by|keep|only|just|lọc|sắp xếp|lưu riêng|"
                   r"chỉ giữ|chỉ gồm|chỉ chứa|chỉ lấy|giữ lại|"
                   r"(?:save|export|put) .{0,60}(?:rows|records|entries|orders|items)|"
                   r"(?:save|export|lưu|xuất) (?:a |bảng )?(?:pivot|join|comparison|consolidation|"
                   r"reconciliation|ghép|so sánh|gộp|đối soát)|"
                   r"(?:lưu|xuất) (?:những |các )?(?:hàng|dòng|bản ghi|đơn hàng)",
    "file_convert": r"convert(?:ed)?|export|save|turn|pdf|txt|plain text|chuyển|đổi|xuất|lưu|văn bản thuần",
    "document_translate": r"translate|translation|dịch",
    "email_draft": r"compose|prepare|write|soạn|(?<!the )(?<!this )(?<!a )draft|save a draft|lưu .{0,50}nháp",
    "expense_reconcile": r"reconcile|match|đối chiếu|đối soát",
    "extract_action_items": r"give (?:me|us)|put together|compile|collect|gather|tổng hợp|gom|lọc|cho (?:mình|tôi)|"
                            r"identify|list|extract|export|create|find|pull|make|turn|trích|lọc ra|liệt kê|xuất|lập|danh sách|chuyển",
    "invoice_extract": r"extract|capture|pull|read|trích|lấy",
    "office_package_files": r"zip|package|bundle|archive|compress|nén|gom|gói",
    "pdf_extract_tables": r"extract(?:ed)?|export|convert|pull|take|trích|xuất|lấy",
    "web_extract_table": r"extract|export|download|save|copy|trích|xuất|lưu",
    "web_monitor_changes": r"monitor|watch|snapshot|check|changed|theo dõi|thay đổi",
    "web_save_sources": r"save|archive|export|spreadsheet of|lưu|xuất|ghi lại",
    "word_edit": r"put|make|thay|ghi|add|append|insert|write|thêm|chèn|viết|bổ sung|them|chen|"
                 r"edit|update|rewrite|change|set|replace|sửa|viết lại|đổi|đặt|cập nhật",
    "word_add_comments": r"add|insert|leave|attach|thêm|để lại|chèn",
    "word_find_replace": r"đổi|doi|"
                         r"replace|swap|change|thay",
    # A merge can execute without any model call. Require a directive, not a
    # mention of the feature or a description of the template the team uses.
    "word_mail_merge": r"(?:^|[.;,] |please |(?:can|could|will|would) you |you to |then |now |"
                       r"hãy |bạn |vui lòng |sau đó |giờ )"
                       r"(?:run|perform|do (?:a |the )?mail merge|use|create|generate|make|prepare|produce|"
                       r"dùng|tạo|soạn|thực hiện|mail merge (?!(?:was|worked|used|for|theory)\b)\w+|"
                       r"trộn thư (?!(?:là|có|được|cần)\b)\w+)",
    "word_apply_template": r"fill|populate|apply|điền|áp dụng|create|make|tạo",
    "excel_batch": r"i[’\x27]d like|thiet lap|làm|lam|ke khung|dong khung|xuong dong|bôi đậm|italicize|"
                   r"(?:allow|accept) only (?:numbers|dates)|chỉ cho phép (?:ngày|số)|enter|make|in đậm|apply|set|insert|put|place|add|format|create|build|append|replace|update|đặt|áp dụng|thêm|chèn|định dạng|"
                   r"tạo|cập nhật|thay|nhập|freeze|cố định|write|use|type|ghi|điền|viết|gán|đưa|gõ|"
                   r"have|want|save|bold|italic|italici[sz]e|highlight|shade|fill|colou?r|paint|cent(?:er|re)|align|auto[ -]?fit|resize|widen|wrap|"
                   r"can giua|can trai|can phai|chuyển|chuyen|draw|lock|pin|outline|mark|rotate|turn|display|"
                   r"bật|xoay|ghim|nới|cho|dùng|sửa|luu|luu lai|tao|thiết lập|lưu|need|"
                   r"style|underline|border|give|change|in nghiêng|tô|căn|canh|đổi|kẻ|đóng băng|bôi|chỉnh|"
                   r"gạch chân|chinh|in dam|in nghieng|to mau|co dinh|dinh dang|ke vien|chen|nhap|them|viet|gan|dat|dien",
    "excel_write": r"set|change|replace|record|thay|update|edit|correct|make|give|save|lưu|điều chỉnh|"
                   r"rename|fix that cell|chỉnh ô đó|add (?:the |a )?note|i (?:need|want) (?:entered|the (?:column )?heading)|"
                   r"assign|overwrite|amend|revise|mark|reset|(?:apply|make) (?:that|this) correction|"
                   r"enter|put|insert|write|type|paste|fill|"
                   r"điền|nhập|gõ|ghi|dán|sửa|đổi|cập nhật|đặt",
    "pdf_fill_form": r"fill|complete|populate|set|điền",
    "pdf_merge": r"merge|combine|join|concatenate|gộp|ghép|nối",
    "pdf_split": r"give me|need|want|cần|move|put|bring|place|shift|đưa|dời|kéo|chuyển|đặt|swap|save|export|take|pull|keep|lưu|xuất|lấy|giữ|remove|delete|drop|get rid|cut|leave|xóa|xoá|bỏ|loại|xoa|rotate|xoay|"
                 r"split|separate|extract|tách|pull pages?|trích (?:các )?trang",
    "pdf_redact": r"redact|mask|black out|che|bôi đen|ẩn",
    "ppt_edit_slide": r"remove|delete|drop|get rid|cut|take|xóa|xoá|bỏ|loại|xoa|put|reposition|bring|đưa|dời|kéo|dua|doi|keo|chuyen|"
                      r"edit|rename|retitle|set|change|update|make|use|give|sửa|đổi|move|chuyển",
    "ppt_speaker_notes": r"use|dùng|leave|ghi|sửa|sua|"
                         r"add|set|write|update|replace|insert|put|change|thêm|chèn|viết|đặt|cập nhật|ghi vào|đổi|thay",
    "ppt_insert_chart": r"insert|add|place|put|chèn|thêm|đặt",
    "ppt_apply_template": r"apply|use|áp dụng|dùng",
}
_EDIT_CUES = {name: re.compile(r"\b(?:" + pattern + r")\b") for name, pattern in _EDIT_CUES.items()}
_LOOKUP = re.compile(
    r"^(?:(?:please|can you|could you|would you|bạn|hãy|vui lòng|giúp tôi|giúp mình) )*"
    r"(?:what|which|where|how many|how much|read|quote|remind me|tell me|show me|"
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
_FILE_TYPES = (r"(?:word|excel|powerpoint|docx?|\.?xlsx|sổ (?:excel|tính)|pptx?|pdf|spreadsheets?|workbooks?|"
               r"documents?|presentations?|slides?|"
               r"decks?|files?|reports?|tệp|tài liệu|văn bản|bảng tính|báo cáo|bài thuyết trình|bản trình chiếu)")
NEW_FILE = (r"(?:in|as|into|to|bằng|thành|sang|ra|vào|trong) (?:(?:an?|one|new|microsoft|một) )*" + _FILE_TYPES + "|" +
            request_for("(?!)", _FILE_TYPES, _MAKE + "|produce|save|export|put together|làm|xuất|lưu"))
# Code is an answer, even when it works with Excel or email.
_CODE = re.compile(r"\b" + request_for(
    r"(?:functions?|scripts?|code|macros?|regex|regular expressions?|formulas?|quer(?:y|ies)|unit tests?|components?|"
    r"snippets?|docstrings?|shortcuts?|apps?|websites?|plugins?|program(?= that| which))",
    r"hàm|macro|công thức(?! nấu| làm| món)|đoạn mã|mã nguồn|truy vấn|phím tắt"))
# These put the user's words in a place they name, as in "write the code X12 in cell B2".
_PLACED = {"excel_write", "excel_batch", "word_edit", "word_add_comments", "word_find_replace", "word_apply_template",
           "pdf_fill_form", "ppt_edit_slide", "ppt_speaker_notes"}


# Only a complete typed export may treat a requested output noun as an edit cue.
_EXPORT_CUE = re.compile(
    r"\b(?:save|export|put|pull|copy|extract|create|make|give|split|need|write|select|generate|want|another|"
    r"their own|fresh|new|separate|filtered|xuất|lưu|trích|tách|riêng|tạo|gộp|lấy|cần|mới|chọn|muốn)\b")


def permits_edits(text, writes, *, parsed_export=False):
    """Check every edit against the active clause, including edits in chains."""
    if not writes:
        return True
    if PREVIEW.search(text):
        return False
    if _CODE.search(text) and not writes & _PLACED:
        return False
    # Evaluate the whole active clause, including qualified addresses such as
    # Sales!D7. An assignment inside a question or condition is not delegated.
    if "excel_write" in writes and re.search(
            r"^(?:(?:i|we) (?:might|could|may)|ví dụ|for example|example)\b|\b(?:did|said|says|say to|(?:has|have) yet to|(?:want|expect)s? to|"
            r"(?:wants?|expects?|tells?|asks?|asked|told|instructed) (?:me|us|them|him|her) to|"
            r"(?:ghi chú|sếp|quản lý|đồng nghiệp|tin nhắn) (?:ghi|nói|yêu cầu|bảo|dặn)|bảo (?:là|rằng))\b|"
            r"\b(?:if|unless|only after|when (?:i|we|approved)|after (?:approval|confirmation)|"
            r"nếu|trừ khi|chỉ khi|sau khi|khi (?:nào|tôi|mình|được)|whether)\b|^liệu\b|"
            r"^(?:did|does|has|have|should|would|can|could|will) (?!you\b)|^có phải\b|"
            r"\b(?:confirm|verify|check) (?:whether|that|if|you)\b", text):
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
    # Each writer needs its own cue. New operations must opt in explicitly.
    # A request to read something followed by another person's commitment
    # cannot authorize that person's part of the work.
    assigned = _ASSIGNED.search(text)
    for name in writes:
        pattern = _EDIT_CUES.get(name)
        if parsed_export and name == "data_filter" and not pattern.search(text):
            pattern = _EXPORT_CUE
        if not pattern or not (cue := pattern.search(text)):
            return False
        if assigned and assigned.start() < cue.start() and not _REQUEST.search(text, assigned.end(), cue.start()):
            # Future tense inside a notice does not cancel a separate imperative to convert it.
            if name == "file_convert" and re.search(
                    r"[.;!?]\s+(?:(?:then|sau đó) )?(?:convert|export|chuyển|xuất)$", text[assigned.end():cue.end()]):
                continue
            return False
    return True
