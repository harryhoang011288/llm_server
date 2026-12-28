"""Ask for a single missing choice or state a capability limit on plain turns without tools."""
import re
import unicodedata


_WORD = r"(?!(?:and|or|but|only|và|hoặc|nhưng|chỉ)\b)[^\W\d_]{1,28}(?:-[^\W\d_]{1,28})?"
_NAME = rf"{_WORD}(?: {_WORD}){{0,2}}"
_TIME = r"(?:(?:[01]?[0-9]|2[0-3]):[0-5][0-9]|(?:0?[1-9]|1[0-2])(?::[0-5][0-9])? ?[ap]m)"
_DEVICE = r"(?: on my (?:phone|tablet|watch))?"
_PHONE = r"(?: trên (?:điện thoại|đồng hồ)(?: của (?:tôi|mình))?)?"
_WHEN = r"(?:(?:sáng|trưa|chiều|tối) )?(?:nay|mai|hôm nay|ngày mai|ngày kia)"
_CONCISE = re.compile(
    r"[.!?] (?:(?:reply|respond|answer|confirm) (?:briefly|in one (?:short )?sentence)|"
    r"(?:chỉ cần )?(?:trả lời|xác nhận) (?:thật ngắn|ngắn gọn|trong một câu(?: ngắn)?))$", re.I)

# Match the command, including its object. A mention of an action in a draft,
# a tutorial or a report of something already done is not a request to do it.
_ACTIONS = (
    (r"send (?:a |an |the )?(?:reminder|message|email|text) to (?:my |our )?"
     rf"{_NAME}(?: now)?(?: and (?:confirm(?: (?:that )?it (?:went out|was sent))?|let me know when sent))?",
     r"gửi (?:một )?(?:tin nhắn|lời nhắc|email|thư) (?:cho|đến) " + _NAME + r"(?: ngay)?(?: và xác nhận)?",
     "I can't send messages or confirm delivery from this chat.",
     "Tôi không thể gửi tin nhắn hoặc xác nhận việc gửi trong cuộc trò chuyện này."),
    (r"cancel my (?:gym |club |monthly |annual |online )?(?:membership|subscription|reservation|booking)"
     r"(?: directly)?(?: with (?:the |my )?(?:provider|club|hotel))?"
     r"(?: and (?:give|send) me (?:a |the )?confirmation(?: number| code)?)?",
     r"hủy (?:đăng ký|gói đăng ký|đặt phòng|đặt chỗ|thẻ thành viên)(?: của (?:tôi|mình))?"
     r"(?: và (?:gửi|cho) (?:tôi|mình) mã xác nhận)?",
     "I can't cancel it with the provider or issue a confirmation number from this chat.",
     "Tôi không thể trực tiếp hủy với nhà cung cấp hoặc cấp mã xác nhận trong cuộc trò chuyện này."),
    (rf"set (?:a |an |the )?alarm{_DEVICE} (?:for|at) {_TIME}(?: tomorrow| today)?{_DEVICE}",
     rf"đặt báo thức{_PHONE} (?:lúc|vào) {_TIME}(?: {_WHEN})?{_PHONE}",
     "I can't set an alarm on your device from this chat.",
     "Tôi không thể đặt báo thức trên thiết bị của bạn từ cuộc trò chuyện này."),
    (r"(?:check|look at|access) my (?:personal |work )?(?:calendar|schedule)"
     r"(?: (?:for (?:openings|free time|free slots)|to see when i(?: am|'m) free))?"
     r"(?: (?:today|tomorrow|this)(?: (?:morning|afternoon|evening))?)?",
     rf"(?:kiểm tra|xem) lịch(?: cá nhân| làm việc)? của (?:tôi|mình)"
     rf"(?: (?:để )?xem(?: {_WHEN})? (?:còn )?(?:trống|rảnh) (?:lúc|giờ) nào)?",
     "I can't access your calendar here to check your availability.",
     "Tôi không truy cập được lịch của bạn để kiểm tra giờ trống."),
    (r"(?:look up|check|show me|tell me) my (?:current |available )?(?:bank |store |customer )?"
     r"(?:account )?balance(?: in (?:the |my )?(?:store|bank)(?: system| app)?)?",
     r"(?:tra cứu|kiểm tra|xem) số dư(?: hiện tại| khả dụng)?(?: của)? tài khoản"
     r"(?: khách hàng| ngân hàng)? của (?:tôi|mình)(?: trong (?:hệ thống )?(?:cửa hàng|ngân hàng))?",
     "I don't have access to your account here to check the balance.",
     "Tôi không truy cập được tài khoản của bạn để kiểm tra số dư."),
)


def _unavailable(text):
    command = _CONCISE.sub("", text).casefold()
    if (re.search(r"\b(?:if|unless|then|instead|not|except|draft|write|nếu|rồi|không cần|viết|soạn)\b", command)
            or command.count(" on my ") + command.count(" trên ") > 1):
        return
    for english, vietnamese, en, vi in _ACTIONS:
        if re.fullmatch(r"(?:(?:please|can you|could you|would you) )?" + english, command):
            return en
        if re.fullmatch(r"(?:hãy |vui lòng |bạn có thể )?" + vietnamese + r"(?: giúp (?:tôi|mình)| không)?", command):
            return vi


_ASK = re.compile(
    r"(?:(?:please )?ask (?:me )?(?:just )?(?:one|a|a single) (?:clarifying )?question|"
    r"(?P<vi>(?:hãy |chỉ )?hỏi(?: lại)? (?:mình |tôi )?(?:một câu(?: hỏi)?|điều còn thiếu)))"
    r"(?: (?P<reason>.+))?", re.I)
_PURPOSES = {
    "date": r"(?:to (?:confirm|clarify) |about )(?:the )?(?:intended )?date|(?:để xác nhận|về) ngày",
    "person": r"to identify the (?:right person|recipient)|để (?:biết|xác định) đúng người(?: trước khi viết)?",
    "address": r"about (?:the )?address|về địa chỉ",
    "budget": r"about (?:my |the )?(?:budget|spending limit)(?: first)?|về (?:ngân sách|mức chi)(?: trước)?",
    "language": r"about (?:the )?target language|về ngôn ngữ đích",
}
_DATE = re.compile(
    r"(?:(?:the |my )?(?:booking |travel |meeting )?(?:note|form|ticket|message|date) "
    r"(?:says|shows|lists|is)|(?:ghi chú|vé|tin nhắn|ngày) (?:ghi|là)) "
    r"((0?[1-9]|1[0-2])([/-])(0?[1-9]|1[0-2])(?:\3[1-9][0-9]{3})?)"
    r"(?: (?:and gives no|with no|without a) date (?:convention|format)| nhưng không (?:ghi|nêu) định dạng ngày)?",
    re.I)
_ADDRESS = re.compile(
    r"i have an? (home|work|office|billing|shipping|mailing) address and an? "
    r"(home|work|office|billing|shipping|mailing) address"
    r"(?:\. which (?:one|address) should (?:i|we) (?:use|put on (?:my |the )?(?:shipping |mailing )?label))?", re.I)
_ADDRESS_VI = re.compile(
    r"(?:tôi|mình) có địa chỉ (nhà|cơ quan|văn phòng|giao hàng|thanh toán) và (?:địa chỉ )?"
    r"(nhà|cơ quan|văn phòng|giao hàng|thanh toán)(?:\. (?:tôi |mình )?nên dùng địa chỉ nào)?", re.I)
_PERSON = re.compile(
    rf"(?:i have|there are|(?:my|our) (?:team|class) has) (?:two|three|several|[2-9]) "
    rf"(?:people|colleagues|contacts|students|friends) (?:named|called) ({_NAME})"
    rf"(?:\. i (?:want|need) to (?:email|thank|message|write to) ({_NAME}))?", re.I)
_PERSON_VI = re.compile(
    rf"(?:lớp|nhóm|đội|tổ|công ty|mình|tôi) có (?:hai|ba|nhiều|[2-9]) "
    rf"(?:bạn|người|đồng nghiệp|học sinh) (?:cùng )?tên ({_NAME})"
    rf"(?:\. (?:mình|tôi) muốn (?:(?:ghi|viết) lời cảm ơn gửi|nhắn tin cho|gửi thư cho|cảm ơn) ({_NAME}))?", re.I)
_QUOTED = r"""(?:“(?! *”)[^“”]{1,160}”|"(?! *")[^"]{1,160}"|'(?! *')[^']{1,160}')"""
_TRANSLATE = re.compile(
    rf"(?:(?:i (?:want|need) to )?translate (?:the (?:sentence|message) )?{_QUOTED}"
    r"(?:,? but i (?:haven't|have not) (?:chosen|specified) (?:a |the )?target language)?|"
    rf"(?:(?:mình|tôi) muốn )?dịch (?:câu |đoạn |tin nhắn )?{_QUOTED}"
    r"(?: nhưng chưa (?:chọn|nói|cho biết) (?:ngôn ngữ đích|tiếng nào))?)", re.I)
_BUDGET = re.compile(
    r"(?:i (?:want|need) to (?:choose|buy|pick|find) (?:a |an )?(?:gift|present|phone|laptop|hotel|camera)"
    r"(?: (?:within|on) (?:a |my )?budget)?(?:,? but i (?:haven't|have not) (?:set|given|specified) (?:a |my )?budget)?|"
    r"(?:mình|tôi) muốn (?:chọn|mua|tìm) (?:quà|điện thoại|máy tính|khách sạn|máy ảnh)"
    r"(?: trong ngân sách)?(?: nhưng chưa (?:nói|cho biết|chọn) (?:mức chi|ngân sách))?)", re.I)


def _question(data, topic, vi):
    if (topic == "date" or not topic and re.search(r"\b(?:date|ngày)\b", data, re.I)) and (m := _DATE.fullmatch(data)):
        a, b = int(m[2]), int(m[4])
        if a != b:
            return (f"{m[1]} là ngày {a} tháng {b} hay ngày {b} tháng {a}?" if vi else
                    f"Does {m[1]} use day/month or month/day order?")
    if topic in ("", "address") and (m := (_ADDRESS_VI if vi else _ADDRESS).fullmatch(data)):
        a, b = (s.casefold() for s in m.groups())
        if a != b:
            return (f"Bạn muốn dùng địa chỉ {a} hay địa chỉ {b}?" if vi else
                    f"Which address would you prefer, your {a} address or your {b} address?")
    if topic in ("", "person") and (m := (_PERSON_VI if vi else _PERSON).fullmatch(data)):
        if (not m[2] or m[2].casefold() == m[1].casefold()) and all(w[0].isupper() for w in m[1].split()):
            return (f"Bạn muốn nhắn cho {m[1]} nào (ví dụ, họ tên hoặc nhóm của bạn ấy)?" if vi else
                    f"Which {m[1]} do you mean (last name or team)?")
    if topic in ("", "language") and _TRANSLATE.fullmatch(data):
        return "Bạn muốn dịch sang ngôn ngữ nào?" if vi else "Which language should I translate it into?"
    if (topic in ("", "budget") and _BUDGET.fullmatch(data)
            and (topic or re.search(r"\b(?:budget|ngân sách|mức chi)\b", data, re.I))):
        return "Bạn muốn chi tối đa bao nhiêu?" if vi else "What’s the most you’d like to spend?"


def clarify(text: str) -> str | None:
    """For callers that have ruled out conversation history, attachments and available tools."""
    if not isinstance(text, str) or not 6 <= len(text) <= 420 or not text.isprintable():
        return None
    text = re.sub(r"[.!?]$", "", unicodedata.normalize("NFC", text.strip()).replace("’", "'"))
    # Only the final sentence can request clarification. Never act on a
    # command inside quoted input or a partial match in a longer request.
    parts = re.split(r"[.?!] (?=(?:please |hãy |chỉ )?(?:ask|hỏi) )", text, flags=re.I)
    if len(parts) != 2:
        return _unavailable(text)
    data, instruction = parts
    if ask := _ASK.fullmatch(instruction):
        if not ask["reason"] or re.fullmatch(r"before (?:choosing|deciding)|trước khi chọn", ask["reason"], re.I):
            return _question(data, "", bool(ask["vi"]))
        for topic, purpose in _PURPOSES.items():
            if re.fullmatch(purpose, ask["reason"], re.I):
                return _question(data, topic, bool(ask["vi"]))
