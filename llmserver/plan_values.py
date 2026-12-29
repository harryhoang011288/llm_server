"""Parse named numeric values and evaluate explicit ranking requests."""
from decimal import Decimal
import re


_PAIR = re.compile(r"([^\W\d_][\w-]{0,31})\s*[:=]\s*([+-]?\d{1,15}(?:\.\d{1,8})?)")
_ORDER = re.compile(
    r"(?:sort|order|rank|xếp|sắp xếp) (?:the )?(?:labels?|keys?|names?|nhãn|tên)"
    r"(?: (?:by value|theo giá trị))?,? (?:in )?"
    r"(lowest first|highest first|ascending|descending|smallest to largest|largest to smallest|tăng dần|giảm dần)"
    r"(?: order)?[.,] (?:return|output|give|chỉ ghi|chỉ trả về) (?:only )?(?:the )?"
    r"(?:comma[- ]separated (?:letters|labels|names|keys)|(?:các )?(?:chữ cái|nhãn|tên) (?:ngăn )?cách nhau bằng dấu phẩy|"
    r"(?:các )?(?:chữ cái|nhãn|tên) ngăn cách bằng dấu phẩy)")
_EXTREME = re.compile(
    r"(?:(?:return|give|output) only (?:the )?(?:label|key|name) with (?:the )?|"
    r"chỉ (?:ghi|trả về) (?:nhãn|tên) (?:có )?(?:giá trị )?)"
    r"(largest|smallest|lowest|highest|maximum|minimum|lớn nhất|nhỏ nhất)(?: value)?")


_FILTER = re.compile(
    r"(?:which labels (?:exceed|are greater than)|nhãn nào lớn hơn) ([+-]?\d{1,15}(?:\.\d{1,8})?)\? "
    r"(?:return only the (?:letters|labels) in alphabetic(?:al)? order separated by commas|"
    r"chỉ ghi các chữ cái theo thứ tự bảng chữ cái, cách nhau bằng dấu phẩy)")


def named_values(data):
    """Parse a bounded, complete series of unique scalar assignments, retaining original literals."""
    if len(data) > 1500:
        return None
    pairs = re.split(r"[,;]\s*", data)
    if not 2 <= len(pairs) <= 24:
        return None
    values = {}
    for pair in pairs:
        m = _PAIR.fullmatch(pair.strip())
        if not m or m[1].casefold() in {k.casefold() for k in values}:
            return None
        values[m[1]] = m[2]
    return values


def label_target(prompt):
    """Verify a single fully specified ranking of named scalar values. Never guess ties or units."""
    if not 6 <= len(prompt) <= 1500:
        return None
    parts = re.split(r"(?:\.\s+|\n+)", prompt.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    data, instruction = parts
    literals = named_values(data)
    if not literals:
        return None
    values = {name: Decimal(value) for name, value in literals.items()}
    if len(set(values.values())) != len(values):
        return None
    instruction = " ".join(instruction.casefold().rstrip(".?!").split())
    if threshold := _FILTER.fullmatch(instruction):
        if not all(re.fullmatch("[A-Za-z]", key) for key in values):
            return None
        selected = (key for key, value in values.items() if value > Decimal(threshold[1]))
        return ",".join(sorted(selected, key=str.casefold)) or None
    order = _ORDER.fullmatch(instruction)
    if order:
        reverse = order[1] in {"highest first", "descending", "largest to smallest", "giảm dần"}
        return ",".join(sorted(values, key=values.get, reverse=reverse))
    extreme = _EXTREME.fullmatch(instruction)
    if extreme:
        pick = min if extreme[1] in {"smallest", "lowest", "minimum", "nhỏ nhất"} else max
        return pick(values, key=values.get)
