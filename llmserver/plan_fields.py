"""Project and serialize literal fields from a complete, bounded user-supplied record."""
import csv
import io
import json
import re

from .plan_output import extract
from .plan_values import named_values


_KEY = r"[^\W\d][\w-]{0,39}"
_TOKEN = r"[\w-]{1,64}"
_VALUE = r"[\w'-]{1,64}(?: [\w'-]{1,25}){0,5}"
_INTEGER = r"-?[0-9]{1,18}"
_DECIMAL = r"[+-]?[0-9]{1,18}\.[0-9]{1,12}"
_TYPE = r"(?:string|integer|boolean|null|chuỗi|số nguyên)"
_SEP = r"(?:, ?(?:and |và )?| (?:and|và) )"
_ONLY = r"(?:(?:give|return|extract|output|copy) (?:only|just) (?:the )?|chỉ (?:ghi|trả lời|trả về) )"
_JSON = (r"(?:(?:give|return|output|use|write) (?:only )?(?:a )?json(?: object)?(?: only)? with|"
         r"chỉ (?:trả về|ghi|xuất) json (?:với|có)) ")
_KEYS = _JSON + r"(?:the |các )?(?:exact |just |đúng |một )?(?:keys?|fields?|khóa|trường) "
_WIDTHS = {word: i for words in ("one two three four five six seven eight nine ten".split(),
                                 "một hai ba bốn năm sáu bảy tám chín mười".split())
           for i, word in enumerate(words, 1)}
_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth")
_NUMERIC_WIDTH = "(?:[1-9][0-9]?|" + "|".join(_WIDTHS) + ")"
_AMBIGUOUS = re.compile(r"\b(?:or|and|then|except|not|no|if|instead|hoặc|và|rồi|trừ|không|nếu)\b", re.I)
_TRANSLATIONS = {"xe": ("vehicle", "car", "asset"), "chỗ": ("seats", "places"), "mã": ("code", "id"),
                 "hộp": ("boxes",), "vé": ("tickets",), "phòng": ("room",), "giường": ("beds",)}


def _simple(value):
    """An unquoted value may be a single token or one proper name, not a clause."""
    if re.fullmatch(_DECIMAL, value):
        return True
    return (re.fullmatch(_VALUE, value) is not None and not _AMBIGUOUS.search(value)
            and not value.startswith("'") and not value.endswith("'")
            and (" " not in value or all(word[0].isupper() for word in value.split())))


def _cast(value, kind):
    if kind in ("string", "chuỗi"):
        return value
    if kind in ("integer", "số nguyên") and re.fullmatch(_INTEGER, value):
        return int(value)
    if kind == "boolean" and value in ("true", "false"):
        return value == "true"
    if kind != "null" or value != "null":
        raise ValueError("incompatible field type")
    return None


def _assignments(data):
    """Reject incomplete or repeated bindings even outside the requested subset."""
    row = {}
    for field in re.split(r"[,;] ?", data):
        pair = re.fullmatch(rf"({_KEY}) ?= ?({_VALUE}|{_DECIMAL})", field)
        if not pair or pair[1] in row or not _simple(pair[2]):
            return
        row[pair[1]] = pair[2]
    if len(row) <= 12 and len({name.casefold() for name in row}) == len(row):
        return row


def _object(data, request):
    """Use explicit field names and types. Never select a source by its type alone."""
    aliases = {}
    if source := re.fullmatch(r"(?:data row|row|record|dòng dữ liệu|dòng|bản ghi): (.+)", data, re.I):
        row = _assignments(source[1])
        if not row:
            return
        if subset := re.fullmatch(
                r"(?:export|return|output) only (.+) as json strings in (?:a |one |a single )object|"
                r"chỉ (?:ghi|trả về) (?:hai |các )?trường (.+) dạng chuỗi trong một đối tượng json", request, re.I):
            keys = re.split(_SEP, subset[1] or subset[2], flags=re.I)
            if ("hai trường " in request.casefold() and len(keys) != 2) or len(set(keys)) != len(keys):
                return
            if all(k in row for k in keys):
                return {k: row[k] for k in keys}
            return
    elif source := re.fullmatch(rf"({_KEY}) ({_TOKEN}) (?:has|có) ([0-9]{{1,18}}) ({_KEY})", data, re.I):
        # A labelled identifier and a count, including Vietnamese labels
        # paired with English schema keys.
        first, last = source[1].casefold(), source[4].casefold()
        if first == last or _AMBIGUOUS.search(data):
            return
        row = {first: source[2], last: source[3]}
        for field in row:
            for key in (field, *_TRANSLATIONS.get(field, ())):
                if key in aliases:
                    return
                aliases[key] = field
    else:
        return
    fields = re.fullmatch(_KEYS + r"(.+)", request, re.I)
    if not fields:
        return
    result, used = {}, set()
    for entry in re.split(_SEP, fields[1], flags=re.I):
        item = re.fullmatch(rf'(["\x60]?)({_KEY})\1 \(({_TYPE})\)', entry, re.I)
        if not item:
            return
        name, kind = item[2], item[3].casefold()
        key = aliases.get(name.casefold()) if aliases else name
        if key not in row or key in used:
            return
        used.add(key)
        result[name] = _cast(row[key], kind)
    return result


def _array(data, request):
    row = re.fullmatch(r"(?:data row|row|dòng dữ liệu|dòng)[:]? (.+)", data, re.I)
    fields = re.fullmatch(r"(?:(?:return|output|give) (?:only )?(?:a )?json array with|"
                          r"chỉ (?:ghi|trả về) mảng json gồm) (.+)", request, re.I)
    if not row or not fields:
        return
    cells = row[1].split("|")
    specs = re.split(_SEP, fields[1], flags=re.I)
    if len(specs) != len(cells) or not 2 <= len(cells) <= len(_ORDINALS) or not all(map(_simple, cells)):
        return
    result = []
    for i, entry in enumerate(specs):
        ordinal = rf"(?:the )?{_ORDINALS[i]}(?: field)? as (?:an? )?"
        if len(cells) == 2:
            ordinal = rf"(?:{ordinal}|trường {'đầu' if not i else 'sau'} dạng )"
        if not (item := re.fullmatch(ordinal + rf"({_TYPE})", entry, re.I)):
            return
        result.append(_cast(cells[i], item[1].casefold()))
    return result


def _literal(data, request):
    """Only copy a value which the user identifies explicitly as literal text."""
    if row := re.fullmatch(rf"(?:record|item|bản ghi) ({_TOKEN}) (?:belongs to|thuộc) ({_VALUE})", data, re.I):
        nested = re.fullmatch(
            _JSON + rf"(?:one object under|một đối tượng trong khóa) ({_KEY}) "
            rf"(?:containing (?:just )?|gồm hai khóa )({_KEY}) (?:and|và) ({_KEY})", request, re.I)
        if not nested or not _simple(row[2]):
            return
        labels = [k.casefold() for k in nested.group(2, 3)]
        if set(labels) == {"code", "city"} or set(labels) == {"id", "city"}:
            return {nested[1]: {k: row[2] if k.casefold() == "city" else row[1] for k in nested.group(2, 3)}}
        return
    spec = re.fullmatch(_KEYS + rf"({_KEY})(?: \((?:string|chuỗi)\))?(?: (.+))?", request, re.I)
    if not spec:
        return
    key, reference = spec[1], spec[2] or ""
    if m := re.fullmatch(r'(?:the |printed |the printed )?(?:label is|nhãn ghi) "([^"\\]{0,128})"', data, re.I):
        if re.fullmatch(r"(?:holding|containing) (?:this|the) (?:literal )?label|chứa nguyên nhãn", reference, re.I):
            return {key: m[1]}
    elif m := re.fullmatch(rf"(?:(?:{_KEY} )?(?:code|id|identifier)(?: is)?|mã (?:({_KEY}) )?là) ({_TOKEN})",
                           data, re.I):
        ref = re.fullmatch(r"(?:set to|holding) (?:that|the) (?:code|identifier|id)|chứa mã (?:(\w+) )?này",
                           reference, re.I)
        if ref and not _AMBIGUOUS.search(data) and (not ref[1] or ref[1].casefold() == (m[1] or "").casefold()):
            return {key: m[2]}
    elif m := re.fullmatch(rf"(?:(?:location|destination|city|name) is|(?:nơi giao|địa điểm|tên) là) ({_VALUE})",
                           data, re.I):
        if _simple(m[1]) and re.fullmatch(r"and this name|và giá trị là tên(?: nơi giao| địa điểm)?", reference, re.I):
            return {key: m[1]}
    elif m := re.fullmatch(r"(?:description is|text is|mô tả là): ([^.?!]{1,180})\. "
                           r"(?:omit (?:the |the final )?period|bỏ dấu chấm cuối)", data, re.I):
        if not reference and key.casefold() in ("text", "description", "message", "mô_tả"):
            return {key: m[1]}


def _row(values, delimiter):
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter, lineterminator="", quoting=csv.QUOTE_MINIMAL).writerow(values)
    return out.getvalue()


def _delimited(text):
    match = re.fullmatch(
        r"(?:(?:write|output|return) one (csv|tsv) row without a header in the order|"
        r"chỉ (?:ghi|trả về) một dòng (csv|tsv) không tiêu đề theo thứ tự) ([^.]+)\. (.+)", text, re.I)
    if match:
        headers = [s.casefold() for s in re.split(r", ?", match[3])]
        if (not 2 <= len(headers) <= 12 or len(set(headers)) != len(headers)
                or any(not re.fullmatch(rf"{_KEY}(?: {_KEY})?", h) for h in headers)):
            return
        fields = {}
        for cell in re.split(r", ?", match[4]):
            hits = [h for h in headers if cell[:len(h)+1].casefold() == h + " "]
            if len(hits) != 1 or hits[0] in fields:
                return
            value = cell[len(hits[0])+1:]
            if not _simple(value):
                return
            fields[hits[0]] = value
        if len(fields) == len(headers):
            return _row([fields[h] for h in headers], "," if (match[1] or match[2]).lower() == "csv" else "\t")
    if match := re.fullmatch(r"(?:produce|write|give|output) only one csv row\. (.+)\. "
                             r"use minimal (?:double )?quoting", text, re.I):
        cells = match[1].split(". ")
        if not 2 <= len(cells) <= len(_ORDINALS):
            return
        values = []
        for ordinal, cell in zip(_ORDINALS, cells):
            value = re.fullmatch(rf"{ordinal}(?: field)? is ([^.?!]{{1,120}}?)( including the comma)?", cell, re.I)
            if not value or (value[2] and "," not in value[1]):
                return
            if not all(_simple(part.replace('"', '')) for part in re.split(r", ?", value[1])):
                return
            values.append(value[1])
        return _row(values, ",")


def _plain(text):
    if m := re.fullmatch(
            rf"(?:write|format|viết) ([0-9]{{1,64}}) (?:as exactly|dưới dạng đúng) ({_NUMERIC_WIDTH}) "
            r"(?:digits, (?:padding|pad) on the left with zeros|chữ số, thêm số 0 bên trái)"
            r"(?:\. (?:no other text|không ghi gì thêm))?", text, re.I):
        width = int(m[2]) if m[2].isdigit() else _WIDTHS.get(m[2].casefold())
        if width is not None and len(m[1]) <= width <= 64:
            return m[1].zfill(width)
    if m := re.fullmatch(
            rf"(.+)\. {_ONLY}(?:value of |giá trị (?:của )?)?({_KEY})(?:\. preserve trailing zeros|"
            r", giữ nguyên số 0 cuối)", text, re.I):
        if pairs := named_values(m[1]):
            return pairs.get(m[2])
        if scalar := re.fullmatch(rf"{re.escape(m[2])} ?[:=] ?({_DECIMAL})", m[1]):
            return scalar[1]
    if m := re.fullmatch(rf"((?:record|bản ghi) {_TOKEN} (?:was sent to|được gửi đến) {_VALUE}) "
                         rf"(?:yesterday|today|hôm qua|hôm nay)\. {_ONLY}(.+)", text, re.I):
        return extract(m[1], m[2])
    if m := re.fullmatch(rf"(?:put|write|chỉ ghi) ({_TOKEN}(?:{_SEP}{_TOKEN}){{1,15}}) "
                         r"(?:on separate lines in that order(?:\. no bullets or extra text)?|"
                         r"theo thứ tự đó, mỗi mục một dòng(?:, không đánh dấu đầu dòng)?)", text, re.I):
        return "\n".join(re.split(_SEP, m[1], flags=re.I))
    if m := re.fullmatch(rf"(?:read|deduplicate|lọc trùng) ({_TOKEN}(?:, ?{_TOKEN}){{1,23}})\. "
                         r"(?:keep first occurrences only\. give comma-separated values(?: and no explanation)?|"
                         r"chỉ ghi lần xuất hiện đầu tiên theo thứ tự, cách nhau bằng dấu phẩy)", text, re.I):
        return ",".join(dict.fromkeys(re.split(r", ?", m[1])))
    return _delimited(text)


def render_fields(text: str, allow_json: bool) -> str | None:
    """Preserve supplied case, accents, ordering and precision. Defer unrecognized contracts."""
    if not isinstance(text, str) or not 8 <= len(text) <= 640 or not text.isprintable():
        return None
    text = text.strip().removesuffix(".")
    if not re.search(r"\bjson\b", text, re.I):
        return _plain(text)
    if allow_json:
        data, sep, request = text.rpartition(". ")
        if sep:
            try:
                for project in (_object, _array, _literal):
                    if (result := project(data, request)) is not None:
                        return json.dumps(result, ensure_ascii=False, allow_nan=False)
            except ValueError:
                return None
