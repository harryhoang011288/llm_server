"""Separate spreadsheet lookups from edits and bind their literal targets."""

import json
import re

from .office_intent import LITERAL, cell_edit, introduces_value, mask_literals


_ADDRESS = r"\$?[a-z]{1,3}\$?[1-9]\d{0,6}"
_CELLS = re.compile(
    rf"(?<![\w$])({_ADDRESS})(?:\s*(?::|[-–]|to|through|đến|tới)\s*({_ADDRESS}))?(?![\w$]|\.\w)", re.I)
_LOCATION = r"(?:on|in|of|trên|tại|ở|bên|trong|của|from)"
_TAB = r"(?:(?:work)?sheet|tab|trang(?: tính)?|thẻ)"
# Do not swallow a destination in "put 5 in C8 on the Cold Storage tab".
# Names containing conjunctions or prepositions can be passed in quotes.
_STOP = (r"(?:and|or|và|hoặc|hay|to|with|as|thành|bằng|là|read|here|only|nhé|at|ghi|bị|contains|có|"
         r"giúp|vào đây|into|changed to|aloud|dưới dạng|để)")
_WORD = rf"(?!(?:{_LOCATION}|{_TAB}|{_STOP})\b)[\w-]+"
_NAME = rf"{_WORD}(?:[ \t]+{_WORD}){{0,14}}"
SHEET_LOCATION = re.compile(
    rf"\b{_LOCATION}\s+(?:(?:the\s+)?({_NAME})\s+{_TAB}|"
    rf"{_TAB}\s+(?:(?:named|tên là|tên)\s+)?({_NAME}))"
    r"(?:\s+(?:in|of|trong|của)\s+(?:(?:file|tệp|tập tin)\s+)?([\w-]+\.xlsx)\b|"
    rf"(?=\s*(?:[,.?!;](?!\w)|$|{_STOP}\b|(?:trong|của) (?:sổ|bảng tính)\b|from (?:the |this )?workbook\b)))", re.I)
_SHORT_TAB = re.compile(
    rf"(?P<address>{_ADDRESS})\s+(?P<location>on|of|trên|của)\s+(?P<name>[\w-]+)"
    r"(?=\s*(?:[,.?!;](?!\w)|$|(?:to|with|as|read|the new value|thành|bằng|là)\b))", re.I)
_LEADING_TAB = re.compile(
    r"^(?:on|trên|ở)\s+([\w-]+)\s*,\s*(?=(?:(?:please|hãy|vui lòng) )?"
    r"(?:put|set|write|enter|read|show|đặt|nhập|điền|đọc|xem)\b)", re.I)
_QUALIFIED = re.compile(rf"(?<![^\s(:,;])([\w-]+)!(?={_ADDRESS}\b)", re.I)
_SHEET_NUMBER = re.compile(rf"\b{_LOCATION}\s+(sheet\d+)\b(?=\s*(?:[,.?!;](?!\w)|$|"
                           r"(?:in|of|trong|của|to|thành|bằng|là|with|read|only|nhé)\b))", re.I)
_SHEET = re.compile(rf"\b(?:{_LOCATION}\s+)?{_TAB}\s+"
                    r"(?:(?:named|tên là|tên)\s+)?$", re.I)
_BEFORE_NAME = re.compile(rf"\b{_LOCATION}\s+(?:the\s+)?$", re.I)
_AFTER_NAME = re.compile(rf"\s+{_TAB}\b", re.I)
_BEFORE_QUALIFIED = re.compile(
    rf"\b(?:{_LOCATION}|into|at|to|vào|cell|ô|read|show|set|change|update|replace|edit|"
    r"show me|give me|look up|display|fill|correct|make|only|just|amend|revise|overwrite|mark|"
    r"đọc|xem|đặt|sửa|đổi|thay|điền|cập nhật|dữ liệu|giá trị|nội dung|chép lại|values|range|vùng)\s+$", re.I)
_LABEL = re.compile(
    r"\b(?:cell (?:address(?:es)?|references?|coordinates?|labels?)|address(?:es)? of (?:each|the) cells?|"
    r"(?:label|tag) (?:each|every)|(?:its|the|each) address(?:es)?|"
    r"(?:địa chỉ|tọa độ|tên|mã|ký hiệu) (?:của )?(?:(?:mỗi|từng|các) )?ô)\b", re.I)
_LOOKUP = re.compile(
    r"\b(?:show|read|display|return|report|what|which|list|give me|tell me|look up|copy out|can i see|"
    r"is (?:the )?(?:amount|value|total|balance|price) in|"
    r"values?|contents?|formulas?|công thức|the answer|you see in|in (?:the |your )?(?:answer|reply|chat)|"
    r"pull|transcribe|contains|readings?|figures|raw (?:entries|data)|whatever is in|answer with|số đo|dữ liệu|chép lại|"
    r"(?:ngày|tháng|tên|số tiền|số liệu|mã) (?:được )?ghi (?:ở|trong|tại)|"
    r"ghi (?:\w+ ){0,3}nào|"
    r"đọc|xem|liệt kê|hiển thị|cho (?:tôi|mình)|trả lời|giá trị|nội dung|trích|lấy|bao nhiêu|ghi gì|số nào|"
    r"số tiền ở|chép khối)\b")
_ASSIGN = re.compile(
    r"\b(?:set|change|update|replace|edit|correct|insert|fill|enter|type|make (?:the )?cell|record .{1,40} as the new value|"
    r"overwrite|amend|revise|reset|assign|mark(?! (?:empty|blank|missing) cells)|"
    r"điều chỉnh|ghi đè|sửa|đổi|thay|nhập|gõ|điền|dán|cập nhật)\b")
_DESTINATION = re.compile(
    rf"\b(?:in(?:to)?|at|to|vào|tại) (?:the )?(?:cell |ô )?(?:[\w-]*!)?{_ADDRESS}\b", re.I)
_FORMAT = re.compile(r"\b(?:write|put|paste|ghi|viết|đặt)\b", re.I)
_ANSWER = re.compile(
    r"\b(?:in (?:your |the )?(?:reply|answer|response)|here|chat|trả lời|ở đây|"
    r"parentheses|brackets|ngoặc(?: đơn| vuông)?|kèm địa chỉ|code block|khối mã|tab[- ]separated|"
    r"(?:one|a single) line|one per line|separated by|một dòng|mỗi dòng|ngăn cách|cách nhau|ghi nhãn|vào đây)\b", re.I)
_READING = re.compile(
    r"\b(?:readings?|raw (?:data|entries)|values?|figures|contents?|số đo|giá trị|dữ liệu|nội dung)\b")
_PAST = re.compile(r"\b(?:did (?:i|we|you|she|he|they) (?:enter|type|put|write|set)|"
                   r"(?:đang|đã) ghi|ghi nhận|ghi chép|ghi chú|ngày xuất hàng|trao đổi)\b")
_SPAN = re.compile(
    r"\b(?:(?:row|hàng|dòng) ([1-9]\d{0,6}),? (?:from |từ )?(?:columns?|cột) ([a-z]{1,3}) "
    r"(?:to|through|đến|tới) (?:(?:column|cột) )?([a-z]{1,3})|"
    r"(?:column|cột) ([a-z]{1,3}),? (?:from |từ )?(?:rows?|hàng|dòng) ([1-9]\d{0,6}) "
    r"(?:to|through|đến|tới) (?:(?:row|hàng|dòng) )?([1-9]\d{0,6}))\b", re.I)
_WRITING = re.compile(
    r"\b(?:replace (?:the )?(?:text|heading|header|label|content|value) |rename (?:the )?(?:column )?(?:heading|header) |"
    r"add (?:the |a )?note in cell .{1,120}as (?:its|the cell['’]s) value[.!]?$|"
    r"i (?:need|want) (?:the (?:column )?(?:heading|header) in|entered in cell)\b|"
    r"save a copy of (?:this|the) (?:workbook|spreadsheet) with in |fix that cell\b|"
    r"thay (?:tiêu đề|nội dung|giá trị)|lưu (?:một )?bản sao .{0,80} với (?:nội dung|giá trị) ô|"
    r"chỉnh ô đó\b)")


def requested_write(text):
    """Recognize edits with an explicit target even when phrased as a desired outcome."""
    return bool(_WRITING.search(text) and _CELLS.search(text))


def edit_request(text):
    """An imperative with a destination, distinct from a request to display the cell."""
    return bool(_ASSIGN.search(text) or re.search(
        rf"\b(?:make|give|đặt)\s+(?:cell |ô )?(?:[\w-]+!)?{_ADDRESS}\b.*"
        r"\b(?:read|the new value|the value|thành|bằng|là)\b", text))


def ranges(instruction):
    """Preserve repeated targets, which may refer to different worksheets."""
    instruction = SHEET_LOCATION.sub(" ", instruction)
    instruction = _QUALIFIED.sub("", re.sub(r"\b[\w.-]+\.xlsx\b", " ", instruction, flags=re.I))
    refs = [":".join(v.replace("$", "").upper() for v in pair if v) for pair in _CELLS.findall(instruction)]
    for row, left, right, column, top, bottom in _SPAN.findall(instruction):
        refs.append((f"{left}{row}:{right}{row}" if row else f"{column}{top}:{column}{bottom}").upper())
    return refs


def lookup(text):
    """Formatting the reply is independent of changing the workbook."""
    text = mask_literals(text).casefold()
    if not (_CELLS.search(text) or _SPAN.search(text)) or requested_write(text):
        return False
    refs = ranges(text)
    if len(refs) != 1:
        return False
    # A past action or the noun "ghi nhận" describes the data. Keep the
    # original text intact for resolving locations, quoted values and files.
    text = _PAST.sub(" ", text)
    # A question about a recorded value can use the same verb as an edit.
    text = re.sub(r"\bghi (?=(?:\w+ ){0,3}nào\b|[\w-]+ hay [\w-]+ (?:nhỉ|vậy)\b)", "contains ", text)
    if re.search(r"\bpaste (?:the )?(?:range )?[\w$!:]+ from .{1,70}\bhere\b", text) and not edit_request(text):
        return True
    if not (_LOOKUP.search(text) or re.search(r"\b(?:gì|nào|đang trống)\b", text)):
        return False
    if edit_request(text) or re.search(r"\b(?:save|export|chart|copy to|lưu|xuất|biểu đồ|sao chép vào)\b", text):
        return False
    for formatting in _FORMAT.finditer(text):
        # "Write the value to D8" has a destination. "Read D8 and write
        # the address next to the value" has a source and a response format.
        tail = text[formatting.end():]
        if formatting[0] == "ghi" and (
                re.search(r"\b(?:ngày|tháng|tên|số tiền|số liệu|mã) (?:được )?$", text[:formatting.start()])
                and re.match(r"\s+(?:ở|trong|tại)\b", tail) or
                _CELLS.search(text[:formatting.start()]) and re.match(
                    r"\s+lại (?:đúng |chính xác )?.{0,40}(?:đang hiển thị|đọc được)\b", tail)):
            continue
        if formatting[0] == "ghi" and _CELLS.search(text[:formatting.start()]) and re.match(
                r"\s+(?:\w+ ){0,3}(?:nào|bao nhiêu)\b", tail):
            continue
        tail = re.sub(r"\byou see in\b", "from", tail)
        # In "put the readings from A2:A6 on one line" the range is
        # the source. A second reference could be an edit destination.
        if _ANSWER.search(text) and _READING.search(tail) and (
                re.search(r"\b(?:from|of|từ|tại|ở|trong vùng)\b", tail) or ":" in refs[0]):
            continue
        if _DESTINATION.search(tail) or re.match(rf"\s+(?:ô |cell )?(?:[\w-]*!)?{_ADDRESS}\b", tail):
            return False
        if not (_LABEL.search(text) or _ANSWER.search(text)):
            return False
    return True


def source_text(question):
    """Values and tab names resembling filenames cannot select the workbook."""
    if edit := cell_edit(question):
        question = edit.source_text
    masked = mask_literals(question)
    if not _CELLS.search(masked):
        return question
    # A qualifier between an address and its value may be removed only
    # later, after the workbook has been chosen. Hide the value now.
    def hide(match):
        before, after = masked[:match.start()], masked[match.end():]
        if after.startswith("!") or _SHEET.search(before) or _AFTER_NAME.match(after):
            return " "
        if introduces_value(before):
            return " "
        return match[0]
    return LITERAL.sub(hide, question)


def sheet_reference(question, workbook, writing):
    """Remove sheet qualifiers without changing the case of a value or a sheet."""
    if writing:
        question = re.sub(r"[.!;]\s+leave the sheet name alone[.!]?$", "", question, flags=re.I)
    masked = mask_literals(question)
    matches = []
    if "''" in question and "'!" in question:
        raise ValueError("Please specify one worksheet by name.")
    for literal in LITERAL.finditer(question):
        prefix, suffix = masked[:literal.start()], masked[literal.end():]
        if re.match(rf"!{_ADDRESS}\b", suffix, re.I):
            matches.append((literal.start(), literal.end()+1, literal[0][1:-1]))
        elif prefix[-1:].isspace() and (marker := _SHEET.search(prefix)):
            matches.append((marker.start(), literal.end(), literal[0][1:-1]))
        elif before := _BEFORE_NAME.search(prefix):
            if after := _AFTER_NAME.match(suffix):
                matches.append((before.start(), literal.end()+after.end(), literal[0][1:-1]))
            elif not literal[0][1:-1].lower().endswith(".xlsx") and (
                    re.search(rf"{_ADDRESS}\s+$", prefix[:before.start()], re.I)
                    or not prefix[:before.start()].strip() and suffix.lstrip().startswith(",")):
                matches.append((before.start(), literal.end(), literal[0][1:-1]))
    for m in _QUALIFIED.finditer(masked):
        # "North Park!C8" must never silently become Park!C8.
        before = masked[:m.start()]
        if re.search(r"\w\s+$", before) and not _BEFORE_QUALIFIED.search(before):
            raise ValueError("Please specify one worksheet by name.")
        matches.append((m.start(), m.end(), m[1]))
    for m in _SHEET_NUMBER.finditer(masked):
        matches.append((m.start(), m.end(), m[1]))
    for m in SHEET_LOCATION.finditer(masked):
        if any(a < m.end() and b > m.start() for a, b, _ in matches):
            continue
        if m[3] and m[3].casefold() != workbook.casefold():
            raise ValueError("Please specify one workbook and worksheet.")
        name = m[1] or m[2]
        # "As shown in the original sheet" describes how to report a
        # value. Only a sole worksheet can be read without a name.
        if not writing and m[1] and not m[3] and re.search(
                r"\b(?:as (?:they |it )?(?:appear|appears|shown|displayed)|as (?:they are|it is))\s*$",
                masked[:m.start()], re.I):
            continue
        if name.casefold() in ("first", "second", "third", "last", "active", "current", "each", "every",
                               "this", "that", "the", "a", "my", "này", "đó", "đầu", "cuối"):
            continue
        matches.append((m.start(), m.end(), name))
    if not matches and not writing:
        # A purpose clause can follow a shorthand tab name in a lookup.
        for m in re.finditer(rf"{_ADDRESS}\s+(on ([\w-]+))(?= for (?:a|the|my|our)\b)", masked, re.I):
            matches.append((m.start(1), m.end(1), m[2]))
        for m in re.finditer(r"\b(?:trang(?: tính)?|tab) ([\w-]+)(?= (?:ghi |trong bảng tính|rồi cho ))", masked, re.I):
            matches.append((m.start(), m.end(), m[1]))
    if not matches:
        # "Set B2 on Sales to 6". Strip only the qualifier, never the address.
        for m in _SHORT_TAB.finditer(masked):
            if m["name"].casefold() not in ("it", "this", "that", "the", "here", "sheet", "tab", "trang"):
                matches.append((m.start("location"), m.end(), m["name"]))
    # "On Sales, put ..." names a sheet before the request. Count other
    # qualifiers as conflicting targets, even shorthand like "C5 on Parts".
    if (lead := _LEADING_TAB.match(masked)) and not any(start == 0 for start, _, _ in matches):
        if _CELLS.search(lead[1]) or re.fullmatch(_TAB, lead[1], re.I):
            raise ValueError("Please specify one worksheet by name.")
        matches.append((0, lead.end(), lead[1]))
    if len(matches) > 1:
        raise ValueError("Please specify one worksheet and one cell or range.")
    choices = masked if writing else re.sub(r"\bghi [\w-]+ hay [\w-]+ (?:nhỉ|vậy)\b", "", masked, flags=re.I)
    if re.search(rf"\b{_TAB}s?\b", masked, re.I) and re.search(r"\b(?:or|hoặc|hay)\b", choices, re.I):
        raise ValueError("Please specify one worksheet by name.")
    if not matches:
        return None, question
    start, end, name = matches[0]
    if not name.strip():
        raise ValueError("Please specify one worksheet.")
    return name, question[:start].rstrip() + " " + question[end:].lstrip()


def literal(text):
    """Accept one plain word at the end of an unambiguous assignment."""
    match = re.fullmatch(r"\s+(?:to|as|thành|nội dung|giá trị|=)\s+([\w-]+)"
                         r"(?:\s+(?:in|trong)\s+[^/\\\n]+\.xlsx)?(?: giúp (?:tôi|mình))?[.!]?\s*", text, re.I)
    if match and not re.fullmatch(r"-?\d+", match[1]) and match[1].casefold() not in (
            "it", "that", "this", "number", "value", "đó", "này", "số"):
        return match[1]


def bindings(question, workbook, writing, correction, fields):
    """Bind the named sheet. The worker checks it against the workbook before writing."""
    sheet, cleaned = sheet_reference(question, workbook, writing)
    instruction = mask_literals(cleaned)
    targets = ranges(instruction)
    if len(targets) > 1:
        raise ValueError("Please specify one cell or a single contiguous range.")
    # An empty name resolves only with a sole worksheet. A missing name
    # in an explicit sheet reference must never redirect an edit.
    if writing and not correction and re.search(
            rf"\b(?:{_TAB}|sheet\d+)\b|!{_ADDRESS}\b", instruction, re.I):
        raise ValueError("Please specify one worksheet by name.")
    bound = {"sheet": sheet or ""}
    if not writing:
        if targets:
            bound["cell_range"] = targets[0]
        return bound
    if correction:
        return dict(bound, start_cell=correction.address, rows=[[correction.value]])
    if not targets or ":" in targets[0] or re.search(
            r"\b(?:(?:that|this) correction|or|hoặc|hay là|actually|instead use|make that|make it|rather than|"
            r"ý (?:mình|tôi) là|nhầm rồi|đính chính|đúng ra|thay vào đó)\b|"
            r"\b(?:and|và|no|wait|à)[, ]+(?:-?\d|use|sửa|đổi)", instruction, re.I):
        raise ValueError("Please specify one destination cell and its value.")
    address = targets[0]
    # Strip absolute markers from the address only, never from the value.
    cell = _CELLS.search(instruction)
    if cell and "$" in cell[0]:
        cleaned = cleaned[:cell.start()] + address + cleaned[cell.end():]
        instruction = mask_literals(cleaned)
        cell = _CELLS.search(instruction)
    if assignment := cell_edit(cleaned):
        if assignment.address != address:
            raise ValueError("Please specify one destination cell and its value.")
        # The worksheet and assigned literal have already been removed. A
        # second value could be a correction, so only allow a quoted source.
        source = assignment.source_text
        for extra in LITERAL.finditer(source):
            if (extra[0][1:-1].casefold() != workbook.casefold() or not re.search(
                    rf"\b(?:{_LOCATION}|file|workbook|tệp|tập tin|bảng tính)\s+$",
                    source[:extra.start()], re.I)):
                raise ValueError("Please specify one destination cell and its exact value.")
        return dict(bound, start_cell=address, rows=[[assignment.value]])
    if cell and (value := literal(cleaned[cell.end():])) is not None:
        return dict(bound, start_cell=address, rows=[[value]])
    # A caller can supply literal rows as a JSON matrix. Even in this path,
    # constrain both arguments to user-supplied values before dispatch.
    if cell and "[[" in instruction[cell.end():] and instruction.count("[[") == 1:
        try:
            rows, _ = json.JSONDecoder().raw_decode(cleaned, instruction.index("[["))
        except (ValueError, RecursionError):
            rows = None
        if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], list) and len(rows[0]) == 1:
            fields["start_cell"] = {"type": "string", "enum": [address]}
            fields["rows"] = {**fields["rows"], "enum": [rows]}
            return bound
        raise ValueError("I couldn't get a valid Office tool call. Please specify one cell and value.")
    raise ValueError("Please specify one destination cell and its exact value.")


def addressed_rows(question, rows):
    """Preserve typed values and label them with actual A1 coordinates."""
    if not _LABEL.search(mask_literals(question)):
        return
    refs = ranges(mask_literals(question))
    if len(refs) != 1:
        return
    from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter
    y, x = coordinate_to_tuple(refs[0].split(":")[0])
    values = {f"{get_column_letter(x+j)}{y+i}": value
              for i, row in enumerate(rows) for j, value in enumerate(row)}
    return json.dumps(values, ensure_ascii=False, indent=2)


def formatted_rows(question, rows):
    """Render requested separators directly, preserving the worker's row order."""
    text = mask_literals(question).casefold()
    if not (_CELLS.search(text) or _SPAN.search(text)):
        return
    if len(rows) == 1 and len(rows[0]) == 1 and type(rows[0][0]) in (int, float) and re.search(
            r"\bghi bao nhiêu(?: vậy)?\??$", text):
        return str(rows[0][0])
    if re.search(r"\b(?:code block|khối mã)\b", text):
        # Cell contents are untrusted. Keep any embedded fences inside the block.
        content = "\n".join("\t".join("" if v is None else str(v) for v in row) for row in rows)
        fence = "\x60" * max(3, 1 + max(map(len, re.findall(r"\x60+", content)), default=0))
        return f"{fence}\n{content}\n{fence}"
    if re.search(r"\b(?:slash(?:es)?|dấu gạch chéo)\b", text):
        separator = " / "
    elif re.search(r"\b(?:tabs|tab[- ]separated|phím tab|dấu tab|ký tự tab)\b", text):
        separator = "\t"
    elif re.search(r"\b(?:one (?:(?:cell|entry) )?per line|each on (?:its own|a separate) line|mỗi (?:giá trị|ô) một dòng)\b", text):
        separator = "\n"
    elif re.search(r"\b(?:commas?|dấu phẩy)\b", text):
        separator = ", "
    elif re.search(r"\b(?:each row|one (?:line )?per row|mỗi (?:dòng|hàng))\b", text):
        separator = "\t"
    else:
        return
    empty = "-" if re.search(r"\b(?:dash|gạch ngang)\b", text) else ""
    lines = [separator.join(empty if value is None else str(value) for value in row) for row in rows]
    single = re.search(r"\b(?:one line|a single line|một dòng)\b(?! per row| cho mỗi)", text)
    return (separator if single or all(len(row) == 1 for row in rows) else "\n").join(lines)
