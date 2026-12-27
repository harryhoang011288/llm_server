"""Resolve explicit calendar questions and verify requested dates against clock observations."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import re
import unicodedata

from .builtin_tools import clock_result
from .tools import zone


_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_VI = ("thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật")
_WEEK = {day.casefold(): i for names in (_DAYS, _VI) for i, day in enumerate(names)}
_DAY = "(?:" + "|".join(_WEEK) + ")"
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "(?:" + "|".join(_MONTHS) + ")"
_NUMBERS = {word: i for names in ("one two three four five six seven eight nine ten".split(),
                                   "một hai ba bốn năm sáu bảy tám chín mười".split())
            for i, word in enumerate(names, 1)}
_N = "([1-9][0-9]{0,2}|" + "|".join(_NUMBERS) + ")"
_SUBJECT = r"[^\W\d_]{1,24}(?: [^\W\d_]{1,24}){0,5}"
_TIME = r"[0-9]{1,2}:[0-9]{2}"
_ISO = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_ZONE = r"(?:utc|gmt)(?:[+-][0-9]{1,2}(?::[0-9]{2})?)?"
_SEP = r"(?:, ?(?:and |or |và |hoặc )?| (?:and|or|và|hoặc) )"
_AND = r"(?:, ?(?:and |và )?| (?:and|và) )"
_RETURN = r"(?:(?:give|return|reply|output|answer) (?:only )?(?:with )?|chỉ (?:ghi|trả về|trả lời) |only )"
_FORMAT = re.compile(
    rf"(?:[.?!,;] | )(?:(?:{_RETURN})?(?:the date |the time |the (?:office's )?local (?:start )?time |"
    r"giờ (?:hẹn )?(?:tại chỗ tôi |địa phương )?)?(?:only )?(?:in |as |theo mẫu )?"
    r"(?:iso )?(?P<format>hh:mm|yyyy-mm-dd)(?: format)?(?: only)?|"
    rf"{_RETURN}(?:the )?(?:english )?weekday(?: name)?(?: with an initial capital)?(?: only)?|"
    r"chỉ (?:ghi|trả lời) (?:tên (?:thứ|ngày)|ngày hai (?:tổ|người|nhóm) cùng rảnh)"
    r"(?:, (?:bắt đầu bằng chữ thứ|viết như [“\"]thứ \w+[”\"]))?)$")


def _minutes(value):
    hours, minutes = map(int, value.split(":"))
    t = time(hours, minutes)
    return t.hour * 60 + t.minute


def _clock(minutes):
    return f"{minutes // 60 % 24:02}:{minutes % 60:02}"


def _offset(value):
    if len(value) == 3:
        return timezone.utc
    hours, _, minutes = value[4:].partition(":")
    amount = int(hours) * 60 + int(minutes or 0)
    if int(minutes or 0) >= 60 or amount > 14 * 60:
        raise ValueError("invalid UTC offset")
    return timezone(timedelta(minutes=amount if value[3] == "+" else -amount))


def _convert(text, output):
    # Match both directions explicitly. In particular, an offset's minutes
    # are part of the zone, never a second reading from a clock.
    source = (
        rf"(?:(?:at|convert|đổi|lúc|{_SUBJECT} (?:starts? at|begins? at|(?:bắt đầu )?lúc)) )?"
        rf"(?P<time>{_TIME}) (?:in |at |giờ )?(?P<zone>{_ZONE})|"
        rf"(?:(?:in|at|tại|ở|{_SUBJECT} ở) (?:nơi có )?(?:múi giờ )?)?"
        rf"(?P<first>{_ZONE})[,]? (?:it is|đang là|là|lúc|hẹn lúc) (?P<local>{_TIME})(?: giờ địa phương)?")
    target = (
        rf"(?:(?:what (?:time|date) is (?:it|that) )?(?:at|in|to)|sang|ở(?: múi giờ)?|"
        rf"{_SUBJECT} (?:is|is in|ở)|giờ) (?P<dest>{_ZONE})"
        rf"(?: khi đó là (?:bao nhiêu|mấy giờ)|, {_SUBJECT} (?:bắt đầu )?lúc mấy giờ)?")
    match = re.fullmatch(rf"(?:{source})(?: (?:on|ngày) (?P<date>{_ISO}))?[.,;]? {target}", text)
    if not match or output not in ("hh:mm", "yyyy-mm-dd") or len(re.findall(r"\b(?:utc|gmt)\b", text)) != 2:
        return
    if ((output == "yyyy-mm-dd" and (not match["date"] or "what time" in text or "mấy giờ" in text))
            or (output == "hh:mm" and "what date" in text)):
        return
    start = _offset(match["zone"] or match["first"])
    dest = _offset(match["dest"])
    minutes = _minutes(match["time"] or match["local"])
    if match["date"]:
        when = datetime.combine(date.fromisoformat(match["date"]), time(minutes // 60, minutes % 60), start)
        local = when.astimezone(dest)
        return local.date().isoformat() if output == "yyyy-mm-dd" else local.strftime("%H:%M")
    return _clock(minutes + (dest.utcoffset(None) - start.utcoffset(None)) // timedelta(minutes=1))


def _shift(anchor, distance, language):
    if anchor in _WEEK:
        if language in ("en", "vi"):
            return (_DAYS if language == "en" else _VI)[(_WEEK[anchor] + distance) % 7]
        return
    day = date.fromisoformat(anchor) + timedelta(days=distance)
    if language == "yyyy-mm-dd":
        return day.isoformat()
    if language in ("en", "vi"):
        return (_DAYS if language == "en" else _VI)[day.weekday()]


def _count(value):
    return int(value) if value.isdigit() else _NUMBERS[value]


def _working_day(text, output):
    # No assumption about weekends or holidays: the request must give the
    # complete set of closure days.
    closed = rf"({_DAY}(?:{_AND}{_DAY})*)"
    match = re.fullmatch(
        rf"{_SUBJECT} (?:nghỉ|closed on) {closed}, (?:không nghỉ ngày nào khác|no other days off)\. "
        rf"(?:(?:what is the )?next (?:business|working) day after ({_DAY})|"
        rf"{_SUBJECT} ({_DAY}) (?:được \w+ )?vào ngày làm việc (?:kế tiếp|tiếp theo))", text)
    if match:
        skip = {_WEEK[day] for day in re.split(_AND, match[1])}
        start = match[2] or match[3]
        for n in range(1, 8):
            if (_WEEK[start] + n) % 7 not in skip:
                return _shift(start, n, output)


def _calendar(text, output):
    if re.search(r"\b(?:business day|working day|ngày làm việc)\b", text):
        return _working_day(text, output)
    # Resolve an English month name only when the same clause supplies its year.
    if m := re.match(rf"{_SUBJECT} in ([0-9]{{4}}) (?:ends|starts) on ({_MONTH}) ([0-9]{{1,2}})\. ", text):
        anchor = date(int(m[1]), _MONTHS.index(m[2]) + 1, int(m[3]))
        text = anchor.isoformat() + ". " + text[m.end():]
    anchor = rf"({_DAY}|{_ISO})"
    prefix = rf"(?:(?:{_SUBJECT} (?:starts|ends|falls|is) on|{_SUBJECT} (?:diễn ra )?vào) )?"
    if m := re.fullmatch(rf"(?:(?:{_SUBJECT} is|what (?:date|day) is|what is the date) )?{_N} "
                         rf"(?:calendar )?days? (before|after) (?:a |an )?{anchor}(?: arrival| departure)?", text):
        distance = _count(m[1])
        return _shift(m[3], distance if m[2] == "after" else -distance, output)
    if m := re.fullmatch(rf"(trước|sau) {anchor} {_N} ngày (?:sẽ )?là (?:ngày|thứ) nào", text):
        distance = _count(m[3])
        return _shift(m[2], distance if m[1] == "sau" else -distance, output)
    if m := re.fullmatch(rf"{prefix}{anchor}\. (?:what is the |give the )?(next|previous) "
                         r"(?:calendar )?(?:date|day)", text):
        return _shift(m[1], 1 if m[2] == "next" else -1, output)
    if m := re.fullmatch(rf"{prefix}{anchor}\. (?:give the date |what is the date )?{_N} "
                         r"(?:calendar )?days? (later|earlier)", text):
        distance = _count(m[2])
        return _shift(m[1], distance if m[3] == "later" else -distance, output)
    if m := re.fullmatch(rf"{prefix}{anchor}\. (?:nhắc tôi )?(trước|sau) (?:sự kiện |đó )?(?:đúng )?{_N} "
                         r"ngày (?:thì )?(?:sẽ )?là (?:ngày|thứ) nào", text):
        distance = _count(m[3])
        return _shift(m[1], distance if m[2] == "sau" else -distance, output)


def _duration(text):
    match = re.search(
        rf"[.?!] (?:(?:how many (minutes|hours) (?:are )?between them\? )?{_RETURN}"
        r"(?:the )?(?:(?:travel time|duration) in (minutes|hours) as a number|number(?: only)?|"
        r"(?:tổng )?số phút(?: thực làm việc| giữ phòng)?|thời lượng theo giờ(?: dưới dạng số thập phân)?"
        r"(?:, dùng dấu chấm)?|minutes(?: only)?|hours(?: only)?))$", text)
    if not match:
        return
    span = text[:match.start()]
    units = match[0]
    if query := re.match(r"(?:how many (?:minutes|hours)|bao nhiêu phút) ", span):
        units += query[0]
        span = span[query.end():]
    hours = "hours" in units or "theo giờ" in units
    if hours == ("minutes" in units or "phút" in units):
        return
    extra = 0
    if pause := re.search(r", (?:nghỉ (?:giữa ca )?([0-9]{1,3}) phút|with a ([0-9]{1,3})-minute break)$", span):
        extra = -int(pause[1] or pause[2])
        span = span[:pause.start()]
    elif buffer := re.search(r"\. (?:phòng )?(?:cần )?(?:được )?giữ thêm ([0-9]{1,3}) phút trước "
                             r"(?:giờ \w+ )?và ([0-9]{1,3}) phút sau(?: đó)?$", span):
        extra = int(buffer[1]) + int(buffer[2])
        span = span[:buffer.start()]
    interval = re.fullmatch(
        rf"(?:(?:{_SUBJECT} )?(?:from|từ)|{_SUBJECT} (?:arrives|leaves|starts) at) "
        rf"({_TIME}) (?:to|until|đến|tới|and (?:{_SUBJECT} )?(?:arrives|leaves|ends) at) ({_TIME})"
        r"(?: (that day|the same day|cùng ngày|the next day|ngày hôm sau))?(?: in the same time zone)?", span)
    if not interval:
        return
    elapsed = _minutes(interval[2]) - _minutes(interval[1])
    if interval[3] in ("the next day", "ngày hôm sau"):
        elapsed += 24 * 60
    if elapsed <= 0 or (total := elapsed + extra) < 0:
        return
    if not hours:
        return str(total)
    if total % 3 == 0:  # no rounding policy needed for a terminating decimal
        return format(Decimal(total) / 60, "f")


def _common(text, output):
    question = re.search(
        r"[.;] (?:which (?:start )?(?:time|day|weekday) works for (both|everyone|all)|"
        r"(?:give|return|find) the (earliest|latest) common (?:time|slot))$", text)
    if question:
        if (output == "yyyy-mm-dd" or (output == "hh:mm" and "day" in question[0]) or
                (output != "hh:mm" and ("time" in question[0] or "slot" in question[0]))):
            return
        text = text[:question.start()]
    elif output != "vi":
        return
    participants = re.split(r"[.;] ", text)
    if not 2 <= len(participants) <= 8 or ((not question or question[1] == "both") and len(participants) != 2):
        return
    value = _TIME if output == "hh:mm" else _DAY
    choices = rf"{value}(?:{_SEP}{value})*"
    free = rf"(?:can meet|is (?:free|available)|rảnh)(?: at| lúc| on| vào)? ({choices})"
    busy = rf"(?:is busy|bận)(?: at| lúc| on| vào)? ({choices}), (?:but |nhưng )?"
    options = {}
    parse = _minutes if output == "hh:mm" else _WEEK.__getitem__
    for person in participants:
        match = re.fullmatch(rf"({_SUBJECT}) (?:{busy})?{free}", person)
        if not match or match[1] in options:
            return
        available = {parse(slot) for slot in re.split(_SEP, match[3])}
        if match[2] and available.intersection(parse(slot) for slot in re.split(_SEP, match[2])):
            return
        options[match[1]] = available
    common = set.intersection(*options.values())
    order = question and question[2]
    if not common or (len(common) > 1 and not order):
        return
    if output == "hh:mm":
        return _clock(max(common) if order == "latest" else min(common))
    if len(common) == 1:
        return (_DAYS if output == "en" else _VI)[common.pop()]


def _gap(text):
    interval = rf"{_TIME} ?- ?{_TIME}"
    match = re.fullmatch(
        rf"(?:work|working|office) hours(?: are |: ?| )({interval})\. "
        rf"(?:my |the )?(?:meetings?|appointments?) (?:occupy|are) ({interval}(?:{_AND}{interval})*)\. "
        r"when can a ([1-9][0-9]{0,3})-minute (?:call|meeting|appointment) start(?: without overlap)?", text)
    if not match:
        return
    start, stop = map(_minutes, match[1].split("-"))
    busy = sorted(tuple(map(_minutes, pair.split("-"))) for pair in re.split(_AND, match[2]))
    if any(not start <= left < right <= stop for left, right in busy):
        return
    duration, cursor, slot = int(match[3]), start, None
    for left, right in [*busy, (stop, stop)]:
        if left - cursor >= duration:
            if slot is not None or left - cursor > duration:
                return  # More than one possible start.
            slot = cursor
        cursor = max(right, cursor)
    if slot is not None:
        return _clock(slot)


def time_answer(text: str) -> str | None:
    """Return one requested scalar, or defer when time, scope or format is uncertain."""
    if not isinstance(text, str) or not 8 <= len(text) <= 600:
        return None
    text = " ".join(unicodedata.normalize("NFC", text).casefold().split()).rstrip(".?!")
    text = re.sub("[–—−]", "-", text)
    if re.search(r"\b(now|today|current|clock|live|tomorrow|web|not|never|neither|except|if|unless|maybe|about|"
                 r"dst|est|edt|pst|pdt|cet|cest|book|schedule|send|search|bây giờ|hiện tại|hôm nay|"
                 r"nếu|đừng|ngoại trừ|không(?! nghỉ ngày nào khác)|có thể|khoảng)\b", text):
        return None
    try:
        if result := _FORMAT.search(text):
            request = text[:result.start()].rstrip(".?!")
            output = result["format"] or ("vi" if "chỉ" in result[0] else "en")
            if re.search(r"\b(?:utc|gmt)\b", request):
                return _convert(request, output)
            if "cùng rảnh" in result[0] or re.search(r"\b(works for|common (?:time|slot))\b", request):
                answer = _common(request, output)
            elif output == "hh:mm":
                return _gap(request)
            else:
                answer = _calendar(request, output)
            if "bắt đầu bằng chữ thứ" in result[0] and not (answer or "").startswith("thứ "):
                return None
            return answer
        return _duration(text)
    except (ValueError, OverflowError):
        # Invalid dates, impossible times and out-of-range offsets are not facts.
        return None


def clock_zone(text):
    """Only bind a live clock for an explicit location and an ISO date-only answer."""
    if not isinstance(text, str) or len(text) > 240:
        return None
    match = re.fullmatch(
        r"(?:use (?:the )?(?:clock|get_datetime) (?:for|in)|(?:check|look up) (?:the )?(?:local )?date in|"
        r"dùng (?:đồng hồ|get_datetime) (?:kiểm tra ngày )?(?:tại|ở)|kiểm tra ngày (?:tại|ở)) "
        r"((?:[A-Za-z_+-]{1,32}/){1,2}[A-Za-z_0-9+-]{1,32}|UTC|GMT)[.?!] "
        r"(?:(?:return|give|output) (?:only|just) (?:the )?(?:local )?date (?:in|as)|"
        r"chỉ (?:trả lời|ghi|trả về) (?:ngày )?(?:theo )?(?:định dạng|mẫu)) "
        r"(?:YYYY-MM-DD|ISO 8601)(?: format)?[.!]?", text, re.I)
    if match:
        try:
            zone(match[1])
        except ValueError:
            return None
        return match[1]


def clock_date(name, result):
    """Use the actual instant observed, including offset transitions and date rollover."""
    if not isinstance(result, str) or len(result) > 300:
        return None
    try:
        stamp = datetime.fromisoformat(result.rpartition(" ISO 8601: ")[2])
        if stamp.tzinfo is None:
            return None
        local = stamp.astimezone(zone(name))
        if stamp.utcoffset() != local.utcoffset() or result != clock_result(local, name):
            return None
        return local.date().isoformat()
    except (ValueError, OverflowError):
        return None
