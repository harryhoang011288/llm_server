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
