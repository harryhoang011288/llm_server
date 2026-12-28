"""Render only values determined by an entire short instruction, never fragments of an open-ended task."""
import json
import re
import unicodedata

from .plan_checks import corrected_id
from .plan_values import named_values

_ONLY = r"(?:return|give|show|output|extract|copy) only (?:the )?|chỉ (?:ghi|trả lời|trả về|sao chép) (?:bằng )?"
_COUNT = r"[0-9]{1,12}"
_TOKEN = r"[\w-]{1,64}"
_LOCATION = r"[^\W\d_][\w'-]{0,25}(?: [\w'-]{1,25}){0,5}"
_NUMBER = re.compile(r"number|result(?: in digits)?|digits|total|số|kết quả(?: bằng số)?", re.I)


def quantity(data, field):
    """Evaluate a single subtraction or an exact product of counts with matching nouns."""
    if _NUMBER.fullmatch(field):
        if m := re.fullmatch(rf"subtract (-?{_COUNT}) from (-?{_COUNT})", data, re.I):
            return str(int(m[2]) - int(m[1]))
        if m := re.fullmatch(rf"(?:lấy )?(-?{_COUNT}) trừ (-?{_COUNT})", data, re.I):
            return str(int(m[1]) - int(m[2]))
    if m := re.fullmatch(rf"({_COUNT}) \w{{1,24}} (?:hold|contain|have) ({_COUNT}) (\w{{1,24}}) each", data, re.I):
        if field.casefold() in ("total", "total number", "total number of " + m[3].casefold(), "total " + m[3].casefold()):
            return str(int(m[1]) * int(m[2]))
    if m := re.fullmatch(rf"(?:có )?({_COUNT}) (\w{{1,24}}), mỗi \2 (?:có|chứa) ({_COUNT}) (\w{{1,24}})", data, re.I):
        if field.casefold() in ("tổng số", "tổng số " + m[4].casefold()):
            return str(int(m[1]) * int(m[3]))


def extract(data, field):
    """Copy a named scalar or an explicit attribute of one record. Preserve the original spelling."""
    if pairs := named_values(data):
        name = re.sub(r"^(?:value of |giá trị (?:của )?)", "", field, flags=re.I)
        if name in pairs:
            return pairs[name]
    shipment = re.fullmatch(
        rf"(?:record|bản ghi|send|gửi) ({_TOKEN}) (?:was sent to|to|được gửi đến|đến) ({_LOCATION})", data, re.I)
    if shipment:
        if re.fullmatch(r"identifier|id|record id|mã bản ghi", field, re.I):
            return shipment[1]
        if re.fullmatch(r"destination(?:, including accents)?|địa điểm nhận(?:, giữ nguyên dấu)?", field, re.I):
            if (all(word[0].isupper() for word in shipment[2].split())
                    and not re.search(r"\b(?:and|or|then|if|và|hoặc|rồi|nếu|sau đó)\b", shipment[2], re.I)):
                return shipment[2]
    return quantity(data, field)


def literal_json(text):
    """Keep quoted identifiers as strings and count literals as integers, including zero."""
    if m := re.fullmatch(
            r'(?:return only json|return json only) with key ([\w-]{1,40}) \(string\) for (?:the )?'
            r'(?:id|identifier|code) "([\w-]{1,64})"[.!]?', text, re.I):
        return json.dumps({m[1]: m[2]}, ensure_ascii=False)
    if m := re.fullmatch(
            rf"(zero|{_COUNT}) (?:items|units|records) remain\. return json only with key "
            r"(count|qty|quantity|remaining) \(integer\)[.!]?", text, re.I):
        return json.dumps({m[2]: 0 if m[1].casefold() == "zero" else int(m[1])})
    if m := re.fullmatch(
            r"(?:return|give|output) only (?:a )?json array (?:with|of) (?:the )?strings "
            r"([\w-]{1,64}(?:, [\w-]{1,64}){0,10},? and [\w-]{1,64})(?:, in that order)?[.!]?", text, re.I):
        return json.dumps(re.split(r",? and |, ", m[1], flags=re.I), ensure_ascii=False)


def _transform(text):
    """One exact orthographic edit of quoted data. Never run instructions inside the value."""
    if m := re.fullmatch(
            r'(?:create|make|give) initials (?:for|from) “([^\W\d_]+(?: [^\W\d_]+){1,12})” '
            r'(?:from|using) the first letter of each word\. (?:only uppercase letters|uppercase only),? '
            r'(?:without|no) (?:dots|periods) or spaces[.!]?', text, re.I):
        letters = [word[0].upper() for word in m[1].split()]
        if all(len(letter) == 1 and letter.isupper() for letter in letters):
            return "".join(letters)
    if m := re.fullmatch(
            r'(?:bỏ|loại bỏ) dấu tiếng việt (?:trong|cho) “([^“”]{1,260})”, đổi đ thành d và '
            r'giữ (?:nguyên )?cách viết hoa(?: ban đầu)?\. chỉ (?:ghi|trả về) kết quả[.!]?', text, re.I):
        raw = unicodedata.normalize("NFD", m[1].translate(str.maketrans("đĐ", "dD")))
        value = "".join(c for c in raw if not unicodedata.combining(c))
        if value.isascii() and value.isprintable() and value.strip():
            return value
    if m := re.fullmatch(
            r'replace (both|all) (?:vertical bars|pipes) in “([^“”]{1,240})” with line breaks\. '
            r'(?:give|return) only the (?:([1-9][0-9]?|three) )?lines(?:, preserving spelling)?[.!]?', text, re.I):
        parts = m[2].split("|")
        count = 3 if (m[3] or "").casefold() == "three" else int(m[3] or len(parts))
        if (1 < len(parts) == count and (m[1].lower() != "both" or count == 3)
                and all(v.strip() == v and v and v.isprintable() for v in parts)):
            return "\n".join(parts)


def exact_output(text, allow_json):
    """Abstain if the input has an additional operation, qualifier or conflicting value."""
    if len(text) > 512 or "\n" in text:
        return None
    if code := corrected_id(text) or _transform(text):
        return code
    if m := re.fullmatch(
            r"(?:record|order|item) [\w-]{1,64} has no (?:recorded )?(?:[a-z]{1,32} ){0,2}([a-z]{1,32})\. "
            r"return (?:just|only) (?:its |the )?\1 or (UNKNOWN|N/A|NULL)[.!]?", text, re.I):
        return m[2]
    if allow_json and "json" in text.casefold():
        return literal_json(text)
    match = re.fullmatch(r"(.{1,360})\. (?:" + _ONLY + r")([^.!?]{1,100})[.!]?", text, re.I)
    if match:
        return extract(match[1], match[2])


def numbered_bullets(text, count):
    """Convert an exact, consecutive numbered list without dropping explanatory text."""
    lines = text.strip().splitlines()
    matches = [re.fullmatch(r"([1-9]\d?)[.)]\s+(\S.*)", line.strip()) for line in lines]
    items = [m for m in matches if m]
    if len(items) != count or [int(m[1]) for m in items] != list(range(1, count + 1)):
        return None
    if any(line.strip() and not m and not (i == 0 and line.endswith(":"))
           for i, (line, m) in enumerate(zip(lines, matches))):
        return None
    return "\n".join("- " + m[2] if m else line for line, m in zip(lines, matches))
