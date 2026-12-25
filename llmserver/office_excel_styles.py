"""Bind fully specified Excel styling requests to one bounded batch.

Selectors and style attributes are parsed separately. An unknown instruction,
ambiguous target or conflicting attribute invalidates the entire request.
"""
import re
from unicodedata import normalize

from .office_intent import LITERAL


def _fold(s):
    from .office_excel_language import fold
    return fold(s)


_CELL = r"[a-z]{1,3}[1-9][0-9]{0,5}"
_AREA = rf"(?:from {_CELL} (?:to|through) {_CELL}|(?:tu )?{_CELL} (?:through|den|toi) {_CELL}|{_CELL}(?:\s*:\s*{_CELL})?)"
_LABEL = r"(?:\w+(?:-\w+)*)"
_SHEET = re.compile(
    rf"(?<![\w.])({_LABEL})!(?={_CELL}\b)|"
    rf"(?:^|\b(?:on|in|of|trong|tren|tai|o|cua|cho|vao) )(?:the )?(?:worksheet|sheet|tab|trang tinh|trang) (?!nha|nhe)"
    rf"({_LABEL})(?=\s|[,.:;?!]|$)|"
    rf"\b(?:on|in|of) (?:the )?(?!the\b)({_LABEL}) (?:worksheet|sheet|tab)\b|"
    rf"(?<!turn )\bon (?!(?:the|row|cell|range|column|all|top|sheet|this|a|screen|workbook)\b|{_CELL}\b)({_LABEL})(?= |[,.?!]|$)")
_HEADER = r"(?:(?:column )?headers?(?: row| cells?)?|headings?|(?:hang |dong |cac o |o )?tieu de(?: cot)?)"
_COL = r"(?:columns?|cols?|cot)"
_SPAN = rf"(?:{_COL} )?([a-z]{{1,2}}\s*:\s*[a-z]{{1,2}})|{_COL} (?:tu )?([a-z]{{1,2}} (?:to|through|den|toi) [a-z]{{1,2}})"
# Use quotes for longer column labels. Never translate headers or sheet names.
_NAME = rf"(?:doanh thu|loi nhuan|chi phi|so luong|tong tien|don gia|ho ten|{_LABEL})"
_TARGET = re.compile(
    rf"\b(?:(?P<area>{_AREA})|(?P<span>{_SPAN})|"
    r"(?P<first>(?:top|first) (?:two|three|[1-9]\d?) rows|(?:hai|ba|[1-9]\d?) (?:dong|hang) dau(?: tien)?)|"
    r"(?:(?:rows?|dong|hang) (?P<row>[1-9][0-9]{0,5}))|"
    rf"(?P<header>{_HEADER}|(?:top|first) row|(?:dong|hang) (?:dau(?: tien)?|tren cung|thu nhat))|"
    rf"{_COL} (?!(?:width|size|to|in|as|and|with|for|tieu de|theo|co|thanh|va|cho|la|ghi chu)\b)(?P<column>{_NAME})|"
    rf"(?P<prefix>(?!(?:the|a|all|each|entire|fit|auto-?fit|make|set|of|for|to|just|resizing|first|two|"
    rf"as|in|format|change|align|center|and|or|highlight|fill|apply|bold|widen|resize)\b){_LABEL}) columns?|"
    rf"(?:(?<=format )|(?<=dinh dang )|(?<=style ))(?P<named>(?!(?:the|cac|vung|cot|cells?|range|row|dong|hang|"
    rf"gia tri|{_CELL})\b){_NAME})(?= (?:as|theo|dang|kieu|thanh|in) ))\b")
_STYLE_CUE = re.compile(
    r"\b(?:bold|boldface|italic\w*|underline\w*|fill|color|colour|highlight|background|font|shade|center\w*|"
    r"centre\w*|align\w*|borders?|freeze|autofit|width|wide|wrap(?:ping)?|currency|percentage|usd|vnd|decimals?|"
    r"freezing|dates?|ngay|tien viet|ngat|xuong|times new roman|calibri|pt|points?|line|"
    r"rotate|xoay|ghim|indent|height|cao|outline|format\w*|style|dam|nghieng|gach chan|mau|nen|can (?=trai|phai|giua|deu)|canh|vien|khung|co dinh|dong bang|"
    r"dinh dang|rong|co chu|phong|tien te|phan tram|thap phan|auto[ -]fit)\b")
_COMMAND = re.compile(
    r"^(?:make|switch|display|rotate|pin|draw|outline|mark|turn|change|right-align|left-align|set|change|put|add|apply|use|give|format|style|bold|boldface|italicize|italicise|underline|"
    r"color|colour|fill|highlight|shade|paint|center|centre|align|freeze|auto[ -]?fit|fit|resize|wrap|"
    r"bat|xoay|ghim|noi|chi sua|in|boi|to|doi|chuyen|dat|dinh dang|dam|lam|can|canh|ke|ve|tao|them|co dinh|dong bang|gach|"
    r"chinh|tuy chinh|su dung|ap dung|tu dong|xuong dong|dieu chinh|cho|"
    r"(?:i(?:'d| would) like|i want|toi muon|minh muon))\b")
_POLITE = re.compile(
    r"^(?:(?:please|kindly|could you|can you|would you|would you mind|can we|hay|xin|vui long|"
    r"ban|ban oi|co the|nho ban|lam on|giup (?:toi|minh))[, ]+)+")
_COURTESY = re.compile(
    r"\b(?:in (?:the |this |my )?(?:excel )?(?:workbook|spreadsheet|file)|"
    r"(?:trong|vao|tren) (?:tep|file|bang tinh|so tinh)(?: excel)?(?: nay)?|"
    r"(?:giup|cho|ho) (?:to|toi|minh|em)|please|for me|nhe|nha|duoc khong|voi a|thanks?)\b")


def _selectors(raw, quoted):
    """Extract qualified addresses before splitting conjunctions."""
    text = _fold(raw)
    if len(text) != len(raw):
        return

    def name(m, key):
        value = raw[m.start(key):m.end(key)]
        return quoted.get(value, value)

    sheets = []
    for m in _SHEET.finditer(text):
        sheets.append(name(m, m.lastindex))
    tab = re.search(rf"^trong ({_LABEL}), (?:co dinh|ghim)|"
                    rf"\b(?:freeze|freeze panes|co dinh) (?:at |tai |o )?{_CELL} in ({_LABEL})(?= and|[,.]|$)|"
                    rf"\bco dinh (?:rieng )?cot [a-z] cua ({_LABEL})(?= de|[,.]|$)", text)
    if tab:
        sheets.append(name(tab, tab.lastindex))
        start = tab.start(tab.lastindex)
        start -= (6, 3, 4)[tab.lastindex-1]
        end = tab.end(tab.lastindex)
        text = text[:start] + " "*(end-start) + text[end:]
    if len(set(sheets)) > 1:
        return
    # Preserve offsets for the remaining tokens.
    text = _SHEET.sub(lambda m: " " * len(m[0]), text)
    targets = []

    def mark(m):
        if m["area"]:
            area = m[0].removeprefix("from ").removeprefix("tu ")
            target = {"range": re.sub(r"\s*:\s*| (?:through|to|den|toi) ", ":", area).upper()}
        elif m["first"]:
            n = re.search(r"two|three|hai|ba|\d+", m[0])[0]
            target = {"first_rows": int(n) if n.isdigit() else _DIGITS[n]}
        elif m["span"]:
            span = re.sub(rf"^{_COL} (?:tu )?", "", m[0])
            target = {"columns": re.sub(r"\s*:\s*| (?:to|through|den|toi) ", ":", span).upper()}
        elif (m["header"] in ("headings", "headers", "tieu de") and len(targets) == 1
              and re.fullmatch("[A-Z]+1:[A-Z]+1", targets[0].get("range", ""))):
            # A subsequent reference to the headings keeps explicit row-one bounds.
            target = targets[0]
        elif m["row"] or m["header"]:
            target = {"row": int(m["row"] or 1)}
        else:
            label = name(m, m.lastindex)
            # Letter selectors such as "column A" include row one. A name
            # denotes the rows below that single, matching header.
            if re.fullmatch(r"[a-zA-Z]{1,2}", label) and m.lastgroup == "column" and not m["column"].startswith("q_"):
                target = {"columns": label.upper()}
            else:
                target = {"column": label}
        targets.append(target)
        return " @" + str(len(targets)-1) + " "

    text = _TARGET.sub(mark, text)
    return " ".join(text.split()), targets, sheets[0] if sheets else ""


_COLORS = {
    "light blue": "ADD8E6", "pale blue": "ADD8E6", "xanh duong nhat": "ADD8E6", "xanh nhat": "ADD8E6",
    "navy blue": "000080", "xanh navy": "000080", "dark green": "006400", "xanh la dam": "006400",
    "pale yellow": "FFFFE0", "pale pink": "FFD1DC", "hong nhat": "FFD1DC", "dark red": "8B0000", "do sam": "8B0000",
    "light orange": "FFD580", "cam nhat": "FFD580", "purple": "800080", "tim nhat": "E6E6FA", "tim": "800080",
    "lavender": "E6E6FA", "teal": "008080", "xanh mong ket": "008080",
    "xanh da troi nhat": "ADD8E6", "soft green": "90EE90",
    "dark blue": "00008B", "navy": "000080", "xanh duong dam": "00008B", "xanh dam": "00008B", "blue": "0000FF",
    "xanh duong": "0000FF", "xanh da troi": "87CEEB", "xanh lam": "0000FF",
    "light yellow": "FFFFE0", "vang nhat": "FFFFE0", "yellow": "FFFF00", "vang": "FFFF00",
    "light green": "90EE90", "xanh la nhat": "90EE90", "green": "008000", "xanh la": "008000",
    "red": "FF0000", "do": "FF0000", "white": "FFFFFF", "trang": "FFFFFF",
    "black": "000000", "den": "000000", "orange": "FFA500", "cam": "FFA500",
    "light gray": "D3D3D3", "light grey": "D3D3D3", "xam nhat": "D3D3D3",
    "gray": "808080", "grey": "808080", "xam": "808080", "pink": "FFC0CB", "hong": "FFC0CB",
}
_COLOR = r"(?:#[0-9a-f]{6}|" + "|".join(_COLORS) + ")"
_PAINT = re.compile(
    rf"(?<!\w)(?:(?P<prefix>text|font|chu|fill|background|nen|highlight|shade|shading) )?"
    rf"(?P<color>{_COLOR})(?: (?P<suffix>text|font|fill|background|shading|lettering))?(?!\w)")
_FONT_SIZE = re.compile(r"\b(?:(?:font size|size|co chu|co|kich thuoc chu|font) (\d{1,3})|(\d{1,3})[ -]?(?:pt|points?))\b")
_WIDTH = re.compile(r"\b(?:(?:width|do rong|rong) (\d{1,3})|(\d{1,3}) (?:characters? wide|wide|ky tu))\b")
_PRECISION = re.compile(
    r"\b(zero|one|two|three|four|no|mot|hai|ba|bon|\d) (?:decimal(?: places?|s)?|(?:chu )?so (?:thap phan|le))\b")
_DIGITS = {"zero": 0, "no": 0, "one": 1, "mot": 1, "two": 2, "hai": 2, "three": 3, "ba": 3, "four": 4, "bon": 4}
_NEGATIVE = re.compile(
    r"\b(?:(?:all )?negative(?: (?:values?|amounts?|numbers?|cells?|entries))?|"
    r"(?:cac )?(?:(?:gia tri|so|o|khoan) )?am|(?:values?|numbers?) (?:below|less than) (?:zero|0)|"
    r"(?:gia tri|so) (?:duoi|nho hon) 0)\b")
_FORMATS = [
    ("usd", r"usd|us dollars?|dollars?|us currency|do la my"),
    ("vnd", r"vnd|vietnamese dong|dong viet nam"),
    ("eur", r"eur|euros?"),
    ("currency", r"currency|tien te|tien"),
    ("accounting", r"accounting|ke toan"),
    ("percent", r"percent(?:age)?s?|phan tram"),
    ("integer", r"integers?|whole numbers?|so nguyen"),
    ("date", r"dates?|ngay(?: thang)?|yyyy-mm-dd"),
    ("dmy", r"dd/mm/yyyy"),
    ("mdy", r"mm/dd/yyyy"),
    ("date_short_month", r"dd-mmm-yyyy"),
]
_OPTIONS = [
    ("bold", True, r"bold(?:face)?|(?:boi |in |lam )?dam"),
    ("italic", True, r"italics?|italici[zs]e|(?:in )?nghieng"),
    ("underline", True, r"underline(?:d)?|gach chan"),
    ("freeze", True, r"freeze|co dinh|dong bang|ghim"),
    ("wrap", True, r"wrap(?:ping)?(?: text)?|(?:tu dong )?ngat dong(?: tu dong)?|(?:tu )?xuong dong(?: tu dong)?"),
    ("autofit", True, r"auto[ -]?fit|tu dong (?:dieu )?chinh (?:do )?rong|tu dong gian|vua noi dung"),
    ("borders", True, r"(?:thin |all |full )?borders?|(?:ke |tao |them )?(?:duong )?vien|ke khung"),
    ("bands", True, r"alternating row colors|banded rows|to mau xen ke"),
    ("vertical", "center", r"vertically cent(?:er|re)(?:ed)?|cent(?:er|re)(?:ed)? vertically|(?:can|canh) giua theo chieu doc"),
    ("alignment", "center", r"cent(?:er|re)(?:ed|ing)?(?:[ -]align(?:ed)?)?|(?:can|canh) giua"),
    ("alignment", "left", r"left(?:[ -]align(?:ed)?)?|(?:can|canh) trai"),
    ("alignment", "right", r"right(?:[ -]align(?:ed)?)?|(?:can|canh) phai"),
    ("alignment", "justify", r"justify|can deu"),
]
_SEPARATOR = re.compile(r"\b(?:a )?(?:thousands? separator[s]?|separators for thousands|comma separators?|(?:dau )?(?:phan cach|tach) hang nghin)\b")
_FONT = re.compile(r"\b(?:calibri|aptos|arial|times new roman|verdana|tahoma|courier new|cambria|consolas)\b")
# Keep unsupported modifiers, numbers and operations visible to the final check.
_NOISE = re.compile(
    r"\b(?:make|set|change|give|put|add|apply|use|style|format(?:ting)?|color|colour|paint|in|on|as|to|"
    r"the|a|an|all|using|with|of|for|to be|be|use|at|and|it|them|its|these|those|that|their|"
    r"values?|cells?|range|data|number(?:s)?|rows?|columns?|only|"
    r"i(?:'d| would) like|i want|toi muon|minh muon|"
    r"lam|cho|dat|chinh|dieu chinh|doi|dung|su dung|ap dung|them|tao|chuyen|cac|tat ca|ca|phan|"
    r"o|vung|day|tu|cot|trong|tai|cua|bang|la|theo|voi|kieu|dang|thanh|co|gia tri|dinh dang|"
    r"mau|to|sang|nhung|nay|hien thi|chu|du lieu|van ban|noi dung|text|align|"
    r"switch|bat|noi|chi sua|resize|widen|give|mark|use|just|whole|entire|block|toan bo|toan|khoi|"
    r"exactly|luon|uniform|cung|tren|horizontal|horizontally|lettering|figures|amounts?|so|ky tu|"
    r"font|alignment|turned on|can|ve|goc|tu|symbol|ky hieu|custom|counts|entries|chi|vua|ngay|"
    r"het|cach|noi|bat|xen|widen|trailing|rieng|gio|so|height|hien|dung|len|ben|ma|khung|pin|nen)\b")


# An explicit rectangle can be introduced by a descriptive noun phrase.
# Match recognizable nouns only, preserving unknown commands and modifiers.
_LABELS = re.compile(
    r"\b(?:(?:product|driver|subject|customer|employee|student) names|"
    r"(?:order|product|customer|employee|student) (?:codes|ids)|"
    r"(?:fuel|fare|route|status) (?:fields|values|cells)|"
    r"names|codes|ids|fields|notes|labels|nhan|revenue|costs?|profits?|doanh thu|loi nhuan|chi phi|"
    r"ma (?:don|tuyen|lop|san pham)|ten (?:san pham|tai xe|mon)|"
    r"trang thai|ghi chu|tien cuoc|nhien lieu|suc chua|departure|khoi hanh)\b")
# A cell's content or existing appearance can be a predicate. Never
# reinterpret that predicate as free text or a style to apply to every cell.
_SUBSET = re.compile(
    rf"\b(?:(?:{_COLOR}|bold|italic|underlined|text|date|number) (?:cells|entries|values|rows)|"
    r"(?:only|just) (?:text|dates?|numbers?|data)|(?:numbers?|dates?|text) only|"
    r"(?:cac )?o (?:co (?:mau|so|chu|gia tri|du lieu)|trong trong|rong)|"
    r"(?:chi|rieng) (?:cac )?(?:so|chu|van ban|ngay))\b")
_CONDITIONAL = {"negative_fill", "negative_font"}
_PRESERVE = re.compile(
    r"(?:[,.;] | )(?:(?:and |then )?save (?:it|the (?:edited |updated )?(?:result|workbook|file))|"
    r"(?:roi )?luu (?:lai|ban da chinh)|keep the (?:underlying )?(?:dates|values|data)|"
    r"without changing (?:the )?(?:figures|values|data)|giu (?:nguyen )?(?:gia tri|so lieu)(?: ngay| nhu cu)?|"
    r"apply it directly|ap dung thang vao bang|leave the inner (?:cell )?borders alone|"
    r"giu nguyen vien (?:cac )?o ben trong)$")
# A change in appearance must never ignore conditions or a second operation.
_FORBIDDEN = re.compile(
    r"\b(?:delete|remove|insert|sort|export|hide|unhide|merge|split|rename|if|unless|"
    r"after approval|when approved|preview|example|what|how|why|did|can i|should|would|could|"
    r"tell|explain|lesson|undo|cancel|never|not|dont|neu|xoa|sap xep|doi ten|khoan|hoi|huong dan)\b")


def _context(words):
    # Drop a reason for a display setting only if it contains no further targets
    # or actions. For example, a frozen header remains visible during scrolling.
    words = " ".join(_PRESERVE.sub("", words).split())
    words = re.sub(r"^(?:(?:some |the |our |co (?:may |vai )?)?(?:[a-z]+ ){0,2}"
                   r"(?:ids|codes|names|labels|notes|values|text|ma don|ma hang|ten|ghi chu|chu) "
                   r"(?:are getting cut off|are cut off|bi khuat|bi cat)|"
                   r"(?:i want (?:the )?|(?:minh|toi) muon (?:phan )?)"
                   r"(?:margins?|totals?|profits?|headings?|labels?|prices?|costs?|lai|loi nhuan|doanh thu|gia|tong) "
                   r"(?:to stand out|noi bat(?: hon)?))[.,] (?:ban |please )?"
                   r"(?=(?:turn on|bat|wrap|make|boi|in dam|bold|highlight) )", "", words)
    words = re.sub(r"[.?!,] (?:just (?:change|set) the currency format|"
                   r"chi (?:doi|chinh) dinh dang tien te(?: thoi)?)$", "", words)
    words = re.sub(r"^turn on (?:text wrapping|wrap text)\b", "wrap", words)
    words = words.replace("so thap phan", "decimal") if not _PRECISION.search(words) else words
    words = re.sub(r"\b(?:show|display) (?=@\d+ as (?:dollars?|usd|vnd|percentages?|dates?)\b)", "format ", words)
    words = re.sub(r"\btu dong (?:dieu )?chinh (?:do )?rong\b", "autofit", words)
    words = re.sub(r" (?:for this [a-z]+ log|trong (?:tep|file|bang|trang|nhat ky)(?: [a-z]+)? nay)$", "", words)
    words = re.sub(r"^trong nhat ky [a-z ]{1,25}, ", "", words)
    words = re.sub(r" (?:with |a )?monospace font, specifically ", " font ", words)
    words = re.sub(r" don cach (?:cho )?(@\d+), chon (?:dung )?", r" \1 ", words)
    words = re.sub(r" (?:to|cho) (?:that )?(?:three-cell block|cum ba o do)$", "", words)
    words = re.sub(r"\. (?:save (?:those )?colors to the workbook|luu file voi hai mau do)$", "", words)
    words = re.sub(r"(?:, )(?=co dau (?:tach|phan cach))", " ", words)
    words = re.sub(r"\b(?:to separate|de tach) (?:the )?@\d+ (?:from the|voi) [a-z ]{1,40}$", "", words)
    words = re.sub(r" (?:(?:so|de) (?:i can |minh )?(?:follow|de do|see) [a-z ]{1,50}|cho de nhan ra)$", "", words)
    words = re.sub(r" (?:where the new [a-z]+ starts|o dau [a-z]+ moi)$", "", words)
    if re.match(r"^(?:freeze|co dinh|ghim) ", words):
        if not _SPLIT.search(words):
            words = re.sub(r" (?:so |de )(?:[a-z ]|@\d+){0,80}(?:scroll|scrolling|cuon|keo xuong|keo sang phai)"
                           r"(?: [a-z ]{0,60})?(?:@\d+ [a-z ]{0,50})?$", "", words)
    words = re.sub(r"^[a-z ]{1,45}(?:cut off|bi cat)[.,] (?=(?:set|resize|widen|noi|chinh) )", "", words)
    words = re.sub(r" (?:on|in) the sheet$| tren sheet$", "", words)
    words = re.sub(r"(?:[,.;] | )?(?:and |va )?(?:save (?:it|the result)|luu lai)$", "", words)
    words = re.sub(r"\s+['’]s\b", "", words)
    words = words.replace("to show ", "").replace("to display ", "")
    words = words.replace("turned on", "").replace("so tuy chinh", "custom")
    words = words.replace("freeze panes", "freeze").replace("co dinh khung", "co dinh")
    words = re.sub(r"\b(?:de luc nao cung hien dung|chi tiet|ghi chu)\b", "", words)
    words = re.sub(r"(?<=\d) (?:la |bang |len )(?=\d)", " ", words)
    words = re.sub(r"(?<=\d) (?:chua \w+ )(?=rong)", " ", words)
    words = re.sub(r"(?<=\d) (?:to |la )?(?=\d+ (?:pt|points?))", " ", words)
    words = re.sub(r"(?<=\d) (?:and |va )(?=co chu (?:km|kg|h|m)\b)", " ", words)
    if words.startswith(("show ", "display ")):
        if not re.search(r"\b(?:custom number format|apply that number format|currency symbol|vietnamese dong)\b", words):
            return ""
        words = re.sub(r"^(?:show|display) ", "format ", words)
        words = words.replace(". apply that number format to the file", "")
    words = re.sub(r"(?:, |and |va )(?=(?:with |voi |a )?(?:thousands? separator|dau phan cach|"
                   r"(?:zero|one|two|three|four|mot|hai|ba|bon|\d) (?:decimal|(?:chu )?so (?:sau dau )?thap phan)))", " ", words)
    words = re.sub(r"\b(?:horizontally and vertically|ca chieu ngang lan chieu doc)\b", "both axes", words)
    words = re.sub(r"\b(?:khong co (?:phan thap phan|so le))\b", "zero decimals", words)
    words = words.replace("so sau dau thap phan", "so thap phan")
    words = re.sub(r"(?:, |and |va )(?=zero decimals|cho @)", " ", words)
    words = re.sub(r"(?:and |va )(?=no decimals)", " ", words)
    words = re.sub(r"(?<=thap phan) va (?=co chu )", " ", words)
    words = re.sub(r"\b(?:hai|two) (?=@)", "", words)
    words = re.sub(r"\b(?:de luc nao cung )?hien dung (?=(?:hai|ba|bon|mot) )", "", words)
    words = words.replace("font color", "font").replace("chu o ", "chu ")
    words = re.sub(r"(?:chieu cao|height) +(@\d+) +(?:la |bang |len |to )?", r"height \1 ", words)
    words = re.sub(r"(?<=height) (?:of |to |is )+|(?<=chieu cao) (?:len |la |bang )+", " ", words)
    words = re.sub(r"\b(\d{1,3}) (?:pt|points?) (?=high)", r"height \1 ", words)
    words = re.sub(r"\b(?:cach hien thi|ky hieu|theo chieu ngang|giu nguyen du lieu)\b", "", words)
    return " ".join(words.split())


def _border(words, put):
    # Match edges before text alignment, colors before fill/font defaults.
    if not re.search(r"\b(?:borders?|outline|grid|vien|ke o|ke net|khung|line below)\b", words):
        return words
    for key, pattern in (
            ("outline", r"outside|outline|outer|(?:mep )?ngoai|khung"),
            ("rows", r"below each row|duoi tung dong"),
            ("inside", r"inside|ben trong"),
            ("top", r"top|tren"), ("bottom", r"bottom|duoi"),
            ("left", r"left|(?:ben )?trai"), ("right", r"right|(?:ben )?phai")):
        rx = re.compile(r"\b(?:" + pattern + r")\b")
        if rx.search(words):
            put("border_mode", key)
            words = rx.sub(" ", words)
    for key, pattern in (("thin", "thin|manh|solid|lien"), ("medium", "medium|vua"),
                         ("thick", "thick|day|dam"), ("double", "double|doi"), ("dotted", "dotted|cham")):
        rx = re.compile(r"\b(?:" + pattern + r")\b")
        if rx.search(words):
            put("border_style", key)
            words = rx.sub(" ", words)
    for m in _PAINT.finditer(words):
        if m["prefix"] or m["suffix"]:
            raise ValueError
        put("border_color", _COLORS.get(m["color"], m["color"].lstrip("#").upper()))
    words = _PAINT.sub(" ", words)
    return re.sub(r"\b(?:ke|vien|duong|net|a|them|dong|grid|line|borders?|draw|along|across|"
                  r"under|around|quanh|chay ngang|chay doc|every|tung|mau|mot|o)\b", " ", words)


_DIMENSIONS = [
    ("height", re.compile(r"\b(?:height|chieu cao) (\d{1,3})(?: (?:pt|points?))?\b")),
    ("rotation", re.compile(r"\b(\d{1,2}) (?:degrees?|do)\b")),
    ("indent", re.compile(r"\b(one|mot|[1-9]) (?:levels?|muc)\b")),
]


def _attributes(words):
    """Parse one target's modifiers. Reject unexplained or conflicting terms."""
    attrs = {}

    def put(k, v):
        if k in attrs and attrs[k] != v:
            raise ValueError
        attrs[k] = v

    if "both axes" in words:
        put("vertical", "center")
        words = words.replace("both axes", "")
    words = words.replace("top-left", "top left").replace("tren ben trai", "top left")
    if "top left" in words:
        put("vertical", "top")
        words = words.replace("top left", "left")
    for key, pattern in _DIMENSIONS:
        for m in pattern.finditer(words):
            put(key, int(m[1]) if m[1].isdigit() else 1)
        words = pattern.sub(" ", words)
    if "height" in attrs:
        words = re.sub(r"\b(?:row|high|raise|nang)\b", " ", words)
    if "rotation" in attrs:
        words = re.sub(r"\b(?:rotate|xoay|by|mot goc)\b", " ", words)
    if "indent" in attrs:
        words = re.sub(r"\b(?:indent|thut|by|vao)\b", " ", words)
    if re.search(r"\b(?:borders?|outline|grid|vien|ke o|ke net|khung|line below)\b", words):
        words = _border(words, put)
        if not attrs.keys() & {"border_style", "border_mode", "border_color"}:
            put("borders", True)

    # Parse numbers before consuming words such as 'do' (red) and 'co'.
    words = words.replace("chieu rong", "do rong").replace("right-align", "align right").replace("left-align", "align left")
    words = re.sub(r"\b(width|do rong|size|co chu) (?:of |to |la |thanh |bang )+", r"\1 ", words)
    for pattern, key in ((_WIDTH, "width"), (_FONT_SIZE, "font_size")):
        for m in pattern.finditer(words):
            put(key, int(m[1] or m[2]))
        words = pattern.sub(" ", words)
    for m in _PRECISION.finditer(words):
        put("decimals", _DIGITS.get(m[1], int(m[1]) if m[1].isdigit() else None))
    words = _PRECISION.sub(" ", words)
    if _SEPARATOR.search(words):
        words = _SEPARATOR.sub(" ", words)
        if not re.search(r"\b(?:whole numbers?|integers?|so nguyen)\b", words):
            attrs.setdefault("decimals", 0)
    words = re.sub(r"(?<!\w)%(?!\w)", " percent ", words)
    words = words.replace("₫", " vnd ").replace("$", " usd ").replace("tien viet", "vnd")
    if re.search(r"\baccounting\b", words) and re.search(r"\b(?:dollar sign|usd|do la)\b", words):
        if attrs.pop("decimals", None) != 0:
            return
        put("format", "accounting_usd")
        words = re.sub(r"\b(?:accounting|dollar sign|usd|do la)\b", " ", words)
    if re.search(r"\b(?:custom|tuy chinh)\b", words):
        for m in re.finditer(r"\b(km|kg|m|h)\b", words):
            put("unit", m[1])
        if "unit" not in attrs:
            return
        words = re.sub(r"\b(?:custom|tuy chinh|km|kg|m|h|phia sau|trailing|after|de|hien)\b", " ", words)
    for key, pattern in _FORMATS:
        rx = re.compile(r"\b(?:"+pattern+r")\b")
        if rx.search(words):
            if key == "currency" and attrs.get("format") in ("usd", "vnd", "eur"):
                pass
            elif key == "date" and re.search(r"\b(?:dd/mm/yyyy|mm/dd/yyyy|dd-mmm-yyyy)\b", words):
                pass
            else:
                put("format", key)
            words = rx.sub(" ", words)
    if "decimals" in attrs or re.search(r"\bdecimals?\b", words):
        attrs.setdefault("format", "decimal")
        words = re.sub(r"\bdecimals?\b", " ", words)
    for m in _FONT.finditer(words):
        put("font_name", m[0].title())
    words = _FONT.sub(" typeface ", words)
    for m in re.finditer(r"\btypeface +(\d{1,3})\b", words):
        put("font_size", int(m[1]))
    words = re.sub(r"\btypeface(?: +\d{1,3})?\b", " ", words)
    neg = bool(_NEGATIVE.search(words))
    words = _NEGATIVE.sub(" ", words)
    words = words.replace("xanh la", "xanh_la")
    words = words.replace("monospace", "").replace("don cach", "") if "font_name" in attrs else words
    words = " ".join(re.sub(r"\b(?:font colou?r|text colou?r|mau chu)\b", "font", words).split())
    words = " ".join(re.sub(r"\b(?:in|to|la|mau|voi|with|the|a|and|as|for|on|of|chon|sang|cells?|range|vung|o|thanh)\b", " ", words).split())
    words = words.replace("xanh_la", "xanh la")
    for m in _PAINT.finditer(words):
        color = _COLORS.get(m["color"], m["color"].lstrip("#").upper())
        font = (m["prefix"] or m["suffix"]) in ("text", "font", "chu", "lettering")
        key = ("negative_font" if font else "negative_fill") if neg else ("font_color" if font else "fill_color")
        put(key, color)
    words = _PAINT.sub(" ", words)
    if neg and not _CONDITIONAL & attrs.keys():
        if not re.search(r"\b(?:highlight|shade|fill|boi|nen)\b", words):
            return
        put("negative_fill", "FF0000")
    for key, value, pattern in _OPTIONS:
        rx = re.compile(r"\b(?:" + pattern + r")\b")
        if rx.search(words):
            put(key, value)
            words = rx.sub(" ", words)
    if attrs.keys() & ({"font_name", "font_size", "font_color"}):
        words = re.sub(r"\b(?:font|phong chu|phong)\b", " ", words)
    if neg or "fill_color" in attrs:
        words = re.sub(r"\b(?:highlight|fill|background|shade|shading|nen|boi)\b", " ", words)
    if neg and attrs.keys() - _CONDITIONAL:
        return
    if not attrs or _NOISE.sub(" ", words).strip(" ,:"):
        return
    return attrs


_SPLIT = re.compile(r"\s*(?:[,;]+|\.(?=\s)|\b(?:and(?: then)?|then|also|va|roi|sau do|dong thoi)\b|&)\s*")
_MARK = re.compile(r"@(\d+)")


def _combined(words, targets):
    """Handle requests where multiple coordinated selectors share one action."""
    # Rows are addressed with an anchor in column A. Height is a row property.
    m = re.fullmatch(
        r"(?:make (?:every |all )?(?:data )?rows? (?:from )?|(?:dat|chinh) chieu cao (?:tat ca )?(?:cac )?"
        r"(?:dong|hang) (?:du lieu )?tu )(\d{1,6}) (?:through|to|den|toi) (\d{1,6}) "
        r"(?:exactly |bang |la )?(?:height )?(\d{1,3})(?: (?:points?|pt))?(?: high)?", words)
    if m and not targets:
        return [dict(kind="style", range=f"A{m[1]}:A{m[2]}", height=int(m[3]))]
    if len(targets) == 1 and "range" in targets[0]:
        # Two different border modes can share the same area as long
        # as their edges are disjoint. Keep each line style and color.
        parts = _SPLIT.split(words.replace("@0", ""))
        if len(parts) == 2 and re.search(r"\b(?:inside|ben trong)\b", words):
            borders = [_attributes(" ".join(part.split())) or {} for part in parts]
            if {edge.get("border_mode") for edge in borders} == {"inside", "outline"}:
                return [dict(kind="style", **targets[0], **edge) for edge in borders]
        # A red parenthesized integer format is distinct from a rule
        # that paints negative cells. Require both sign and precision.
        if (re.search(r"\b(?:red parentheses|mau do (?:nam )?trong ngoac don)\b", words)
                and _NEGATIVE.search(words) and re.search(r"\b(?:integers?|whole numbers?|so nguyen)\b", words)):
            rest = _NEGATIVE.sub(" ", words.replace("@0", " "))
            rest = re.sub(r"\b(?:red parentheses|mau do (?:nam )?trong ngoac don|integers?|whole numbers?|"
                          r"so nguyen|via|appear|show|other|as|display|de|con lai|va|roi)\b", " ", rest)
            if not _NOISE.sub(" ", rest).strip(" .,:"):
                return [dict(kind="style", **targets[0], format="negative_integer")]
    # Two named ranges with a separate instruction for their headings.
    if len(targets) == 3 and targets[2] == {"row": 1}:
        m = re.fullmatch(r"(.+?) @0 (?:and|va) @1 (?:and|then|va|roi) (.+?) @2(?: (.+))?", words)
        if not m or not all("range" in t for t in targets[:2]):
            return
        body = _attributes(m[1].removesuffix(" hai vung"))
        head = _attributes((m[2].removesuffix(" hai") + " " + ("" if m[3] == "do" else m[3] or "")).strip())
        if not body or not head or not (body.keys() | head.keys()) <= {
                "alignment", "vertical", "bold", "italic", "underline", "font_color", "fill_color"}:
            return
        headers = []
        for t in targets[:2]:
            cells = t["range"].split(":")
            if not re.fullmatch("[A-Z]+1", cells[0]):
                return
            last = re.sub(r"\d+$", "1", cells[-1])
            headers.append(cells[0] if cells[0] == last else f"{cells[0]}:{last}")
        return ([dict(kind="style", **t, **body) for t in targets[:2]] +
                [dict(kind="style", range=h, **head) for h in headers])


def _pane(target, attrs):
    if "columns" in target:
        cols = target["columns"].split(":")
        if len(attrs) == 1 and cols[0] == "A" and len(cols[-1]) == 1 and cols[-1] < "Z":
            return dict(freeze_at=chr(ord(cols[-1])+1)+"1")
    elif len(attrs) == 1 and "range" in target and re.fullmatch(_CELL, target["range"], re.I) and target["range"] != "A1":
        return dict(freeze_at=target["range"])
    elif target.get("row") == 1 or re.fullmatch(r"[A-Z]+1:[A-Z]+1", target.get("range", "")):
        return attrs


def _changes(text, targets):
    # For "bold and center A1:D1", the destination follows both
    # instructions. For "A1:D1 bold and centered", the reverse applies.
    groups = []
    current = pending = None
    conditional = False
    clauses = _SPLIT.split(text)
    for index, part in enumerate(clauses):
        if not part:
            continue
        selected = [targets[int(k)] for k in _MARK.findall(part)]
        body = " ".join(_MARK.sub(" ", part).split())
        if selected and "range" in selected[-1]:
            body = " ".join(_LABELS.sub(" ", body).split())
        if len(selected) == 2 and "range" in selected[0] and "columns" in selected[1] and "by resizing" in body:
            if all(c == selected[1]["columns"] for c in re.findall("[A-Z]+", selected[0]["range"])):
                selected = selected[:1]
                body = body.replace("by resizing", "")
        if "width" in body or "rong" in body:
            body = body.replace("ky tu", "")
        if "widen" in body:
            body = body.replace("widen", "width")
        if selected and current and groups and "width" in groups[-1] and re.fullmatch(r"to \d+", body):
            body = "width " + body
        if current and not selected and body.removeprefix("co mau ") in _COLORS:
            body = body.removeprefix("co mau ")
            if groups and groups[-1].keys() & {"italic", "bold", "font_name", "font_size"}:
                body = "font " + body
        if not selected and not body:
            continue
        if len(selected) == 2 and "row" in selected[0] and "range" in selected[1]:
            # "Header row A1:D1" supplies bounds. A conflicting row is unsafe.
            rows = re.findall(r"\d+", selected[1]["range"])
            if all(int(row) == selected[0]["row"] for row in rows):
                selected.pop(0)
        if len(selected) > 1:
            return
        target = selected[0] if selected else None
        if target and not current and not groups and not body and not pending:
            current = target
            continue
        attrs = _attributes(body.replace("that row", "it").replace("dong do", "it").replace("hang do", "it"))
        if not attrs:
            return
        # "Bold and highlight the negatives" and "highlight the
        # negatives and make them bold" both qualify the emphasis.
        # Require a separate explicit target for an unconditional edit.
        negative = bool(_CONDITIONAL & attrs.keys())
        if (negative and pending) or (conditional and not target and not negative):
            return
        conditional = negative
        # "Widen M, wrap and set font size 10 in M2:M51" has one
        # column property followed by two cell properties. A matching
        # explicit subrange scopes the latter, leaving M1 untouched.
        if (not target and current and "columns" in current and groups
                and groups[-1].keys() & {"width", "autofit"} and index+1 < len(clauses)
                and attrs.keys() <= {"wrap", "bold", "italic", "underline", "font_size", "alignment", "vertical"}
                and not re.search(r"\b(?:it|them|these|those|that|nay|do)\b", body)):
            following = _MARK.findall(clauses[index+1])
            if len(following) == 1:
                area = targets[int(following[0])].get("range")
                if area and set(re.findall("[A-Z]+", area)) == {current["columns"]}:
                    target = targets[int(following[0])]
        if "freeze" in attrs:
            if not target and re.search(r"\b(?:it|that row|dong do|hang do)\b", body):
                target = current
            if not target or ("first_rows" not in target and not (attrs := _pane(target, attrs))):
                return
        if not target and (("autofit" in attrs and "col" in body) or
                           (attrs.keys() & {"negative_fill", "negative_font"} and current == {"row": 1})):
            current = None
        if not target and not current:
            if attrs.keys() & {"negative_fill", "negative_font", "autofit"}:
                target = {"used": True}
            else:
                if re.search(r"\b(?:it|them|these|those|that|nay)\b", body):
                    return
                pending = _merge(pending or {}, attrs)
                continue
        current = target or current
        if pending:
            attrs = _merge(pending, attrs)
            pending = None
        if "first_rows" in current:
            if attrs != {"freeze": True}:
                return
            anchor = f"A{current['first_rows']+1}"
            groups.append(dict(kind="style", range=anchor, freeze_at=anchor))
            continue
        match = next((g for g in groups if current.items() <= g.items()), None)
        if match:
            _merge(match, attrs)
        else:
            groups.append(dict(kind="style", **current, **attrs))
    if groups and not pending and len(groups) <= 50:
        if sum(bool({"freeze", "freeze_at"} & g.keys()) for g in groups) > 1:
            return
        return groups


def _merge(dest, attrs):
    if any(dest[k] != attrs[k] for k in dest.keys() & attrs.keys()):
        raise ValueError
    dest.update(attrs)
    return dest


_DROPDOWN = r"(?:drop[ -]?down(?: list| menu)?|pick ?list|(?:danh sach|menu) (?:tha xuong|xo xuong|chon))"
_DEST = r"(?:(?:every|each|the) )?(?:(?:cells?|range) (?:in )?|(?:tung |cac )?(?:o |vung ))?@0"
_LIST = re.compile(rf"(?:(?:add|create|insert|set up|apply|put|tao|them|chen|dat) (?:a |mot )?{_DROPDOWN} "
                   rf"(?:to|in|for|on|vao|cho|o|trong) {_DEST}|"
                   rf"(?:make|give|turn) {_DEST} (?:into )?a {_DROPDOWN})")
_CHOICES = re.compile(r"(?: (?:with|containing|gom|voi|bao gom)(?: (?:(?:the |cac )?"
                      r"(?:(?P<count>two|three|four|hai|ba|bon|\d{1,2}) )?(?:choices|options|values|lua chon|gia tri)))?:? |"
                      r" so (?:(?:staff|users|people|employees|they) )?can (?:pick|select|choose)(?: from)? |"
                      r" de (?:(?:nhan vien|nguoi dung|moi nguoi) )?(?:co the )?chon |: (?![a-z]{1,3}\d))")
_STOP = re.compile(r"(?:\. |,? (?:and |va )?)(?:block (?:anything else(?: from being typed in)?|other entries)|"
                   r"reject (?:other|invalid) (?:values|entries|input)|chan (?:luon )?(?:neu ai nhap )?gia tri khac|"
                   r"khong cho (?:phep )?nhap (?:gia tri )?khac)$")
# An unquoted choice can be one label or a conventional status phrase.
# Require quotes for arbitrary prose, which can also describe a constraint.
_STATUS = re.compile(
    r"to do|in (?:progress|review)|on hold|not started|under review|"
    r"tu choi|hoan (?:tat|thanh)|hen lai|tam dung|(?:cho|dang|da|chua) "
    r"(?:xu ly|duyet|phe duyet|goi|lien he|phan hoi|xac nhan|thanh toan|lam|xong|huy|dong|gui|nhan)")
_NOT_CHOICE = re.compile(
    rf"{_CELL}|only|or|and|then|except|please|with|from|on|save|notify|send|email|print|instead|"
    r"for|when|after|before|copy|block|allow|restrict|require[ds]?|mandatory|optional|blanks?|empty|"
    r"roi|chi|va|hoac|sau|trong|tu|tren|khi|gui|xuat|luu|nhe|sheet|tab|cot|rows?|columns?")


def _dropdown(raw, quoted):
    """Only one explicit area and a closed list of literal choices. The worker enforces stop validation."""
    words = _fold(raw)
    words = re.sub(r"(?:,? (?:nhe|nha|please|for me|giup minh|giup toi|duoc khong))+$", "", words.rstrip(" .!?"))
    words = _STOP.sub("", words)
    words = re.sub(r" (?:as the only (?:choices|options|values)|thoi)$", "", words)
    if not (split := _CHOICES.search(words)):
        return
    prefix, options = raw[:split.start()], raw[split.end():len(words)]
    # A trailing sheet qualifier belongs to the target, never to the last
    # option. The entire qualifier still passes through the same selectors.
    suffix = next((m for m in _SHEET.finditer(_fold(options)) if m.end() == len(options)), None)
    if suffix:
        prefix += " " + options[suffix.start():]
        options = options[:suffix.start()].rstrip()
    if area := re.search(rf" (?:to|for|in|cho|vao|o) (?:range |cells |vung )?{_AREA}$", _fold(options)):
        prefix += options[area.start():]
        options = options[:area.start()]
    if not (parsed := _selectors(prefix, quoted)):
        return
    command, targets, sheet = parsed
    command = _POLITE.sub("", command.strip(" ,"))
    command = " ".join(_COURTESY.sub(" ", command).split())
    if len(targets) != 1 or "range" not in targets[0] or not _LIST.fullmatch(command):
        return
    items = re.split(r",\s*(?:(?:and|or|và|va|hoặc|hoac) )?| (?:and|or|và|va|hoặc|hoac) ", options, flags=re.I)
    if not 2 <= len(items) <= 50:
        return
    if (count := split["count"]) and len(items) != (int(count) if count.isdigit() else _DIGITS[count]):
        return
    values = []
    for token in items:
        if token not in quoted:
            key = _fold(token)
            if any(pattern.fullmatch(key) for pattern in (_COMMAND, _FORBIDDEN, _NOT_CHOICE)):
                return
            if not (_STATUS.fullmatch(key) or re.fullmatch(r"[^\W\d_][\w-]*", token)):
                return
        values.append(quoted.get(token, token))
    if len({v.casefold() for v in values}) != len(values):
        return
    change = dict(kind="validation", **targets[0], values=values)
    return "excel_batch", {"sheet": sheet, "changes": [change]}, ()


def parse(text):
    """Return a complete batch, or abstain when any styling choice is unclear."""
    if not 1 <= len(text) <= 2000 or "@" in text or re.search(r"\bq_\d+\b", text, re.I):
        return
    quoted = {}

    def quote(m):
        label = f"q_{len(quoted)}"
        quoted[label] = m[0][1:-1]
        return label

    raw = " ".join(LITERAL.sub(quote, normalize("NFC", text)).split())
    if re.search(r"\b(?:đừng|dừng|đung|dung (?=(?:in|to|dinh dang|can|co dinh|lam|chinh|doi|ke|dong bang)\b))", raw, re.I):
        return
    # Check before accent folding. Vietnamese "trống" (blank) and
    # "trong" (in) otherwise become the same preposition.
    if re.search(r"\b(?:trống|rỗng|blank|empty)\b", raw, re.I):
        return
    folded = _fold(raw)
    if re.search(_DROPDOWN, folded):
        return _dropdown(raw, quoted)
    if _SUBSET.search(folded):
        return
    if not _STYLE_CUE.search(folded) and not re.search(r"\btô\b", raw, re.I):
        return
    # In "white on navy", the latter color is a background, not a tab.
    raw = re.sub(rf"\b({_COLOR})(?: text)? on ({_COLOR})\b(?! (?:sheet|tab|worksheet)\b)",
                 r"\1 text on a \2 background", raw, flags=re.I)
    parsed = _selectors(raw, quoted)
    if not parsed:
        return
    words, targets, sheet = parsed
    words = _POLITE.sub("", words.strip(",.:!? "))
    words = re.sub(r"^dung ", "su dung ", words)
    words = _COURTESY.sub(" ", words).strip(",.:!? ")
    if len(targets) == 1 and "range" in targets[0] and (off := re.fullmatch(
            r"(?:take|remove|turn off|bo) (?:the )?(bold(?:face)?|italics?|underline|in dam|in nghieng|gach chan) "
            r"(?:formatting )?(?:off |from |in |o |cho )?(?:range |vung |cells |cac o )?@0", words)):
        key = {"in dam": "bold", "boldface": "bold", "in nghieng": "italic",
               "italics": "italic", "gach chan": "underline"}.get(off[1], off[1])
        change = dict(kind="style", **targets[0], **{key: False})
        return "excel_batch", {"sheet": sheet, "changes": [change]}, ()
    if _FORBIDDEN.search(words) or re.fullmatch(
            r"(?:set|change|put|enter|doi|dat) (?:cell |o )?@\d+ (?:to|thanh|la|bang) [\w-]+", words):
        return
    if re.search(r"\b(?:so i can|de minh|to separate|de tach) [^.,;]+\b(?:and|va|roi|then|also)\b", words):
        return
    words = _context(words)
    if not _COMMAND.match(words) or re.search(r"\b(?:when|khong|without)\b", words):
        return
    try:
        if changes := _combined(words, targets) or _changes(words, targets):
            return "excel_batch", {"sheet": sheet, "changes": changes}, ()
    except ValueError:
        return
