"""Apply one explicit substitution to a quoted field or mask a specified part of an identifier."""
import re

from .accents import composed


# Keep commands separate from quoted data. Every word outside the quotation must be accounted for.
_QUOTE = re.compile(r'"([^"“”]+)"|“([^"“”]+)”')
_VERB = r"(?:(?:only|chỉ) )?(?:replace|mask|redact|hide|thay(?: thế)?|che|ẩn)"
_FIELD = r"(?P<field>[\w' -]{1,48})"
_IN = r"(?:in|trong) (?:(?:the )?(?:sentence|line|text|câu|dòng|đoạn) )?§"
_WITH = r"(?:with|bằng|thành) (?P<mark>\[[\w-]{1,24}\]|\*{1,8}|\?|dấu hỏi|dấu sao)"
_COMMANDS = (
    rf"{_VERB} {_FIELD} {_IN} {_WITH}",
    rf"{_VERB} {_FIELD} {_WITH} {_IN}",
    rf"(?:{_IN}|(?:anonymi[sz]e|redact|ẩn danh) §(?=[,.]? (?:only|chỉ) ))[,.]? {_VERB} {_FIELD} {_WITH}",
    rf"(?:ẩn|che) {_FIELD} {_IN} bằng cách thay (?P<again>[\w ]{{1,32}}) {_WITH}",
)
_RETURN = re.compile(
    r"(?:\.|(?<=§)) (?:(?:output|return|give) (?:just|only) (?:the )?(?:edited |redacted |updated )?"
    r"(?:english )?(?:sentence|text|line|result)|"
    r"(?:chỉ (?:ghi|trả về)|ghi lại) (?:nguyên )?(?:câu|dòng|văn bản|kết quả)"
    r"(?: đã sửa| sau khi ẩn tên)?(?:, không thêm giải thích)?)$", re.I)
_FIELDS = {
    "email": r"(?:entire |whole )?(?:e-?mail(?: address)?|address)|địa chỉ (?:email|thư điện tử)",
    "name": r"(?:full |guest's )?name|(?:họ và )?tên(?: người| khách| đầy đủ)?",
    "city": r"city(?: name)?|(?:tên )?thành phố",
    "unit": r"(?:apartment|unit) (?:number|code)|(?:mã|số) căn(?: hộ)?",
}
_PROPER = r"[^\W\d_]+(?: [^\W\d_]+){0,4}"
_FRAME = {
    "name": rf"(?:(?:the )?(?:guest|customer|recipient|name|khách mời|khách hàng|tên)"
            rf"(?: is | là |: )|my name is )(?P<value>{_PROPER})[.!]?",
    "city": rf"(?:(?:city|thành phố): |(?P<subject>{_PROPER}) (?:lives? in|sống ở|sống tại) )(?P<value>{_PROPER})[.!]?",
    "unit": r"(?:căn(?: hộ)?|unit|apartment) (?P<value>[a-z]{0,4}[0-9]{1,6}[a-z]?)"
            r"(?:, (?:tầng|floor) [0-9]{1,3})?[.]?",
}
_EMAIL = re.compile(r"(?<!\S)(?P<value>[a-z0-9_+%-]+(?:\.[a-z0-9_+%-]+)*@"
                    r"(?:[a-z0-9]+(?:-[a-z0-9]+)*\.)+[a-z]{2,63})(?=[.,!?]?(?: |$))", re.I | re.ASCII)


def _kind(field):
    for kind, pattern in _FIELDS.items():
        if re.fullmatch(r"(?:the )?(?:" + pattern + ")", field, re.I):
            return kind


def _replace(source, command, tail):
    kind = _kind(command["field"])
    other = command.groupdict().get("again")
    if not kind or (other and _kind(other) != kind):
        return None
    if "sau khi ẩn tên" in tail and kind != "name":
        return None
    if "english" in tail and not re.search(r"\b(?:lives? in|is|email|city:|unit|apartment) ", source, re.I):
        return None
    if kind == "email":
        # "Address" by itself could mean a street address, even if an email is also present.
        if re.fullmatch(r"(?:the )?(?:entire |whole )?address", command["field"], re.I):
            if not re.fullmatch(r"(?:(?:e-?mail|write to|contact)[: ]+)?\S+@\S+(?: [a-z]+){0,3}[.!]?", source, re.I):
                return None
        match = _EMAIL.search(source) if source.count("@") == 1 else None
    else:
        match = re.fullmatch(_FRAME[kind], source, re.I)
    if not match:
        return None
    value = match["value"]
    mark = command["mark"]
    mark = {"dấu hỏi": "?", "dấu sao": "*"}.get(mark.casefold(), mark)
    if kind in ("name", "city"):
        subject = match.groupdict().get("subject") or ""
        words = (value + " " + subject).split()
        if not all(w[0].isupper() and w.casefold() not in ("and", "or", "và", "hoặc") for w in words):
            return None
        if set(value.casefold().split()).intersection(re.findall(r"[^\W\d_]+", mark.casefold())):
            return None
    answer = source[:match.start("value")] + mark + source[match.end("value"):]
    if value.casefold() not in answer.casefold():
        return answer


_COUNT = r"(?P<count>(?a:[1-9]|1[0-2]|one|two|three|four|five|six))"
_KIND = r"(?:characters?|digits?|ký tự|chữ số)"
_CODE = r"(?P<item>voucher|code|id|ticket|card|mã(?: thẻ| vé| giảm giá)?|số thẻ) (?P<code>[a-z0-9]{2,64})"
_SYMBOL = r"(?P<symbol>\*|#|x|(?:an )?asterisk|dấu sao)"
_MASKS = (
    rf"(?:show|keep|reveal) only (?:the )?last {_COUNT} {_KIND} of (?:the )?{_CODE}\. "
    rf"(?:replace|mask) (?:each|every) (?:earlier|preceding|remaining) (?:character|digit) with {_SYMBOL}",
    rf"mask all (?:but|except) (?:the )?last {_COUNT} {_KIND} of (?:the )?{_CODE} with {_SYMBOL}",
    rf"chỉ (?:hiện|hiển thị|giữ) {_COUNT} {_KIND} cuối(?: cùng)? của {_CODE}\. "
    rf"(?:thay|che) (?:từng|mỗi) (?:ký tự|chữ số) (?:trước đó|còn lại) bằng {_SYMBOL}",
)


def _masked(text):
    suffix = (r"(?:\. (?:(?:return|output|give) (?:just|only) (?:the )?masked (?P=item)"
              r"|chỉ (?:ghi|trả về) (?P=item) đã che))?")
    for pattern in _MASKS:
        if m := re.fullmatch(pattern + suffix, text, re.I):
            code, count = m["code"], m["count"].lower()
            n = int(count) if count.isdigit() else "one two three four five six".split().index(count) + 1
            if not code.isascii() or not re.search("[0-9]", code) or n >= len(code):
                return None
            if not code.isdigit() and re.search(r"\b(?:digits?|chữ số)\b", text, re.I):
                return None
            mask = m["symbol"] if len(m["symbol"]) == 1 else "*"
            answer = mask * (len(code) - n) + code[-n:]
            if answer.casefold() != code.casefold():
                return answer


def redact(text: str) -> str | None:
    """Decline ambiguous targets, unspecified replacements and requests with additional instructions."""
    if len(text) > 512 or not text.isprintable():
        return None
    text = re.sub(r"[.!]$", "", text.strip())
    text = re.sub(r"^(?:please |hãy |for a (?:public|shared) (?:note|message|post), )", "", text, flags=re.I)
    quote = _QUOTE.search(text)
    if not quote:
        return _masked(composed(text))
    source = quote[1] or quote[2]
    request = composed(text[:quote.start()] + "§" + text[quote.end():])
    command = _RETURN.sub("", request)
    for pattern in _COMMANDS:
        if match := re.fullmatch(pattern, command, re.I):
            return _replace(source, match, request[len(command):].casefold())
