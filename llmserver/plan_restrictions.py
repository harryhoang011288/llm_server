"""Recognize user tool exclusions and copy requests without treating quoted content as instructions."""
import re

from .office_intent import mask_literals

_DIRECT = (r"(?:without (?:using|calling|invoking) (?:any )?tools?|"
           r"(?:do not|don['’]t|never) (?:use|call|invoke) (?:any )?tools?|"
           r"không (?:được )?(?:dùng|sử dụng|gọi) (?:bất kỳ )?công cụ(?: nào)?)")
_SHORT = r"(?:without (?:any )?tools?|no tools?(?: allowed)?)"
_BAN = rf"(?:{_DIRECT}|{_SHORT})"
# A product description such as "requires no tools for assembly" is data.
# Require a directive boundary or a response verb for the abbreviated ban.
_EXCLUDE = re.compile(
    rf"\b{_DIRECT}\b|(?<=[0-9)]) without (?:any )?tools?\b|"
    r"(?:^\s*|[.,;:!?\n]\s*|\b(?:answer|respond|reply|solve|calculate|explain)"
    rf"(?: (?:this|it|the question))? )(?:please )?{_SHORT}\b"
    r"(?=\s*(?:$|[.,;:!?]|\n)| (?:please|answer|respond|reply|solve|calculate|explain|copy|return)\b)", re.I)
_NO_MATH = re.compile(r"\b(?:(?:do not|don['’]t|never) (?:calculate|evaluate|compute)|"
                      r"without (?:calculating|evaluating)|không (?:được )?tính)(?: it)?[.!]?$", re.I)
_CODE = re.compile(
    rf"(?:{_BAN}[.,]? )?(?:(?:please )?(?:copy|repeat|return|output) (?:only )?(?:the )?"
    r"(?:part number|product code|serial number|identifier|code|id)|"
    r"(?:chỉ )?(?:sao chép|chép lại|ghi) mã(?: linh kiện| sản phẩm)?)"
    r"(?: *:)? ([\w-]{1,80})[.!]?", re.I)
_EXPRESSION = re.compile(
    r"(?:(?:please )?(?:copy|repeat|return|output) (?:the )?expression|(?:chỉ )?chép lại (?:nguyên văn )?biểu thức)"
    r" ([0-9(.][0-9 ()+*/×÷−,.-]{0,120}[0-9)])(?: exactly as written| verbatim| nguyên văn)?"
    r"(?:[.,] (?:(?:do not|don['’]t) (?:calculate|evaluate|compute)(?: it)?|không tính))?[.!]?", re.I)


def copy_target(text):
    if len(text) > 512 or "\n" in text:
        return None
    if m := _CODE.fullmatch(text):
        if any(c.isdigit() for c in m[1]) or m[1].isupper():
            return m[1]
    if m := _EXPRESSION.fullmatch(text):
        return m[1]


def exclude_tools(text):
    """The caller supplies the user instruction only, never previous tool output or file contents."""
    instruction = mask_literals(text)
    if _EXCLUDE.search(instruction):
        return True
    return bool(_NO_MATH.search(instruction) and re.search(r"\b(copy|return|repeat|chép|ghi)\b", instruction, re.I)
                or copy_target(text))
