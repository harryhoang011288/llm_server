"""Bind literal Word content and check model drafts before creating a file."""
import re

from .office_intent import LITERAL, mask_literals


_BODY = re.compile(r"\b(?:exact (?:body|text|content)|(?:body|content) verbatim|"
                   r"(?:only|just) (?:this|the following) (?:text|sentence)(?: and no (?:heading|title))?|"
                   r"chỉ (?:ghi|viết) (?:đúng )?(?:câu|đoạn) (?:này|sau)|"
                   r"nội dung (?:nguyên văn|chính xác)|nguyên văn nội dung)\s*:?\s*(" +
                   LITERAL.pattern + r")[.!]?\s*$", re.I)
NO_HEADING = re.compile(r"\b(?:no (?:heading|title)|without (?:a )?(?:heading|title)|"
                        r"không (?:có |cần )?tiêu đề)\b", re.I)
_TIME = r"\b(?:[01]?\d|2[0-3])(?::[0-5]\d(?:\s*(?:am|pm))?|\s*(?:am|pm|giờ|h))\b"
_HALF_DAY = r"a\.?m|p\.?m|sáng|trưa|chiều|tối"
_CLOCK = re.compile(r"\b(noon|midnight)\b|(?<![\d.,:])([01]?\d|2[0-3])(?:[:.]([0-5]\d)(?!\d|\.\d)|"
                    r"\s*(?:h|giờ|o['’]clock)(?![a-zà-ỹ])\s*([0-5]\d)?(?!\d)|(?=\s*(?:" + _HALF_DAY + r")\b))"
                    r"\s*(?:(" + _HALF_DAY + r")\b)?")
_DAYS = (("weekend|cuối tuần", r"weekend|\bsat(?:urday)?\b|\bsun(?:day)?\b|cuối tuần|thứ (?:bảy|7)|chủ nhật"),
         ("weekday|ngày trong tuần", r"weekday|\bmon(?:day)?\b|(?:working|business) days?|ngày (?:trong tuần|thường|làm việc)|"
                                     r"thứ (?:hai|2)"))
_INCOMPLETE = re.compile(r"(?:^|\n)\s*(?:content|body|text|nội dung|phần nội dung)\s*:?\s*$|"
                         r"\b(?:content|body|nội dung)\s*:\s*$", re.I)
_PROMISE = re.compile(r"\b(?:(?:this (?:document|article)|the content) will (?:contain|cover|include)|"
                      r"(?:bài viết này|nội dung|tài liệu này) sẽ (?:cung cấp|bao gồm|được viết)|"
                      r"tôi có thể giúp bạn|you can copy and paste|bạn có thể copy và paste)\b", re.I)


def literal_body(question):
    match = _BODY.search(question)
    if match:
        return match[1][1:-1]


def event_notice(question):
    """Keep the supplied audience, event, place and date together in a short notice."""
    text = " ".join(question.split()).rstrip(".!")
    audience = r"([\w-]+(?: [\w-]+){0,4}?)"
    event = r"[\w-]+(?: [\w-]+){0,14}?"
    place = r"[\w-]+(?: [\w-]+){0,9}?"
    match = re.fullmatch(
        r"(?:please )?(?:draft|write|create|prepare) a (?:brief |short )?"
        r"(?:notice in a (?:new )?word document|word (?:notice|announcement|document)) "
        r"(?:to (?:tell|inform|let) |for )" + audience + r"(?: know| announcing)? that (" + event +
        r" (?:will be held|takes place|is) (?:at|in) " + place + r" on \d{1,2} [a-z]+ \d{4})", text, re.I)
    if match:
        statement = match[2]
        return {"title": "Notice for " + match[1], "content": statement[0].upper() + statement[1:] + "."}
    match = re.fullmatch(
        r"(?:hãy )?(?:soạn|viết|tạo|lập) (?:một )?(?:tài liệu|văn bản|tệp) word(?: mới)? "
        r"(?:với )?thông báo(?: ngắn)? (?:cho|gửi|đến) " + audience + r" về (" + event +
        r" tại " + place + r" (?:vào )?ngày \d{1,2} tháng \d{1,2} năm \d{4})", text, re.I)
    if match:
        return {"title": "Thông báo gửi " + match[1],
                "content": f"Xin thông báo về {match[2]}."}
    return {}


def opening_notice(question):
    """Render only a fully specified opening-hours announcement.

    Match the whole instruction so a date, exception, translation or additional
    paragraph request cannot be silently dropped by this shortcut.
    """
    text = " ".join(question.split()).rstrip(".!")
    subject = r"([\w-]+(?: [\w-]+){0,5}?)"
    match = re.fullmatch(
        r"(?:please )?(?:write|prepare|draft|create|make) (?:a )?(?:one-page |short |brief )?"
        r"word (?:document|notice|announcement)(?: for " + subject + r")? "
        r"(?:announcing|explaining|about|with) (?:the )?(?:" + subject + r"['’]s )?"
        r"(?:new )?(weekend|weekday|daily) opening hours[, :] *(?:from )?(" + _TIME + r") to (" + _TIME + r")",
        text, re.I)
    if match and not (match[1] and match[2]):
        place = match[1] or ("the " + match[2] if match[2] else "")
        where = " for " + place if place else ""
        period = match[3].lower()
        return {"title": f"{period.capitalize()} opening hours",
                "content": f"The {period} opening hours{where} are from {match[4]} to {match[5]}."}
    vietnamese = (
        r"(?:hãy )?(?:soạn|viết|tạo|lập) (?:giúp (?:mình|tôi) )?(?:một )?(?:tài liệu|văn bản|thông báo|tệp) word"
        r"(?: dài (?:một|1) trang)?(?: cho " + subject + r")?,? (?:thông báo|về) giờ mở cửa(?: mới)?"
        r"(?: của " + subject + r")? (?:vào )?(cuối tuần|các ngày trong tuần|hàng ngày|hằng ngày)"
    )
    day_slot = r"(?:thứ (?:hai|ba|tư|năm|sáu|bảy|[2-7])|chủ nhật) từ " + _TIME + " đến " + _TIME
    hours = r"(?:từ " + _TIME + " đến " + _TIME + "|" + day_slot + r"(?:(?:, | và )" + day_slot + "){0,6})"
    match = re.fullmatch(vietnamese + r"[, :] *(" + hours + r")", text, re.I)
    if match and not (match[1] and match[2]):
        place = match[1] or match[2] or "Chúng tôi"
        schedule = " " + match[4]
        if not match[4].casefold().startswith("từ "):
            schedule = " theo lịch sau.\n" + match[4][0].upper() + match[4][1:]
        return {"title": "Thông báo giờ mở cửa",
                "content": f"{place[0].upper() + place[1:]} mở cửa {match[3]}{schedule}."}
    return {}


def clock_times(text):
    """Times of day as (minutes, certain). 3:00 without am or pm can also mean 15:00."""
    times = []
    for word, hour, minutes, after, half in _CLOCK.findall(text):
        if word:
            times.append((720 if word == "noon" else 0, True))
            continue
        hour = int(hour)
        if hour < 12 and (half[:1] in ("p", "c") or half == "tối" or half == "trưa" and hour < 10):
            hour += 12
        elif hour == 12 and (half[:1] == "a" or half == "sáng"):
            hour = 0
        times.append((60 * hour + int(minutes or after or 0), bool(half) or hour > 12))
    return times


def check_body(question, content):
    """Check the body itself. A plausible heading cannot complete a missing paragraph."""
    rest = [s for s in re.split(r"(?<=[.!?])\s+|\n+", content) if not _PROMISE.search(s)]
    if (not content.strip() or _INCOMPLETE.search(content)
            or _PROMISE.search(content) and len(" ".join(rest).split()) < 6):
        raise ValueError("Write the complete document body in content, without placeholders or a content label.")
    text, body = mask_literals(question.casefold()), content.casefold()
    # Other languages have their own words for days and hours.
    if (re.search(r"\b(?:opening hours|business hours|giờ mở cửa|giờ làm việc)\b", text)
            and re.search(r"\b(?:the|and|are|is|we|from|to|open)\b|[ăđơưạ-ỹ]", body)):
        found = iter(clock_times(body))
        if not all(any(a == b or not (sure and certain) and (a - b) % 720 == 0 for b, certain in found)
                   for a, sure in clock_times(text)):
            raise ValueError("Include the exact opening and closing times in content, in the requested order.")
        for asked, words in _DAYS:
            if (day := re.search(asked, text)) and not re.search(words, body):
                raise ValueError("Include the requested days in content: " + day[0])
