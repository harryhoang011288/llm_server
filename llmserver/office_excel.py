"""Fully bound spreadsheet requests. Never let model text supply a batch or a second file."""
import json
import re

from . import office_comparisons
from .office_intent import LITERAL, mask_literals

_CELL = r"[A-Za-z]{1,3}[1-9]\d{0,6}"
_AREA = rf"{_CELL}:{_CELL}"
_QUOTED = r'(?:"[^"]+"|“[^”]+”|‘[^’]+’)'
_NAME = rf"(?:{_QUOTED}|[\w-]+)"
_NUMBER = r"-?(?:0|[1-9]\d{0,14})(?:\.\d{1,12})?"
_FILE = r"[\w-]+\.(?:xlsx|csv|tsv)"
_POLITE = re.compile(r"^(?:please |(?:could|can|would) you (?:please )?|hãy |vui lòng |bạn )", re.I)
_SHEET = re.compile(rf"\b(?:on|in|of|into|trên|ở|trong|vào|của) (?:the )?(?:(?:worksheet|sheet|tab|trang tính|trang) "
                    rf"({_NAME})|({_NAME}) (?:worksheet|sheet|tab))(?= |[,.?!]|$)", re.I)
_QUALIFIED = re.compile(rf"(?<![\w.])({_NAME}|'[^']+')!(?={_CELL}\b)", re.I)
_READ_END = re.compile(
    r"(?:[?.,;] *| +)(?:"
    r"(?:just )?(?:give me|reply with) (?:the )?(?:number|count|result)(?: only)?|"
    r"(?:and )?(?:reply|answer|report(?: them)?) (?:only )?(?:in chat|here)|"
    r"(?:and )?tell me the (?:sum|total|result)(?: here)?|(?:here,? )?with (?:their )?(?:counts|frequencies)|"
    r"in (?:everyday|simple|plain) (?:english|language)|for broken references|"
    r"(?:chỉ )?(?:cần )?trả lời (?:bằng )?(?:con số|số lượng|kết quả)(?: thôi)?|"
    r"(?:rồi )?(?:báo lại|trả lời) trong (?:đoạn )?chat|rồi cho (?:mình|tôi) biết (?:tổng|kết quả)(?: ngay ở đây)?|"
    r"bằng lời dễ hiểu(?: nhé)?|xem có tham chiếu bị lỗi (?:nào )?không|kèm (?:số lần xuất hiện|tần suất)|"
    r"là bao nhiêu|bằng bao nhiêu|in this workbook|trong (?:bảng tính|sổ tính) này)$", re.I)
NO_EXPORT = re.compile(r"(?:,? )(?:without (?:saving|exporting|creating) (?:anything|a file)|"
                        r"không (?:cần )?(?:xuất|tạo|lưu) (?:tệp|file))$", re.I)
_STATS = {
    "median": "median", "trung vị": "median", "mean": "mean", "average": "mean", "trung bình": "mean",
    "sum": "sum", "total": "sum", "tổng": "sum", "min": "min", "minimum": "min", "nhỏ nhất": "min",
    "max": "max", "maximum": "max", "lớn nhất": "max", "cao nhất": "max",
    "distinct count": "distinct", "count distinct": "distinct", "số giá trị khác nhau": "distinct",
    "duplicates": "duplicates", "duplicate values": "duplicates", "giá trị trùng lặp": "duplicates",
    "growth": "growth", "growth rate": "growth", "tăng trưởng": "growth", "tỷ lệ tăng trưởng": "growth",
}
_STAT = "|".join(_STATS)
_FORMATS = {"percentage": "percent", "percent": "percent", "phần trăm": "percent", "date": "date",
            "ngày": "date", "currency": "currency", "tiền tệ": "currency", "vnd": "vnd", "usd": "usd", "decimal": "decimal",
            "số nguyên": "integer", "integer": "integer"}
_START = re.compile(r"^(?:calculate|compute|find|show|list|give|tell|what|how|explain|check|audit|inspect|"
                    r"hiển thị|tính|tìm|xem|cho|liệt|kiểm|giải|tổng|trung|đếm|cột|cộng|nhập|freeze|cố định|set|put|insert|place|add|create|build|"
                    r"highlight|tô|allow|accept|chỉ cho phép|format|apply|append|preview|filter|export|save|join|compare|consolidate|reconcile|replace|"
                    r"i need|tôi cần|mình cần|đặt|thêm|chèn|tạo|định|áp|lọc|xuất|lưu|ghép|so|gộp|đối|thay|median|average|sum|growth)\b", re.I)


def unquote(token):
    return token[1:-1] if LITERAL.fullmatch(token) else token


_COMPARE = {op: words for op, words in office_comparisons.patterns().items() if op != "contains"}


def _conditions(text):
    masked = mask_literals(text)
    masked = office_comparisons.JOINED.sub(lambda m: "·"*len(m[0]), masked)
    parts = re.split(r" (and|or|và|hoặc) ", masked, flags=re.I)
    if len(parts) > 15:
        return
    matches = {"any" if w.casefold() in ("or", "hoặc") else "all" for w in parts[1::2]}
    if len(matches) > 1:
        return
    filters, pos = [], 0
    for i in range(0, len(parts), 2):
        chunk = text[pos:pos+len(parts[i])]
        rule = re.fullmatch(rf"({_NAME}) *(?:{office_comparisons.groups(_COMPARE)}) *"
                            rf"(?P<value>{_QUOTED}|{_NUMBER}|\d{{4}}-\d\d-\d\d)", chunk, re.I)
        if not rule:
            return
        token = rule["value"]
        clause = dict(column=unquote(rule[1]), operator=next(op for op in _COMPARE if rule[op]), value=unquote(token))
        if re.fullmatch(_NUMBER, token):
            clause["type"] = "number"
        elif re.fullmatch(r"\d{4}-\d\d-\d\d", token):
            clause["type"] = "date"
        filters.append(clause)
        if i+1 < len(parts):
            pos += len(parts[i]) + len(parts[i+1]) + 2
    return dict(filters=filters, match=next(iter(matches), "all"))


def analysis(text):
    for _ in range(4):
        shortened = _READ_END.sub("", text)
        if text == shortened:
            break
        text = shortened
    text = re.sub(r"^(list|show|find|liệt kê|tìm) (?:here|ngay ở đây) ", r"\1 ", text, flags=re.I)
    text = re.sub(rf"(?<!\w)(?:the )?({_NAME}) column$", r"column \1", text, flags=re.I)
    text = re.sub(r"^(?:add up (?:the )?values in|cộng (?:các )?giá trị trong) ", "sum ", text, flags=re.I)
    if m := re.fullmatch(rf"(?:how many (?:blank|missing) (?:values|cells) (?:are there )?in (?:column )?|"
                         rf"đếm (?:số )?ô trống (?:trong |ở )?(?:cột )?)({_NAME})(?: (?:where|khi|với) (.+))?", text, re.I):
        condition = _conditions(m[2]) if m[2] else {}
        if condition is not None:
            return dict(kind="profile", column=unquote(m[1]), **condition)
    if m := re.fullmatch(r"(?:show (?:me )?(?:the )?(?:matching )?rows (?:here |in chat )?where|"
                         r"(?:hiển thị|cho (?:tôi|mình) xem) (?:các )?dòng (?:trong chat )?(?:có|khi)) (.+)", text, re.I):
        if condition := _conditions(m[1]):
            return dict(kind="rows", **condition)
    if m := re.fullmatch(rf"(?:how many (?:distinct|unique) values (?:are there )?in column ({_NAME})|"
                         rf"cột ({_NAME}) có (?:bao nhiêu|mấy) giá trị (?:khác nhau|riêng biệt))", text, re.I):
        return dict(kind="distinct", column=unquote(m[1] or m[2]))
    if m := re.fullmatch(r"(?:explain|check|audit|show|kiểm tra|giải thích|xem) (?:the |all |các )?"
                         rf"(?:formulas?|công thức)(?: (?:in|at|trong|ở|tại) (?:cell |ô )?({_CELL}))?", text, re.I):
        return dict(kind="formulas", cell=(m[1] or "").upper())
    if m := re.fullmatch(rf"(?:find|list|show|tìm|liệt kê) (?:the |các )?(?:duplicates?|duplicate values|"
                         rf"giá trị trùng(?: lặp)?) (?:in|trong|ở) (?:the )?(?:column |cột )?({_NAME})", text, re.I):
        return dict(kind="duplicates", column=unquote(m[1]))
    if m := re.fullmatch(rf"(?:what percentage of|tỷ lệ của) ({_NAME}) (?:is|so với) ({_NAME})", text, re.I):
        a, b = unquote(m[1]), unquote(m[2])
        if text.casefold().startswith("what"):
            a, b = b, a
        return dict(kind="percentage", column=a, total_column=b)
    # Require named columns or a simple metric. A reply must not imply an export.
    text = re.sub(r"^(?:what(?: is|’s|'s)|tell me|give me|calculate|compute|show|cho (?:tôi|mình) biết|tính) "
                  r"(?:(?:giúp|cho) (?:tôi|mình) )?", "", text, flags=re.I)
    text = re.sub(r" (?:là bao nhiêu|bằng bao nhiêu|trong bảng tính này|in this workbook)$", "", text, flags=re.I)
    match = re.fullmatch(rf"(?:the |giá trị )?({_STAT}) (?:(?:of|for|in|của|cho|trong) )?(?:the )?"
                         rf"(?:column |cột )?({_NAME})(?: (?:where|khi|với) (.+))?", text, re.I)
    if not match or match[2].casefold() in ("rows", "cells", "columns", "records", "hàng", "dòng", "cột", "ô"):
        return
    result = dict(kind=_STATS[match[1].casefold()], column=unquote(match[2]))
    if match[3]:
        conditions = _conditions(match[3])
        if not conditions:
            return
        result.update(conditions)
    return result


def _entry_rule(text):
    # An explicit list prevents sentence fragments from becoming dropdown items.
    if m := re.fullmatch(rf"(?:(?:add|create|apply|insert) (?:a )?drop[ -]?down(?: list)? (?:to|in|for)|"
                         rf"(?:thêm|tạo|chèn) danh sách (?:thả xuống|chọn) (?:cho|vào|ở)) (?:vùng )?({_AREA})"
                         rf"(?: (?:with|containing|gồm|với))?:? ({_QUOTED}(?:, *{_QUOTED})+)", text, re.I):
        return dict(kind="validation", range=m[1].upper(), values=[unquote(v) for v in re.findall(_QUOTED, m[2])])
    if m := re.fullmatch(rf"(?:(?:allow|accept) only (numbers|dates) in|chỉ cho phép (số|ngày) (?:trong|ở)) "
                         rf"(?:vùng )?({_AREA}) (?:between|từ) ({_NUMBER}|\d{{4}}-\d\d-\d\d) (?:and|đến) "
                         rf"({_NUMBER}|\d{{4}}-\d\d-\d\d)", text, re.I):
        kind = "date" if (m[1] or m[2]).casefold() in ("dates", "ngày") else "number"
        return dict(kind="validation", type=kind, range=m[3].upper(), min=m[4], max=m[5])
    if m := re.fullmatch(r"(?:highlight (?:the |entire |whole )?rows (?:in )?(red|yellow|green|blue) (?:where|when)|"
                         r"tô (?:màu )?(đỏ|vàng|xanh lá|xanh dương) (?:cả |các )?(?:dòng|hàng) (?:có|khi)) (.+)", text, re.I):
        if condition := _conditions(m[3]):
            color = (m[1] or m[2]).casefold()
            names = {"đỏ": "red", "vàng": "yellow", "xanh lá": "green", "xanh dương": "blue"}
            return dict(kind="highlight_rows", color=names.get(color, color), **condition)


def _batch(text):
    if rule := _entry_rule(text):
        return [rule]
    if changes := _fill_down(text):
        return changes
    if m := re.fullmatch(rf"(?:make (?:the )?headers in ({_AREA}) bold with (?:a )?light blue fill|"
                         rf"in đậm (?:chữ )?và tô nền xanh dương nhạt cho (?:các ô )?tiêu đề (?:trong vùng )?({_AREA}))",
                         text, re.I):
        return [dict(kind="style", range=(m[1] or m[2]).upper(), light_blue_header=True)]
    if m := re.fullmatch(rf"(?:format|định dạng) (?:vùng )?({_AREA}) (?:with (?:a )?thousands separator and "
                         r"(?:two|2) decimal places|(?:để )?hiển thị dấu phân cách hàng nghìn và hai chữ số sau dấu thập phân)",
                         text, re.I):
        return [dict(kind="style", range=m[1].upper(), format="decimal")]
    if m := re.fullmatch(rf"(?:insert|add|create) (?:an? )?(?:editable |native )?excel (column|bar|line|pie) chart "
                         rf"using ({_AREA}) (?:to show|of) ({_NAME}) by ({_NAME})", text, re.I):
        return [dict(kind="chart", range=m[2].upper(), type=m[1].casefold(), headers=[unquote(m[4]), unquote(m[3])])]
    if m := re.fullmatch(rf"(?:chèn|thêm|tạo) biểu đồ (cột|thanh|đường|tròn) (?:có thể chỉnh sửa )?trong excel,? "
                         rf"(?:dùng|từ) vùng ({_AREA}) để thể hiện (?:[\w ]+ \()?({_NAME})\)? theo "
                         rf"(?:[\w ]+ \()?({_NAME})\)?", text, re.I):
        return [dict(kind="chart", range=m[2].upper(), headers=[unquote(m[4]), unquote(m[3])],
                     type={"cột": "column", "thanh": "bar", "đường": "line", "tròn": "pie"}[m[1].casefold()])]
    if m := re.fullmatch(rf"(?:insert|put|place|set|add|chèn|thêm|đặt|nhập) (?:the |a )?(?:excel )?"
                         rf"(?:formula|công thức) (?:excel )?"
                         rf"(=[a-z]+\(.+\)) (?:in|into|at|vào|ở|tại) (?:cell |ô )?({_CELL})", text, re.I):
        return [dict(kind="formula", cell=m[2].upper(), formula=m[1])]
    if m := re.fullmatch(rf"(?:set|đặt) (?:cell |ô )?({_CELL}) (?:to|bằng|thành) (?:the )?(?:formula|công thức) "
                         r"(=[a-z]+\(.+\))", text, re.I):
        return [dict(kind="formula", cell=m[1].upper(), formula=m[2])]
    if m := re.fullmatch(rf"(?:replace|thay) ({_QUOTED}) (?:with|bằng) ({_QUOTED}) (?:only |riêng )?"
                         rf"(?:in|ở|trong) (?:cell |ô )?({_AREA}|{_CELL})", text, re.I):
        return [dict(kind="replace", range=m[3].upper(), old=unquote(m[1]), new=unquote(m[2]))]
    if re.fullmatch(r"(?:freeze (?:the )?(?:top|first) row|cố định (?:dòng|hàng) (?:trên cùng|đầu tiên))"
                    r"(?: and save (?:the )?(?:updated )?workbook| rồi lưu (?:sổ|bảng) tính(?: đã cập nhật)?)?", text, re.I):
        return [dict(kind="style", range="A1:A1", freeze=True)]
    if m := re.fullmatch(rf"(?:format|định dạng) (?:cells |vùng )?({_AREA}) (?:as|dạng|thành|kiểu) (.+)", text, re.I):
        fmt = re.sub(r"^kiểu | (?:with (?:2|two) decimal places|với (?:hai|2) chữ số thập phân)$", "",
                     m[2].casefold())
        if fmt := _FORMATS.get(fmt):
            return [dict(kind="style", range=m[1].upper(), format=fmt)]
    if m := re.fullmatch(rf"(?:add|insert|create|chèn|thêm|tạo) (?:an? |một )?(?:editable |native )?(?:excel )?"
                         rf"(bar chart|column chart|line chart|pie chart|biểu đồ (?:cột|thanh|đường|tròn))(?: excel)?"
                         rf"(?: có thể chỉnh sửa)?(?: of|, thể hiện) ({_NAME}) (?:by|theo) ({_NAME})"
                         rf",? (?:using|from|từ) (?:cells |range |vùng )?({_AREA})", text, re.I):
        if re.search(r"\b(?:excel|native)\b", text, re.I):
            shape = {"cột": "column", "thanh": "bar", "đường": "line", "tròn": "pie"}
            kind = m[1].casefold().split()
            return [dict(kind="chart", range=m[4].upper(), type=shape.get(kind[-1], kind[0]),
                         headers=[unquote(m[3]), unquote(m[2])])]
    if m := re.fullmatch(rf"(?:create|add|insert|build|tạo|chèn|thêm) (?:a |an |một )?(?:native |excel )?"
                         rf"(dashboard|(?:bar|column|line|pie) chart|biểu đồ (?:cột|thanh|đường|tròn)) (?:from|for|using|từ|cho) "
                         rf"(?:range |vùng )?({_AREA})(?: (?:in|trong) (?:this |the )?(?:workbook|excel))?", text, re.I):
        kind = m[1].casefold()
        if kind == "dashboard":
            return [dict(kind="dashboard", range=m[2].upper())]
        if re.search(r"\b(?:excel|native|workbook)\b", text, re.I):
            shape = {"cột": "column", "thanh": "bar", "đường": "line", "tròn": "pie"}
            return [dict(kind="chart", range=m[2].upper(), type=shape.get(kind.split()[-1], kind.split()[0]))]
    if m := re.fullmatch(r"(?:append rows?|thêm (?:dòng|hàng)) (\[.+\])", text, re.I):
        try:
            rows = json.loads(m[1])
        except (ValueError, RecursionError):
            return
        return [dict(kind="append", rows=rows if rows and isinstance(rows[0], list) else [rows])]
    # Explicit batch syntax, independent of ordinary single-cell requests.
    if m := re.fullmatch(r"(?:set cells|đặt các ô|apply changes|áp dụng thay đổi) *: *(.+)", text, re.I):
        pairs = m[1].split(";")
        result = []
        for pair in pairs:
            item = re.fullmatch(rf"({_CELL}) *= *({_NUMBER}|{_QUOTED})", pair.strip())
            if not item:
                return
            value = unquote(item[2]) if LITERAL.fullmatch(item[2]) else json.loads(item[2])
            result.append(dict(kind="set", cell=item[1].upper(), value=value))
        return result


_RANGE_STATS = {
    "median": r"median|trung vị", "mean": r"average|mean|trung bình",
    "min": r"minimum|min|lowest|nhỏ nhất|thấp nhất", "max": r"maximum|max|highest|lớn nhất|cao nhất",
    "sum": r"sum|add up|total|tổng", "distinct": r"(?:count|number of) (?:unique|distinct)|số giá trị khác nhau",
    "duplicates": r"duplicates?|more than once|repeated|trùng(?: lặp)?|nhiều lần",
}
_RANGE_REF = re.compile(rf"(?<![\w.:])(?:({_NAME}|'[^']+')!)?({_CELL}(?::{_CELL})?)(?![\w:]|\.\w)", re.I)


def _range_answer(text):
    """Recognize a single explicit range, without silently dropping a filter or a second operation."""
    from .office_excel_language import exclusion
    if exclusion(text):
        return
    refs = list(_RANGE_REF.finditer(text))
    if len(refs) != 1 or re.search(r"\b(?:if (?!it)|where|when|except|exclude|only rows|skip|filter|sort|chart|"
                                   r"khi|ngoại trừ|bỏ qua|lọc|sắp xếp|biểu đồ|xlsx|csv|tsv)\b|[<>=]", text, re.I):
        return
    ref = refs[0]
    if mask_literals(text)[ref.start(2)] == " ":
        return
    # Unquoted multiword sheet names are ambiguous. Do not take only the last word.
    prefix = text[:ref.start()].rstrip()
    if ref[1] and prefix and not re.search(
            r"\b(?:of|in|at|across|from|range|up|check|audit|sum|mean|median|average|total|"
            r"trong|từ|ở|tại|vùng|ô|tổng|trung bình|trung vị|kiểm tra)$", prefix, re.I):
        return
    sheet = unquote(ref[1]) if ref[1] else ""
    area = ref[2].upper()
    body = text[:ref.start()]+" "+text[ref.end():]
    body = re.sub(r"(?:leaving the sheet unchanged|giữ nguyên trang tính)$", "", body, flags=re.I)
    if re.search(r"\b(?:how to|how (?:do|can) i|how (?:do|can) we|teach|tutorial|hướng dẫn|cách (?:thêm|viết|"
                 r"nhập|chèn)|should i|write|insert|thêm|viết|add a formula|draft|script|code)\b", body, re.I):
        return
    if re.search(r"\b(?:sheet|worksheet|tab|trang tính|trang|save|export|update|enter|create|put|"
                 r"lưu|xuất(?! hiện)|tạo|cập nhật|nhập|đặt|chèn)\b", body, re.I):
        return
    if re.search(r"\b(?:formula[s]?|công thức)\b", body, re.I) and re.match(
            r"^(?:walk me through|explain|show|check|audit|giải thích|xem|kiểm tra|nếu vùng)\b", body, re.I):
        return sheet, dict(kind="formulas", cell=area)
    if ":" not in area or re.search(
            r"\d|[+*/%]|\b(?:for|by|on|per|plus|minus|above|below|greater|less|between|over|under|"
            r"rows?|visible|excluding|including|trên|dưới|theo|mỗi|cho các|trừ|cộng thêm|hàng|dòng|"
            r"lớn hơn|nhỏ hơn|chỉ tính|chia|nhân|without|ẩn)\b", body, re.I):
        return
    stats = [name for name, pattern in _RANGE_STATS.items() if re.search(r"\b(?:"+pattern+r")\b", body, re.I)]
    if stats and not re.search(r"\b(?:copy|paste|quote|transcribe|round|chép|dán|làm tròn|nguyên văn)\b", body, re.I):
        return sheet, dict(kind="range", range=area, statistics=stats)


def _fill_down(text):
    """Only expand adjacent rows of one explicit, relative arithmetic formula."""
    m = re.fullmatch(r"(?:enter|insert|put|nhập|chèn) (?:the formula |công thức )?"
                     r"=([a-z]{1,3})([1-9]\d{0,6}) *([-+*/]) *([a-z]{1,3})([1-9]\d{0,6}) "
                     r"(?:in|into|vào) (?:cell |ô )?([a-z]{1,3})([1-9]\d{0,6}) (?:and |rồi |và )?"
                     r"(?:fill (?:the formula |it )?down (?:through|to)|kéo công thức xuống đến) "
                     r"(?:ô )?([a-z]{1,3})([1-9]\d{0,6})(?:, adjusting the row references|"
                     r" để các tham chiếu thay đổi theo từng hàng)?", text, re.I)
    if not m or m[6].upper() != m[8].upper() or not 0 <= int(m[9])-int(m[7]) < 50:
        return
    return [dict(kind="formula", cell=m[6].upper()+str(int(m[7])+i),
                 formula=f"={m[1].upper()}{int(m[2])+i}{m[3]}{m[4].upper()}{int(m[5])+i}")
            for i in range(1+int(m[9])-int(m[7]))]


def _export_selection(text):
    """Explicit output plus one named worksheet and one bounded comparison."""
    match = re.fullmatch(rf"export (?:only )?(?:the )?rows from ({_NAME}) where (.+?) "
                         r"to a (?:new|separate) (?:excel )?workbook(?:\. include the headers)?", text, re.I)
    if not match:
        match = re.fullmatch(rf"lọc (?:các )?(?:hàng|dòng) trên trang(?: tính)? ({_NAME}) có (.+?) "
                             r"rồi xuất (?:riêng )?(?:các )?(?:hàng|dòng) đó (?:cùng hàng tiêu đề )?"
                             r"sang (?:một )?tệp excel mới", text, re.I)
    if not match:
        match = re.fullmatch(rf"(?:save|export) (?:a )?(?:new |separate )?(?:workbook|xlsx file) (?:containing |with )?"
                             rf"(?:only |just )?(?:the )?rows on ({_NAME}) (?:where|with) (.+?)"
                             r"(?:\. Keep the original (?:file )?intact)?", text, re.I)
    if not match:
        match = re.fullmatch(rf"(?:lưu|xuất) (?:các )?(?:hàng|dòng) (?:ở|trên) trang(?: tính)? ({_NAME}) có "
                             r"(.+?) (?:vào|ra) (?:một )?(?:tệp excel|bảng tính|sổ tính) (?:riêng|mới)"
                             r"(?:\. giữ nguyên tệp gốc)?", text, re.I)
    if not match:
        match = re.fullmatch(rf"i need a (?:new |separate )?\.?xlsx file with (?:only|just) (?:the )?({_NAME}) rows "
                             rf"where ({_NAME}) (?:is|equals) ([\w-]+)", text, re.I)
        if not match:
            match = re.fullmatch(rf"(?:tôi|mình) cần một tệp \.?xlsx (?:riêng |mới )?chỉ gồm (?:các )?(?:hàng|dòng) "
                                 rf"trên trang(?: tính)? ({_NAME}) (?:mà )?cột ({_NAME}) (?:có giá trị |bằng )?là "
                                 rf"([\w-]+)", text, re.I)
        if match:
            clause = dict(column=unquote(match[2]), operator="eq", value=match[3])
            return "data_filter", dict(sheet=unquote(match[1]), query=dict(kind="filter", filters=[clause])), ()
    if match and (conditions := _conditions(match[2])):
        return "data_filter", dict(sheet=unquote(match[1]), query=dict(kind="filter", **conditions)), ()


def _strict(question):
    """Return (operation, arguments, explicit source names) only for a complete instruction."""
    text = _POLITE.sub("", question.strip()).strip().rstrip(".!?").rstrip()
    sheet = ""
    if re.search(r"[a-z]\d", text, re.I) and re.match(
            r"^(?:do|what|how|calculate|give|tell|show|average|sum|find|median|add up|explain|walk me through|"
            r"check|audit|xem|trung|tổng|tính|trong|cho|giải thích|nếu vùng|kiểm tra)\b", text, re.I):
        if found := _range_answer(text):
            return "data_analyze", dict(sheet=found[0], analysis=found[1]), ()
    if re.match(r"^(?:save|export|lưu|xuất|lọc|i need|tôi cần|mình cần)\b", text, re.I) and (plan := _export_selection(text)):
        return plan
    if not _START.match(text) and not _SHEET.match(text) and not re.match(r"^(?:make|enter|in đậm)\b", text, re.I):
        return
    # Never remove a sheet-like phrase from a literal, formula, or JSON matrix.
    masked = LITERAL.sub(lambda m: "·"*len(m[0]), text)
    refs = [m for regex in (_SHEET, _QUALIFIED) for m in regex.finditer(text)
            if masked[m.start()] != "·" or regex is _QUALIFIED]
    if len(refs) > 1:
        return
    if refs:
        ref = refs[0]
        sheet = unquote(ref[1] or ref[2])
        before, after = text[:ref.start()], text[ref.end():]
        if ref.re is _QUALIFIED:
            if not re.match(r"(?:format|định dạng|make|in đậm|explain|giải thích|check|kiểm tra)\b", text, re.I):
                return
            text = before+after
        else:
            before = re.sub(r"\b(?:directly|trực tiếp) $", "", before, flags=re.I)
            if not before:
                text = _POLITE.sub("", after.lstrip(", "))
            else:
                text = (before.rstrip() + (" " if after.startswith(" ") else "") + after.lstrip()).strip()
    if not refs:
        # A short English tab name between an explicit cell destination and an action.
        if name := re.search(rf"\bon ({_NAME})(?= (?:and fill|using {_AREA}\b))", text, re.I):
            if mask_literals(text)[name.start()] != " ":
                sheet = unquote(name[1])
                text = text[:name.start()] + text[name.end():].lstrip()
    readonly = NO_EXPORT.sub("", text)
    if readonly != text:
        result = analysis(readonly)
        if result:
            return "data_analyze", dict(sheet=sheet, analysis=result), ()
        return
    if m := re.fullmatch(r"(?:inspect|show|list|xem|liệt kê) (?:the |các )?(?:headers?|tiêu đề(?: cột)?) "
                         r"(?:on|in|at|ở|tại) (?:row|hàng|dòng) (\d{1,7})", text, re.I):
        return "excel_inspect", {"detail": dict(sheet=sheet, header_row=int(m[1]), limit=100)}, ()
    if result := analysis(text):
        return "data_analyze", dict(sheet=sheet, analysis=result), ()
    preview = re.match(r"(?:preview(?: only)?(?: the change to)?|xem trước)(?: *: *| +)", text, re.I)
    if preview:
        assignment = re.fullmatch(rf"(?:set|đặt) (?:cell |ô )?({_CELL}) (?:to|=|thành|bằng) ({_NUMBER}|{_QUOTED})",
                                  text[preview.end():], re.I)
        if assignment:
            value = unquote(assignment[2]) if LITERAL.fullmatch(assignment[2]) else json.loads(assignment[2])
            change = dict(kind="set", cell=assignment[1].upper(), value=value)
            return "data_analyze", dict(sheet=sheet, analysis=dict(kind="preview", changes=[change])), ()
    if changes := _batch(text[preview.end():] if preview else text):
        if preview:
            return "data_analyze", dict(sheet=sheet, analysis=dict(kind="preview", changes=changes)), ()
        return "excel_batch", dict(sheet=sheet, changes=changes), ()
    if m := re.fullmatch(r"(?:filter|lọc|export|xuất) (?:the )?(?:rows |các dòng |các hàng )?"
                         r"(?:where |khi |với |có )?(.+?)"
                         r"(?: to a (?:new|separate) workbook| ra một (?:bảng|sổ) tính (?:riêng|mới)|"
                         r" and save (?:the )?matching rows in a new excel file| rồi lưu (?:(?:các|những) )?dòng phù hợp vào tệp excel mới)?",
                         text, re.I):
        conditions = _conditions(m[1])
        if conditions and (len(conditions["filters"]) > 1 or re.search(r" (?:and save|rồi lưu) ", text, re.I)):
            return "data_filter", dict(sheet=sheet, query=dict(kind="filter", **conditions)), ()
    if m := re.fullmatch(rf"(?:save|export|lưu|xuất) (?:a |bảng )?pivot (?:of )?(sum|mean|tổng|trung bình) "
                         rf"(?:of )?({_NAME}) (?:by|theo) ({_NAME}) (?:across|theo cột) ({_NAME})", text, re.I):
        query = dict(kind="pivot", operation=_STATS[m[1].casefold()], column=unquote(m[2]),
                     group_by=[unquote(m[3])], pivot_by=unquote(m[4]))
        return "data_filter", dict(sheet=sheet, query=query), ()
    if m := re.fullmatch(rf"(?:export|save|xuất|lưu) (join|comparison|consolidation|reconciliation|bảng ghép|"
                         rf"so sánh|bảng gộp|đối soát) (?:of |for )?({_FILE}) (?:and|with|và|với) ({_FILE})"
                         rf"(?: (?:by|on|theo) ({_NAME}))?(?: (?:for|cột) ({_NAME}))?", text, re.I):
        kind = {"join": "join", "bảng ghép": "join", "comparison": "compare", "so sánh": "compare",
                "consolidation": "consolidate", "bảng gộp": "consolidate",
                "reconciliation": "reconcile", "đối soát": "reconcile"}[m[1].casefold()]
        if sheet:
            return
        query = dict(kind=kind)
        if m[4]:
            query["key"] = unquote(m[4])
        if m[5]:
            query["column"] = unquote(m[5])
        return "data_filter", dict(query=query), (m[2], m[3])


_OPENING = re.compile(
    r"(?:(?:please|(?:can|could|would|will) you|would you mind|help me|ban(?: co the)?|vui long|hay|"
    r"nho ban|giup (?:minh|toi)|lam on) ){1,3}")
_CLOSING = re.compile(
    r"(?:,? (?:please|thanks|thank you|for me|for us|(?:giup|gium|ho|cho) (?:minh|toi|em)|"
    r"voi|nhe|nha|duoc khong)){1,3}$")


def _named_source(kinds):
    """(a file name in front of the request, a file name in it) for these kinds of file."""
    book = rf"""(?:"[^"]+\.{kinds}"|“[^”]+\.{kinds}”|[\w-]+\.{kinds})"""
    return (re.compile(rf"(?:(?:in|on|from|using|for|looking at|trong|tren|tu|voi|o|dung) (?:the )?(?:(?:file|tep|workbook) )?)?"
                       rf"({book}(?= |[,:])|[\w-]+(?: [\w.-]+){{1,6}}\.{kinds}(?=[,:]))[,:]? "),
            re.compile(rf" (?:in|from|of|on|using|trong|tren|tu|cua|o) (?:the )?(?:(?:file|tep|workbook) )?({book})(?=$|[, ]|[?.!]$)"))


_BOOK, _TEXT_TABLE = _named_source("xlsx"), _named_source("(?:csv|tsv)")


def _trim(text):
    from .office_excel_language import fold, names_someone
    text = text.strip().rstrip(".!?").rstrip()
    words = fold(mask_literals(text))
    start = m.end() if (m := _OPENING.match(words)) else 0
    end = m.start() if (m := _CLOSING.search(words)) and not names_someone(text[m.start():], text) else len(text)
    return text[start:end].strip()


def parse(question, *, xlsx=True):
    """Keep each explicit source separate from sheet names, output names and data."""
    if len(question) > 1800:
        return _parse_action(question, xlsx=xlsx)
    from .office_excel_language import fold
    text = _trim(question) if xlsx else question
    front, inside = _BOOK if xlsx else _TEXT_TABLE
    if re.search(r"\.xlsx\b" if xlsx else r"\.[ct]sv\b", text, re.I):
        if len(re.findall(r"\.(?:xlsx|csv|tsv)\b", text, re.I)) > 1:
            # Explicit two-table queries keep both sources in mention order.
            return _strict(text)
        if re.search(r"\.(?:docx?|pptx?|pdf|txt|md)\b", text, re.I):
            return
        words = fold(text)
        if source := front.match(words) or inside.search(words):
            # Do not reinterpret a filename in quoted data as an attachment.
            if source.start() and mask_literals(text)[source.start()+1] == " ":
                return
            name = unquote(text[slice(*source.span(1))])
            rest = text[:source.start()] + text[source.end():]
            # Asking to show an existing formula is a raw lookup. Only
            # explanations and checks need the analysis operation.
            if re.search(r"\b(?:show (?:me )?|read |doc |cho (?:toi|minh) xem )(?:the )?(?:formula|cong thuc)\b",
                         fold(rest)) and not re.search(r"\b(?:check|explain|verify|kiem tra|giai thich)\b", fold(rest)):
                return
            plan = _parse_action(_trim(rest), xlsx=xlsx)
            if plan and not plan[2]:
                return plan[0], plan[1], (name,)
            return
    return _parse_action(text, xlsx=xlsx)


def _parse_action(question, *, xlsx):
    from . import office_excel_filters, office_excel_language as language, office_excel_styles
    # An explicit formula assignment can mention totals and ranges too.
    if xlsx and len(question) <= 1800 and language.mentions_formula(question):
        if formula := language.formula_edit(question):
            return formula
    if plan := _strict(question):
        if xlsx and plan[0] == "data_analyze" and not plan[1].get("sheet"):
            # As with conversational summaries, evaluate supported arithmetic
            # on a single workbook. Unsupported formulas still fail closed.
            analysis = plan[1]["analysis"]
            if analysis["kind"] in ("sum", "mean", "median", "min", "max", "distinct", "range"):
                analysis["arithmetic"] = True
        return plan
    if len(question) > 1800:
        return
    if not xlsx:  # a CSV file has no formulas or styles, but its rows are filtered like a workbook's
        return office_excel_filters.parse(question)
    if plan := language.conversational(question):
        return plan
    preview = re.match(r"(?:preview(?: only)?|xem truoc)(?: *: *| +)", language.fold(question))
    text = question[preview.end():] if preview else question
    plan = language.formula_edit(text) or office_excel_styles.parse(text)
    if not plan and not preview:
        export = office_excel_filters.parse(question)
        if export:
            export[1]["query"]["arithmetic"] = True
        return export
    if plan and preview:
        return language.Request(plan[0], plan[1]["sheet"], {"changes": plan[1]["changes"]}, preview=True).plan()
    return plan


def bind(plan, files):
    name, options, names = plan
    allowed = {"xlsx"} if name in ("excel_batch", "excel_inspect") else {"xlsx", "csv", "tsv"}
    sources = [f for f in files if f["name"].casefold().split(".")[-1] in allowed]
    if names:
        ordered = []
        for requested in names:
            hits = [f for f in sources if f["name"].casefold() == requested.casefold()]
            if len(hits) != 1 or hits[0] in ordered:
                raise ValueError("Attach the uniquely named workbook." if len(names) == 1
                                 else "Attach two distinct, uniquely named tables.")
            ordered.append(hits[0])
        if len(ordered) == 1:
            return dict(options, file_id=ordered[0]["id"])
        return dict(options, file_id=ordered[0]["id"], other_file_id=ordered[1]["id"])
    if len(sources) != 1:
        raise ValueError("Please specify one workbook.")
    return dict(options, file_id=sources[0]["id"])


_TITLES = {"sum": "total", "mean": "average", "min": "lowest", "max": "highest", "count": "filled cells", "distinct": "different values",
           "unique": "values", "duplicates": "repeated values", "current_total": "total now", "projected_total": "new total",
           "projected_mean": "new average", "projected_min": "new lowest", "projected_max": "new highest"}


def _show(value, pair=": "):
    """A cell, a list of cells or a list of rows as plain text in Markdown. Numbers stay as they are: one may be a year or a code."""
    if isinstance(value, list):
        return ", ".join(pair.join(map(_show, v)) if isinstance(v, list) else _show(v) for v in value) or "none"
    return re.sub(r"([\\\[\]!*<>#_\x60|])", r"\\\1", " ".join(str("" if value is None else value).split()))


def _result(value):
    """A calculated number, with up to four decimals."""
    return f"{round(value, 4) or value:,}" if type(value) in (int, float) else _show(value, " × ")


def _items(data):
    for key, value in data.items():
        title = f"- {key.replace('_', ' ')}: "
        if isinstance(value, dict):
            value = [value] if value else []
        if isinstance(value, list) and value and isinstance(value[0], dict):
            yield title
            for item in value:
                yield "  - " + ", ".join(f"{k.replace('_', ' ')}: {_show(v)}" for k, v in item.items() if v != [])
        elif value != []:
            yield title + _show(value)


def answer(result):
    """What the user reads instead of the raw result."""
    def lines(title, values):
        return f"{title}:\n\n" + "\n".join(f"- {_TITLES.get(k, k)}: {_result(v)}" for k, v in values.items())

    kind = result.get("kind")
    if "value" in result and "column" in result:
        unit = "%" if kind in ("percentage", "growth") else ""
        return f"{result['column']} = {result['value']}{unit}"
    if kind == "range":
        return lines(f"{_show(result['sheet'])}, {result['cell_range']}", result["statistics"])
    if kind == "scenario":
        cost = f" minus {_show(result['cost_column'])}" if "cost_column" in result else ""
        return lines(f"{_show(result.get('column') or result['range'])} {result['percent']:+g}%{cost}",
                     {k: result[k] for k in ("current_total", "projected_total", "change", "projected_mean", "projected_min", "projected_max")})
    if kind == "lookup" and result["values"]:
        return f"{_show(result['column'])}: {_show(result['values'])}"
    if "preview_truncated" in result:
        columns, rows = result.get("columns"), result.get("rows")
        if not rows:
            return {"duplicates": "No repeated values.", "unique": "No values."}.get(kind, "No matching rows.")
        groups = "column" in result and kind not in ("duplicates", "unique")   # the last column is the result for each group
        rows = [["---"] * len(columns)] + [[*map(_show, row[:-1]), (_result if groups else _show)(row[-1])] for row in rows]
        return "\n".join("| " + " | ".join(row) + " |" for row in ([_show(c) for c in columns], *rows)) + (
            "\n\nOnly the first rows are shown." if result["preview_truncated"] else "")
    return "\n".join(_items(result))


def ambiguous_number(question, writing=False):
    """A decimal point with three digits can denote a thousands group in Vietnamese.
    No file shows what 25.000 means as a new value (`writing`), so ask in every language then."""
    text = mask_literals(question)
    unclear = re.findall(r"(?<![\w.])[1-9]\d{0,2}\.\d{3}(?!\w)", text)
    return bool(unclear) and (writing and any(n.endswith("00") for n in unclear) or bool(
        re.search(r"\b(?:đặt|áp dụng|lọc|xuất|cột|tính|vùng|thêm|nhập|chèn|giá trị|trong|"
                  r"sửa|đổi|điền|ghi|cập nhật)\b", text, re.I)))
