"""How people write a comparison in English and Vietnamese. Everything that reads a condition in a request uses this list,
so that a new word works everywhere. tests/test_office_comparisons.py asks the same questions with every one of them."""
import re

_MORE, _LESS = "(?:greater|more|higher|larger|bigger)", "(?:less|fewer|lower|smaller)"
_UP, _DOWN = "(?:lớn|nhiều|cao)", "(?:nhỏ|ít|thấp)"
# The order matters: "not more than" has to come before "more than", "is not" before "is" and "<>" before "<".
WORDS = {
    "gte": rf"{_MORE} than or equal to|equal to or {_MORE} than|at or above|at least|not? {_LESS} than|not (?:under|below)|"
           rf"{_UP} hơn hoặc bằng|(?:ít nhất|tối thiểu)(?: là)?|không (?:dưới|{_DOWN} hơn)",
    "lte": rf"{_LESS} than or equal to|equal to or {_LESS} than|at or below|at most|up to|not? {_MORE} than|not (?:over|above)|does not exceed|"
           rf"{_DOWN} hơn hoặc bằng|(?:nhiều nhất|tối đa)(?: là)?|không (?:quá|vượt(?: quá)?|trên|(?:{_UP} )?hơn)",
    "ne": r"not equal to|does not equal|different from|is not|không bằng|khác(?: với)?",
    "gt": rf"{_MORE} than|over|above|exceed(?:s|ing)?|vượt(?: quá)?|(?:{_UP} )?hơn|trên",
    "lt": rf"{_LESS} than|under|below|{_DOWN} hơn|dưới",
    "eq": r"(?:exactly )?equal to|equals|is exactly|is|(?:có giá trị )?là|(?:đúng )?bằng",
    "contains": r"contains?|chứa",
}
# An "or" that belongs to a comparison doesn't join two conditions.
JOINED = re.compile(rf"\b(?:at or (?:above|below)|(?:{_MORE}|{_LESS}) than or equal to|equal to or (?:{_MORE}|{_LESS}) than|"
                    rf"(?:{_UP}|{_DOWN}) hơn hoặc bằng)\b", re.I)
SIGNS = {"gte": ">=|≥", "lte": "<=|≤", "ne": "!=|<>", "gt": ">", "lt": "<", "eq": "==?"}


def patterns(more=()):
    """{operator: what stands for it}, a sign or whole words. `more`: words that only one reader knows."""
    more = dict(more)
    return {op: rf"(?:(?<!\w)is +)?(?:{SIGNS[op] + '|' if op in SIGNS else ''}(?<!\w)(?:{'|'.join([words, *filter(None, [more.get(op)])])})(?!\w))"
            for op, words in WORDS.items()}


def groups(found):
    """One pattern for all of them, with a group for each operator."""
    return "|".join(f"(?P<{op}>{pattern})" for op, pattern in found.items())
