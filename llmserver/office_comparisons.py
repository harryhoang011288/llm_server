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


# Rows to leave out: "filter out the rows where", "everything except", "lọc bỏ các dòng có", "trừ". Several of these words
# mean something else elsewhere ("Loại" is also a column), so they count only in front of rows or behind them.
_ROW = r"(?:rows?|records?|orders?|entries|lines?|items?|transactions?|sales|trips?|products?|customers?)"
_ROW_VI = r"(?:dòng|hàng|đơn hàng|đơn|bản ghi|giao dịch|sản phẩm|khách hàng|chuyến)"
_ANY, _ANY_VI = r"(?:(?:all|any|every|the|those|these|of) ){0,3}", r"(?:(?:hết|đi|ra|tất cả|mọi|các|những) ){0,3}"
_DROP = r"(?:filter|leave|take|weed|strip|cut|throw|clean) out|exclude|eliminate|remove|delete|drop|skip|omit|discard|ignore|get rid of|(?:take|throw) away"
_DROP_VI = (r"(?:lọc và )?(?:(?:lọc|loại|gạt|xo[áa]|xóa) bỏ|loại trừ|loại|bỏ (?:qua|đi|ra)|bỏ|xóa|xoá)|ngoại trừ|trừ|"
            r"không (?:lấy|gồm|bao gồm|tính|kể)")
_THAT, _THAT_VI = r"(?:where|with|whose|that have|having|in which|for which|for)", r"(?:có|với|mà|của)"
# "Drop the rows where" and "skip the last column" ask for a change. "Drop the report" and "skip the chart" call one off.
PARTS = rf"(?:{_ANY}(?:\w+ )?(?:rows?|columns?|records?|entries|lines?|duplicates?|blanks?|pages?|slides?|sheets?|tabs?)|{_ANY}{_ROW} {_THAT})\b"
# Taking something out of a table, in words that mean nothing else there.
TAKES_OUT = rf"{_DROP}|(?:lọc|loại|gạt|xóa|xoá) bỏ|loại trừ|xóa|xoá|bỏ (?:qua|đi|ra|các|những|hết)"
# "Export the unpaid orders" is about rows that are there. "Create a table with two rows" makes new ones.
PICKS_ROWS = (rf"(?:export|save|keep|extract|only|just|pull|copy) (?:[\w-]+ ){{0,5}}{_ROW}|"
              rf"(?:xuất|lưu|lọc|giữ|chỉ|lấy|tách|trích) (?:[\w-]+ ){{0,4}}{_ROW_VI}")
_BUT = (r"(?:but|except|excluding|leaving out|omitting|skipping|without(?! \w+ing\b)|other than|apart from|not including|minus)"
        r"(?: for)?")
_BUT_VI = r"(?:ngoại trừ|loại trừ|trừ(?: ra)?|không (?:lấy|gồm|bao gồm|tính|kể)|bỏ qua|loại bỏ|loại|bỏ|ngoài)"
_POLITE = r"(?:(?:please|can you|could you|hãy|vui lòng|giúp (?:mình|tôi)|nhờ bạn|bạn) ){0,2}"
_ALL = rf"(?:{_ROW}|everything|all),? {_BUT}"
_LEAVE_OUT = (
    (re.compile(rf"^(\s*{_POLITE})(?:{_DROP}) {_ANY}{_ROW} ({_THAT}) ", re.I), r"\1Filter the rows \2 "),
    (re.compile(rf"^(\s*{_POLITE})(?:{_DROP_VI}) {_ANY_VI}{_ROW_VI} (?:{_THAT_VI} )?", re.I), r"\1Lọc các dòng có "),
    (re.compile(rf"\b{_ANY}{_ALL} (?:{_ANY}(?:{_ROW}|ones) )?({_THAT}) ", re.I), r"the rows \1 "),
    (re.compile(rf"\b{_ANY}{_ALL} (?={_ANY})", re.I), "the rows for "),
    (re.compile(rf"\b(?:{_ANY_VI}(?:{_ROW_VI}|dữ liệu)|tất cả),? {_BUT_VI} (?:{_ANY_VI}{_ROW_VI} )?(?:{_THAT_VI} )?", re.I), "các dòng có "),
)
_REST = re.compile(r"\b(?:save|export|lưu|xuất|ghi)( (?:the (?:rest|others|remaining(?: rows)?)|everything else|"
                   r"(?:phần|các dòng|những dòng|số) còn lại))\b", re.I)
LEAVES_OUT = rf"(?:{_DROP}) {_ANY}{_ROW}|(?:{_DROP_VI}) {_ANY_VI}{_ROW_VI}|{_ALL}|(?:{_ROW_VI}|dữ liệu|tất cả),? {_BUT_VI}"
# The same right in front of a condition, where a few words are clear without rows.
_BEFORE = re.compile(rf"(?<!\w)(?:{LEAVES_OUT}|(?:filter(?:ing)?|leav(?:e|ing)) out|exclud(?:e|es|ing)|discard(?:ing)?|omitting|except(?: for)?|"
                     r"(?:lọc|loại) bỏ|(?:loại|ngoại) trừ|không (?:lấy|gồm|bao gồm|tính|kể))"
                     r"(?: (?!(?:then|and|rồi|và|sau)\b)[\w·-]+){0,5}\s*$", re.I)


def leave_out(question, masked):
    """The question asked the other way round, "" if it doesn't ask to leave rows out: "Exclude the rows where Zone is North
    and save the rest" as "Filter the rows where Zone is North and save". `masked`: the question without its quoted text."""
    for pattern, kept in _LEAVE_OUT:
        if m := pattern.search(masked):
            rest = _REST.search(masked, m.end())
            end = question[m.end():rest.start(1)] + question[rest.end(1):] if rest else question[m.end():]
            return question[:m.start()] + m.expand(kept) + end
    return ""


def leaves_out(before):
    """Whether the condition behind these words names the rows that go."""
    return bool(_BEFORE.search(before))
