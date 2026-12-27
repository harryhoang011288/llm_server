"""Read explicit revisions of short user-supplied records without treating assistant text as a source."""
import json
import re


# Keep unrelated fields separate, even when their values look alike (billing vs delivery).
_FIELDS = {
    "venue": ("meeting place", "địa điểm"),
    "pickup": ("pickup location", "pickup point", "điểm đón"),
    "city": ("delivery city", "shipping city", "destination", "thành phố", "nơi giao"),
    "billing": ("billing city",),
    "code": ("mã",),
    "room": ("phòng",),
    "status": ("trạng thái",),
    "size": ("kích cỡ",),
    "color": ("colour", "màu"),
    "drink": ("đồ uống",),
    "time": ("start time", "giờ", "giờ bắt đầu"),
    "booker": ("người đặt",),
    "passenger": ("người đi", "hành khách"),
    "owner": ("người phụ trách",),
}
_KEY = {alias: field for field, words in _FIELDS.items() for alias in (field, *words)}
_FIELD = "(?:" + "|".join(sorted(_KEY, key=len, reverse=True)) + ")"
_VALUE = r"[\w-]{1,32}(?: [\w-]{1,32}){0,3}"
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_ONLY = r"(?:(?:(?:give|return|output|reply with) (?:only|just)|reply only with) (?:the )?|chỉ (?:trả lời|trả về|ghi) )"
_CURRENT = r"(?:(?:current|new|corrected|updated|latest|final) )?"
_SCALAR = re.compile(_ONLY + _CURRENT + rf"({_FIELD})(?: mới(?: nhất)?| hiện tại| đã sửa)?", re.I)
_BOTH = re.compile(
    r"(?:(?:return|give|output) (?:only json|json only) with (?:keys )?|chỉ (?:ghi|trả về) json (?:với |gồm )(?:hai khóa )?)"
    r"(\w{1,24}) (?:and|và) (\w{1,24})(?: (as lowercase strings|theo thông tin mới nhất)"
    r"|, using the original capitalization for (\w+))?", re.I)
_LATEST = re.compile(
    r"(?:(?:use|choose|take) the (?:latest|newest|most recent) (?:time|timestamp|update)"
    r"(?:, (?:regardless of|ignoring) (?:message|input) order)?|(?:dùng|chọn|lấy) (?:mốc )?thời gian mới nhất)"
    r"[.:] (?:(?:today|hôm nay) )?(.+)", re.I)
_ENTRY = re.compile(
    rf"(?:(?:at|lúc) )?({_TIME})[:,]? (?:(?:the )?({_FIELD})(?::| was| is| là) )?({_VALUE})", re.I)
_AMBIGUOUS = re.compile(r"\b(?:and|or|except|if|maybe|not|instead|it|here|there|today|tomorrow|yesterday|"
                        r"then|also|now|unless|above|same|previous|earlier|later|before|after|"
                        r"và|hoặc|trừ|nếu|không|đó|này|hôm nay|hôm qua|ngày mai)\b", re.I)


def _safe(value):
    return (re.fullmatch(_VALUE, value) and not _AMBIGUOUS.search(value)
            and (" " not in value or all(word[0].isupper() or word.isdigit() for word in value.split())))


def _newest(entries, field):
    # No mixed subjects, cross-day arithmetic or tie-breaking by a message's position.
    values = {}
    for entry in re.split(r"[,;] (?:(?:and|và) )?", entries, flags=re.I):
        m = _ENTRY.fullmatch(entry)
        if not m or m[1] in values or not _safe(m[3]):
            return None
        if not field or (not m[2] and not values) or (m[2] and _KEY.get(m[2].casefold()) != field):
            return None
        if not m[2] and _KEY.get(m[3].split()[0].casefold(), field) != field:
            return None
        values[m[1]] = m[3]
    if len(values) >= 2:
        return values[max(values)]


_SET = re.compile(
    rf"(?:(?:the |my )?({_FIELD})(?: của tôi)?(?: is| was| là|:| =)|"
    rf"(?:switch|change|update|set|đổi|sửa) (?:the )?({_FIELD}) (?:to|thành|sang)) ({_VALUE}|{_TIME})", re.I)
_LOCATIONS = {
    "city": rf"(?:(?:first|initially|lúc đầu|ban đầu) )?(?:route to|deliver to|ship to|giao (?:tới|đến)) ({_VALUE})",
    "pickup": rf"(?:please )?use ({_VALUE}) for pickup",
    "venue": rf"(?:(?:we're|we are) meeting at|the meeting (?:has )?moved to) ({_VALUE})",
}
_CORRECTION = re.compile(r"^(?:correction|actually|đính chính|sửa lại)[,:]? ", re.I)


def _assignment(text):
    if m := _SET.fullmatch(text):
        if field := _KEY.get((m[1] or m[2]).casefold()):
            return {field: m[3]}
    for field, grammar in _LOCATIONS.items():
        if m := re.fullmatch(grammar, text, re.I):
            return {field: m[1]}
    if m := re.fullmatch(rf"({_VALUE}) đặt vé cho chính mình", text, re.I):
        return {"booker": m[1], "passenger": m[1]}
    if m := re.fullmatch(r"(?:my order is|i ordered) (?:a|an) ([^\W\d_]+) [\w-]+ in (?:size )?([xsml]{1,4})", text, re.I):
        return {"color": m[1], "size": m[2]}
    if m := re.fullmatch(rf"(?:(?:the )?(?:meeting|appointment) starts at|(?:cuộc hẹn|cuộc họp) bắt đầu lúc) ({_TIME})",
                         text, re.I):
        return {"time": m[1]}


def _apply(line, slots):
    """Keep versions per field so a reversal can restore just that field's previous value."""
    keep = re.search(rf" (?:but|and) keep (?:the )?({_FIELD})$", line, re.I)
    if keep:
        line = line[:keep.start()]
    correction = _CORRECTION.match(line)
    if correction:
        line = line[correction.end():]
    distinct = re.search(r", không phải người đặt$", line, re.I)
    change = _assignment(line[:distinct.start()] if distinct else line)
    if not change or correction and not change.keys() <= slots.keys():
        return False
    if keep:
        fixed = _KEY.get(keep[1].casefold())
        if fixed not in slots or fixed in change:
            return False
    if distinct and ("booker" not in slots or set(change) != {"passenger"}
                     or change["passenger"].casefold() == slots["booker"][-1].casefold()):
        return False
    for name, value in change.items():
        if not (re.fullmatch(_TIME, value) if name == "time" else _safe(value)):
            return False
        slots.setdefault(name, []).append(value)
    return True


def _apply_turn(instruction, slots):
    if m := re.fullmatch(rf"only ({_FIELD})\. change it to ({_VALUE})", instruction, re.I):
        if _KEY.get(m[1].casefold()) not in slots:
            return False
        instruction = f"Change {m[1]} to {m[2]}"
    return all(_apply(clause, slots) for clause in re.split(r"\. |, (?:and|và) ", instruction, flags=re.I))


def _shift(body, when):
    # A direction stated only as "move forward" or "lùi" can have either interpretation.
    later = re.fullmatch(r"(?:(?:không|đúng), )?(?:(?:mình|tôi) muốn )?lùi giờ bắt đầu ([1-9][0-9]{0,2}) phút, "
                         r"(?:tức|nghĩa) là (?:bắt đầu )?(?:muộn|trễ) hơn", body, re.I)
    move = re.fullmatch(r"(?:move|shift) (?:the )?start(?: time)? (?:by )?([1-9][0-9]{0,2}) minutes? (earlier|later)",
                        body, re.I)
    if later or move:
        hour, minute = map(int, when.split(":"))
        delta = int((later or move)[1])
        if move and move[2].casefold() == "earlier":
            delta = -delta
        h, m = divmod(hour * 60 + minute + delta, 60)
        if 0 <= h < 24:
            return f"{h:02}:{m:02}"


def _project(slots, output):
    if match := _SCALAR.fullmatch(output):
        key = _KEY.get(match[1].casefold())
        if key in slots:
            if len(slots[key]) < 2 and re.search(r"\b(?:new|updated|corrected|mới|đã sửa)\b", output, re.I):
                return None
            return slots[key][-1]
    if pair := _BOTH.fullmatch(output):
        keys = [pair[1], pair[2]]
        names = [_KEY.get(k.casefold()) for k in keys]
        if len(set(names)) != 2 or not set(names) <= slots.keys():
            return None
        if pair[4] and (pair[4] not in keys or len(slots[_KEY[pair[4].casefold()]]) != 1):
            return None
        lower = (pair[3] or "").casefold() == "as lowercase strings"
        result = {k: slots[name][-1] for k, name in zip(keys, names)}
        return json.dumps({k: v.lower() if lower else v for k, v in result.items()}, ensure_ascii=False)


def _clarified(first, question, body, output, allow_json):
    """The assistant may ask for a missing field, but its answer never supplies the value."""
    if re.fullmatch(r"(?:which|what) city are you (?:starting|leaving) from\?|where are you starting from\?", question, re.I):
        route = re.fullmatch(rf"(?:(?:i need|show me) (?:a |the )?)?route to ({_VALUE})", first, re.I)
        start = re.fullmatch(rf"from ({_VALUE})", body, re.I)
        form = re.fullmatch(_ONLY + r"route (?:in the form|as) origin (->|→) destination", output, re.I)
        if route and start and form and _safe(route[1]) and _safe(start[1]):
            return f"{start[1]} {form[1]} {route[1]}"
    if not allow_json:
        return None
    if re.fullmatch(r"(?:which|what) size(?: would you like| do you want)?\?", question, re.I):
        drink = re.fullmatch(r"(?:i'd like|i would like|i want) (?:a|an) ([\w-]+)", first, re.I)
        size = re.fullmatch(r"(small|medium|large|extra large)(?:,? please)?", body, re.I)
        if drink and size and drink[1].casefold() in (
                "coffee", "tea", "espresso", "latte", "mocha", "cappuccino", "juice", "lemonade", "smoothie", "soda"):
            return _project({"drink": [drink[1]], "size": [size[1]]}, output)
    if re.fullmatch(r"(?:bạn đặt bàn cho |bàn cho )?(?:mấy|bao nhiêu) người\?", question, re.I):
        reservation = re.fullmatch(rf"(?:(?:tôi|mình) (?:muốn |đang soạn lời )?)?đặt bàn lúc ({_TIME})", first, re.I)
        guests = re.fullmatch(r"([1-9][0-9]?|\w+) (?:người|khách)(?: nhé)?", body, re.I)
        typed = re.fullmatch(r"chỉ (?:ghi|trả về) json với time dạng hh:mm và guests là số nguyên", output, re.I)
        if reservation and guests and typed:
            words = "một hai ba bốn năm sáu bảy tám chín mười".split()
            n = guests[1].casefold()
            if n in words:
                n = str(words.index(n) + 1)
            if re.fullmatch(r"[1-9][0-9]?", n):
                return json.dumps({"time": reservation[1], "guests": int(n)})


def updated_value(text: str, prior: list[dict], allow_json: bool) -> str | None:
    """Resolve exact output requests over a bounded history. Every user clause must parse in full."""
    if not isinstance(text, str) or not text.isprintable() or len(text) > 512 or len(prior) > 8 or len(prior) % 2:
        return None
    instructions = []
    for i, message in enumerate(prior):
        value = message.get("content")
        if (message.get("role") != ("assistant" if i % 2 else "user") or not isinstance(value, str)
                or not 0 < len(value) <= 320 or not value.isprintable() or message.get("tool_calls")):
            return None
        if i % 2 == 0:
            instructions.append(value.strip().removesuffix("."))
    body, _, output = text.strip().removesuffix(".").rpartition(". ")
    scalar = _SCALAR.fullmatch(output)
    if not prior and scalar and (stamped := _LATEST.fullmatch(body)):
        return _newest(stamped[1], _KEY.get(scalar[1].casefold()))
    if len(instructions) == 1 and body:
        if answer := _clarified(instructions[0], prior[-1]["content"].strip(), body, output, allow_json):
            return answer
    if not (scalar or allow_json and _BOTH.fullmatch(output) or prior):
        return None
    slots = {}
    if not all(_apply_turn(instruction, slots) for instruction in instructions):
        return None
    if m := re.fullmatch(rf"what was the original ({_FIELD})(?: before the move| before the change)?\? "
                         rf"(?:reply with|give|return) the \1(?: name)? only", output, re.I):
        name = _KEY.get(m[1].casefold())
        if not body and len(slots.get(name, [])) >= 2:
            return slots[name][0]
        return None
    if not body and "city" in slots and re.fullmatch(
            r"(?:which|what) city should receive the (?:shipment|package)\? (?:give|return) the city only", output, re.I):
        return slots["city"][-1]
    if undo := re.fullmatch(rf"(?:undo|revert) (?:my |the )?last change to (?:the )?({_FIELD})", body, re.I):
        name = _KEY.get(undo[1].casefold())
        if len(slots.get(name, [])) < 2:
            return None
        requested = r"(?:pickup location|location|pickup)" if name == "pickup" else re.escape(undo[1])
        if re.fullmatch(_ONLY + r"(?:restored |previous )?" + requested, output, re.I):
            return slots[name][-2]
        return None
    if "time" in slots and re.fullmatch(
            _ONLY + r"(?:giờ mới theo mẫu|new (?:start )?time as) hh:mm", output, re.I):
        return _shift(body, slots["time"][-1])
    if body and not _apply_turn(body, slots):
        return None
    if not prior and not any(len(values) > 1 for values in slots.values()):
        return None
    if scalar or allow_json:
        return _project(slots, output)
