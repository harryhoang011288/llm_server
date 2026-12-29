"""Check the shape of a short conversational reply without making the writer's decision."""
from dataclasses import dataclass
import json
import re
import unicodedata

from .plan_choices import label_options
from .plan_requirements import _fields, Requirements, strict_json


_DIRECTIVE = r"(?:(?:return|reply|respond|output|answer|give|say|show)(?: with)? )?"
_ONLY = rf"{_DIRECTIVE}(?:only(?: with)?|just(?: say)?|a single|a bare) "
_VI = r"chỉ (?:ghi|trả lời|trả về|trả|xuất) "
_NUMBER = r"[+-]?[0-9]{1,42}(?:\.[0-9]{1,18})?"
_CHOICE = r"[\w-]{1,24}(?: [\w-]{1,24}){0,2}"
_LIST = rf"{_CHOICE}(?:, {_CHOICE}){{0,8}},? (?:or|hoặc|hay) {_CHOICE}"
_META = re.compile(
    r"\b(?:without|exclude|except|excluding|uppercase|lowercase|letters?|digits?|numbers?|integers?|words?|"
    r"spaces?|punctuation|periods?|dots?|symbols?|format|explanation|initials?|one of|"
    r"chữ hoa|chữ thường|chữ số|dấu chấm|khoảng trắng|ký hiệu|không (?:có|dùng|kèm|ghi|thêm))\b", re.I)
_PREFIX = re.compile(r"(?:the (?:final )?(?:answer|result|choice|label)|my (?:choice|answer)|"
                     r"(?:câu trả lời|đáp án|kết quả|lựa chọn)(?: cuối cùng)?)(?: is| là)?[: ]+|"
                     r"(?:answer|result|choice|label): *", re.I)
_UNCERTAIN = re.compile(r"\b(?:not|never|maybe|probably|unsure|possibly|incorrect|wrong|instead|but|however|"
                        r"or|either|if|unless|guess|think|might|could|không|sai|hoặc|hay|nhưng|nếu|có thể)\b|\?", re.I)
_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.I | re.S)
_TYPES = {"string": (str,), "number": (int, float), "integer": (int,), "boolean": (bool,)}
_TYPE = r"integer|boolean|number|string|số nguyên|số|chuỗi"


def _bare(text):
    text = text.strip().removesuffix(".")
    for left, right in (('"', '"'), ("“", "”"), ("'", "'"), ("**", "**"), ("`", "`")):
        if text.startswith(left) and text.endswith(right):
            return text[len(left):-len(right)].strip()
    return text


def _choice(options, descriptions, text):
    if descriptions:
        copied = re.fullmatch(r"([a-zA-Z])[:)] +(.+)", text.removesuffix("."))
        if copied:
            key = copied[1].upper()
            if key in options and descriptions[options.index(key)] == copied[2]:
                return key
            return
    # A final declaration may repeat the same option but cannot override an
    # alternative or a qualification in the body.
    pieces = re.split(r"(?:[.!] |\n+)(?:therefore|thus|so|vì vậy|do đó),? ", text, flags=re.I)
    if len(pieces) > 2:
        return
    prefix = _PREFIX.match(pieces[-1])
    value = _bare(pieces[-1][prefix.end():] if prefix else pieces[-1])
    for label in options:
        if label.casefold() != value.casefold():
            continue
        if len(pieces) == 2:
            if not prefix or _UNCERTAIN.search(pieces[0]) or _PREFIX.search(pieces[0]):
                return
            if any(re.search(r"(?<!\w)" + re.escape(other) + r"(?!\w)", pieces[0], re.I)
                   for other in options if other != label):
                return
        return label


def _number(text, kind, question):
    # Explicitly labelled final results or a standalone display box. A bare
    # last number, an unfinished equation or a conflicting conclusion is unsafe.
    box = re.search(r"(?:(\\\[|\\\()\s*)?\\boxed\{(" + _NUMBER + r")\}(?:\s*(\\\]|\\\)))?\.?$", text)
    final = re.search(r"(?:^|[.!]\s+|\n)(?:(?:therefore|thus|so|vì vậy|do đó),? )?"
                      r"(?:(?:the |your )?(?:final )?(?:answer|result|score|total)|"
                      r"(?:đáp án|kết quả|tổng điểm)(?: cuối cùng)?)(?: is | là |: *)([^\n]+)$", text, re.I)
    if box:
        if {r"\[": r"\]", r"\(": r"\)"}.get(box[1]) != box[3]:
            return
        if box.start():
            before = text[:box.start()]
            lead = re.search(r"(?:^|[.!]\s+|\n)(?:(?:therefore|thus|so),? )?(?:the )?(?:final )?"
                             r"(?:answer|result|total(?: number of [^\W\d_][^\d.!?\n]{0,55})?)(?: is |: *)$", before, re.I)
            if not lead and not before.endswith("\n"):
                return
            before = before[:lead.start()] if lead else before
            numbers = re.findall(_NUMBER, before)
            if (_UNCERTAIN.search(before) or re.search(r"\\boxed|\b(?:answer|result|đáp án|kết quả)\b", before, re.I)
                    or numbers and box[2] != numbers[-1]):
                return
        text = box[2]
    elif final:
        before = text[:final.start()]
        if _UNCERTAIN.search(before) or re.search(r"\d|\b(?:answer|result|đáp án|kết quả)\b", before, re.I):
            return
        text = final[1]
    value = _bare(text)
    match = re.fullmatch(rf"({_NUMBER})(?: ([^\W\d_]{{1,24}}))?", value)
    if not match:
        return
    if match[2]:
        unit = match[2]
        if (unit.casefold() in {"or", "not", "maybe", "hay", "hoặc", "không"} or
                not re.search(r"\b(?:how many|number of|bao nhiêu|mấy|tổng số) " +
                              re.escape(unit) + r"\b", question, re.I)):
            return
    if kind == "digits" and not match[1].isdigit() or kind == "integer" and "." in match[1]:
        return
    return match[1]


def _scalar(text, kind, question):
    # Only strip a preamble that repeats the requested field.
    if intro := re.fullmatch(r"(?:sure, )?here(?: is|'s) (the name [^:]{1,110}): (.+)", text, re.I):
        def key(phrase):
            return re.sub(r"\b(?:an?|the) +", "", phrase.casefold())
        if not key(question).endswith(key(intro[1])):
            return
        text = intro[2]
    prefix = _PREFIX.match(text)
    value = _bare(text[prefix.end():] if prefix else text)
    if kind == "time":
        return value if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) else None
    if not re.fullmatch(r"[^\W\d_][\w'’-]{0,35}(?: [^\W\d_][\w'’-]{0,35}){0,4}", value):
        return
    if kind == "name":
        if (_UNCERTAIN.search(value) or re.search(r"\b(?:and|và|no|none|unknown)\b", value, re.I)
                or len(value.split()) > 1 and not all(w[0].isupper() or w in {"van", "de", "of"} for w in value.split())):
            return
        return value
    if " " not in value:
        return value.upper() if kind == "upper" else value.lower() if kind == "lower" else value


@dataclass(frozen=True)
class ReplyFormat:
    kind: str
    options: tuple = ()
    descriptions: tuple = ()
    question: str = ""
    subtype: str = ""
    fields: tuple = ()
    item_type: str = ""

    def render(self, draft):
        if not isinstance(draft, str) or len(draft) > 8192 or not (text := draft.strip()):
            return
        if self.kind == "json":
            if fence := _FENCE.fullmatch(text):
                text = fence[1].strip()
            try:
                value = strict_json(text)
                # strict_json rejects duplicate fields and non-standard constants.
                # Overflowing exponent literals can also decode as infinity.
                json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
            except (ValueError, RecursionError, OverflowError):
                return
            if self.subtype == "array":
                if not isinstance(value, list) or (self.item_type and any(
                        type(v) not in _TYPES[self.item_type] for v in value)):
                    return
            if self.subtype == "object":
                if not isinstance(value, dict) or Requirements(fields=self.fields, exact=True).json_issues(text):
                    return
            return text
        text = unicodedata.normalize("NFC", text)
        if self.kind == "choice":
            return _choice(self.options, self.descriptions, text)
        if self.kind == "number":
            return _number(text, self.subtype, self.question)
        return _scalar(text, self.subtype, self.question)


def _json(tail):
    if not re.search(r"\b(?:only|just|chỉ)\b", tail, re.I):
        return
    if not re.match(rf"(?:{_VI}|{_ONLY}|(?:return|give|output|reply|respond|json) )", tail, re.I):
        return
    if re.search(r"\b(?:explain|markdown|also|giải thích|kèm)\b", tail, re.I):
        return
    if re.search(r"\b(?:json array|mảng json)\b", tail, re.I):
        if re.search(r"\b(?:keys?|fields?|khóa|trường|objects?|or|hoặc)\b", tail, re.I):
            return
        kinds = [tag for tag, pattern in (("integer", "integers?|số nguyên"), ("boolean", "booleans?"),
                                          ("number", r"numbers?|số(?! nguyên)"),
                                          ("string", "strings?|names?|words?|tên|chuỗi"))
                 if re.search(rf"\b(?:{pattern})\b", tail, re.I)]
        if len(kinds) <= 1:
            return ReplyFormat("json", subtype="array", item_type=kinds[0] if kinds else "")
        return
    keys = (re.search(r"\b(?:keys?|fields?|khóa|trường)[: ]+(.+)", tail, re.I)
            or re.search(r"\bjson object with (.+)", tail, re.I))
    if keys:
        spec = keys[1].removesuffix(" only")
        shared = "number" if re.search(r"\b(?:numbers? of|số \w+ mỗi)\b", tail, re.I) else ""
        if suffix := re.search(rf"(?: (?:as|là) |, (?:both |all ))({_TYPE})s?(?: for [\w ]+)?$", spec, re.I):
            shared = suffix[1].casefold()
            spec = spec[:suffix.start()]
        elif suffix := re.search(r", (?:giá trị )?true (?:if|nếu) .+, false (?:otherwise|nếu .+)$", spec, re.I):
            spec = spec[:suffix.start()]
            shared = "boolean"
        elif suffix := re.search(r", giá trị là (số nguyên|số|chuỗi)(?: [\w ]+)?$", spec, re.I):
            shared = suffix[1].casefold()
            spec = spec[:suffix.start()]
        spec = re.sub(rf": *({_TYPE})(?=,| and | và |$)", r" (\1)", spec, flags=re.I)
        fields = _fields(spec)
        if not fields:
            return
        if shared:
            if any(t for _, t in fields):
                return
            shared = {"số": "number", "số nguyên": "integer", "chuỗi": "string"}.get(shared, shared)
            fields = tuple((name, shared) for name, _ in fields)
        return ReplyFormat("json", subtype="object", fields=fields)
    if re.fullmatch(rf"(?:{_VI}|{_DIRECTIVE}(?:only |just )?)(?:an? )?(?:valid )?json( object)?(?: only)?", tail, re.I):
        return ReplyFormat("json", subtype="object" if "object" in tail.lower() else "")


def _labels(text, tail):
    # A disjunction of formatting rules ("without punctuation or spaces")
    # cannot name a finite set of answers.
    if _META.search(tail) and not re.fullmatch("uppercase label only", tail, re.I):
        return ()
    if direct := label_options(text):
        return direct
    if match := re.fullmatch(rf"(?:{_ONLY}|{_VI})(?:(?:the|trạng thái) [\w ]{{1,30}}, )?({_LIST})", tail, re.I):
        labels = match[1]
    elif match := re.fullmatch(rf"{_DIRECTIVE}({_LIST}) only", tail, re.I):
        labels = match[1]
        if not match.start(1):
            parts = re.split(r",? (?:or|hay|hoặc) |, ", labels, flags=re.I)
            if not (all(part.isupper() for part in parts) or
                    text[:text.rfind(tail)].strip().endswith("?") and all(" " not in part for part in parts)):
                return ()
    elif re.fullmatch("field name only|uppercase label only", tail, re.I):
        stem = text[:text.rfind(tail)].strip().removesuffix("?")
        start = r", " if tail.lower().startswith("field") else " "
        if not (match := re.search(start + r"([\w-]+(?:, [\w-]+){0,6} or [\w-]+)$", stem, re.I)):
            return ()
        labels = match[1].upper() if tail.lower().startswith("uppercase") else match[1]
    else:
        return ()
    options = tuple(re.split(r",? (?:or|hay|hoặc) |, ", labels, flags=re.I))
    if (len(set(v.casefold() for v in options)) != len(options)
            or re.search(r"\b(?:the|one|or else|and|if|with|explain|only|then|name|answer|in|using|"
                         r"và|nếu|chỉ|theo|kèm|giải thích|cho|tên)\b", labels, re.I)):
        return ()
    return options


def reply_format(question):
    """Recognize a complete, trailing output instruction. Quoted data cannot set the format."""
    if not isinstance(question, str) or len(question) > 1200 or "```" in question:
        return
    text = " ".join(unicodedata.normalize("NFC", question).split())
    if not text or re.search(r"\b(?:explain|show your work|give reasons|giải thích|trình bày)\b", text, re.I):
        return
    tail = re.split(r"[.!?] +", text.rstrip(".!"))[-1]
    if re.search(r"\bjson\b", tail, re.I):
        return _json(tail)
    if re.fullmatch(r"(?:letter only|chỉ ghi chữ cái)", tail, re.I):
        entries = re.findall(r"(?:^|[.?!] )([A-Z])[:)] ([^.!?]{1,140})(?=\. )", text)
        markers = re.findall(r"(?:^| )([A-Za-z])[:)] ", text)
        if (markers == [k for k, _ in entries] and 2 <= len(entries) <= 10 and len(set(markers)) == len(entries)
                and len(set(v for _, v in entries)) == len(entries)):
            return ReplyFormat("choice", tuple(k for k, _ in entries), tuple(v for _, v in entries))
        return
    if options := _labels(text, tail):
        return ReplyFormat("choice", options)
    if re.search(r"\b(?:or|hoặc|hay|and|và|without|except|không kèm)\b", tail, re.I):
        return
    if re.fullmatch(rf"(?:{_DIRECTIVE}(?:an? |the )?(?:number|count|integer|digits) only|"
                    rf"{_ONLY}(?:the |an? |my )?(?:number|count|digits|integer|score)(?: of [\w -]{{1,45}})?|"
                    rf"{_VI}(?:(?:một |tổng )?số(?: nguyên)?|kết quả bằng số|tổng điểm))", tail, re.I):
        form = "integer" if re.search(r"\b(?:integer|số nguyên)\b", tail, re.I) else (
            "digits" if "digits" in tail.lower() else "number")
        return ReplyFormat("number", question=text, subtype=form)
    if re.fullmatch(rf"(?:{_DIRECTIVE}hh:mm only|{_VI}hh:mm)", tail, re.I):
        return ReplyFormat("scalar", subtype="time")
    if not re.search(r"\b(?:ngày|theo mẫu|weekday|day name)\b", tail, re.I) and re.fullmatch(
                    rf"(?:name only|{_ONLY}(?:the )?(?:[\w'-]{{1,16}} ){{0,3}}name(?: (?:of|for) [\w' -]{{1,90}})?|"
                    rf"{_VI}tên(?: [\w -]{{1,90}})?)", tail, re.I):
        return ReplyFormat("scalar", subtype="name", question=tail)
    if re.fullmatch(r"(?:one |(?:lowercase|uppercase) )?(?:word|noun) only|one (?:lowercase|uppercase) word|"
                    r"chỉ ghi một từ(?: chữ (?:thường|hoa))?", tail, re.I):
        case = "lower" if re.search(r"lowercase|thường", tail, re.I) else (
            "upper" if re.search(r"uppercase|hoa", tail, re.I) else "")
        return ReplyFormat("scalar", subtype=case)
