"""Translate fully specified quantity questions into one operation and its exact value."""
from decimal import Decimal
import re
import unicodedata

_INT = r"(0|[1-9][0-9]{0,7})"
_PRICE = r"((?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,2})?)"
_NOUN = r"[^\W\d_]{1,24}"
_ONLY = (r"(?:(?:return|output|give|answer with) (?:just|only) (?:the |a )?(?:number|result|value)|"
         r"(?:number|digits) only|chỉ (?:trả lời|ghi|trả về) (?:bằng )?số)")
_TOTAL = (r"(?:(?:return|output|give) (?:just|only) (?:the )?(?:total|sum|total cost)(?: as a decimal| in digits)?|"
          r"chỉ (?:ghi|trả về) tổng (?:số )?tiền(?: bằng số)?)")
_LINE = rf"{_INT} {_NOUN} at ([$£€]){_PRICE}(?: each| apiece)?"
_VI_LINE = rf"{_INT} ({_NOUN}) (?:giá|với giá) {_PRICE} (usd|đồng|eur|vnd) mỗi \2"


def _bill(question):
    entries = []
    if question.startswith(("mua ", "tôi mua ")):
        for line in question.split("mua ", 1)[1].split(" và "):
            if not (m := re.fullmatch(_VI_LINE, line)):
                return
            entries.append((m[1], m[4], m[3]))
    else:
        items = re.sub(r"^(?:(?:my |the )?(?:bill|invoice|order) (?:has|includes) |i (?:bought|ordered) )",
                       "", question)
        for line in items.split(" and "):
            if not (m := re.fullmatch(_LINE, line)):
                return
            entries.append(m.groups())
    if 2 <= len(entries) <= 5 and len({currency for _, currency, _ in entries}) == 1:
        expression = " + ".join(f"{n} * {price}" for n, _, price in entries)
        total = sum(int(n) * Decimal(price) for n, _, price in entries)
        if len(total.as_tuple().digits) <= 12:
            return expression, total


def _numbers(question):
    if m := re.fullmatch(rf"subtract {_INT} from {_INT}", question):
        return f"{m[2]} - {m[1]}", int(m[2]) - int(m[1])
    if m := re.fullmatch(rf"(?:lấy )?{_INT} trừ {_INT}", question):
        return f"{m[1]} - {m[2]}", int(m[1]) - int(m[2])
    if m := re.fullmatch(rf"how many {_INT}[- ]seat (?:buses|vans|cars|coaches|boats) "
                         rf"(?:are (?:needed|required)|do we need) to (?:move|transport|carry) "
                         rf"{_INT} (?:people|passengers|students|guests)(?: in one trip)?", question):
        capacity, size = map(int, m.groups())
    elif m := re.fullmatch(rf"cần (?:ít nhất )?bao nhiêu (xe|thuyền) để chở {_INT} (?:người|khách) "
                           rf"nếu mỗi \1 chở (?:tối đa )?{_INT} (?:người|khách)", question):
        size, capacity = int(m[2]), int(m[3])
    else:
        return
    if capacity:
        return f"({size} + {capacity} - 1) // {capacity}", -(-size // capacity)


def quantity(text):
    """Return a calculator expression and an independently computed numeric string, or abstain."""
    if not isinstance(text, str) or len(text) > 420:
        return None
    text = " ".join(unicodedata.normalize("NFC", text).lower().split()).rstrip(".!?")
    parts = re.split(r"[.?] ", text)
    if len(parts) < 2:
        return None
    question, output = parts[0], parts[-1]
    result = None
    if len(parts) == 3 and re.fullmatch(_ONLY, output):
        if m := re.fullmatch(rf"(?:pack|put|divide) {_INT} ({_NOUN}) (?:into|in) (?:full )?{_NOUN} of {_INT}", question):
            if re.fullmatch(rf"how many {m[2]} (?:remain(?: loose)?|are left(?: over)?|are left unpacked)", parts[1]):
                if int(m[3]):
                    result = f"{m[1]} % {m[3]}", int(m[1]) % int(m[3])
    elif len(parts) == 2:
        if re.fullmatch(_TOTAL, output):
            result = _bill(question)
        elif re.fullmatch(r"(?:give|return|output) (?:only|just) (?:the )?(?:final|discounted|sale) price"
                          r"(?: in digits| as a number)?|chỉ (?:ghi|trả về) (?:số )?tiền (?:cần|phải) trả(?: bằng số)?",
                          output):
            m = (re.fullmatch(rf"(?:(?:a|an|the) {_NOUN} costs|(?:the )?(?:list )?price is) "
                              rf"[$£€]?{_PRICE}(?: credits| dollars| usd)? before (?:a )?{_PRICE}% discount", question)
                 or re.fullmatch(rf"giá(?: niêm yết| gốc)? (?:là )?{_PRICE} (?:đồng|usd|vnd),? giảm {_PRICE}%", question))
            if m and Decimal(m[2]) <= 100:
                cost = Decimal(m[1]) * (100 - Decimal(m[2])) / 100
                if cost == cost.quantize(Decimal("0.01")):
                    result = f"{m[1]} * (100 - {m[2]}) / 100", cost
        elif m := re.fullmatch(rf"chia(?: đều)? {_INT} (?:viên |chiếc |cái )?({_NOUN}) cho {_INT} người"
                               r"(?:, mỗi người nhận số nguyên lớn nhất có thể)?", question):
            if int(m[3]) and re.fullmatch(rf"chỉ (?:ghi|trả về) số {m[2]} (?:còn )?dư", output):
                result = f"{m[1]} % {m[3]}", int(m[1]) % int(m[3])
        elif m := re.fullmatch(rf"{_INT} {_NOUN} (?:contain|have|hold) {_INT} ({_NOUN}) each", question):
            if re.fullmatch(rf"(?:give|return|output) (?:only|just) (?:the )?total (?:number of )?{m[3]}", output):
                result = f"{m[1]} * {m[2]}", int(m[1]) * int(m[2])
        elif m := re.fullmatch(rf"có {_INT} ({_NOUN}), mỗi \2 (?:chứa|có) {_INT} ({_NOUN})", question):
            if re.fullmatch(rf"chỉ (?:trả về|ghi) tổng số {m[4]}", output):
                result = f"{m[1]} * {m[3]}", int(m[1]) * int(m[3])
        elif re.fullmatch(_ONLY, output):
            result = _numbers(question)
    if result:
        expression, answer = result
        return expression, format(Decimal(answer).normalize(), "f")
