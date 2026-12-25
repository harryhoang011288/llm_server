"""Bilingual Excel requests. Use normalized words for intent, original spans for identifiers and data."""
from dataclasses import dataclass
import re
import unicodedata

from .office_intent import LITERAL, mask_literals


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
_COL = re.compile(rf"\b(?:column|cot) ({_LABEL})")
_BEFORE_COL = re.compile(rf"(?<!\w)({_LABEL}) column\b")
_NO_VALUE = re.compile(r"^(?:the|each|a|my|this|is|la|co|bay|and|nay|cac|of|in|so|for|total|what|moi|ten|"
                       r"our|of|in|the|their|these|on|new|my|its|value|values|amount|trong|nay|nhat|cong|la|gia|so|tien|theo|them|"
                       r"if|on|of|to|with|for|one|two|another|first|second|final|last|nhe|rows?|column|trong|tat|toan|nay|cua|sheet|here|cells?|gia|du|do|voi|only|used)$")
_STATS = {
    "median": r"median|trung vi",
    "mean": r"average|avg|mean|trung binh|binh quan",
    "min": r"min(?:imum)?|least|lowest|shortest|smallest|cheapest|re nhat|ngan nhat|nho nhat|thap nhat|it nhat",
    "max": r"max(?:imum)?|highest|longest|dai nhat|largest|biggest|lon nhat|cao nhat|nhieu nhat",
    "distinct": r"unique|distinct|different (?:values|names|items|entries)|khac nhau|rieng biet|duy nhat|khong trung",
    "duplicates": r"duplicates?|repeated|reused|recur|repeats?|more than once|twice|bi lap|(?<!khong )trung lap|bi trung|lap lai|nhieu lan",
    "sum": r"subtotal|total(?:s|led|ed)?|sum|add (?:those [a-z]+ together|[a-z]+[0-9]+)|add(?: it| them| these| those)? up|altogether|combined|in all|tong(?: cong)?|"
           r"cong (?:ca|cot|don|lai|het|tat ca|giup|ho|cho|cac|tu|vung|rieng)",
    "count": r"non[ -]?blank|non[ -]?empty|filled cells|o co (?:du lieu|gia tri)|khong trong",
}
_METRICS = {name: re.compile(r"\b(?:" + aliases + r")\b") for name, aliases in _STATS.items()}
_FORMULA = re.compile(r"\b(?:formulas?|cong thuc)\b")
_AUDIT = re.compile(r"\b(?:explain|what (?:do|does)|walk me through|break down|check|audit|review|"
                    r"verify|look for|errors?|broken|references?|inspect|giai thich|kiem tra|ra soat|tham chieu|"
                    r"soat|nham|loi|tinh gi|lam gi|nghia la gi)\b")
_PROJECTION = re.compile(r"(?<![\w.,+-])(\d{1,5}(?:[.,]\d{1,4})?) *(?:%|percent\b|phan tram\b)")
_UP = re.compile(r"\b(?:rais(?:e|es|ed)|up|ris(?:e|es)|rose|increas(?:e|es|ed|ing)|higher|more|grow|grew|"
                 r"grows|jumped|improved|boost(?:ed)?|uplift|hike|tang|cao hon|cong them)\b")
_DOWN = re.compile(r"\b(?:cut|trimmed|cutting|dip|cat|down|drop(?:s|ped)?|fall(?:s)?|fell|lose|lower(?:ed)?|decreas(?:e|ed|es|ing)|"
                   r"less|reduc(?:e|ed|tion)|discount|declin(?:e|es)|giam|bot|thap hon)\b")
_READ_CONTEXT = re.compile(r"\b(?:if|preview|project(?:ion|ed)?|would|what[- ]if|simulate|hypothetical|"
                           r"scenario|imagine|hypothetically|suppose|in chat|without changing|what happens|neu|gia su|gia dinh|"
                           r"du kien|xem truoc|tinh thu|mo phong|se la|thi sao|khong (?:can )?sua)\b")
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
    r"(?: (?:a|the|new|this|to|my|any|anything|file|copy|workbook|sheet|spreadsheet|excel|it|them|original|data|values)){0,6}|"
    r"(?:don['’]t|do not) save anything,? i just need to know|"
    r"(?:leave|keep) (?:the |my )?(?:file|workbook|sheet|spreadsheet|original) (?:as is|as it is|unchanged|intact)|"
    r"(?:dung|khong|khong can) (?:chinh sua|sua|ghi|doi|thay doi|chinh|luu|tao|xuat)"
    r"(?: (?:file|tep|excel|bang|tinh|ban|goc|gi|du|lieu|nhe|nha|moi|nao|ca)){0,6}|"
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


_HEADER_CUES = (
    r"\b(?:total|sum|average|mean|median|min|max|minimum|maximum|combined|lowest|highest|largest|"
    r"smallest|distinct|unique|tong(?: cong)?|trung binh|trung vi|cong) (?:of |for |in |cua )?",
    r"\b(?:use|based on|according to|dua vao|trong|in|from|of|each|moi|tung|if|neu|gia su|cot|ma) ",
)
_AFTER_HEADER = re.compile(r" (?:values?|figures?|tang|giam|rose|fell|grows|cao nhat|thap nhat|"
                           r"lon nhat|nho nhat|trung binh|trung vi|co gia tri|khac nhau|khong trung|bi lap)\b")


def _header(text, body):
    # Resolve a single named operand only. Unknown labels fail the worker's exact-header check.
    for pattern in (*_HEADER_CUES, r"\b"):
        found = []
        for m in re.finditer(pattern + r"([a-z][\w-]*)\b", body):
            if _NO_VALUE.fullmatch(m[1]) or m[1] in {
                    "it", "what", "all", "just", "this", "chat", "price", "numbers", "data", "excel", "range",
                    "number", "that", "which", "how", "nao", "go", "before", "if", "with", "chi", "vung", "trung", "ca", "nhung",
                    "day", "ban", "ket", "tong", "bao", "at", "se", "suc", "ma", "tabs", "sheets", "worksheets", "lien", "minh", "toi", "file", "record", "dung", "cong"}:
                continue
            if pattern == r"\b" and not _AFTER_HEADER.match(body, m.end()):
                continue
            found.append((text[m.start(1):m.end(1)], m.span(1)))
        if len({v.casefold() for v, _ in found}) == 1:
            return found[0]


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
        cols = [m for m in _COL.finditer(body) if not _NO_VALUE.fullmatch(m[1])]
        if not cols:
            cols = list(_BEFORE_COL.finditer(body))
        if len(cols) == 1:
            col, = cols
            column = _name(text, col)
            start, end = col.span()
            if body[:start].endswith("theo "):
                start -= 5
        elif not cols and (found := _header(text, body)):
            column, (start, end) = found
        else:
            return
        if _NO_VALUE.fullmatch(fold(column)) or len(column) == 1 and not LITERAL.fullmatch(text[start:end]):
            return
        body = body[:start] + " "* (end-start) + body[end:]
    return sheet, area, column, " ".join(body.split())


def _scenario(body, area, column):
    body = re.sub(r"\b(?:how much more|how much less|how much would we save|would we save|don['’]t round)\b",
                  lambda m: "would" if "would" in m[0] else "", body)
    amounts = list(_PROJECTION.finditer(body))
    up, down = _UP.search(body), _DOWN.search(body)
    if len(amounts) != 1 or bool(up) == bool(down) or not _READ_CONTEXT.search(body):
        return
    pct = amounts[0]
    rest = body[:pct.start()] + " " + body[pct.end():]
    if re.search(r"\d|%|[=<>+*/]|\b(?:except|where|excluding|only rows|if only|filter|loc|profit|margin|"
                 r"loi nhuan|thue|tax|only (?:the|a|some)|(?:for|on) (?!the |all |every )\w+ (?:orders|rows|items)|"
                 r"unpaid|paid|visible|hidden|filtered|chi (?:lay|tinh|cac)|tren tung|median|trung vi|compound|each year|per month|"
                 r"each month|hang thang|plus|minus|profit|net|balance|unchanged|constant|fixed|flat|stays|same|giu nguyen|khong doi|save|luu|ghi|cap nhat|export|apply|update|write|tao|chinh sua)\b", rest):
        return
    return dict(kind="scenario", arithmetic=True, percent=float(pct[1].replace(",", ".")) * (-1 if down else 1),
                **({"range": area} if area else {"column": column}))


_GROUP = re.compile(
    r"\b(sum|total|average|mean|median|cong|tong|trung binh|trung vi) (?:of |cot )?([\w-]+) "
    r"(?:per|by|for each|theo(?: tung)?|cho moi) ([\w-]+)\b|"
    r"\b([\w-]+) (trung binh|trung vi) (?:cua|cho) moi ([\w-]+)\b")


def _grouped(text, words):
    """One named summary per header, explicitly requested inline."""
    if not re.search(r"\b(?:in chat|here|as text|trong chat|tai day|o day|cuoc tro chuyen|bang chu)\b", words):
        return
    matches = list(_GROUP.finditer(words))
    if len(matches) != 1:
        return
    m, = matches
    remaining = words[:m.start()] + " " + words[m.end():]
    if _UNSUPPORTED.search(remaining) or re.search(
            r"\d|\b(?:sheet|trang|except|unless|if|where|filter|only|chi|dong|group|each|moi|tung)\b", remaining):
        return
    op, col, group = (1, 2, 3) if m[1] else (5, 4, 6)
    if _NO_VALUE.fullmatch(m[col]) or _NO_VALUE.fullmatch(m[group]) or m[col] == m[group]:
        return
    metric = {"average": "mean", "mean": "mean", "trung binh": "mean", "median": "median", "trung vi": "median"}
    analysis = dict(kind=metric.get(m[op], "sum"), column=text[slice(*m.span(col))],
                    group_by=[text[slice(*m.span(group))]], arithmetic=True)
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


def conversational(question):
    """A calculation or review must have a single explicit operand and preserve its qualifiers."""
    if len(question) > 1800:
        return
    text = spoken_range(read_clause(question.strip()))
    words = fold(text)
    # A bare multiword metric needs one complete operand; never
    # strip additional words which could be a condition or a second metric.
    if m := re.fullmatch(
            r"(?:(?:please |can you |could you )?(?:what is |calculate |show me |tell me |tinh |cho (?:toi|minh) biet )?)"
            r"(?:the )?(sum|total|mean|average|median|tong(?: cong)?|trung binh|trung vi) "
            r"(?:of |cua )?(?:the )?(?:column |cot )?"
            r"(doanh thu|chi phi|so luong|loi nhuan|don gia|so tien|unit price)"
            r"(?: la bao nhieu| bang bao nhieu| trong bang nay| in this workbook)?[.?!]?", words):
        kind = next(name for name, pattern in _METRICS.items() if pattern.fullmatch(m[1]))
        return Request("data_analyze", "", dict(analysis=dict(kind=kind, column=text[slice(*m.span(2))], arithmetic=True))).plan()
    if not (_FORMULA.search(words) or _PROJECTION.search(words) or _GROUP.search(words) or any(p.search(words) for p in _METRICS.values())):
        return
    if _PROJECTION.search(words):
        if re.search(r"\b(?:unchanged|stays?|held|fixed|constant|giu nguyen|khong doi|no change)\b", words):
            return
        words = re.sub(r"\b(?:would we save|we['’]d save|without editing|do not apply it|don['’]t apply it|"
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
                                                r"first occurrence|repeated entries|what percent|moi dong|cho tung|cua moi|bao nhieu .* (?:am|duong))\b", body):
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
        if re.search(r"\bfor\b", body) and not re.search(r"\bfor(?: the)?(?: range| cells| values)?(?: in)?(?: here| please)? *[.?!]*$", body):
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


def formula_edit(question):
    """One explicit insertion, always validated again against the worker formula grammar."""
    if "=" not in question or len(question) > 1000:
        return
    text = question.strip().rstrip(".!?")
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
    refs = list(_REF.finditer(body))
    if len(refs) != 1 or ":" in refs[0][2]:
        return
    ref, = refs
    sheet = text[ref.start(1):ref.end(1)].strip("'“”\"") if ref[1] else ""
    tabs = list(_TAB.finditer(body))
    if tabs:
        if len(tabs) != 1 or sheet:
            return
        tab, = tabs
        sheet = _name(text, tab)
        body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
    elif not sheet and (tab := re.search(rf"\bon ({_LABEL})$", body.rstrip())):
        sheet = _name(text, tab)
        body = body[:tab.start()] + " "*len(tab[0]) + body[tab.end():]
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
                 r"without|instead|another|different|else|overwrite|not|cancel|dont|khong|chua|dung thay)\b", body):
        return
    lead = r"(?:(?:please|(?:can|could|would) you|i need you to|ban|vui long|hay|nho ban|co the) ){0,3}"
    target = r"(?:(?:into|in|at|to|vao|tai|o|trong|cho) )?(?:cell |o )?DEST"
    value = (r"(?:(?:the |a )?(?:excel |multiplication |addition |subtraction |division )?"
             r"(?:formula|calculation|cong thuc|phep tinh)(?: excel| nhan)? )?EXPR")
    description = r"[a-z][a-z '’\-]{0,72}"
    tail = (rf"(?: (?:so|de|for|to show|to calculate|cho minh|doi chieu) {description}|"
            r" (?:as|lam|duoi dang|giu duoi dang|and leave it as) (?:an? |the )?(?:working |excel )?"
            rf"(?:formula|cong thuc)(?: {description})?)?")
    if re.search(r"\b(?:delete|clear|modify|hide|remove|replace|paste|extract|highlight|export|update|move|"
                 r"xoa|an cot|thay|chuyen|dan|loc|xuat|cap nhat o|luu thanh|sua)\b", body):
        return
    if not re.fullmatch(lead + rf"(?:{_INSERT} (?:{value} {target}|{target} (?:to |as |bang |la |thanh )?{value})|"
                        rf"{target} (?:please |hay )?{_INSERT} {value}|"
                        rf"(?:make|cho|have) (?:cell |o )?DEST (?:calculate|track|tinh|dung) (?:{description} "
                        rf"(?:with|using|bang|by entering) )?{value}(?: in that cell)?|"
                        rf"(?:add|make the sheet calculate|cho bang tu tinh) {description} {target} (?:using|bang) {value}|"
                        rf"(?:i want|i need) {target} to contain {value})" + tail, body):
        return
    change = dict(kind="formula", cell=ref[2].upper(), formula=expression)
    if "(" not in expression or re.match(r"=(?:SUM|AVERAGE|COUNT|MIN|MAX)\(", expression, re.I):
        change["arithmetic"] = True
    return Request("excel_batch", sheet, {"changes": [change]}).plan()
