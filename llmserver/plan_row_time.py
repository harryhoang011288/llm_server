"""Bind explicit calendar-day and minute-clock metrics to columns in an already selected table."""
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, localcontext

from office_tools import _dates, _numbers
from .office_comparisons import patterns


# Capture a single identifier or a backtick-quoted header, never a free-text expression.
_FIELD = r"(?:[^\W\d][\w-]{0,63}|`[\w -]{1,64}`)"
_START, _END, _VALUE, _PAUSE = (rf"(?P<{role}>{_FIELD})" for role in ("start", "end", "value", "pause"))
_FIND = r"(?:(?:find|calculate|report|compute|give|tìm|tính) (?:the )?)?"
_SUM = r"(?:sum|add|total|cộng|tính tổng)(?: up)?"
_PEAK = r"(?:peak|maximum|greatest|highest)"
_ACTIVE = r"(?:simultaneous|concurrent)"
_RECORDS = r"(?:records|rows|permits|leases|contracts|loans|orders|transactions|cases)"
_DATES = (rf"from {_START} inclusive (?:up to but excluding|to before|(?:to|until)(?= {_FIELD} exclusive)) "
          rf"{_END}(?: exclusive)?")
_DATES_VI = rf"từ (?:đầu ngày )?{_START} (?:đến|tới) (?:ngay )?trước (?:ngày )?{_END}"
_DAYS = r"(?:monday(?:-| to | through )friday days|weekdays|business days|working days)"
_DAYS_VI = r"(?:ngày từ thứ hai (?:tới|đến) thứ sáu|ngày làm việc)"
_HOLIDAYS = r"(?:ignor(?:e|ing) holidays|without (?:adjusting for|excluding) holidays)"
_LATE = rf"(?:past|after) {_START} (?:until|through) {_END}(?: inclusive)?"
_SHIFT = r"(?:shifts|runs|sessions|jobs|intervals)"
_NET = r"(?:productive|net|active|working)"
_VNET = r"(?:chạy thực|làm việc thực tế|hoạt động|thực chạy)"
_DAILY = r"(?:(?:clocks use|times are|use) minutes since midnight|(?:giờ ghi theo|tính theo) phút từ nửa đêm)"
_OPS = patterns({"lt": "earlier than|before"})
_WORDS = {word: i for words in ("one two three four five six seven eight nine ten",
                                "một hai ba bốn năm sáu bảy tám chín mười")
          for i, word in enumerate(words.split(), 1)}
_QUANTITY = rf"(?P<quantity>[1-9][0-9]{{0,3}}|{'|'.join(_WORDS)})"

# Each form must consume the whole metric. A second field, excluded date or different
# endpoint convention must never silently change the question into a supported one.
_CALENDAR = (
    ("weekdays", rf"(?:across (?:all )?{_RECORDS} )?{_SUM} (?:the )?{_DAYS} after {_START} "
                 rf"(?:through|to) {_END} inclusive {_HOLIDAYS}(?: and use iso dates)?"),
    ("weekdays", rf"{_SUM} (?:số )?{_DAYS_VI} sau {_START} đến hết {_END}"
                 r"(?: của từng (?:giấy phép|dòng|hợp đồng|hồ sơ))? bỏ qua ngày lễ(?: ngày theo chuẩn iso)?"),
    ("weekdays", rf"{_SUM} (?:the )?{_DAYS} between {_START} \(exclusive\) and {_END} \(inclusive\) {_HOLIDAYS}"),
    ("weekdays", rf"{_SUM} (?:the )?{_DAYS} from {_START} (?P<left>inclusive|exclusive) "
                 rf"to {_END} (?P<right>inclusive|exclusive) {_HOLIDAYS}"),
    ("roll", rf"(?:move|roll|shift) weekend (?:deadlines|dates|due dates) \({_END}\) to (?:the )?(?:following|next) monday "
             rf"(?:how many calendar days of extension does that grant|{_SUM} (?:the )?calendar days (?:added|of extension))"
             rf"(?: across all {_RECORDS})?"),
    ("roll", rf"nếu {_END} rơi vào cuối tuần thì (?:chuyển|dời) sang thứ hai (?:kế tiếp|tiếp theo) "
             r"(?:cộng|tính tổng) số ngày lịch được gia hạn(?: của tất cả (?:giấy phép|hồ sơ|hợp đồng))?"),
    ("late", rf"{_SUM} {_VALUE} (?:times|multiplied by) (?:the )?(?:number of )?calendar days {_LATE} "
             r"(?:with a minimum of zero per row|counting early (?:closures|payments) as zero)"),
    ("late", rf"each late (?:closure|payment) (?:locks|holds) (?:the )?{_VALUE} for (?:every|each) calendar day {_LATE} "
             rf"{_FIND}(?:combined|total) (?P=value)[ -]days with early (?:closures|payments) contributing zero"),
    ("late", rf"mỗi (?:hồ sơ|hợp đồng) đóng muộn giữ lại {_VALUE} cho từng ngày lịch trễ từ sau {_START} đến hết {_END} "
             r"cộng số tiền nhân ngày bị giữ đóng sớm tính 0"),
    ("month", rf"how much {_VALUE} belongs to {_RECORDS} closed in a different calendar month from "
              rf"(?:the one in which|when) they opened use {_END} and {_START}"),
    ("month", rf"{_SUM} {_VALUE} (?:where|when) {_START} and {_END} (?:are|fall) in different calendar months"),
    ("month", rf"{_SUM} {_VALUE}(?: của các (?:giấy phép|dòng|hồ sơ))? có tháng dương lịch của {_END} khác tháng của {_START}"),
    ("exposure", rf"{_FIND}{_PEAK} {_ACTIVE} (?:total|sum|value) of (?:active )?{_VALUE} {_DATES}"),
    ("exposure", rf"{_FIND}{_PEAK} concurrency weighted by {_VALUE} {_DATES}"),
    ("exposure", rf"{_FIND}{_PEAK} {_ACTIVE} value of active (?P<asset>\w+) (?:a|an) {_VALUE} is active {_DATES}"),
    ("exposure", rf"{_FIND}(?:mức|tổng) {_VALUE} (?:cộng gộp )?(?:đang hoạt động )?cao nhất "
                 rf"(?:tại cùng một thời điểm|đồng thời) (?:tính )?{_DATES_VI}"),
    ("exposure", rf"{_FIND}{_PEAK} (?:concurrency|{_ACTIVE} count) {_DATES}"),
)

# All intervals start on a common day for occupancy. For elapsed time each row
# has its own midnight. No dates or units are inferred from a column position.
_CLOCK = (
    ("occupancy", rf"all {_SHIFT} start on (?:one date|the same (?:date|day)) {_FIND}{_PEAK} "
                  rf"(?:number simultaneously occupying a machine|concurrency|{_ACTIVE} {_SHIFT}) "
                  rf"including (?:pauses|breaks) {_START} (?:is )?inclusive (?:and )?{_END} (?:is )?exclusive "
                  r"(?:with midnight at 1440|wrapping at 1440 minutes)"),
    ("occupancy", rf"(?:mọi|tất cả) ca bắt đầu cùng ngày {_FIND}số ca (?:chiếm máy )?đồng thời cao nhất "
                  rf"(?:kể cả|bao gồm) lúc nghỉ tính {_DATES_VI} qua nửa đêm ở phút 1440"),
    ("overnight", rf"{_DAILY} {_SUM} {_NET} minutes (?:only for|for) overnight {_SHIFT} "
                  rf"\({_END} {_OPS['lt']} {_START}\) (?:removing|minus|less|subtracting) (?:each )?{_PAUSE}"),
    ("overnight", rf"{_DAILY} (?:chỉ )?{_SUM} phút {_VNET} của ca qua đêm "
                  rf"\({_END} {_OPS['lt']} {_START}\) (?:sau khi )?trừ {_PAUSE}"),
)
_WINDOW = (
    rf"(?:(?:elapsed minutes run|use|measure|count minutes) )?(?:from )?{_START} to {_END} "
    rf"(?:on a 1440[- ]minute clock|wrap(?:ping)? at 1440(?: minutes)?|with midnight at 1440|"
    rf"wrapping at midnight \(1440 minutes\))"
    rf" (?:then )?(?:less|minus|deduct|subtract) {_PAUSE}",
    rf"(?:(?:tính|ca) )?từ {_START} (?:đến|tới) {_END} "
    rf"(?:theo đồng hồ 1440 phút|qua 1440 thì quay về 0|vòng ngày ở 1440|qua nửa đêm ở phút 1440) "
    rf"(?:rồi |sau khi )?trừ {_PAUSE}",
)
_PRODUCTIVE = (
    ("minutes", rf"{_SUM} (?:the )?{_NET} minutes"),
    ("minutes", rf"{_SUM} (?:số )?phút {_VNET}"),
    ("hourly", rf"{_FIND}(?:pooled|combined|overall) {_VALUE} per {_NET} hour round(?:ed)? down"),
    ("hourly", rf"(?:sản lượng|tính) {_VALUE} mỗi giờ {_VNET} khi gộp dữ liệu(?: là bao nhiêu)? làm tròn xuống"),
    ("weighted", rf"{_FIND}time[- ]weighted (?:average|mean) of {_VALUE} by {_NET} minutes round(?:ed)? down"),
    ("weighted", rf"{_FIND}trung bình (?:có )?trọng số của {_VALUE} theo (?:số )?phút {_VNET} làm tròn xuống"),
    ("unused", rf"(?:billing rounds|round) each {_NET} (?:run|shift|session) up to a multiple of {_QUANTITY} minutes "
               rf"(?:how many unused minutes are billed|{_SUM} (?:the )?unused billed minutes)"),
    ("unused", rf"(?:từng|mỗi) ca tính tiền theo bội số {_QUANTITY} phút làm tròn lên "
               r"cộng số phút đã tính tiền nhưng không dùng"),
    ("slow", rf"how many {_VALUE} (?:came from|belong to) {_SHIFT} taking (?:strictly )?{_OPS['gt']} "
             rf"{_QUANTITY} {_NET} minutes per (?P<item>\w+)"),
    ("slow", rf"(?:có )?bao nhiêu (?P<noun>sản phẩm|đơn vị|kiện) {_VALUE} thuộc ca mất {_OPS['gt']} "
             rf"{_QUANTITY} phút {_VNET} cho mỗi (?P=noun)"),
)


def _parse(text):
    for kind, form in (*_CALENDAR, *_CLOCK):
        if match := re.fullmatch(form, text):
            return kind, match.groupdict()
    for window in _WINDOW:
        for pattern in (" " + window + "$", "^" + window + " "):
            span = re.search(pattern, text)
            if not span:
                continue
            rest = text[:span.start()] or text[span.end():]
            for kind, action in _PRODUCTIVE:
                if match := re.fullmatch(action, rest):
                    return kind, {**span.groupdict(), **match.groupdict()}


def _date(cell):
    if isinstance(cell, str) and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", cell.strip()):
        raise ValueError("Expected an ISO calendar date")
    date = _dates.read(cell, day_first=None)
    if date is None or date.tzinfo is not None or any((date.hour, date.minute, date.second, date.microsecond)):
        raise ValueError("Expected a calendar date without a time")
    return date.date()


def _number(cell):
    # CSV data may use either decimal mark. Grouped numbers cannot be
    # disambiguated using just the rows retained by the caller.
    if isinstance(cell, str):
        if not re.fullmatch(r"[0-9]{1,15}(?:[.,][0-9]{1,2})?", cell.strip()):
            raise ValueError("Expected an unambiguous nonnegative number")
        cell = cell.replace(",", ".")
    if type(cell) not in (str, int, float, Decimal):
        raise ValueError("Missing numeric cell")
    number = _numbers.number(cell)
    if number is None or not 0 <= number < 10**15 or number.as_tuple().exponent < -6:
        raise ValueError("Invalid amount")
    return number


def _minute(cell):
    value = _number(cell)
    if value >= 1440 or value != int(value):
        raise ValueError("Expected whole minutes within a day")
    return int(value)


def _weekdays(start, end, left, right):
    # A full week always contributes five, even across year boundaries.
    count = max(0, (end - start).days + (right == "inclusive") - (left == "exclusive"))
    first = start.weekday() + (left == "exclusive")
    weeks, rest = divmod(count, 7)
    return weeks * 5 + sum((first + i) % 7 < 5 for i in range(rest))


def _evaluate(rows, kind, fields, quantity, bounds):
    if not rows or len(rows) > 100_000:
        raise ValueError("Expected a bounded nonempty selection")
    total = minutes = 0
    changes = defaultdict(int)
    for row in rows:
        value = _number(row.get(fields["value"])) if "value" in fields else 1
        if kind in ("exposure", "month", "late", "weekdays", "roll"):
            end = _date(row.get(fields["end"]))
            if kind == "roll":
                total += (7 - end.weekday()) % 7 if end.weekday() >= 5 else 0
                continue
            start = _date(row.get(fields["start"]))
            if end < start and kind != "late":
                raise ValueError("Reversed calendar interval")
            if kind == "weekdays":
                total += _weekdays(start, end, *bounds)
            elif kind == "late":
                total += value * max(0, (end - start).days)
            elif kind == "month":
                if start.month == end.month and start.year != end.year:
                    raise ValueError("Ambiguous comparison across years")
                if start.month != end.month:
                    total += value
            else:
                changes[start] += value
                changes[end] -= value
            continue
        start, end = (_minute(row.get(fields[k])) for k in ("start", "end"))
        if start == end:
            raise ValueError("Cannot distinguish zero and full-day intervals")
        span = (end - start) % 1440
        if kind == "occupancy":
            changes[start] += 1
            changes[start + span] -= 1
            continue
        duration = span - _minute(row.get(fields["pause"]))
        if duration < 0 or (not duration and kind in ("hourly", "slow") and value):
            raise ValueError("Impossible productive time")
        if kind in ("hourly", "weighted"):
            minutes += duration
            total += value if kind == "hourly" else value * duration
        elif kind == "slow":
            if not value or value != int(value):
                raise ValueError("Invalid unit count")
            if duration > quantity * value:
                total += value
        elif kind == "unused":
            total += -duration % quantity
        elif kind == "minutes" or (kind == "overnight" and end < start):
            total += duration
    if changes:
        # Apply simultaneous starts and stops together for half-open intervals.
        peak = current = 0
        for at in sorted(changes):
            current += changes[at]
            peak = max(peak, current)
        return peak
    if kind in ("hourly", "weighted"):
        if not minutes:
            raise ValueError("No productive time for a rate")
        return int((total * (60 if kind == "hourly" else 1)) // minutes)
    return total


def _key(text):
    return unicodedata.normalize("NFC", text).casefold()


def bind(text, columns):
    """Return a metric only when the request unambiguously identifies all operands."""
    if not isinstance(text, str) or not 0 < len(text) <= 600:
        return
    text = " ".join(_key(text).replace("–", "-").split())
    parsed = _parse(re.sub(r"[.,;?!](?= |$)", "", text))
    if not parsed:
        return
    kind, args = parsed
    if not columns or any(not isinstance(c, str) or not c.strip() for c in columns):
        return
    headers = {_key(c.strip()): c for c in columns}
    if len(headers) != len(columns):
        return
    fields = {}
    for role in ("start", "end", "pause", "value"):
        if role in args:
            name = args[role].strip("`")
            if name not in headers or headers[name] in fields.values():
                return
            fields[role] = headers[name]
    for role in ("asset", "item"):
        if role in args:
            singular, plural = ((args[role], args["value"]) if role == "item" else (args["value"], args[role]))
            if plural not in (singular, singular + "s"):
                return
    amount = args.get("quantity", "1")
    quantity = _WORDS[amount] if amount in _WORDS else int(amount)
    bounds = args.get("left", "exclusive"), args.get("right", "inclusive")

    def metric(rows):
        with localcontext() as ctx:
            ctx.prec = 40  # 15 integral digits + six decimals, five for rows, seven for dates.
            return _evaluate(rows, kind, fields, quantity, bounds)

    return metric
