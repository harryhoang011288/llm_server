"""Bilingual Excel requests. Use normalized words for intent, original spans for identifiers and data."""
from dataclasses import dataclass
import re
import unicodedata

from .office_intent import LITERAL, mask_literals
from .tool_routing import NOT_A_TOTAL


def fold(text):
    """Keep original string offsets, including when users omit Vietnamese accents."""
    return "".join(unicodedata.normalize("NFD", c.lower())[0] if not c.isascii() else c.lower()
                   for c in text.replace("Đ", "D").replace("đ", "d"))


@dataclass(frozen=True)
class Request:
    operation: str
    sheet: str
    inputs: dict
    preview: bool = False

    def plan(self):
        if self.preview:
            return "data_analyze", dict(sheet=self.sheet, analysis={"kind": "preview", **self.inputs}), ()
        return self.operation, dict(sheet=self.sheet, **self.inputs), ()


_CELL = r"[a-z]{1,3}[1-9]\d{0,6}"
_LABEL = r"""(?:'[^']+'|"[^"]+"|“[^”]+”|[\w-]+)"""
_REF = re.compile(rf"(?<![\w.:])(?:({_LABEL})!)?({_CELL}(?:\s*:\s*{_CELL})?)(?![\w:]|\.\w)")
_TAB = re.compile(rf"\b(?:on|from|in|of|at|trong|tren|cua|tai|o|vao) (?:the )?"
                  rf"(?:(?:sheet|tab|worksheet|trang tinh|trang) ({_LABEL})|({_LABEL}) (?:sheet|worksheet|tab))\b")
_NO_VALUE = re.compile(r"^(?:the|each|a|my|this|is|la|co|bay|and|nay|cac|of|in|so|for|total|what|moi|ten|"
                       r"be|would|new|was|are|every|all|any|nhom|our|of|in|the|their|these|on|my|its|value|values|trong|nay|nhat|cong|la|gia|so|tien|theo|them|"
                       r"if|on|of|to|with|for|one|two|another|first|second|final|last|nhe|rows?|column|trong|tat|toan|nay|cua|sheet|here|cells?|gia|du|do|voi|only|used|grand|overall)$")
_STATS = {
    "median": r"median|trung vi",
    "mean": r"average|avg|mean|trung binh(?: cong)?|binh quan",
    "min": r"min(?:imum)?|least|lowest|shortest|smallest|cheapest|re nhat|ngan nhat|nho nhat|thap nhat|it nhat",
    "max": r"max(?:imum)?|highest|longest|dai nhat|largest|biggest|lon nhat|cao nhat|nhieu nhat",
    "distinct": r"unique|distinct|different (?:values|names|items|entries)|khac nhau|rieng biet|duy nhat|khong trung",
    "duplicates": r"duplicates?|repeated|reused|recur|repeats?|more than once|twice|bi lap|(?<!khong )trung lap|bi trung|lap lai|nhieu lan",
    "sum": r"subtotal|(?:grand |overall )?total(?:s|led|ed)?|sum|add (?:those [a-z]+ together|[a-z]+[0-9]+)|add(?: it| them| these| those)? up|altogether|combined|in all|tong(?: cong)?|"
           r"cong (?:ca|cot|don|lai|het|tat ca|giup|ho|cho|cac|tu|vung|rieng)",
    "count": r"non[ -]?blank|non[ -]?empty|filled cells|o co (?:du lieu|gia tri)|khong trong",
}
_METRICS = {name: re.compile(r"\b(?:" + aliases + r")\b") for name, aliases in _STATS.items()}
_FORMULA = re.compile(r"\b(?:formulas?|cong thuc)\b")
_AUDIT = re.compile(r"\b(?:explain|what (?:do|does)|how does|walk me through|break down|trace|check|audit|review|"
                    r"verify|look for|errors?|broken|references?|inspect|giai thich|kiem tra|ra soat|tham chieu|"
                    r"soat|nham|loi|tinh gi|lam gi|nghia la gi)\b")
_PROJECTION = re.compile(r"(?<![\w.,+-])(\d{1,5}(?:[.,]\d{1,4})?) *(?:%|percent\b|phan tram\b)")
_UP = re.compile(r"\b(?:rais(?:e|es|ed)|up|ris(?:e|es)|rose|increas(?:e|es|ed|ing)|higher|more|grow|grew|"
                 r"grows|jumped|improved|boost(?:ed)?|uplift|hike|tang|cao hon|cong them)\b")
_DOWN = re.compile(r"\b(?:cut|trimmed|cutting|dip|cat|down|drop(?:s|ped)?|fall(?:s|ing)?|fell|lose|lower(?:ed)?|decreas(?:e|ed|es|ing)|"
                   r"less|reduc(?:e|ed|tion)|discount|declin(?:e|es)|giam|bot|thap hon)\b")
_READ_CONTEXT = re.compile(r"\b(?:if|preview|model|project(?:ion|ed)?|would|what[- ]if|simulate|hypothetical|"
                           r"scenario|imagine|hypothetically|suppose|in chat|without changing|what happens|neu|gia su|gia dinh|"
                           r"du kien|xem truoc|tinh thu|mo phong|se la|thi sao|khong (?:can )?sua)\b")
_EXCLUSION = re.compile(
    r"\b(?:leav(?:e|ing) out|ignor(?:e|ing)|omit(?:ting)?|remov(?:e|ing)|skip(?:ping)?|"
    r"exclud(?:e|ing)|except|visible|hidden|only (?:the )?(?:first|last|rows)|"
    r"bo qua|loai (?:bo|tru)|ngoai tru|khong ke|an di|dang an|bi an|chi lay|chi tinh)\b")


def exclusion(text):
    return _EXCLUSION.search(fold(mask_literals(text)))


_UNSUPPORTED = re.compile(r"\b(?:excluding|except|exclude|filtered|where|visible|excluding|only (?:rows|values)|"
                          r"above|below|greater|less than|at least|at most|between|for each|per|by (?!\d)|"
                          r"(?:for|only) (?!the (?:range|values|cells))[\w-]+ (?:rows|entries)|"
                          r"neu (?!co cong thuc)|bo qua|khong tinh|chi tinh|theo|loc|ngoai tru|"
                          r"(?:lon|nho|cao|thap) hon|dieu kien|tru|chia|nhan voi|times|plus|minus|"
                          r"round|lam tron|chart|bieu do|sort|sap xep|copy|paste|verbatim|exactly|"
                          r"transcribe|nguyen van|sao chep|dan vao|highlight|to mau|pivot)\b|[=<>+*/]")
_GUIDE = re.compile(r"\b(?:how (?:do|would|should|can|could) (?:we|i|you)|how to|tips|teach|tutorial|walkthrough|"
                    r"explain how to|should i|formula (?:to|for)|what formula|write (?:a |the )?formula|"
                    r"what is (?:an?|the difference)|for example|example of|huong dan|lam sao|lam the nao|"
                    r"chi (?:minh|toi) cach|cach (?:tinh|chen|dung|tao|them|nhap|viet)|nen dung|cong thuc nao|"
                    r"hay viet|vi du|khong (?:can |duoc )?(?:dung|mo|doc|truy cap)|dung (?:mo|doc|truy cap)|"
                    r"without (?:opening|reading|using|accessing)|do not (?:read|open)|don['’]t (?:read|open)|"
                    r"cancel|never mind|scratch that|hold off|forget it|khoan|huy|de sau|khong lam nua)\b")
_READ_NOTE = re.compile(
    r"(?:[,.;!?] *| +)(?:please )?(?:(?:do not|don['’]t|without|no need to) "
    r"(?:chang(?:e|ing)|modify|modifying|edit(?:ing)?|sav(?:e|ing)|writ(?:e|ing)|touch(?:ing)?|creat(?:e|ing)|export(?:ing)?)"
    r"(?: (?:a|the|new|this|to|my|any|anything|file|copy|workbook|sheet|spreadsheet|excel|it|them|original|data|values|changes)){0,6}|"
    r"(?:don['’]t|do not) save anything,? i just need to know|"
    r"(?:leave|keep) (?:the |my )?(?:file|workbook|sheet|spreadsheet|original) (?:as is|as it is|unchanged|intact)|"
    r"(?:dung|khong|khong can) (?:chinh sua|sua|ghi|doi|thay doi|chinh|luu|tao|xuat)"
    r"(?: (?:file|tep|excel|bang|tinh|ban|goc|gi|du|lieu|nhe|nha|moi|nao|ca|thay doi|vao)){0,6}|"
    r"(?:no (?:changes|edits|file needed|workbook changes)|leave (?:the )?(?:file|sheet|workbook|data) alone|"
    r"kh[oô]i (?:luu|gui|chinh|sua) (?:gi ca|bang nha|file)|giu nguyen (?:du lieu goc|bang nhe))|"
    r"(?:don['’]t|do not) (?:update|fix|apply|edit) (?:the log|it|anything)|"
    r"(?:khoan|chua can|dung) (?:sua|cap nhat)(?: nhat ky| gi| file| nhe)?|"
    r"leave it as is|giu nguyen (?:file|tep|bang tinh)(?: goc)?(?: giup (?:minh|toi))?(?: nhe| nha)?)[.!?]*$")


def read_clause(question):
    """Separate a trailing restriction on *editing* only when planning an explicit read."""
    m = _READ_NOTE.search(fold(mask_literals(question)))
    return question[:m.start()] if m else question


def _name(text, match):
    n = match.lastindex
    return text[match.start(n):match.end(n)].strip("'“”\"")


# A question about one column is made of polite words, a calculation and the column's name. Whatever is neither of the
# first two belongs to the name. So "Tổng doanh thu của Hà Nội" asks for a column that doesn't exist, and normal chat
# answers it, instead of a total that ignores the condition.
_FILE = (r"(?:files?|sheet|table|spreadsheet|workbook|document|attachment|data|excel|csv|tệp|bảng tính|bảng|trang tính|"
         r"dữ liệu|số liệu|danh sách)")
_ME = r"(?:tôi|mình|em|anh|chị)"
_LEAD = (
    r"hi|hello|please|now|then|and|so|the|my|our|(?:what|how) about|(?:can|could|would|will) you|"
    r"i (?:want|need|would like)(?: you)? to(?: know| see)?|i need|(?:tell|give|show) me|get|find|calculate|compute|"
    r"(?:the )?same (?:file|sheet|table|workbook)|"
    r"work out|figure out|report|show|list|what(?:['’]?s| is| are| was| were)?|how much (?:is|are|was|were)|"
    r"how much (?:money )?did (?:we|i) [a-z ]{2,30}\?|"
    rf"(?:in|from|using) (?:(?:the|this|my|attached) )*{_FILE}(?: file)?",
    r"xin|hãy|còn|vui lòng|làm ơn|nhờ|bạn|có thể|bây giờ|giờ|liệt kê|cần|"
    rf"(?:tính|tìm|xem|báo)(?: (?:giúp|giùm|hộ|cho)(?: {_ME})?)?|(?:cho|giúp|giùm|hộ|nhờ) {_ME}|{_ME} (?:cần|muốn)|biết|hỏi|"
    rf"(?:trong|từ|ở|theo|dựa vào) {_FILE}(?: {_FILE})?(?: (?:này|đó|đính kèm|trên))*")
_TAIL = (
    r"please|thanks|thank you|here|now|for me|overall|is|are|column|(?:in|as) (?:the )?(?:chat|text)|"
    r"(?:and|then) (?:tell me|let me know|answer|reply|report(?: it)?)|"
    rf"(?:in|from|of|on) (?:(?:the|this|that|my|our|attached) )*{_FILE}(?: file)?",
    r"(?:là |hết |bằng |được )?bao nhiêu|thì sao|được không|thôi|nhé|luôn|bằng chữ|(?:ở|tại) đây|trong (?:đoạn )?chat|"
    rf"(?:giúp|giùm)(?: {_ME})?|cho {_ME} (?:biết|xem)|(?:rồi|và) (?:báo|cho)(?: lại)?(?: {_ME})?(?: biết)?(?: (?:tổng|kết quả))?|"
    rf"(?:trong|từ|của|ở|trên) {_FILE}(?: {_FILE})?(?: (?:này|đó|đính kèm|trên))*")
_PARTICLES = rf"nha|ạ|à|với|đi|hộ(?: {_ME})?|cho {_ME}"  # without accents these can be nhà, vòi, họ or the name Minh
_LINK = r"(?: (?:of|cua|for|cho|the|all|cac|values (?:of|in)|gia tri (?:cua|trong)|cot|column)(?= ))*"
_COLUMN = r"""(?:'[^']+'|"[^"]+"|“[^”]+”|[^\W_](?:[^?!;:,"“”\n.]|\.(?=\S))*)"""
# Words that join a condition, a group or a second column to the name. Other steps and normal chat handle those.
_JOINED = re.compile(
    r"\b(?:and|or|then|by|per|each|with|without|for|on|in|of|from|to|at|than|only|not|except|excluding|where|when|which|"
    r"who|whose|why|how|if|it|them|this|that|these|those|is|are|was|were|sheet|tab|file|và|hoặc|rồi|theo|từng|mỗi|với|cho|"
    r"của|trong|trên|ở|tại|từ|đến|chỉ|riêng|trừ|khi|nếu|có|không|là|nào|ai|gì|này|đó|(?:các|những) (?:dòng|hàng|ô)|"
    r"trang (?=\S)|goes)\b|[=<>*]")
_JOINED_PLAIN = re.compile(r"\b(?:va|hoac|roi|theo|tung|moi|voi|cho|cua|trong|tren|tu|den|rieng|khi|neu|co|khong|la|nao)\b")
_NO_NAME = re.compile(r"(?:rows?|cells?|columns?|records?|dòng|hàng|cột|ô)(?: \d+)?|grand|overall|[\W\d]+|"
                      # "Lớn nhất lên đầu" sorts
                      r"(?:.* )?(?:first|last|(?:lên|len) (?:đầu|dau|trên|tren|trước|truoc)|(?:xuống|xuong) (?:cuối|cuoi|dưới|duoi))"
                      r"|trước|truoc|sau|đầu(?: tiên)?|dau(?: tien)?|cuối(?: cùng)?|cuoi(?: cung)?")


_NOT_A_SUM = re.compile(rf"\bcông\b|\b{NOT_A_TOTAL}")  # "công nợ" (debt) isn't "cộng" (add)


def _lower(text):
    return "".join(c.lower()[:1] for c in text)


def _is_name(name):
    low = _lower(name)
    return not (_JOINED.search(low) or name.isascii() and _JOINED_PLAIN.search(low) or _NO_NAME.fullmatch(low))


def names_someone(end, text):
    """"cho Minh" is about a person and "for US" about a country, "cho mình" and "for us" are polite. Capitals alone tell."""
    return not text.isupper() and bool(re.search(r"\b(?:Anh|Em|Minh|Chi|Chị|US)\b", end))


def _frame(text):
    """(start, end) of a question without its polite words."""
    low = _lower(text)
    plain = low.isascii()
    lead, tail = ("|".join((en, fold(vi) if plain else vi)) for en, vi in (_LEAD, _TAIL))
    lead = re.compile(rf"(?:{lead})(?:[ ,.:!]+|$)")
    tail = re.compile(rf"(?:^|[ ,.!?]+)(?:{tail if plain else tail + '|' + _PARTICLES})[ .!?]*$")
    start, end = len(low) - len(low.lstrip(" ,.:")), len(low.rstrip(" .!?"))
    while m := lead.match(low, start):
        start = m.end()
    while (m := tail.search(low[start:end])) and not names_someone(text[start+m.start():end], text):
        end = start + m.start()
    return start, end


def _without_wrong_sums(text, words):
    """The words, where "công" and "tổng quan" no longer look like "cộng" and "tổng". Every position stays."""
    body = list(words)
    for m in _NOT_A_SUM.finditer(_lower(text)):
        body[m.start()+1] = "\1"
    return "".join(body)


def _match(pattern, text, words):
    """Match a question without its polite words. The groups of the result are spans in `text`."""
    start, end = _frame(text)
    m = re.fullmatch(pattern, _without_wrong_sums(text, words)[start:end])
    return m and {k: (start + m.start(k), start + m.end(k)) for k, v in m.groupdict().items() if v}


_ANY_METRIC = "|".join(_STATS.values())


def _two_readings(text, words):
    """Without accents "tong cong no" can be "tổng cộng nợ" or "tổng công nợ"."""
    return text.isascii() and re.search(r"\b(?:tong|binh) cong\b(?! cot\b)", words)


def _operand(text, words):
    """Where the only column of a question is: (start, end)"""
    first = _match(rf"(?:{_ANY_METRIC})(?P<link>{_LINK}) (?P<name>{_COLUMN})", text, words)
    last = _match(rf"(?:(?:cot|column|the) )?(?P<name>{_COLUMN})(?<! the)(?<! an)(?: column)? (?!tong$)(?:{_ANY_METRIC})", text, words)
    if first and last and not re.search(r"cot|column", words[slice(*first["link"])] if "link" in first else ""):
        return  # "tổng doanh thu trung bình"
    if _two_readings(text, words):
        return
    found = first or last
    return found and found["name"]


def one_sum(question):
    """Whether it asks for nothing but one sum or average, with or without the name of a column."""
    text = unicodedata.normalize("NFC", question).strip()
    words = fold(text)
    if _match(rf"{_STATS['sum']}|{_STATS['mean']}", text, words) is not None:
        return True
    span = _operand(text, words)
    name = span and _cut(text, span).casefold()
    return bool(name) and _is_name(name) and not re.match(r"số (?!tiền|lượng)", name)  # "tổng số nhân viên" is a count


_IF = re.compile(r"\b(?:if|suppose|assuming|neu|gia su)(?: that)? (?:(?:the|all|every|each|cot|column|moi|tung|cac) )*")
_AROUND = re.compile(r"(?:(?:what|would|will|happens?|be|is|the|new|to|it|by|then|please|here|thi|con|la|bao nhieu|sao|se|"
                     r"ra sao|the nao|nhe|nha|tinh|(?:on|for|cho|tren) (?:each|every|all|moi|tung|tat ca) (?:order|item|row|record|"
                     r"don(?: hang)?|dong|hang)s?)(?: +|$))*")
_WE = re.compile(r"(?:we|i|they|minh|toi|ta|chung (?:ta|toi|minh))? *")
_CHANGED_BY = re.compile(r" (?:(?:the|all|cot|column) )*(.+?)(?: column)?(?: (?:by|them|di|len|xuong|khoang|about))* (?=\d)")


def _changed(words):
    """Where the column is in "What would the total be if Sales rose 10%?" and "What if we cut Sales by 10%?": (start, end)"""
    cue = _IF.search(words)
    verb = min((m.span() for p in (_UP, _DOWN) for m in p.finditer(words, cue.end())), default=None) if cue else None
    if not verb:
        return
    start, end = cue.end(), verb[1]
    if _WE.fullmatch(words, start, verb[0]):
        if not (m := _CHANGED_BY.match(words, end)):
            return
        (start, end), name = m.span(1), m[1]
    else:
        name = re.sub(r"(?: (?:column|values?|is|are|was|were|would|will|goes|went|se|duoc|bi|to))*$", "", words[start:verb[0]].rstrip())
    rest = words[:cue.start()] + " " + words[end:]
    for pattern in (_PROJECTION, *_METRICS.values()):
        rest = pattern.sub(" ", rest)
    if re.fullmatch(_COLUMN, name) and not re.search(r"(?<!\w)\d", name) and _AROUND.fullmatch(
            " ".join(re.sub(r"[.,?!]", " ", rest).split())):
        return start, start + len(name)


def _cut(text, span):
    return text[slice(*span)].strip("'“”\" ")


def _target(text, words):
    refs = list(_REF.finditer(words))
    tabs = list(_TAB.finditer(words))
    if len(refs) > 1 or len(tabs) > 1:
        return
    area = sheet = ""
    body = words
    if refs:
        ref, = refs
        area = ref[2].replace(" ", "").upper()
        if ref[1]:
            prefix = words[:ref.start()].rstrip()
            if prefix and not re.search(
                    r"\b(?:of|from|in|for|on|at|across|range|values|cells?|inside|within|using|over|up|check|audit|"
                    r"sum|mean|total|median|average|add|review|explain|through|and|column|vung|o|tu|"
                    r"tai|tren|trong|cua|cho|cot|bang|day|tong|cong|gia tri|cac|kiem tra|trung binh|trung vi)$", prefix):
                return
            sheet = text[ref.start(1):ref.end(1)].strip("'“”\"")
        body = words[:ref.start()] + " "*len(ref[0]) + words[ref.end():]
        if not sheet and (short := re.match(rf"\s+on ({_LABEL})(?=[?,.!]| (?:please|add up|come to|amount to)|$)", words[ref.end():])):
            sheet = text[ref.end()+short.start(1):ref.end()+short.end(1)].strip("'“”\"")
            body = body[:ref.end()] + " "*len(short[0]) + body[ref.end()+short.end():]
    if tabs:
        if sheet:
            return
        tab, = tabs
        sheet = _name(text, tab)
        body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
    if "!" in re.sub(r"!(?=\s|$)", "", body) or re.search(r"\b(?:sheet|tab|worksheet|trang tinh) [\w-]+\b", body):
        return
    column = ""
    if not area and not sheet and (tab := re.search(
            rf"\b(?:on|ben) ({_LABEL})(?= (?:and|roi|please)|[.?!]|$)", body)):
        if tab[1] not in ("screen", "top", "average", "file", "time", "here"):
            sheet = _name(text, tab)
            body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
    if not area:
        shown = "".join(t if w != " " else " " for t, w in zip(text, body))  # without the sheet
        span = _changed(body) if _PROJECTION.search(body) else _operand(shown, body)
        if not span:
            return
        column = _cut(text, span)
        if not (LITERAL.fullmatch(text[slice(*span)]) or len(column) > 1 and _is_name(column)):
            return
        body = body[:span[0]] + " " * (span[1] - span[0]) + body[span[1]:]
    return sheet, area, column, " ".join(body.split())


def _scenario(body, area, column):
    body = re.sub(r"\b(?:how much more|how much less|how much would we save|would we save|don['’]t round)\b",
                  lambda m: "would" if "would" in m[0] else "", body)
    amounts = list(_PROJECTION.finditer(body))
    up, down = _UP.search(body), _DOWN.search(body)
    if len(amounts) != 1 or bool(up) == bool(down) or not _READ_CONTEXT.search(body):
        return
    # A change to one field cannot project a different field. The target
    # span is already removed, leaving only a possible second operand.
    if re.search(r"\b(?:happens? to|impact on|affect|change in|anh huong (?:den|toi)) "
                 r"(?!(?:the )?(?:total|mean|average|min|max|sum|if)\b)[\w-]+", body):
        return
    pct = amounts[0]
    rest = body[:pct.start()] + " " + body[pct.end():]
    if re.search(r"\d|%|[=<>+*/]|\b(?:except|where|excluding|only rows|if only|filter|loc|profit|margin|"
                 r"loi nhuan|thue|tax|only (?:the|a|some)|(?:for|on) (?!the |all |every )\w+ (?:orders|rows|items)|"
                 r"unpaid|paid|visible|hidden|filtered|grouped|group by|theo tung|for each|ngoai tru|chi (?:lay|tinh|cac)|tren tung|median|trung vi|compound|each year|per month|"
                 r"each month|hang thang|plus|minus|profit|net|balance|unchanged|constant|fixed|flat|stays|same|giu nguyen|khong doi|save|luu|ghi|cap nhat|export|apply|update|write|tao|chinh sua)\b", rest):
        return
    return dict(kind="scenario", arithmetic=True, percent=float(pct[1].replace(",", ".")) * (-1 if down else 1),
                **({"range": area} if area else {"column": column}))


_GROUP = re.compile(
    r"\b(sum|total|average|mean|median|cong|tong|trung binh|trung vi) (?:of |cot )?([\w-]+) "
    r"(?:per|by|for each|theo(?: tung)?|cho moi) ([\w-]+)\b|"
    r"\b([\w-]+) (trung binh|trung vi) (?:cua|cho) moi ([\w-]+)\b")
_PER = re.compile(r"\b(?:per|by|for each|theo|(?:cua|cho) (?:moi|tung))\b")
_SUM_OR_MEAN = r"(?P<metric>sum|total|average|mean|median|cong|tong|trung binh|trung vi)"
_EACH = r"(?:(?:per|by|for each|theo(?: tung)?|(?:cua|cho) (?:moi|tung)) (?:cot |column )?)"


def _grouped(text, words):
    """One named summary per header, explicitly requested inline."""
    if not re.search(r"\b(?:in chat|here|as text|trong chat|tai day|o day|cuoc tro chuyen|bang chu)\b", words):
        return
    if len(_PER.findall(words)) != 1:
        return
    m = (_match(rf"{_SUM_OR_MEAN}{_LINK} (?P<name>{_COLUMN}) {_EACH}(?P<group>{_COLUMN})", text, words) or
         _match(rf"(?P<name>{_COLUMN}) {_SUM_OR_MEAN} {_EACH}(?P<group>{_COLUMN})", text, words))
    if not m:
        return
    column, group = _cut(text, m["name"]), _cut(text, m["group"])
    if min(len(column), len(group)) < 2 or not (_is_name(column) and _is_name(group)) or (
            column.casefold() == group.casefold()):
        return
    metric = {"average": "mean", "mean": "mean", "trung binh": "mean", "median": "median", "trung vi": "median"}
    analysis = dict(kind=metric.get(words[slice(*m["metric"])], "sum"), column=column, group_by=[group], arithmetic=True)
    return Request("data_analyze", "", dict(analysis=analysis)).plan()


_SPOKEN_RANGE = re.compile(
    r"(?<![\w:])([a-z]{1,3})([1-9]\d{0,6}) (?:through|to|den(?: het)?)(?: cell| o)? \1([1-9]\d{0,6})(?![\w:])")


def spoken_range(text):
    words = fold(text)
    if match := _SPOKEN_RANGE.search(words):
        if int(match[2]) > int(match[3]) or mask_literals(text)[match.start():match.end()] != text[match.start():match.end()]:
            return text
        return text[:match.start()] + f"{match[1]}{match[2]}:{match[1]}{match[3]}" + text[match.end():]
    return text


_SUBSET = re.compile(
    r",? (?:where |when |if |(?:only )?(?:for|on) (?:the )?(?:rows|orders|records) (?:where|with) |"
    r"(?:chi )?(?:tinh )?(?:(?:cho|voi|cua|trong) )?(?:cac |nhung )?(?:dong|hang|don hang|don) (?:ma |co )?|"
    r"khi |voi dieu kien |neu )(?P<condition>.+)$")
_GROUP_FIRST = re.compile(
    rf"(?:(?:for|in) each |(?:o |voi |cho |theo )?(?:tung|moi) (?:nhom )?)({_LABEL})(?: category)?(?:,| thi)? ")
_FILTER_FIRST = re.compile(
    r"(?:(?:only )?for (?:the )?(?:orders|rows|records) (?:where|with)|"
    r"(?:neu )?(?:chi )?(?:tinh|xet|lay) (?:cac |nhung )?(?:dong|don|don hang|hang) co) (.+?)(?:,| thi) ")
_GROUP_BY = re.compile(
    rf",? (?:by|per|for each|in each|broken down by|theo(?: tung)?|cho (?:tung|moi)|cua (?:tung|moi)) "
    rf"(?:the |cot )?({_LABEL})(?: column| category)?$")
_ASK = re.compile(
    r"(?:(?:what(?: is| are| does|['’]s)|how much(?: is| was| does)?|what do we get for|give me|get me|tell me|show me|i need|just need|"
    r"figure out|work out|check|find|calculate|compute|cho (?:toi|minh) (?:biet|xem|xin)|"
    r"lay|tinh|xem|tim|dem) (?:(?:giup|ho|cho|gium) (?:minh|toi|em) )?){0,2}")
_SUMMARY = re.compile(
    rf"(?:the |our |gia tri )?({'|'.join(_STATS[k] for k in ('sum','mean','median','max','min'))}) "
    r"(?:(?:giup|ho|cho|gium) (?:minh|toi|em) )?(?:of |for |in |across |cua |trong )?(?:the |our )?"
    rf"(?:column |cot )?({_LABEL})(?: column| figure| value)?")
_POST_SUMMARY = re.compile(
    rf"(?:the |our |cot )?({_LABEL})(?: column)? (?:is |co gia tri |la )?"
    r"(total|totals|average|mean|median|adds? up to|trung binh|binh quan|trung vi|cao nhat|thap nhat|lon nhat|nho nhat)")
_DISTINCT = re.compile(
    r"(?:(?:how many|count|number of) (?:different|distinct|unique) (?:values?|entries|names?) "
    r"(?:(?:do we have|are there|are used) )?(?:in|for) (?:the )?(?:column |cot )?|"
    r"(?:so |bao nhieu )?gia tri (?:khac nhau|khong trung|rieng biet) (?:trong |o )?(?:cot )?)"
    rf"({_LABEL})(?: column)?|(?:cot )?({_LABEL}) co (?:may|bao nhieu) (?:gia tri )?(?:khac nhau|rieng biet|khong trung)")
_REPLY = re.compile(
    r",? (?:here|in chat|right here|in this chat|as text|trong chat|ngay day|o day|tai day|"
    r"(?:la |bang )?(?:bao nhieu|may)(?: vay| nhi| the)?|(?:la )?gi)$")


def _summary(text, words):
    """Bind one complete column calculation, including a group or a row condition."""
    from .office_excel_filters import predicates
    if _two_readings(text, words):
        return
    words = _without_wrong_sums(text, words)
    end = len(words.rstrip("?!., "))
    options = {}
    vi = bool(re.search(r"\b(?:dong|hang|cot|khi|voi|tinh|neu|don)\b", words))
    start = 0
    if group := _GROUP_FIRST.match(words):
        if _NO_VALUE.fullmatch(group[1]):
            return
        options["group_by"] = [_name(text, group)]
        start = group.end()
    elif condition := _FILTER_FIRST.match(words):
        if not (rules := predicates(text[slice(*condition.span(1))], vi)):
            return
        options.update(rules)
        start = condition.end()
    ask = _ASK.match(words, start).end()
    # Each suffix must consume an entire qualifier. Never leave an unmatched
    # comparison for the looser single-column grammar to silently ignore.
    for _ in range(4):
        body = words[ask:end]
        if m := _REPLY.search(body):
            end = ask + m.start()
        elif "group_by" not in options and (m := _GROUP_BY.search(body)):
            if _NO_VALUE.fullmatch(m[1]) or (m[0].startswith(" per ") and m[1] in (
                    "unit", "day", "hour", "month", "year", "person", "order", "record", "row")):
                return
            options["group_by"] = [_name(text[ask:end], m)]
            end = ask + m.start()
        elif "filters" not in options and (m := _SUBSET.search(body)):
            rule = predicates(text[ask+m.start("condition"):end], vi)
            if not rule:
                return
            options.update(rule)
            end = ask + m.start()
        else:
            break
    body = words[ask:end]
    if m := _SUMMARY.fullmatch(body):
        stat, index = m[1], 2
    elif m := _POST_SUMMARY.fullmatch(body):
        stat, index = m[2], 1
    elif m := _DISTINCT.fullmatch(body):
        stat, index = "distinct", m.lastindex
    else:
        return
    if (_NO_VALUE.fullmatch(m[index]) or re.fullmatch(_CELL, m[index]) or len(m[index]) <= 1
            or m[index] in ("tabs", "columns", "sheets", "worksheets", "records", "dong", "hang", "trang", "cot")):
        return
    col = text[ask+m.start(index):ask+m.end(index)].strip("'“”\"")
    kind = next((key for key, pattern in _METRICS.items() if pattern.fullmatch(stat)), "sum")
    return dict(kind=kind, column=col, arithmetic=True, **options)


def intent_words(text):
    # Khoản is a noun (amount or item), khoan can suspend an action.
    # Preserve character offsets and literal header names for extraction.
    return fold(re.sub(r"\bkhoản\b", "items", text, flags=re.I))


def conversational(question):
    """A calculation or review must have a single explicit operand and preserve its qualifiers."""
    if len(question) > 1800:
        return
    text = spoken_range(read_clause(unicodedata.normalize("NFC", question).strip()))
    words = intent_words(text)
    if exclusion(text):
        return
    if summary := _summary(text, words):
        return Request("data_analyze", "", dict(analysis=summary)).plan()
    # A profile or an unconditional aggregate cannot answer a request about a
    # subset. Keep the operation read-only and ask for a precise condition.
    if re.search(r"\b(?:that (?:are|were|have)|still (?:open|pending|active)|only (?:those|the ones)|"
                 r"for (?:orders|rows|records) with|cac (?:dong|don|hang) (?:dang|con|co)|"
                 r"nhung (?:dong|don|hang) (?:dang|con|co))\b", words):
        return
    if (_GROUP_FIRST.match(words) or _FILTER_FIRST.match(words) or re.search(
            r"\b(?:where|when(?! you add )|(?<!truoc )khi|voi dieu kien|cac don co|nhung don co)\b", words)) and not (
            _FORMULA.search(words) or _PROJECTION.search(words)):
        return
    if not (_FORMULA.search(words) or _PROJECTION.search(words) or _GROUP.search(words) or any(p.search(words) for p in _METRICS.values())):
        return
    if _PROJECTION.search(words):
        if re.search(r"\b(?:unchanged|stays?|held|fixed|constant|giu nguyen|khong doi|no change)\b", words):
            return
        words = re.sub(r"\b(?:thay doi (?:the nao|ra sao)|would we save|we['’]d save|without editing|do not apply it|don['’]t apply it|"
                       r"don['’]t update the log|chua ap dung vao file|no export|dung cap nhat nhat ky)\b",
                       lambda m: ("would" if "save" in m[0] else "").ljust(len(m[0])), words)
    if _GUIDE.search(words) or re.search(r"\b(?:tong quan|conceptually|lesson|steps|can.t see)\b", words) or re.search(
            r"\b(?:save|export|write|insert|put|create|add a|chart|edit|replace|update|nhap|viet|chen|sua|doi|"
            r"ghi vao|tao|luu|xuat (?!hien)|cong thuc (?:can|nen)|script|code|macro|xlsx|csv|tsv|"
            r"can you (?:teach|show me how)|have to|should|could i|asked|translated?|dich|khong can|dung lam)\b", words):
        return
    for literal in LITERAL.finditer(text):
        if not (text[literal.end():].startswith("!") or re.search(
                r"\b(?:column|cot|sheet|trang|tab|trang tinh) $", words[:literal.start()]) or
                re.match(r" (?:column|sheet|tab)\b", words[literal.end():])):
            return
    if _PROJECTION.search(words) and _GROUP.search(words):
        # Require an explicit percentage, direction, column and grouping header.
        match = re.fullmatch(r"(?:show (?:me )?|what is (?:the )?|tinh |cho (?:toi|minh) biet )?"
                             r"(?:sum|total|tong) (?:of |cot )?([\w-]+) (?:by|per|theo) ([\w-]+) "
                             r"(?:after (?:an? )?|sau khi )(?:(tang|giam) )?(\d{1,4}(?:[.,]\d{1,4})?) *%"
                             r"(?: (increase|decrease))?(?: in chat| trong chat)?[.?!]?", words)
        if match and bool(match[3]) != bool(match[5]):
            amount = float(match[4].replace(",", "."))
            if (match[3] or match[5]) in ("decrease", "giam"):
                amount *= -1
            analysis = dict(kind="sum", column=text[slice(*match.span(1))], group_by=[text[slice(*match.span(2))]],
                            percent_change=amount, arithmetic=True)
            return Request("data_analyze", "", dict(analysis=analysis)).plan()
        return
    if grouped := _grouped(text, words):
        return grouped
    target = _target(text, words)
    if not target:
        return
    sheet, area, column, body = target
    if re.search(r"\b(?:tabs?|sheets?|worksheets?|trang tinh|column names|column count|tieu de cot|ten cot)\b", body):
        return
    if _FORMULA.search(body):
        if not area or not _AUDIT.search(body) or re.search(
                r"[=<>]|\b(?:set|enter|type|add|place|dat|dien|ghi|verbatim|nguyen van|chinh xac|as written)\b", body):
            return
        analysis = dict(kind="formulas", cell=area)
    elif _PROJECTION.search(body):
        analysis = _scenario(body, area, column)
        if not analysis:
            return
    else:
        if "column" in body and area or re.search(r"\b(?:unpaid|paid|outstanding|pending|overdue|completed|only (?:the|a|some)|difference|khoang chenh|how many .*? (?:are|have) (?:negative|positive)|"
                                                r"most often|ratio|fraction|grouped|group by|divided|and then|including|other than|"
                                                r"first occurrence|repeated entries|what percent|which cell|which order|o nao|voi dieu kien|moi dong|cho tung|cua moi|bao nhieu .* (?:am|duong))\b", body):
            return
        metrics = [name for name, pattern in _METRICS.items() if pattern.search(body)]
        if re.search(r"\b(?:no repeats|deduplicated list|(?:list|get|show) (?:the )?(?:unique|distinct)|"
                     r"(?:lie[t]? ke|danh sach) .{0,45}(?:khong trung|duy nhat|loc trung))\b", body):
            if re.search(r"\b(?:count|dem|how many|bao nhieu)\b", body):
                return
            metrics = ["unique"]
            body = re.sub(r"\b(?:one per line|loc trung)\b", " ", body)
        if len(metrics) > 1 and re.search(r"\b(?:in total|total number|how many|tong cong|bao nhieu)\b", body):
            metrics = [name for name in metrics if name != "sum"]
        if not metrics and area and re.search(r"\b(?:add|cong|how many \w+ did (?:we|you) (?:sell|ship|buy))\b", body):
            metrics = ["sum"]
        body = re.sub(r"\b(?:for me|for us|on average|in all|per trip on average)\b", " ", body)
        if not metrics or _UNSUPPORTED.search(body) or re.search(r"\d|%|\b(?:if|which row|difference|each|"
                r"excluding|skip|unless|on|minus|hoan tat|cho cac dong|cong them|tung dong|giu lai|chi cac|duoi|sau khi|nhung dong)\b", body):
            return
        if re.search(r"\bfor\b", body) and not re.search(r"\bfor(?: the)?(?: range| cells| values)?(?: in)?(?: here| is| please)? *[.?!]*$", body):
            return
        if area and ":" in area:
            analysis = dict(kind="range", range=area, statistics=metrics, arithmetic=True)
        elif column and len(metrics) == 1:
            analysis = dict(kind=metrics[0], column=column, arithmetic=True)
        else:
            return
    return Request("data_analyze", sheet, dict(analysis=analysis)).plan()


_INSERT = (r"(?:add|insert|place|enter|put|write|set|use|apply|type|chen|nhap|dien|viet|dat|ghi|them|gan|"
           r"go|dua|ap dung|tao|create|set up|save|luu|thiet lap|cho)")
_EXPRESSION = re.compile(rf"=(?:[a-z]+\([^()]*\)|{_CELL} *[-+*/] *{_CELL})(?!\w)")
_OVERWRITE = re.compile(
    r"\b(?:text|literal|verbatim|plain|exact string|as written|chuoi|van ban|nguyen van|ky tu|"
    r"teach|instructions?|without|how to|how do|help me understand|instead of|don't|do not|dung sua)\b")


def mentions_formula(question):
    return bool(_FORMULA.search(fold(mask_literals(question))))


def formula_edit(question):
    """One explicit insertion, always validated again against the worker formula grammar."""
    if len(question) > 1000:
        return
    text = question.strip().rstrip(".!?")
    words = fold(text)
    inferred = "=" not in words
    if inferred:
        # Require a formula request, an explicit destination and exactly one
        # simple expression. Keep unmatched words for the full grammar below.
        if not re.search(r"\b(?:formula|cong thuc)\b", words):
            return
        operations = {
            "SUM": "sum|sums|total|totals|tong", "AVERAGE": "averages?|trung binh",
            "MIN": "min(?:imum)?|smallest|nho nhat", "MAX": "max(?:imum)?|largest|lon nhat",
        }
        operators = {"+": r"\+|plus|cong", "-": "minus|tru|-", "*": r"\*|times|nhan(?: voi)?",
                     "/": "/|divided by|chia(?: cho)?"}
        address = rf"(?:cell |o )?({_CELL})"
        pair = rf"{address} *({'|'.join(operators.values())}) *{address}"
        product = rf"(multipl(?:y|ies)|divides?) {address} by {address}"
        total = (rf"({'|'.join(operations.values())}) (?:of |cua )?(?:the )?(?:cells |range |vung |tu |from )?"
                 rf"{address}(?: *: *| (?:to|through|den|toi) ){address}")
        action = r"(?:(?:that|to|de|for) )?(?:(?:calculates?|finds?|tinh|lay) )?(?:the )?"
        m = re.search(rf"\b{action}(?:{total}|{pair}|{product})\b", mask_literals(words))
        if not m:
            return
        if m[1]:
            func = next(key for key, pattern in operations.items() if re.fullmatch(pattern, m[1]))
            code = f"={func}({m[2]}:{m[3]})"
        elif m[4]:
            op = next(key for key, pattern in operators.items() if re.fullmatch(pattern, m[5]))
            code = f"={m[4]}{op}{m[6]}"
        else:
            code = f"={m[8]}{'*' if m[7].startswith('mult') else '/'}{m[9]}"
        text = text[:m.start()] + code.upper() + text[m.end():]
        words = fold(text)
    expr = list(_EXPRESSION.finditer(words))
    if len(expr) != 1 or _OVERWRITE.search(words):
        return
    match, = expr
    if mask_literals(text)[match.start()] == " " or re.search(
            r"\b(?:cancel|maybe|example|did|if|don't|avoid|do not|not|never|vi du|khong nen|dung lam|khoan|huy)\b", words):
        return
    expression = text[match.start():match.end()]
    if "(" not in expression:
        expression = expression.replace(" ", "")
    body = words[:match.start()] + " "*len(match[0]) + words[match.end():]
    # Identify sheet labels before references, since a tab can be named Q1.
    tabs = list(re.finditer(_TAB.pattern.removesuffix(r"\b") + r"(?=$|[\s,])", body))
    sheet = ""
    if tabs:
        if len(tabs) != 1:
            return
        tab, = tabs
        sheet = _name(text, tab)
        body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
    elif tab := re.search(rf"(?<=[0-9]) (?:on|cua|tren) ({_LABEL})(?=$| (?:so|de|to calculate) )", body.rstrip()):
        sheet = _name(text, tab)
        body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
    refs = list(_REF.finditer(body))
    if len(refs) != 1 or ":" in refs[0][2]:
        return
    ref, = refs
    if ref[1]:
        if tabs or sheet:
            return
        sheet = text[ref.start(1):ref.end(1)].strip("'“”\"")
    # Keep both operand positions. Extra clauses, examples and tentative edits cannot pass this grammar.
    for a, b, token in sorted(((match.start(), match.end(), " EXPR "), (ref.start(), ref.end(), " DEST ")), reverse=True):
        body = body[:a] + token + body[b:]
    body = " ".join(body.replace(",", " ").replace(":", " ").split())
    body = re.sub(r"\b(?:giup|ho|cho) (?:minh|toi|em|anh|chi)\b", "", body)
    body = re.sub(r"(?: (?:nhe|nha|a|voi|please|duoc khong|in the workbook|trong tep excel))+$", "", " ".join(body.split()))
    # Additional operations, qualifications and quoted instructions must be clarified, not discarded.
    if re.search(r"[;=<>%]|[0-9]|\b(?:and (?!leave it as a formula)|then|also|roi|va|but|except|fill|copy|"
                 r"when|once|after|pending|approval|approved|until|only|unless|or|hoac|duyet|sau khi|sheets?|"
                 r"worksheets?|tabs?|rows?|columns?|trang tinh|theo dieu kien|blank|before|later|tomorrow|wait|"
                 r"sort|chart|bold|format|to mau|in dam|dinh dang|sao chep|where|unless|neu|khi|"
                 r"excluding|filtered|visible|hidden|nonzero|nonempty|skip|ignore|round|exclude|bo qua|tru khi|lam tron|"
                 r"without|instead|another|different|else|overwrite|not|cancel|dont|khong|chua|dung thay)\b", body):
        return
    lead = r"(?:(?:please|(?:can|could|would) you|i need you to|ban|vui long|hay|nho ban|co the) ){0,3}"
    target = r"(?:(?:into|in|at|to|vao|tai|o|trong|cho) )?(?:cell |o )?DEST"
    formula = r"(?:the |a |mot )?(?:live |working |excel )?(?:formula|cong thuc)"
    value = (r"(?:(?:the |a |mot )?(?:live |working |excel |multiplication |addition |subtraction |division )?"
             r"(?:formula|calculation|cong thuc|phep tinh)(?: excel| nhan)? )?EXPR")
    # "For open orders" and "as a formula for paid invoices" constrain a
    # write. Only consume explicit formula semantics or a calculation label.
    metric = (r"(?:an? |the )?(?:live )?(?:combined |total |average |minimum |maximum |highest |lowest |"
              r"largest |smallest |cheapest |first (?:order|trip)['’]s )?"
              r"(?:amount|cost|total|income|revenue|price|profit|margin|balance|budget|fare|result|"
              r"quantity(?: ordered)?|value|average|km per litre|"
              r"(?:share|ratio|percentage)(?: of [a-z]+ (?:taken|used|sold|booked|occupied))?)")
    vi_metric = (r"(?:(?:tong|gia(?: cuoc)?|doanh thu|chi phi|so luong|thanh tien|loi nhuan|lai|"
                 r"ngan sach|so du|gia tri|ket qua)(?: (?:[a-z]+ )?(?:trung binh|cao nhat|thap nhat|lon nhat|nho nhat|re nhat))?|"
                 r"(?:ty le|phan tram)(?: [a-z]+ (?:da )?(?:co nguoi )?(?:dang ky|su dung|dat|mua))?|"
                 r"(?:so )?(?:km|lit|kg) (?:di duoc )?(?:moi|tren) (?:lit|km|kg))")
    if "/" in expression:
        metric = (rf"{metric}(?: (?:rate|ratio|percentage|per (?:unit|item|person|order|day|product)))?")
        vi_metric = (rf"(?:ty (?:suat|le) )?{vi_metric}"
                     r"(?: (?:tren )?moi (?:don vi|san pham|nguoi|ngay|don hang))?")
    description = rf"(?:{metric}|{vi_metric})"
    tail = (r"(?: (?:as|lam|duoi dang|giu duoi dang|and leave it as) (?:an? |the )?(?:working |excel )?"
            rf"(?:formula|cong thuc)(?: chay duoc| for a cross-check| theo doi {vi_metric})?|"
            r" so (?:the )?(?:[a-z]+ )?(?:total|result|balance|value|it) updates automatically|"
            r" de (?:tong(?: [a-z]+){0,2}|ket qua|so du|gia tri) tu cap nhat|"
            r" de o nay tu tinh tong|"
            rf" (?:to show|to calculate|to get|for|so i can see) {metric}"
            r"(?: at (?:full|maximum) capacity| on the first (?:order|trip|item))?|"
            rf" de (?:tinh|hien|theo doi|minh xem) {vi_metric}(?: cua (?:don|chuyen|muc) dau tien)?)?")
    if "+" in expression:
        tail = (rf"(?:{tail}| so it (?:always )?adds (?:these|those|the) two (?:[a-z]+ )?(?:results|amounts|values)|"
                rf" de (?:cong|gop) {vi_metric} (?:hai|ca hai) (?:don|chuyen|muc) nay)")
    if re.search(r"\b(?:delete|clear|modify|hide|remove|replace|paste|extract|highlight|export|update|move|"
                 r"xoa|an cot|thay|chuyen|dan|loc|xuat|cap nhat o|luu thanh|sua)\b", body):
        return
    # Without a supplied expression, require an exact arithmetic request.
    # A trailing qualification might change which values belong in it.
    simple = (rf"{_INSERT} (?:{formula} EXPR {target}|{target} (?:to |la |bang )?{formula} EXPR)|"
              rf"{_INSERT} {formula} {target} (?:(?:that calculates|to calculate|de tinh|using|la) )?EXPR|"
              rf"(?:make|cho) {target} (?:la )?{formula} EXPR|"
              rf"{target} (?:please |hay )?{_INSERT} {formula} EXPR")
    explicit = (rf"{_INSERT} (?:{value} {target}|{target} (?:to |as |bang |la |thanh )?{value})|"
                rf"{target} (?:please |hay )?{_INSERT} {value}|"
                rf"(?:make|cho|have|i(?:['’]d| would) like|i want) (?:cell |o )?DEST (?:to )?(?:calculate|track|tinh|dung) (?:{description} "
                rf"(?:with|using|bang|by entering) )?{value}(?: in that cell)?|"
                rf"(?:add|make the sheet calculate|cho bang tu tinh) {description} {target} (?:using|bang) {value}|"
                rf"(?:i want|i need) {target} to contain {value}")
    pattern = rf"(?:{simple})" if inferred else rf"(?:{simple}|{explicit})" + tail
    if not re.fullmatch(lead + pattern, body):
        return
    change = dict(kind="formula", cell=ref[2].upper(), formula=expression)
    if "(" not in expression or re.match(r"=(?:SUM|AVERAGE|COUNT|MIN|MAX)\(", expression, re.I):
        change["arithmetic"] = True
    return Request("excel_batch", sheet, {"changes": [change]}).plan()
