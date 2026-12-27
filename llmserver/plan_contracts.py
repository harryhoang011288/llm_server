"""Check explicit final-output contracts after generation, without another writer or tool call."""
import re
from dataclasses import dataclass

from .plan_choices import clean_label, label_options
from .plan_requirements import strict_json, web_intent
from .quality import plain_turn

_BAND = re.compile(r"(?<![\d.,])([1-9]\d{2,4})\s*(?:to|đến|[-–])\s*([1-9]\d{2,4}) (words?|từ)\b", re.I)
_WRITE = re.compile(r"(?:^|[.!?\n]\s*)(?:please |hãy )?(?:write|draft|prepare|compose|create|viết|soạn)\b", re.I)
_HEADINGS = re.compile(r"\b(?:use (?:these|the following) headings in order|dùng các đề mục sau theo thứ tự)"
                       r"(?:, (?:each on its own line|mỗi đề mục trên một dòng riêng))?[.:]\s*([^\n]{3,240})$", re.I)
_DIGITS = re.compile(r"\b(?:use both (?:figures|numbers) as digits|dùng đúng cả hai số liệu dưới dạng chữ số)\b", re.I)
_NUMBER = re.compile(r"[+−-]?(?:\d{1,3}(?:[, .]\d{3})+|\d+)(?:[.,]\d+)?(?:[Ee][+-]?\d+)?")
_SCALAR = re.compile(
    r"(?:^|[.!?]\s+)(?:(?:(?:give|return|reply with|output|show) )?(?:only |just )?(?:the |an? )?"
    r"(?:digits|number|integer|numeric result)(?: alone| only)|"
    r"(?:give|return|reply with|output|show) (?:only |just |a single |a bare )(?:the |an? )?"
    r"(?:number|integer|digits|count|numeric result)(?: of [\w -]{1,55})?|"
    r"only the number|chỉ ghi kết quả bằng số|chỉ (?:ghi|trả về|trả lời|trả) (?:bằng )?(?:một )?(?:con )?số(?: nguyên)?)[.!]?$", re.I)
_ARRAY = re.compile(r"(?:^|[.!?]\s+)(?:(?:give|return|output|reply with) )?"
                    r"(?:only (?:a )?json array|chỉ (?:ghi |trả về )?(?:một )?mảng json)\b", re.I)
_FINAL_NUMBER = re.compile(
    r"(?:^|[.!?]\s+)(?:(?:put|give|write|return) (?:just|only) (?:the )?"
    r"(?:number|numeric(?:al)? (?:answer|result)) on the (?:last|final) line|"
    r"dòng cuối (?:cùng )?chỉ (?:ghi|viết) kết quả bằng số)[.!]?$", re.I)
_SEARCH = re.compile(r"(?:^|[.!?]\s+)(?:search the web|check .{0,60} online|use (?:a web search|online sources)|"
                     r"look up .{0,60} on the web|(?:tìm|tra|kiểm tra|dùng tìm kiếm) .{0,60}trên (?:web|mạng))\b", re.I)
_AFTER = re.compile(r"\b(?:use (?:the )?calculator(?: tool)? after searching|"
                    r"sau khi tìm kiếm,? (?:hãy )?dùng (?:công cụ )?máy tính)\b", re.I)


@dataclass(frozen=True)
class WritingRequest:
    minimum: int
    maximum: int
    headings: tuple
    figures: tuple

    def issue(self, answer):
        count = sum(any(ch.isalnum() for ch in word) for word in answer.split())
        if not self.minimum <= count <= self.maximum:
            return f"The answer has {count} words, outside the requested {self.minimum}–{self.maximum} range."
        if self.headings:
            lines = iter(s.strip(" #*_:\t").casefold() for s in answer.splitlines())
            if not all(h.casefold() in lines for h in self.headings):
                return "The requested headings are missing or out of order."
        if self.figures and not set(self.figures).issubset(re.findall(r"\b\d+\b", answer)):
            return "A required figure is missing from the answer."


def plain_conversation(messages, question):
    """Exclude application instructions, tool transcripts and alternate user payloads."""
    if not messages or messages[-1].get("role") != "user":
        return False
    offset = int(messages[0]["role"] == "system")
    return (plain_turn(messages[:offset] + messages[-1:]) and messages[-1]["content"].strip() == question
            and all(m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
                    and not m.get("tool_calls") for m in messages[offset:-1]))


def writing_request(text):
    """Only one absolute range for the whole work, never examples or per-section limits."""
    if not text or len(text) > 6000 or "```" in text or not _WRITE.search(text):
        return None
    ranges = list(_BAND.finditer(text))
    if len(ranges) != 1:
        return None
    band = ranges[0]
    before, after = text[:band.start()], text[band.end():]
    if (int(band[1]) > int(band[2]) or re.search(r"\b(?:roughly|around|about|approximately|khoảng|tầm)\s*$", before, re.I)
            or re.match(r"\s+(?:per|each|for each|mỗi|cho mỗi)\b", after, re.I)
            or re.search(r"\b(?:each|every|mỗi) (?:paragraph|section|chapter|đoạn|mục|chương)\b", text, re.I)
            or re.search(r"\b(?:sample|example|illustration|ví dụ|mẫu sau)\s*:\s*$", before, re.I)
            or not _WRITE.search(before.rsplit("\n", 1)[-1])):
        return None
    headings = ()
    if m := _HEADINGS.search(after):
        parts = tuple(h.strip() for h in m[1].rstrip(".").split("/"))
        if 2 <= len(parts) <= 10 and all(parts):
            headings = parts
    figures = ()
    if _DIGITS.search(text):
        numbers = re.findall(r"\b\d+\b", before + " " + after)
        if len(numbers) == 2 and not re.search(r"\d[.,]\d", before + " " + after):
            figures = tuple(numbers)
    return WritingRequest(int(band[1]), int(band[2]), headings, figures)


def output_issue(question, answer, actions):
    """Check only unambiguous end instructions. Do not infer the correct decision from an option list."""
    if not question or len(question) > 6000 or "```" in question or len(answer) > 48000:
        return None
    if request := writing_request(question):
        return request.issue(answer)
    if len(question) > 1500:
        return None
    text = answer.strip()
    if _FINAL_NUMBER.search(question):
        if web_intent(question) != "excluded" and _SEARCH.search(question):
            if "web" not in actions:
                return "The requested web calculation has no supporting search results."
            if _AFTER.search(question) and "calculator" not in actions[actions.index("web")+1:]:
                return "A successful calculator call must follow the search."
        if not text or not _NUMBER.fullmatch(text.splitlines()[-1].strip()):
            return "The final line must contain only the numeric result."
    if (not re.search(r"\b(?:and|then|rồi|và) (?:explain|show|giải thích)\b", question, re.I)
            and _SCALAR.search(question) and not _NUMBER.fullmatch(text)):
        return "A single numeric answer was requested."
    if _ARRAY.search(question) and not re.search(r"\b(?:per|each|ví dụ|mỗi|example)\b", question, re.I):
        try:
            if not isinstance(strict_json(text), list):
                return "A JSON array was requested."
        except (ValueError, RecursionError):
            return "The response is not a standalone JSON array."
    if options := label_options(question):
        if not clean_label(options, text):
            return "The answer must identify one of the requested choices."
    if re.search(r"(?:^|[.?!]\s+)(?:hh:mm only|chỉ ghi hh:mm)[.!]?$", question, re.I):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", text):
            return "The answer must be a time in HH:MM format."
