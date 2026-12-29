"""What a question about a table asks for. analyze_table and query_database read it because small models often fill in a call wrongly:
the newest month for the weakest one, or the largest single line for the product that sold most."""
import datetime as dt
import re

from llmserver import office_sorting
from llmserver.office_sorting import folded

FEW = 5     # So few groups are themselves the answer to a question for the highest or the lowest
_RATE = re.compile(r"price|\brate|percent|pct|discount|margin|\bper\b|%|\bgia\b|don gia|ty le|ty suat|thue|\bvat\b|diem|score|rating|grade|\bage\b|tuoi|"
                  r"temperature|nhiet do|speed|height|weight|chieu cao|can nang")
_QUANTITY = re.compile(r"quantity|\bqty\b|\bunits?\b|\bcount\b|pieces|stock|so luong|\bsl\b|ton kho")
_MONEY = re.compile(r"\b(?:revenue|sales|turnover|income|earn\w*|spen[dt]\w*|money|value|worth|doanh (?:thu|so)|so tien|bao nhieu tien|tien|tri gia)\b")
_UNITS = re.compile(r"\b(?:quantity|units?|pieces|how many .{0,40}\bs(?:old|ell)|so luong|(?:bao nhieu|may) (?:cai|chiec|san pham|don vi))\b")
_COUNTS = re.compile(r"\b(?:how many|number of|count|so (?:don|hoa don|khach|lan)|bao nhieu (?!tien)\w+|may (?:don|hoa don|khach))\b")
_HIGH = re.compile(r"\b(?:strongest|busiest|peak|(?:chay|manh|khoe|kha) nhat)\b")
_LOW = re.compile(r"\b(?:weakest|slowest|quietest|poorest|(?:yeu|cham|e|te) nhat)\b")
_FROM_OLD = re.compile(r"\b(?:oldest|earliest|(?:cu|som|lau) nhat)\b")
_NEWEST = re.compile(r"\b(?:last|latest|recent|newest|past|previous|(?:gan|moi) (?:nhat|day)|vua (?:qua|roi)|qua|truoc)\b")
_OLDEST = re.compile(r"\b(?:first|earliest|oldest|dau(?: tien| nam)?)\b")
_PERIODS = dict(day="day|ngay", week="week|tuan", month="month|thang", quarter="quarter|quy", year="year|nam")
# One of these is a single row of a table, so "the largest order" is no total.
_ROWS = (r"orders?|invoices?|bills?|transactions?|purchases?|payments?|receipts?|deals?|contracts?|rows?|lines?|entry|entries|"
         r"don hang|don|hoa don|giao dich|dong|phieu|khoan|hop dong")
_WHO = re.compile(r"\b(?:who|ai)\b")
_PEOPLE = re.compile(r"customer|client|buyer|employee|staff|sales ?(?:person|rep|man)|seller|agent|member|student|khach|nhan vien|nguoi|ho (?:va )?ten|thanh vien|hoc sinh")
_SOLD, _BOUGHT = re.compile(r"\b(?:sold|sells?|earn\w*|ban)\b"), re.compile(r"\b(?:bought|buys?|spen[dt]s?|paid|pays?|ow(?:es|ed)|ordered|mua|chi|no|dat)\b")
_SELLER, _BUYER = re.compile("employee|staff|sales|seller|agent|nhan vien"), re.compile("customer|client|buyer|member|khach")
_PREFIXES = {"tbl", "tb", "dm", "dbo", "name", "ten", "ma", "id", "code", "no"}


def amount(question, names):
    """The place of the column that the question means when the call names none: Amount for the revenue, Quantity for the units sold.
    None if more than one is left. `names`: the columns with amounts."""
    text, plain = folded(question), [_spaced(name) for name in names]
    quantity = [i for i, name in enumerate(plain) if _QUANTITY.search(name)]
    money = [i for i, name in enumerate(plain) if i not in quantity and not _RATE.search(name)]
    found = quantity if _UNITS.search(text) else money if _MONEY.search(text) else []
    return found[0] if len(found) == 1 else None


def added(function):
    """The function for "which product sold most": the smallest line of a bill says nothing about it."""
    return "sum" if function in (None, "", "min", "max") else function


def counts(question):
    """Whether it asks how many there are."""
    return bool(_COUNTS.search(folded(question)))


def counts_of(question, name):
    """Whether a count explicitly names a linked entity, such as customers in an orders table."""
    words = _words(name)
    return bool(words and re.search(rf"\b(?:how many|number of|bao nhieu|so)(?: distinct| different| unique| luong)? {words}\b", folded(question)))


def last(ctx):
    """What the user typed last, without earlier messages and attached files."""
    return ((getattr(ctx, "typed_text", "") or "").strip().splitlines() or [""])[-1]


def order(question, time=False):
    """desc for the highest, asc for the lowest, or None. `time`: the newest counts as the highest."""
    text = folded(question)
    high, low = _HIGH.search(text), _LOW.search(text)
    return office_sorting.order(question, time=time) or ("desc" if high and not low else "asc" if low and not high else None)


def ranked(question, given=None, limit=None, time=False):
    """Whether groups or rows stand from the highest to the lowest. Asked for the lowest, small models leave the order out, or
    ask for the few highest. `given`: the order in the call."""
    asked = order(question, time)
    return (asked if asked and (not given or limit and int(limit) <= FEW) else given) != "asc"


def oldest(question):
    return bool(_FROM_OLD.search(folded(question)))


def arrange(groups, question, args, period=None):
    """The groups in the order that the question asks for, those of them to show, and notes. `groups`: [(name, figure, ...)].
    `args`: the call, with its order and limit."""
    limit = max(1, min(int(args.get("limit") or 20), 100))
    how = _periods(question, args.get("order"), args.get("limit"), len(groups) <= limit) if period else \
        "desc" if ranked(question, args.get("order"), args.get("limit")) else "asc"
    by_name = sorted(groups, key=lambda x: (x[0] is not None, str(x[0])))      # rows without a date come first, as in SQL Server
    best = sorted((g for g in by_name if g[1] is not None), key=lambda x: x[1], reverse=how != "asc")
    now = dt.date.today()
    now = {"month": f"{now:%Y-%m}", "quarter": f"{now.year}-Q{(now.month + 2) // 3}", "year": f"{now.year}"}.get(period)
    unfinished, notes = f"{now} isn't over yet, so it can't be compared with the others", []
    if how in ("desc", "asc"):
        ordered = best + [g for g in by_name if g[1] is None]
        if how == "asc" and now in [g[0] for g in ordered[:limit]]:
            notes.append(unfinished)
        return ordered, ordered[:limit], notes
    dated = [g[0] for g in best if g[0] not in (None, "(empty)")]
    if len(dated) > 2 and period and (order(question) or office_sorting.named(question)):
        notes.append(f"highest {dated[0]}, lowest {dated[-1]}")
        if dated[-1] == now:
            notes.append(unfinished)
    return by_name, by_name[:limit] if how == "oldest" else by_name[-limit:], notes


def _periods(question, given, limit, fits):
    """How groups by month stand: "newest" (the last ones, in their order), "oldest", "desc" or "asc" (by their figures).
    Small models write desc for "the last three months" as well as for "the best three". `fits`: whether all of them are shown."""
    text, asked = folded(question), order(question)
    if asked or office_sorting.named(question):
        return "newest" if fits and (not given or asked and given != asked) else asked or given or "desc"
    if _NEWEST.search(text):
        return "newest"
    if limit and not fits and question and (_OLDEST.search(text) or given == "asc"):
        return "oldest"
    return "desc" if given == "desc" and (not question or limit and int(limit) <= FEW) else "newest"


def rows(question):
    """Whether it asks for single rows, such as the largest order."""
    return bool(re.search(rf"\b(?:single|{office_sorting.MOST}|{office_sorting.LEAST})(?: \w+){{0,2}} (?:{_ROWS})\b|"
                          rf"\b(?:{_ROWS})(?: \w+){{0,4}} (?:lon|cao|nho|thap) nhat\b", folded(question)))


def period(question):
    """month for "which month was the best?" and "tháng nào ...?"."""
    text = folded(question)
    return next((name for name, words in _PERIODS.items() if re.search(rf"\b(?:which|what)(?: \w+){{0,3}} (?:{words})\b|\b(?:{words}) nao\b", text)), None)


def which(question, columns):
    """The place of the column that it asks one of: Product for "which product", Khách hàng for "khách hàng nào", or for "who"
    if there is one column of people. `columns`: for each one, the names that people may use."""
    text = folded(question)
    named = [(len(words), -i) for i, names in enumerate(columns) for words in map(_words, names)
             if words and re.search(rf"\b(?:(?:which|what)(?: \w+){{0,2}}|top \d+) {words}\b|\b{words} nao\b", text)]
    if named:
        return -max(named)[1]
    people = {i: name for i, names in enumerate(columns) if (name := " ".join(map(_spaced, names))) and _PEOPLE.search(name)} if _WHO.search(text) else {}
    for asked, role in ((_SOLD, _SELLER), (_BOUGHT, _BUYER)):
        if len(people) > 1 and asked.search(text):
            people = {i: name for i, name in people.items() if role.search(name)}
    return next(iter(people)) if len(people) == 1 else None


def rate(name):
    """Whether nobody adds up a column with this name: a price, a percentage, an age. The highest single one is meant then."""
    return bool(_RATE.search(_spaced(name)))


def _spaced(name):
    """TaxRate, tax_rate -> tax rate"""
    return folded(re.sub(r"(?<=[^\W\d_A-Z])(?=[A-Z])|_", " ", str(name)))


def _words(name):
    """How people write this name: tblOrderLines is order lines or an order line, SanPham san pham, Customer name customers."""
    words = [w for w in re.findall(r"[a-z0-9]+", _spaced(name)) if w not in _PREFIXES]
    if not words:
        return ""
    end = words[-1]
    end = end[:-3] + "(?:y|ies)" if end.endswith("ies") else end[:-1] + "(?:y|ies)" if re.search("[^aeiou]y$", end) else \
        end if end.endswith("ss") else end.removesuffix("s") + "s?"
    return r"\s*".join([*words[:-1], end])
