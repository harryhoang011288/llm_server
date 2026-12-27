"""Ordered operations on flat, literal lists. Keep duplicates unless removal is explicit."""
import json
import re

_ITEM = r"[\w-]{1,36}(?: [\w-]{1,36}){0,2}"
_LIST = r"([^.!?]{1,320})"
_OUT = (r"(?:(?:give|return|output) (?:only )?(?:a )?json array(?: only)?|"
        r"(?:chỉ )?(?:ghi|trả về|trả) (?:một )?mảng json)")
_ORDER = r"(?: in (?:that|input|original|first-seen) order| theo thứ tự (?:ban đầu|nhập|xuất hiện lần đầu))"


def _items(raw):
    values = []
    for value in re.split(r",\s*", raw):
        if value.startswith("“") and value.endswith("”") or value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        if (not re.fullmatch(_ITEM, value)
                or re.search(r"\b(?:and|or|except|then|not|but|if|instead|và|hoặc|trừ|rồi|nếu|không)\b", value, re.I)):
            return None
        values.append(value)
    return values if 2 <= len(values) <= 32 else None


def _edit(text):
    if m := re.fullmatch(r"(swap (?:the )?first and last|reverse (?:the )?order of)"
                         rf" (?:stops|names|items|entries|labels) (?:in|of) {_LIST}\. {_OUT}"
                         r"(?: of the new (?:route|list)(?:, with names as written)?)?", text, re.I):
        if items := _items(m[2]):
            if m[1].lower().startswith("reverse"):
                return items[::-1]
            return [items[-1], *items[1:-1], items[0]]
    if m := re.fullmatch(rf"(?:remove|drop) (?:only )?the (first|last) occurrence of ({_ITEM}) from "
                         rf"(?:the )?(?:list|sequence) {_LIST}\. (?:{_OUT}|"
                         r"return the remaining (?:names|items) in order as a json array only)", text, re.I):
        if (items := _items(m[3])) and m[2] in items:
            chosen = items.index(m[2]) if m[1].lower() == "first" else len(items) - 1 - items[::-1].index(m[2])
            return items[:chosen] + items[chosen + 1:]
    if m := re.fullmatch(rf"đảo thứ tự (ba )?(?:tên |mục )?trong danh sách {_LIST}\. "
                         rf"(?:giữ nguyên từng tên\. )?{_OUT}", text, re.I):
        if (items := _items(m[2])) and (not m[1] or len(items) == 3):
            return items[::-1]
    if m := re.fullmatch(rf"(?:danh sách(?: việc)?|lịch(?: hôm nay)?) (?:gồm|là) {_LIST}\. "
                         rf"(?:chèn “({_ITEM})” (?:ngay )?(trước|sau) “({_ITEM})”|"
                         rf"chuyển “({_ITEM})” (lên đầu|xuống cuối)(?:, giữ thứ tự các việc khác)?)\. "
                         rf"{_OUT}(?: mới| sau khi chèn)?", text, re.I):
        target = m[4] or m[5]
        if (items := _items(m[1])) and items.count(target) == 1:
            if m[2]:
                items.insert(items.index(target) + (m[3].casefold() == "sau"), m[2])
            else:
                items.remove(target)
                items.insert(0 if m[6].casefold() == "lên đầu" else len(items), target)
            return items


def _unique(text):
    if m := re.fullmatch(rf"merge (?:the )?duplicate (?:labels|names|items) {_LIST} without regard to case\. "
                         r"(?:output|return) only (?:the )?unique (?:labels|names|items) in lowercase as a json array"
                         + _ORDER, text, re.I):
        if items := _items(m[1]):
            return list(dict.fromkeys(i.lower() for i in items)) if all(i.isascii() for i in items) else None
    if m := re.fullmatch(rf"(?:(?:our|the) (?:\w+ )?tags arrived as |(?:tags|items|names|labels): ){_LIST}\. "
                         rf"keep (?:the )?(first|last) occurrence of each (?:tag|item|name|label) and {_OUT}"
                         rf"(?:{_ORDER})?", text, re.I):
        if items := _items(m[1]):
            return list(dict.fromkeys(items)) if m[2].lower() == "first" else list(dict.fromkeys(items[::-1]))[::-1]
    if m := re.fullmatch(rf"danh sách(?: điểm dừng)? là {_LIST}\. bỏ (?:điểm|mục|tên) trùng, "
                         rf"giữ thứ tự xuất hiện lần đầu\. {_OUT}(?: tên các điểm)?", text, re.I):
        if items := _items(m[1]):
            return list(dict.fromkeys(items))
    if m := re.fullmatch(rf"(?:đọc lần lượt )?(?:các lựa chọn|các món|danh sách) “{_LIST}”\. "
                         rf"chỉ giữ lần xuất hiện (đầu|cuối) của mỗi (?:món|mục)\. {_OUT}"
                         r"(?: theo vị trí còn lại)?(?:, không thêm lời)?", text, re.I):
        if items := _items(m[1]):
            return list(dict.fromkeys(items)) if m[2].casefold() == "đầu" else list(dict.fromkeys(items[::-1]))[::-1]


def _intersection(text):
    m = re.fullmatch(rf"(\w+) can (cover|offer|use) {_LIST}\. (\w+) can \2 {_LIST}\. "
                     r"(?:return|give) only (?:their )?shared options in (\w+)'s order as a json array", text, re.I)
    if m and m[1].casefold() != m[4].casefold() and m[6] in (m[1], m[4]):
        first, second = (_items(re.sub(r",? or ", ", ", v, flags=re.I)) for v in (m[3], m[5]))
        if first and second and len(set(first)) == len(first) and len(set(second)) == len(second):
            overlap = set(first).intersection(second)
            if len({v.casefold() for v in first + second}) == len(set(first + second)):
                return [v for v in (first if m[6] == m[1] else second) if v in overlap]


def _filter(text):
    """Apply one explicit positive status, difference or exclusive union in source order."""
    if m := re.fullmatch(r"only (\w+) (guests|students|applicants|employees) (?:get|receive) \w+\. "
                         rf"\2 in (arrival|input|registration) order: {_LIST}\. (?:return|give) eligible names "
                         r"in \3 order as a json array only", text, re.I):
        rows = _items(m[4])
        if not rows or any(len(row.split()) != 2 for row in rows):
            return
        pairs = [row.split() for row in rows]
        if len({name.casefold() for name, _ in pairs}) != len(rows):
            return
        if any(state.casefold() == m[1].casefold() for _, state in pairs):
            return [name for name, state in pairs if state.casefold() == m[1].casefold()]
    a = re.fullmatch(rf"(?:cần mua|danh sách cần mua gồm) {_LIST}\. (?:trong \w+ )?đã có {_LIST}\. "
                     rf"{_OUT} (?:các )?món còn thiếu theo thứ tự (?:ban đầu|nhập)", text, re.I)
    b = re.fullmatch(rf"nhóm (\w+) có {_LIST}\. nhóm (\w+) có {_LIST}\. "
                     rf"ai (?:chỉ )?tham gia đúng một nhóm\? {_OUT} (?:các )?tên theo thứ tự xuất hiện lần đầu", text, re.I)
    if a:
        raw = a[1], a[2]
    elif b and b[1].casefold() != b[3].casefold():
        raw = b[2], b[4]
    else:
        return
    first, second = (_items(re.sub(r",? và ", ", ", value, flags=re.I)) for value in raw)
    if not first or not second or any(len(values) != len(set(values)) for values in (first, second)):
        return
    if len({item.casefold() for item in first + second}) != len(set(first + second)):
        return
    return [i for i in (first if a else first + second) if (i in first) != (i in second)]


def list_answer(text):
    if not isinstance(text, str) or len(text) > 640 or not text.isprintable() or "json" not in text.lower():
        return None
    text = text.strip().removesuffix(".")
    for project in (_edit, _unique, _intersection, _filter):
        if (result := project(text)) is not None:
            return json.dumps(result, ensure_ascii=False)
