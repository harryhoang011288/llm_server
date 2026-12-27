"""Preserve a user's finite set of labels when a writer supplies the decision."""
import re

# A list inside quoted data cannot set the output format. Require a complete
# trailing instruction, or a leading classification with an explicit ending.
_ONLY = (r"(?:(?:reply|respond|answer|return|output|give) (?:with only|only(?: with)?)|"
         r"chỉ (?:ghi|trả lời|trả về)) ")
_PREFIX = (r"(?:(?:the (?:customer's )?sentiment as|(?:một )?nhãn(?: cảm xúc)?|tên nhóm xử lý)"
           r":? )?")
_LABEL = r"[\w-]{1,24}(?: [\w-]{1,24}){0,2}"
_OPTIONS = rf"({_LABEL}(?:, {_LABEL}){{0,8}},? (?:or|hoặc) {_LABEL})"
_END = re.compile(r"(?:^|[.?!,”] )" + _ONLY + _PREFIX + _OPTIONS + r"(?: theo quy định)?[.!]?$", re.I)
_LEAD = re.compile(r"(?:label|classify|route) (?:this|the) (?:text|review|message) (?:to |as )?" +
                   _OPTIONS + r"\. .+?\.? " + _ONLY + r"(?:the )?(?:label|team name|category)[.!]?", re.I)


def label_options(text):
    """Parse a single, unambiguous alternative list. Never infer a preferred option."""
    if not isinstance(text, str) or len(text) > 600 or not text.isprintable():
        return ()
    if not (m := _END.search(text) or _LEAD.fullmatch(text)):
        return ()
    labels = re.split(r",? (?:or|hoặc) |, ", m[1], flags=re.I)
    seen = set()
    for label in labels:
        # Reject prose alternatives and case-sensitive collisions.
        if (label.casefold() in seen or not re.search(r"[^\W\d_]", label)
                or re.search(r"\b(?:and|if|the|either|or|only|explain|in|as|with|it|not|json|explanation|"
                             r"và|hoặc|nếu|chỉ|bằng|theo|kèm|giải thích)\b", label, re.I)):
            return ()
        seen.add(label.casefold())
    return tuple(labels)


def clean_label(options, draft):
    """Normalize capitalization, quoting and terminal punctuation on exactly one label."""
    if not options or not isinstance(draft, str) or len(draft) > 120:
        return None
    value = draft.strip().removesuffix(".")
    for left, right in (('"', '"'), ("“", "”"), ("**", "**"), ("'", "'")):
        if value.startswith(left) and value.endswith(right):
            value = value[len(left):-len(right)]
            break
    return next((name for name in options if name.casefold() == value.casefold()), None)


# Only a finite choice or an explicit, small count can bound the entire
# writer. A word limit, a field inside JSON or a request for units cannot.
_COUNT_ONLY = re.compile(
    r"(?:^|[.?!] )(?:(?:(?:give|return|output|answer|reply) (?:only|with only|only with) (?:the |a )?"
    r"(?:number|count|integer)|number only)|chỉ (?:ghi|trả lời|trả về) (?:một )?số"
    r"(?: [^\W\d_]{1,20}(?: (?:nhóm |lớp |bạn |tôi |mình )?(?:còn|đang) (?:giữ|trống|lại))?)?)[.!]?$", re.I)


def short_limit(text, choices):
    """An upper bound on one label or count, leaving room for multilingual tokens and EOS."""
    if (len(text) > 420 or not text.isprintable() or re.search(
            r"\b(?:json|code|csv|table|essay|repeat|translate|copy|words|list|paragraphs?|explain|long|"
            r"bảng|bài viết|danh sách|mã|dịch|lặp lại|giải thích|đoạn văn)\b", text, re.I)):
        return None
    if choices:
        return max(32, max(len(value.encode()) for value in choices) + 8)
    if (_COUNT_ONLY.search(text) and not re.search(r"[+*/^%=]|\d{10}", text)
            and re.search(r"\b(?:how many|count|bao nhiêu|còn giữ|còn trống|còn lại)\b", text, re.I)):
        return 48


def compact_value(choices, text):
    if choices:
        return clean_label(choices, text)
    return text if re.fullmatch(r"[+-]?[0-9]{1,30}(?:\.[0-9]{1,12})?", text) else None


def retry_prompt(prompt, choices):
    """Retain the request, never feed a repetitive or incomplete generation back as a prefix."""
    instruction = ("Return exactly one of these labels and nothing else: " + " | ".join(choices)
                   if choices else "Return the requested count in digits only. No prose or code.")
    return [*prompt[:-1], {**prompt[-1], "content": prompt[-1]["content"] + "\n\n" + instruction}]
