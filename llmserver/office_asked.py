"""Reads which rows of an attached table a request asks for: "the unpaid orders from Huế over 5 million since June". The conditions come from
the values, amounts and dates of the table itself, so the model isn't asked. It takes minutes on a small computer, and a small one mixes them up."""
import datetime as dt
import re
import unicodedata
from functools import lru_cache
from types import SimpleNamespace

from office_tools import _dates, _numbers
from . import office_comparisons, office_periods, office_sorting
from .grounding import unaccented
from .office_intent import LITERAL
from .office_values import LONGEST, columns_of, one_of, plain, sheets

_MARK = 0xE000      # stands for a condition in the text: characters that nobody writes
_COUNT = "one two three four five six seven eight nine ten".split()
_UNDER_OVER = {(low, high) for low in ("lt", "lte") for high in ("gt", "gte")}
_WHOLE = r"\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3}){2,}|\d+"
_ZEROS = (("nghìn|ngàn|k|thousand", 3), ("triệu|tr|million", 6), ("tỷ|tỉ|bn|billion", 9))
_SCALES = re.compile(r"\b(?:nghìn|ngàn|triệu|tỷ|tỉ|thousands?|millions?|billions?)\b", re.I)
_NUMBER = re.compile(r"[-+$€£₫]?\s*\d[\d.,]*\s*(?:₫|đ|%)?")
_TONE = dict(zip("oà oá oả oã oạ uỳ uý uỷ uỹ uỵ".split(), "òa óa ỏa õa ọa ùy úy ủy ũy ụy".split()))
_TONES = re.compile(rf"(?<!q)(?:{'|'.join(_TONE)})(?!\w)")
_TO_A_FILE = r"(?=\s+(?:new\s+|separate\s+)?(?:excel|xlsx|csv|files?|workbook|spreadsheet|sheet|table)(?!\w))"
_TWO_STEPS = "Ask for this in two steps: first save the rows that fit one part, then ask for the other part with that file."


@lru_cache(2)
def _words(plainly):
    """The patterns for a request. `plainly`: one without any accent, as many people type Vietnamese."""
    say = unaccented if plainly else str
    w = SimpleNamespace()
    w.say, w.plainly = say, plainly
    w.ops = {op: say(words) for op, words in office_comparisons.patterns().items()}
    w.more_or_less = {op: words for op, words in w.ops.items() if op in ("gte", "lte", "gt", "lt")}
    w.zeros = [(say(words), n) for words, n in _ZEROS]
    w.scale = "|".join(words for words, _ in w.zeros)
    w.money = r"\s*(?:" + say("đồng|đ|vnd|vnđ|₫|dollars?|usd") + r")(?!\w)"
    # What can follow an amount without a column. "More than 3 orders" and "trên 30 ngày" are no amounts.
    w.after = re.compile(say(r"\s*(?:$|[.,;:!?)\ue000-\ue0ff]|(?:and|or|to|in|into|from|of|for|by|as|with|but|then|ra|và|hoặc|rồi|lưu|xuất|vào|của|ở|tại|từ|thành|sang|trong|"
                             r"chưa|đã|cho|nhưng|trừ|ngoại|không|đi|lại|nhé|giúp|except|excluding|not|without|please)(?!\w))"), re.I)
    w.output = re.compile(say(r"\b(?:excel|xlsx|workbook|spreadsheet|file|tệp|bảng tính|save|export|lưu|xuất)\b"), re.I)
    new = r"\bput (?:them|these|those)\b|(?:give me|make|create|i (?:need|want)|tạo|cho (?:tôi|mình|em|anh|chị)|lập|cần|muốn) (?:[\w-]+ ){0,8}?(?:orders|rows|records|products|customers|transactions|invoices|đơn|dòng|khách|hóa đơn|giao dịch|sản phẩm)"
    sorted_ = r"(?:sort|arrange) (?:[\w-]+ ){0,5}(?:rows?|records?|orders?|products?|customers?|invoices?)|(?:sắp xếp|xếp) (?:[\w-]+ ){0,4}(?:dòng|hàng|đơn|khách|sản phẩm)"
    w.keeps = re.compile(say(rf"\b(?:{office_comparisons.PICKS_ROWS}|{new}|{sorted_})\b"), re.I)
    w.filters = re.compile(say(r"(?<!\w)(?:filter|lọc)(?!\w)"), re.I)
    w.drops = re.compile(say(rf"\b(?:{office_comparisons.TAKES_OUT})\b"), re.I)
    w.both = re.compile(say(r"\b(?:only|just|keep|chỉ|giữ|filter(?! out)|lọc(?! bỏ))\b"), re.I)     # "filter ... and remove ..." are two
    w.rows = re.compile(say(office_comparisons.ROW_WORDS.pattern), re.I)
    w.either = re.compile(say(r"(?<!\w)(?:or|hoặc)(?!\w)"), re.I)
    w.others = re.compile(say(r"(?<!\w)(?:and|và)\s+(?:also\s+|cả\s+)?(?:those|(?:(?:the|all|any|các|những)\s+)*(?:ones|" + office_comparisons.ROW_WORDS.pattern + r"))(?!\w)"), re.I)
    w.but_not = re.compile(say(
        r"(?:(?<!\w)(?:but|and|nhưng|và)\s+)?(?<!\w)(?:(?:(?:is|are|was|were)n['’]?t|not)|except(?:\s+for)?|excluding|without|other\s+than|apart\s+from|ngoại\s+trừ|trừ(?:\s+ra)?|không(?:\s+(?:lấy|gồm|bao\s+gồm|tính|kể|phải))?)\s+"
        r"(?:(?:the|those|any|ones|orders|rows|customers|from|in|of|các|những|đơn|dòng|khách|hàng|ở|tại|của|là)\s+)*$"), re.I)
    down = r"(?:high|large|big|new|low|small|old|cheap)(?:g?est|st|g?er|r)?"
    down_vi = r"(?:lớn|cao|nhiều|mới|nhỏ|thấp|ít|cũ)"
    w.sort = say(
        r"(?:(?:,|and|then|và|rồi|sau\s+đó)\s*)*(?<!\w)(?:sort(?:ed)?|ordered|arranged?|sắp\s+xếp|xếp)(?:\s+(?:it|them|the\s+rows|lại|chúng|các\s+dòng))?\s+(?:by|theo)\s+(?:the\s+|cột\s+)?"
        r"(?P<h>HEADERS)(?!\w)(?:(?:\s*,)?(?:\s+(?:and|và))?\s+(?:in\s+|theo\s+thứ\s+tự\s+)?(?:descending|ascending|desc|asc|decreasing|increasing|giảm(?:\s+dần)?|tăng(?:\s+dần)?)(?:\s+order)?|"
        rf"(?:\s*,)?\s+(?:with\s+)?(?:the\s+)?(?:from\s+)?{down}\s+(?:first|to\s+{down})|(?:\s*,)?\s+từ\s+{down_vi}\s+(?:đến|tới|xuống|lên)\s+{down_vi}|"
        rf"(?:\s*,)?\s+{down_vi}\s+nhất\s+(?:trước|lên\s+(?:đầu|trước)))?")
    w.sort_rows = say(r"(?<!\w)(?:sort|order|arrange|sắp\s+xếp|xếp)\s+((?:[^\s.;]+\s+){1,10}?)((?:by|theo)\s+(?:the\s+|cột\s+)?(?:HEADERS)(?!\w))")
    w.first = say(rf"(?:(?:,|and|with|và)\s*)*(?<!\w)(?:the\s+)?(?P<how>highest|largest|biggest|lowest|smallest|newest|latest|most\s+recent|oldest|earliest)(?:\s+(?P<h>HEADERS))?\s+(?:ones\s+)?first(?!\w)|"
                  rf"(?:(?:,|và)\s*)*(?<!\w)(?:(?P<h_vi>HEADERS)\s+)?(?P<how_vi>{down_vi})\s+nhất\s+(?:trước|lên\s+(?:đầu|trước))(?!\w)")
    w.rank = say(
        rf"(?<!\w)(?:(?:the|top)\s+)*(?P<n>\d{{1,2}}|{'|'.join(_COUNT)})(?:(?P<between>(?:\s+(?!(?:to|and|then)\b)\w+){{0,5}}?\s+(?:rows?|orders?|records?|invoices?|products?|customers?|ones))\s+with\s+the)?\s+"
        r"(?P<how>highest|largest|biggest|greatest|lowest|smallest|cheapest|newest|latest|most\s+recent|oldest|earliest)(?:\s+(?P<h>HEADERS)(?!\w))?|"
        r"(?<!\w)top\s+(?P<n_top>\d{1,2})(?!\w)|"
        r"(?<!\w)(?P<n_vi>\d{1,2})(?P<between_vi>\s+(?:dòng|hàng|đơn\s+hàng|đơn|hóa\s+đơn|sản\s+phẩm|khách\s+hàng|khách)(?:\s+(?!(?:và|rồi|ra)\s)\w+){0,6}?)\s+(?:có\s+)?(?:(?P<h_vi>HEADERS)\s+)?"
        r"(?P<how_vi>lớn|cao|nhiều|nhỏ|thấp|ít|mới|cũ)\s+nhất(?!\w)")
    # Words around the conditions that say nothing about which rows are meant. "Not", "except" and numbers do.
    w.filler = re.compile(
        rf"(?<!\w)new{_TO_A_FILE}|" + say(r"(?<=(?<!\w)excel )mới(?!\w)|(?<=(?<!\w)file )mới(?!\w)|(?<=(?<!\w)tệp )mới(?!\w)|(?<=(?<!\w)tính )mới(?!\w)|") +
        r"(?<!\w)(?:please|can|could|you|i|need|want|the|an?|all|any|every|only|just|these|those|my|our|and|then|to|into|in|as|from|of|for|with|at|that|which|who|are|is|were|was|have|has|where|"
        r"excel|xlsx|files?|workbook|spreadsheet|sheet|table|copy|save|export|keep|extract|pull|filter|out|remove|delete|drop|exclude|leave|skip|take|get|rid|others?|rest|"
        r"remaining|everything|ones?|them|it|we|results?|containing|give|me|put|create|make|rows?|records?|orders?|entries|lines?|items?|transactions?|sales|trips?|products?|customers?|invoices?|bills?|people|" + say(
            r"xuất|lưu|lọc|giữ|lấy|tách|trích|bỏ|xóa|xoá|loại|ra|đi|lại|chỉ|các|những|mấy|tất|cả|mọi|dòng|hàng|đơn|hóa|hoá|khách|sản|phẩm|giao|dịch|bản|ghi|của|ở|tại|từ|trong|thuộc|có|là|đang|"
            r"bị|đã|được|và|rồi|sau|đó|vào|sang|thành|tệp|bảng|tính|một|giúp|cho|tôi|mình|nhé|hãy|vui|lòng|bạn|em|anh|chị|ạ|cần|muốn|riêng|phần|số|còn|danh|sách|người|tạo|lập|gồm|đính|kèm|này|mà|với")
        + ("" if plainly else "|chứa") + r")(?!\w)|[^\w]+", re.I)      # without accents, chứa (contains) is chưa (not yet)
    w.names = say("an|anh|thành|danh|lập|tính|đính|lưu|lại|tạo")      # of people too, with a capital: "the unpaid orders of An" isn't "an"
    w.people = re.compile(say(r"\b(?:customer|client|name|employee|staff|agent|owner|seller|salesperson|contact|student|member|khách|tên|nhân viên|người|phụ trách|học sinh|thành viên)"), re.I)
    # "More than 3 orders" and "over 30 days" need a count or a date, unless a column has them.
    w.counted = re.compile(say(rf"(?:(?<!\w)(?:with|have|has|having|made|placed|có|mua|đặt)\s+(?P<count>(?:MORE)\s*\d+\s+(?P<rows>{office_comparisons.ROW_WORDS.pattern}))|"
                               r"(?P<time>(?:MORE)\s*\d+\s+(?P<unit>days?|weeks?|months?|hours?|ngày|tuần|tháng|giờ)))(?!\w)").replace("MORE", "|".join(w.more_or_less.values())), re.I)
    w.no_amount = re.compile(say(r"\b(?:id|code|no|number|year|phone|mã|stt|số (?:hđ|điện thoại|hóa đơn|thứ tự)|năm|sđt)\b"), re.I)
    w.states = [(re.compile(say(r"(?<!\w)(chưa|đã)\s+(?:được|bị)(?=\s)"), re.I), r"\1"),
                (re.compile(say(r"(?<!\w)bị(?=\s+(?:hủy|huỷ|hoãn|trả|từ\s+chối)(?!\w))"), re.I), say("đã"))]
    # Other words for a status that the table has.
    w.same = [(re.compile(say(words), re.I), say(usual)) for words, usual in (
        (r"(?<!\w)(?:chưa\s+trả\s+tiền|còn\s+nợ(?:\s+tiền)?)(?!\w)", "chưa thanh toán"), (r"(?<!\w)đã\s+trả\s+tiền(?!\w)", "đã thanh toán"), (r"(?<!\w)(?:still\s+)?owes?(?:\s+us)?(?:\s+money)?(?!\w)", "unpaid"))]
    return w


def _folded(text):
    """Lower case, and one way to write hủy and huỷ, or hóa and hoá."""
    return _TONES.sub(lambda m: _TONE[m[0]], text.casefold())


def _listed(condition):
    return condition["value"] if isinstance(condition["value"], list) else [condition["value"]]


class Asked:
    """`groups`: lists of filters, such as both ends of a range. `match`: "all" or "any", None if only a mix of both says it. `rest`: the words
    that are left. `order`: sort_by, sort and limit. A column that nobody can tell is None."""

    def __init__(self, request="", tables=()):
        self.groups, self.match, self.rest, self.order, self.days = [], "all", "", {}, []
        self.vague, self.counted = [], ""
        request = unicodedata.normalize("NFC", request)
        found = [(name, sheet) for name, body in tables for sheet in sheets(name, body)]
        if len(found) != 1:
            return
        sheet = found[0][1]
        header = next((row for row in sheet[:5] if len(row) > 1 and all(row)), [])
        below = sheet[sheet.index(header)+1:] if header else []
        self.plainly = request.isascii()
        self.w, self.written = _words(self.plainly), {}
        say = self.w.say
        self.header = [say(h) for h in header]
        self.titles = dict(zip(self.header, header))
        if not header or len({h.casefold() for h in self.header}) != len(header):
            return
        cells = {h: [row[i] for row in below if i < len(row) and row[i]] for i, h in enumerate(self.header)}
        self.numbers = [h for h in self.header if cells[h] and all(_NUMBER.fullmatch(c) for c in cells[h])]
        self.amounts = [h for h in self.numbers if not self.w.no_amount.search(h)]
        self.days = [h for h in self.header if cells[h] and h not in self.numbers and all(_dates.read(c) or _dates.read(c, False) for c in cells[h])]
        if (m := self.w.counted.search(request)) and not any(re.search(rf"(?<!\w){re.escape((m['unit'] or m['rows']).rstrip('s'))}s?(?!\w)", h, re.I) for h in self.numbers):
            self.counted = m["count"] or m["time"]
        text = self.named(self.measured(self.dated(self.ordered(request), cells, sheet)), cells)
        used = {f["column"] for f in self.filters} - {None}
        self.joined(re.sub(rf"(?<!\w)(?:{one_of(used)})(?!\w)", " ", text, flags=re.I) if used else text)
        for f in self.filters:
            f["column"] = self.titles.get(f["column"])
        self.days = [self.titles[h] for h in self.days]
        if "sort_by" in self.order:
            self.order["sort_by"] = self.titles.get(self.order["sort_by"])

    @property
    def filters(self):
        return [f for group in self.groups for f in group]

    @property
    def unsure(self):
        return any(f["column"] is None for f in self.filters) or None in self.order.values()

    def mark(self, *filters):
        self.groups.append(list(filters))
        return f" {chr(_MARK + len(self.groups) - 1)} "

    def column(self, name, choices, sure=True):
        """The column in front of a comparison, or the only one of its kind."""
        if name:
            return next((h for h in choices if plain(name).casefold() == h.casefold()), None)
        return choices[0] if sure and len(choices) == 1 else None

    def ordered(self, text):
        """Takes out "sorted by Amount, largest first" and "the 5 largest"."""
        names = one_of(self.header)

        def sort(m):
            header = self.column(m["h"], self.header)
            self.order.update(sort_by=header, sort=office_sorting.order(m[0].replace(m["h"], ""), time=header in self.days) or "asc")
            return " "

        def rank(m, whole=False):
            name, how, n = [m[k] or m[k + "_vi"] for k in ("h", "how")] + [""] if whole else (m[k] or m[k + "_vi"] for k in ("h", "how", "n")) if not m["n_top"] else (None, "highest", m["n_top"])
            days = bool(re.match(self.w.say(r"newest|latest|most\s+recent|oldest|earliest|mới|cũ"), how, re.I))
            self.order.update(sort_by=self.column(name, self.days if days else self.numbers if name else self.amounts), sort=office_sorting.order(how + " nhất" * bool(m["how_vi"]), time=True))
            if whole:       # "largest amount first" is all of them
                return " "
            self.order["limit"] = int(n) if n.isdigit() else _COUNT.index(n.casefold()) + 1
            return f" {m['between'] or m['between_vi'] or ''} "
        def first(m):
            return rank(m, whole=True)
        text = re.sub(self.w.sort_rows.replace("HEADERS", names), r"\1 sort \2", text, count=1, flags=re.I)        # "Sort the paid orders by Amount"
        text = re.sub(self.w.sort.replace("HEADERS", names), sort, text, count=1, flags=re.I)
        text = re.sub(self.w.first.replace("HEADERS", names), first, text, count=1, flags=re.I) if not self.order else text
        return re.sub(self.w.rank.replace("HEADERS", names), rank, text, count=1, flags=re.I) if not self.order else text

    def dated(self, text, cells, sheet):
        """Takes out "after 30 June" and "in March"."""
        if not self.days:
            return text
        years = {d.year for h in self.days for c in cells[h] if (d := _dates.read(c) or _dates.read(c, False))}
        signs = [_dates.Order._signs(cells[h]) for h in self.days]
        local = _numbers.VIETNAMESE.search(text) or any(_numbers.VIETNAMESE.search(c) for row in sheet[:200] for c in row)
        first = False if any(s[1] for s in signs) else True if local or any(s[0] for s in signs) else None

        def take(m, low, high):
            before = re.search(rf"(?<!\w)({one_of(self.header)})(?:\s+(?:is|are|was|{self.w.say('là|có')}))?\s*$", m.string[:m.start()], re.I)
            ends = [dict(column=self.column(before and before[1], self.days), operator=op, value=str(day), type="date") for op, day in (("gte", low), ("lt", high)) if day]
            return self.mark(*ends or [dict(column=None, operator="gte", value="", type="date")])
        return office_periods.replaced(text, min(years) if len(years) == 1 else None, first, dt.date.today(), take)

    def measured(self, text):
        """Takes out "over 5000000" and "between 2000000 and 5000000"."""
        last = [None, None]     # where the one before ended, and its column
        joint = re.compile(self.w.say(r"\s*(?:,|and|và|but|nhưng|or|hoặc)?\s*"), re.I)

        def column(m):
            beside = last[0] is not None and joint.fullmatch(text[last[0]:m.start()])
            last[:] = m.end(), last[1] if beside and not m["column"] else self.column(
                m["column"], self.numbers if m["column"] else self.amounts, m["money"] or self.w.after.match(text, m.end()))
            return last[1]

        def one(m):
            if not m["low"]:
                return self.mark(dict(column=column(m), operator=next(op for op in self.w.more_or_less if m[op]), value=re.sub(r"[.,]", "", m["n"]), type="number"))
            low, high = (re.sub(r"[.,]", "", m[k]) for k in ("low", "high"))
            sure = m["column"] or m["money"] or int(high) >= 1000 and not re.fullmatch("(?:19|20)..", high)     # not the rows from 5 to 10
            home = column(m) if sure and int(low) <= int(high) else None
            return self.mark(*[dict(column=home, operator=op, value=v, type="number") for op, v in (("gte", low), ("lte", high))])
        between = self.w.say(r"(?:between|from|từ|trong\s+khoảng(?:\s+từ)?)\s+(?P<low>WHOLE)(?:MONEY)?\s*(?:and|to|đến|tới|và|-|–)\s*(?P<high>WHOLE)").replace("WHOLE", _WHOLE).replace("MONEY", self.w.money)
        return re.sub(rf"(?:(?<!\w)(?P<column>{one_of(self.header)})\s+(?:is\s+|are\s+|{self.w.say('có|là')}\s+)?)?(?:(?<!\w){between}|(?:{office_comparisons.groups(self.w.more_or_less)})\s*(?P<n>{_WHOLE}))"
                      rf"(?![\w%]|[.,]\d| \d)(?P<money>{self.w.money})?", one, text, flags=re.I)

    def named(self, text, cells):
        """Takes out "unpaid" and "from Huế", values of the table."""
        for pattern, usual in self.w.states:
            text = pattern.sub(usual, text)
        values = {_folded(self.w.say(v)) for h in self.header for v in cells[h]}
        for pattern, usual in self.w.same:
            text = pattern.sub(lambda m, usual=usual: usual if usual in values and _folded(m[0]) not in values else m[0], text)
        text = LITERAL.sub(lambda m: " " + m[0][1:-1] + " ", text)
        lower, homes, common = _folded(text), {}, set()
        if len(lower) != len(text):
            return text
        heads = {_folded(h) for h in self.header}       # "Total" in front of the last row is no value where a column has that name
        for h in self.header:
            for value in dict.fromkeys(cells[h]):
                key = _folded(self.w.say(value))
                if not 1 < len(key) <= LONGEST or key in heads or not re.search(r"[^\W\d_]", key):
                    continue
                if key.startswith("un"):        # "not yet paid" is Unpaid where that is a status. Without one it is everything but Paid.
                    lower = re.sub(rf"(?<!\w)(?:not|(?:ha(?:s|ve|d)|is|are|was|were)n['’]?t)\s+(?:yet\s+)?(?:been\s+)?{re.escape(key[2:])}(?:\s+yet)?(?!\w)", lambda m: key.ljust(len(m[0])), lower)
                if key in lower:
                    homes.setdefault(key, set()).add((h, value))
                    if not self.w.filler.sub("", key):
                        common.add(key)

        # Vietnamese people go by the last word of their name: An is Trần Văn An, and Nguyễn Văn An too.
        people = {}
        for h in filter(self.w.people.search, self.header):
            for value in dict.fromkeys(cells[h]):
                if " " in value and len(value) <= LONGEST:
                    people.setdefault(_folded(self.w.say(value)).split()[-1], {}).setdefault(h, []).append(value)

        def take(m):
            home, here = homes.get(key := " ".join(m[0].split()), ()), self.w.filler.match(lower, m.start())
            if not home:
                if key in heads or re.match(_TO_A_FILE, lower[m.end():]) or not re.search(
                        r"[^\s.!?:;•*-]\s+$" if text[m.start()].isupper() else self.w.say(r"(?<!\w)của\s+$"), text[:m.start()]):
                    return m[0]
                if len(people.get(key, ())) == 1:
                    (h, values), = people[key].items()
                    return self.mark(dict(column=h, operator="in", value=values) if len(values) > 1 else dict(column=h, operator="eq", value=values[0]))
                if re.fullmatch(self.w.names, key):
                    self.vague.append(key)
                return m[0]
            if here and here.end() >= m.end():      # "to an Excel file" where An is a customer, or "to a new file" where New is a status
                if key not in common or re.match(_TO_A_FILE, lower[m.end():]):
                    return m[0]
                if text[m.start():m.end()] != min(home)[1] or key == min(home)[1] or not lower[:m.start()].strip():
                    self.vague.append(key)      # "orders of an" could be either
                    return m[0]
            if len({h for h, _ in home}) != 1 or len({v.casefold() for _, v in home}) != 1:
                return m[0]
            h, value = min(home)
            return self.mark(dict(column=h, operator="eq", value=value))
        return re.sub(rf"(?<!\w)(?:{one_of([*homes, *heads])}|{self.w.names}{'|' * bool(people)}{one_of(people)})(?!\w)", take, lower)

    def joined(self, text):
        """What stands between the conditions says how they belong together."""
        parts = re.split(f"([{chr(_MARK)}-{chr(_MARK + 99)}])", text)
        found = [self.groups[ord(c) - _MARK] for c in parts[1::2]]
        for i, group in enumerate(found):
            if group[0]["operator"] in ("eq", "in") and (m := self.w.but_not.search(parts[2 * i])):
                parts[2 * i] = parts[2 * i][:m.start()]
                found[i] = [dict(group[0], operator="not_in", value=_listed(group[0]))]
        between = parts[2:-1:2]
        self.rest = " ".join(self.w.filler.sub(" ", " ".join([parts[0], *(self.w.either.sub(" ", t) for t in between), parts[-1] if len(parts) > 1 else ""])).split() + self.vague)
        joins = ["any" if self.w.either.search(t) or self.w.others.search(t) else "all" for t in between]
        groups, ways = found[:1], []
        for group, how in zip(found[1:], joins):
            one, other = groups[-1][0], group[0]
            if one["column"] == other["column"] and one["operator"] in ("eq", "in", "not_in") and other["operator"] in ("eq", "in"):       # Huế, Hà Nội and Cần Thơ
                groups[-1] = [dict(one, operator="not_in" if one["operator"] == "not_in" else "in", value=list(dict.fromkeys(_listed(one) + _listed(other))))]
            else:
                groups.append(group)
                ways.append(how)
        self.groups, columns = groups, [g[0]["column"] for g in groups if g[0]["operator"] in ("eq", "in")]
        # Under 1 and over 9 is never both.
        apart = any(low["column"] == high["column"] and (low["operator"], high["operator"]) in _UNDER_OVER and low.get("type") == high.get("type") and low["value"] and high["value"] and
                    (low["value"] <= high["value"] if low["type"] == "date" else float(low["value"]) <= float(high["value"])) for low in self.filters for high in self.filters)
        if "any" in ways or apart:
            single = all(len(g) == 1 for g in groups) and (len(set(ways)) == 1 and not (apart and "all" in ways) or apart and len(groups) == 2)
            self.match = "any" if single else None
        elif len(set(columns)) < len(columns):
            self.match = None


def leaves_out(text):
    return bool(_words(text.isascii()).drops.search(text))


def rows(request, tables):
    """(what to tell, the step) for a request that names the rows of a new file by values of the attached table, by amounts or dates, and by nothing
    else: "Export the unpaid orders from Huế". The model isn't asked, since a small one types the rows again, or saves those that should go. None
    for any other, and what to say if no filter can do it."""
    text, w = LITERAL.sub(" ", request).casefold(), _words(request.isascii())
    drop, output = leaves_out(text), w.output.search(request)
    if drop and w.both.search(text) or not (w.keeps.search(text) and output or not drop and w.filters.search(text) or drop and (output or w.rows.search(text))):
        return None
    asked = Asked(request, tables)
    if asked.counted:
        return f'No column of the table says "{asked.counted}". Which one should I compare?' + (f" For example: {asked.titles[asked.amounts[0]]} over 1000." if asked.amounts else "")
    if len(asked.groups) == 1 and (one := asked.filters[0])["operator"] == "not_in" and "limit" not in asked.order:
        drop = not drop         # "Remove everything except the paid ones" keeps the paid ones
        one.update(operator="in") if len(one["value"]) > 1 else one.update(operator="eq", value=one["value"][0])
    if asked.rest or asked.unsure or not asked.groups and "limit" not in asked.order or drop and (
            "limit" in asked.order or any(f["operator"] == "not_in" for f in asked.filters)):
        return None
    if not asked.match:
        return _TWO_STEPS
    query = dict(kind="filter", **(dict(filters=asked.filters, match=asked.match) if asked.groups else {}), **asked.order)
    query |= {"exclude": True} if drop else {}
    query |= {"arithmetic": True} if tables[0][0].casefold().endswith(".xlsx") else {}
    query |= {"vietnamese": True} if any(f["operator"] not in ("eq", "in") for f in asked.filters) and _numbers.VIETNAMESE.search(request) else {}
    return said(**query, days=asked.days), ("data_filter", dict(sheet="", query=query), ())


def said(filters=(), match="all", exclude=False, sort_by="", sort="asc", limit=None, days=(), **_):
    """What was understood without the model, for the message with the file."""
    signs = dict(eq="is", ne="is not", **{"in": "is"}, not_in="isn't", gt="is over", gte="is at least", lt="is under", lte="is at most")
    names, left = [], list(filters)
    while left:
        f, after = left.pop(0), left[0] if left else {}
        day = f.get("type") == "date"
        if f["operator"] == "gte" and after.get("operator") == ("lt" if day else "lte") and after["column"] == f["column"] and match == "all":
            last = left.pop(0)["value"]
            last = str(dt.date.fromisoformat(last) - dt.timedelta(days=1)) if day else last
            names.append(f"{f['column']} is {f['value']}" + (f" to {last}" if last != f["value"] else ""))
        elif day:
            names.append(f"{f['column']} is {f['value']} or later" if f["operator"] == "gte" else f"{f['column']} is before {f['value']}")
        else:
            names.append(f"{f['column']} {signs[f['operator']]} {' or '.join(f['value']) if isinstance(f['value'], list) else f['value']}")
    where = f" where {(' or ' if match == 'any' else ' and ').join(names)}" if names else ""
    top = ("newest", "oldest") if sort_by in days else ("highest", "lowest")
    first = f"the {limit} rows with the {top[sort != 'desc']} {sort_by}" if limit else "the rows"
    return f"{'Left out' if exclude else 'Kept'} {first}{where}{f', sorted by {sort_by}, {top[sort != "desc"]} first' if sort_by and not limit else ''}."


def only_rows(request, tables):
    """Whether a request names rows by the table's values, by amounts or dates, and no other column, as "with only Code and Amount" would."""
    asked = Asked(request, tables)
    return bool(asked.groups) and not any(re.search(rf"(?<!\w){re.escape(h)}(?!\w)", asked.rest, re.I) for name, body in tables for h in columns_of(name, body))


def values(request, tables):
    """[(header, value)] for the values of the table that the request names."""
    return [(f["column"], v) for f in Asked(request, tables).filters if f["operator"] in ("eq", "in", "not_in") for v in _listed(f)]


def alternatives(request, tables):
    """Whether the conditions of a request don't all have to hold: "the unpaid orders or the ones over 5 million"."""
    asked, w = Asked(request, tables), _words(request.isascii())
    return asked.match != "all" or len(asked.groups) < 2 and bool(w.either.search(re.sub("|".join(w.ops.values()), " ", LITERAL.sub(" ", request), flags=re.I))) and not any(
        f["operator"] == "in" for f in asked.filters)


def amounts(request, tables):
    """The numbers behind "over", "at least" and the like, as digits."""
    found = re.finditer(rf"(?:{'|'.join(_words(request.isascii()).more_or_less.values())})\s*({_WHOLE})(?![\w%]|[.,]\d)", scaled(request, tables), re.I)
    return [re.sub(r"[.,]", "", m[1]) for m in found]


def scaled(request, tables):
    """5000000 for 5 triệu or 5 million behind "over", or for both in "between 2 and 5 million". Not for a table that counts in millions itself."""
    if not tables or LITERAL.search(request) or any(_SCALES.search(cell) for name, body in tables for sheet in sheets(name, body) for row in sheet[:5] for cell in row):
        return request
    request = unicodedata.normalize("NFC", request)
    w = _words(request.isascii())
    request = re.sub(w.say(rf"(?<!\w)(?:(half\s+an?|nửa)|an?|one|một)\s+(?!(?:tr|k)\b)(?=(?:{w.scale})\b)"), lambda m: "0.5 " if m[1] else "1 ", request, flags=re.I)
    amount = rf"(\d[\d.,]*\s*(?:{w.scale})?)"
    request = re.sub(w.say(r"(?<!\w)từ\s+AMOUNT\s+trở\s+lên(?!\w)").replace("AMOUNT", amount), "at least \\1" if w.plainly else "≥ \\1", request, flags=re.I)
    request = re.sub(w.say(r"(?<!\w)(?:từ\s+)?AMOUNT\s+trở\s+xuống(?!\w)").replace("AMOUNT", amount), "at most \\1" if w.plainly else "≤ \\1", request, flags=re.I)

    def whole(n, words):
        digits, _, part = n.replace(",", ".").partition(".")
        return (digits + part.ljust(next(zeros for scale, zeros in w.zeros if re.fullmatch(scale, words, re.I)), "0")).lstrip("0") or "0"
    several = (rf"(?<![\w.,])(?P<front>(?:between|from|{w.say('từ|trong khoảng(?: từ)?')})\s+)?(?P<a>\d{{1,4}}(?:[.,]\d{{1,2}})?)\s*(?P<one>{w.scale})?\s*"
               rf"(?P<to>and|to|{w.say('đến|tới')}|-|–)\s*(?P<b>\d{{1,4}}(?:[.,]\d{{1,2}})?)\s*(?P<two>{w.scale})(?!\w)")
    request = re.sub(several, lambda m: f"{m['front'] or 'between '}{whole(m['a'], m['one'] or m['two'])} {m['to']} {whole(m['b'], m['two'])}", request, flags=re.I)
    return re.sub(rf"(?P<before>(?:{'|'.join(w.more_or_less.values())})\s*)(?P<n>\d{{1,4}}(?:[.,]\d{{1,2}})?)\s*(?P<scale>{w.scale})(?!\w)",
                  lambda m: m["before"] + whole(m["n"], m["scale"]), request, flags=re.I)
