"""When no rule recognises a change to an attached file, the model picks one action from a short menu.

The rules in office_route.route are fast and exact, but people word things in many ways. The menu holds only
actions that fit the attached files and that the account may use. The model names one of them, or none, and
then fills in its fields. Every action saves a new copy, as with the rules."""
import re
import unicodedata
from typing import Callable, NamedTuple, Optional

from . import office_scope, office_sorting
from .office_comparisons import EXCEPT, PICKS_ROWS, TAKES_OUT
from .office_intent import LINK, action_text, mask_literals, request_parts
from .office_route import ext
from .tool_contract import arguments

XLSX = frozenset({"xlsx"})
COMPARE = {"greater": "gt", "at least": "gte", "less": "lt", "at most": "lte", "equal": "eq", "not equal": "ne",
           "contains": "contains"}
COLORS = ("red", "orange", "yellow", "green", "blue", "purple", "pink", "gray")
FORMATS = {"plain number": "integer", "two decimals": "decimal", "percent": "percent",
           "date like 2026-12-31": "date", "date like 31/12/2026": "dmy", "Vietnamese dong": "vnd", "US dollar": "usd",
           "euro": "eur"}


class Action(NamedTuple):
    label: str                              # what the model reads
    files: frozenset
    op: str                                 # the Office operation that does it
    fields: Optional[dict] = None           # None: office_inputs.spec describes the fields
    build: Optional[Callable] = None        # turns the model's fields into the operation's arguments


def _text(description, **more):
    return {"type": "string", "description": description, "minLength": 1, **more}


def _change(**item):
    return {"changes": [item]}


SCALES = {"k|nghìn|ngàn|thousand": 3, "tr|triệu|m|million": 6, "bn|tỷ|tỉ|billion": 9}


def _amount(value):
    """5000000 for 5 triệu. The file's columns take it from there."""
    for words, zeros in SCALES.items():
        if m := re.fullmatch(rf"[$€£₫]?\s*(\d{{1,6}})(?:[.,](\d{{1,2}}))?\s*(?:{words})(?:\s*(?:đ|₫|vnd|đồng|dollars?|usd))?", value.strip(), re.I):
            return m[1] + (m[2] or "").ljust(zeros, "0")
    return value


def _rows(args, **more):
    """The filter for the rows that fit. Several values of one column are alternatives, conditions on several columns hold together."""
    conditions = args["conditions"]
    columns = [c["column"] for c in conditions]
    either = len(columns) > 1 and len(set(columns)) == 1 and all(c["comparison"] in ("equal", "contains") for c in conditions)
    if not either and len(set(columns)) > 1:
        same = {c["column"]: [x["value"] for x in conditions if x["column"] == c["column"] and x["comparison"] == "equal"] for c in conditions}
        listed = [{"column": h, "operator": "in", "value": list(dict.fromkeys(values))} for h, values in same.items() if len(values) > 1]
        conditions = [c for c in conditions if c["comparison"] != "equal" or len(same[c["column"]]) < 2]
        if any(columns.count(c["column"]) > 1 and c["comparison"] == "contains" for c in conditions):
            raise ValueError("Ask for this in two steps: first the rows with one of several values, then the other condition.")
    else:
        listed = []
    filters = [{"column": c["column"], "operator": COMPARE[c["comparison"]], "value": _amount(c["value"]) if c["comparison"] in ("greater", "at least", "less", "at most") else c["value"]} for c in conditions] + listed
    return {"query": {"kind": "filter", "filters": filters, "match": "any" if either else "all", **more}}


def _format(args):
    name = args["column"]
    where = {"columns": name.upper()} if re.fullmatch(r"[A-Za-z]{1,2}", name) else {"column": name}
    return _change(kind="style", format=FORMATS[args["format"]], **where)


def _calculated(a):
    right = [a[k] for k in ("right", "number") if a.get(k) is not None]
    if len(right) != 1 or a.get("number") == 0:
        raise ValueError("Give either right, a header, or number, such as 0.1 for 10%.")
    return _change(kind="add_column", name=a["name"], left=a["left"], operator=a["operator"], right=right[0])


FLAG = {"type": "boolean"}
HEADER, COLUMN = "header", "column"     # become the file's real headers, and those plus the column letters
# The same actions as people type them without accents, which a small model does not always recognise.
VIETNAMESE = {
    "remove_empty_rows": "xoa dong trong", "remove_duplicate_rows": "xoa dong trung", "sort_rows": "sap xep",
    "keep_rows": "loc, xuat, luu cac dong co", "drop_rows": "xoa, bo cac dong co", "top_rows": "lay may dong cao nhat, thap nhat", "color_cells": "to mau o", "add_calculated_column": "them cot tinh toan",
    "add_row": "them dong", "replace_value": "doi chu trong o", "number_format": "dinh dang so, tien, ngay",
    "freeze_header": "co dinh dong dau", "hide_columns": "an cot", "remove_columns": "xoa cot", "show_columns": "hien lai cot",
    "rename_sheet": "doi ten sheet", "make_chart": "ve bieu do", "replace_words": "thay chu",
    "add_comment": "them nhan xet", "compare_documents": "so sanh", "convert_to_pdf": "chuyen sang pdf",
    "translate_document": "dich", "join_pdfs": "ghep pdf", "take_out_pages": "tach, xoa, xoay trang",
    "black_out_text": "che chu", "read_scanned_page": "doc ban scan", "table_to_excel": "lay bang ra excel",
    "fill_form": "dien form", "edit_slide": "sua, xoa slide", "slide_notes": "ghi chu slide",
    "zip_files": "nen file",
}
CONDITIONS = {"type": "array", "minItems": 1, "maxItems": 4, "description": "The rows that are named. One entry for each condition, and two for two cities.", "items": {
    "type": "object", "additionalProperties": False, "required": ["column", "comparison", "value"],
    "properties": {"column": HEADER, "comparison": {"type": "string", "enum": list(COMPARE)}, "value": _text("One value to compare with")}}}
ACTIONS = {
    "remove_empty_rows": Action("remove or delete the empty rows", XLSX, "excel_batch", {},
                                lambda a: _change(kind="remove_rows", rows="empty")),
    "remove_duplicate_rows": Action("remove repeated (duplicate) rows", XLSX, "excel_batch", {},
                                    lambda a: _change(kind="remove_rows", rows="duplicate")),
    "sort_rows": Action("sort the rows by a column, such as newest, oldest, largest or smallest first", XLSX, "excel_batch",
                        {"column": HEADER, "descending": {**FLAG, "description": "true for newest, largest or Z first"}},
                        lambda a: _change(kind="sort_rows", **a)),
    "keep_rows": Action("filter: save, export or keep only the rows where a column matches a value, such as one city, customer or status", XLSX | {"csv", "tsv"}, "data_filter",
                        {"conditions": CONDITIONS}, _rows),
    # Its own action, because small models forget to turn the comparison round, and then save the rows that should go.
    "drop_rows": Action("remove or leave out the rows where a column matches a value, and save the others", XLSX | {"csv", "tsv"}, "data_filter",
                        {"conditions": CONDITIONS}, lambda a: _rows(a, exclude=True)),
    "top_rows": Action("save only the few rows with the highest or lowest values in a column, such as the 10 largest", XLSX | {"csv", "tsv"}, "data_filter",
                       {"column": HEADER, "descending": {**FLAG, "description": "true for the highest, largest or newest"},
                        "count": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "How many rows to keep"}},
                       lambda a: {"sort_by": a["column"], "sort": "desc" if a["descending"] else "asc", "limit": a["count"]}),
    "color_cells": Action("color or highlight the cells that match a value", XLSX, "excel_batch",
                          {"column": {"optional": HEADER}, "comparison": {"type": "string", "enum": list(COMPARE)},
                           "value": _text("The value to compare with"), "color": {"type": "string", "enum": list(COLORS)}},
                          lambda a: _change(kind="mark_cells", column=a.get("column", ""), operator=COMPARE[a["comparison"]],
                                            value=a["value"], color=a["color"])),
    "add_calculated_column": Action("add a new column calculated from two columns, or from a column and a number", XLSX, "excel_batch",
                                    {"name": _text("Header of the new column"), "left": HEADER,
                                     "operator": {"type": "string", "enum": ["+", "-", "*", "/"]}, "right": {"optional": HEADER},
                                     "number": {"optional": {"type": "number", "description": "In place of right: a number, such as 0.1 for 10%"}}},
                                    _calculated),
    "add_row": Action("add a new row at the end", XLSX, "excel_batch",
                      {"values": {"type": "array", "items": {"type": ["string", "number", "null"]}, "minItems": 1, "maxItems": 100,
                                  "description": "One value for each column, in order"}},
                      lambda a: _change(kind="add_row", values=a["values"])),
    "replace_value": Action("replace one cell text with another, everywhere in the sheet", XLSX, "excel_batch",
                            {"old": _text("The text now"), "new": {"type": "string", "description": "The new text"}},
                            lambda a: _change(kind="replace", range=a["used"], old=a["old"], new=a["new"])),
    "number_format": Action("change how a column's numbers or dates are shown", XLSX, "excel_batch",
                            {"column": COLUMN, "format": {"type": "string", "enum": list(FORMATS)}},
                            _format),
    "freeze_header": Action("keep the header row in view while scrolling (freeze)", XLSX, "excel_batch", {},
                            lambda a: _change(kind="style", used=True, freeze=True)),
    "hide_columns": Action("hide columns", XLSX, "excel_batch",
                           {"columns": {"type": "array", "items": COLUMN, "minItems": 1, "maxItems": 20}},
                           lambda a: _change(kind="hide_columns", **a)),
    "remove_columns": Action("delete columns, and keep the others", XLSX, "excel_batch",
                             {"columns": {"type": "array", "items": COLUMN, "minItems": 1, "maxItems": 20, "description": "The columns to delete"}},
                             lambda a: _change(kind="remove_columns", **a)),
    "show_columns": Action("show hidden columns again", XLSX, "excel_batch",
                           {"columns": {"type": "array", "items": COLUMN, "minItems": 1, "maxItems": 20}},
                           lambda a: _change(kind="hide_columns", show=True, **a)),
    "rename_sheet": Action("rename a sheet or tab", XLSX, "excel_batch", {"name": _text("The new sheet name", maxLength=31)},
                           lambda a: _change(kind="rename_sheet", **a)),
    "make_chart": Action("draw a chart from the table", XLSX | {"csv", "tsv"}, "chart_create"),
    "replace_words": Action("replace a word or phrase everywhere in the document", frozenset({"docx"}), "word_find_replace"),
    "add_comment": Action("add a comment to a paragraph", frozenset({"docx"}), "word_add_comments"),
    "compare_documents": Action("show what changed between two documents", frozenset({"docx"}), "word_compare"),
    "convert_to_pdf": Action("save the document as a PDF", frozenset({"docx"}), "file_convert"),
    "translate_document": Action("translate the whole document into a new file", frozenset({"docx"}), "document_translate"),
    "join_pdfs": Action("join several PDFs into one", frozenset({"pdf"}), "pdf_merge"),
    "take_out_pages": Action("save some pages of the PDF as a new file, or remove or rotate pages", frozenset({"pdf"}), "pdf_split"),
    "black_out_text": Action("black out (hide) names, numbers or words in the PDF", frozenset({"pdf"}), "pdf_redact"),
    "read_scanned_page": Action("read the text in a scanned page or picture", frozenset({"pdf", "png", "jpg", "jpeg"}), "pdf_ocr"),
    "table_to_excel": Action("copy a table from the PDF into Excel", frozenset({"pdf"}), "pdf_extract_tables"),
    "fill_form": Action("fill in the fields of the PDF form", frozenset({"pdf"}), "pdf_fill_form"),
    "edit_slide": Action("change the title or text of a slide, or delete slides", frozenset({"pptx"}), "ppt_edit_slide"),
    "slide_notes": Action("write speaker notes for a slide", frozenset({"pptx"}), "ppt_speaker_notes"),
    "zip_files": Action("pack the attached files into one ZIP", frozenset({"xlsx", "csv", "tsv", "docx", "pdf", "pptx"}),
                        "office_package_files"),
}

# Words for a change. Accents tell Vietnamese words apart (nối is join, nói is say; to is also an English word),
# so words typed without them count only in phrases that leave no doubt.
_EDIT = (
    r"get rid of|remove|delete|drop|take (?:out|away)|exclude|omit|discard|(?:leave|filter|throw|strip) out|skip|cut|clean(?: up)?|sort|in order of|arrange|re-?order|"
    r"rename|retitle|call (?:the|this|it|sheet)|hide|unhide|colou?r|highlight|shade|mark|paint|flag|add(?! up)|insert|append|"
    r"change|replace|swap|convert|format|merge|join|combine|stick|glue|staple|split|separate|"
    r"(?:should|must) (?:be|stay|look|say|read|have|start|end|not)|black out|blank out|redact|censor|anonymi[sz]e|annotate|translate|zip|compress|bundle|freeze|scan(?:ned)?|"
    r"xoá|xóa|bỏ|loại|sắp xếp|xếp|đổi|sửa|ẩn|hiện lại|tô|bôi|đánh dấu|thêm|chèn|thay|chuyển|gộp|ghép|nối|dán|tách|cắt|"
    r"che|giấu|dịch|nén|gói|điền|định dạng|cố định|đóng băng|đặt (?:lại )?tên|(?:cho|sang|thành) màu|quét|"
    r"xoa|loai bo|bo (?:het|may|cac|nhung|dong|hang|cot|di|trang)|sap xep|xep (?:lai|theo)|doi (?!tac|thu|song)|sua|"
    r"an (?:cot|dong|hang|sheet|di)|hien lai|to (?:mau|do|vang|xanh|cam|hong|tim|dam|nhung|cac)|boi|danh dau|"
    r"them (?:cot|dong|hang|ghi|nhan|binh|chu|mot|1|slide|trang)|chen|thay (?!vi)|chuyen|gop|ghep|noi (?:cac|hai|2|file|may|lai|nhung)|"
    r"dan (?:cac|hai|2|file|may|lai)|tach|giau|dich|nen (?:cac|hai|2|file|may|lai|thanh|nhung)|"
    r"dien (?:vao|form|mau|thong)|dinh dang|co dinh|dong bang|dat (?:lai )?ten|(?:cho|sang|thanh) mau|quet")
# These fit a question or a reading step just as well, so they count only when no rule knows a step.
_MAYBE = (
    r"pull|order|put|show|switch|turn|make|display|extract|copy|get|grab|cover|comment|note|pack|save|export|fill|complete|"
    r"write (?:\w+ )?(?:notes?|comments?)|update|fix|correct|edit|move|set|keep|filter|draw|plot|pin|compare|differences?|"
    r"what(?:['’]s| is| has)? (?:changed|different)|(?:they|he|she|it|anyone|anything) change|"
    r"(?:nobody|no one) should|as (?:(?:a|an|one|its|own|new|separate) ){0,3}(?:pdf|file|zip|word|"
    r"excel|docx|xlsx|document)|new (?:document|file|version|copy)|(?:one|single) (?:pdf|file|document)|"
    r"trích|gom|lưu|xuất|viết (?:ghi chú|nhận xét)|ghi|nhận xét|bình luận|cập nhật|hiển thị|giữ|lọc|vẽ|lấy|làm|đặt|so sánh|khác nhau|khác gì|"
    r"đừng để|(?:thành|ra) (?:một |1 )?(?:file|pdf|word|excel|bản)|"
    r"trich|gom|luu|xuat|nhan xet|binh luan|cap nhat|hien thi|chi giu|loc|ve (?:bieu do|do thi|chart|so do)|lay|lam|dat lai|"
    r"so sanh|khac (?:nhau|gi)|dung de|(?:thanh|ra) (?:mot |1 )?(?:file|pdf|word|excel|ban)")
# Without a file in the same message, a change word may be about something else in the chat: "write a function",
# "change the tone". It needs a part of a file next to it, unless it says that itself.
_PARTS = re.compile(
    r"\b(?:files?|(?:work|spread)?sheets?|workbooks?|tabs?|columns?|rows?|cells?|tables?|headers?|totals?|charts?|duplicates?|"
    r"pages?|pdfs?|slides?|decks?|paragraphs?|documents?|docx?|word|excel|xlsx|csv|contracts?|reports?|"
    r"sort|rename|hide|unhide|highlight|freeze|merge|zip|redact|black out|"
    r"tệp|cột|dòng|hàng|ô|bảng|trang|tài liệu|đoạn|biểu đồ|hợp đồng|báo cáo|sắp xếp|ẩn|nén|ghép|"
    r"tep|cot|dong|hang|bang|trang|tai lieu|doan|bieu do|hop dong|bao cao|sap xep|ghep)\b")
_CHANGE = {True: re.compile(rf"\b(?:{_EDIT})\b"), False: re.compile(rf"\b(?:{_EDIT}|{_MAYBE})\b")}
_QUESTION = re.compile(
    r"^(?:(?:ok|okay|so|and|then|also|vay|the|con)[, ]+)*(?:how|why|when|where|who|explain|tell me|should|would it|do you|does|"
    r"did(?! (?:they|he|she|it|anyone|anything) change)|is there|"
    r"are there|what(?!(?:['’]s| is)? (?:changed|different)|['’]?s? the difference between th(?:e|ese|ose) (?:two|files|versions))|"
    r"which|can (?:i|we)|could (?:i|we)|thanks?|thank you|summari[sz]e|"
    r"tai sao|vi sao|lam sao|lam the nao|cach|khi nao|ai|o dau|co nen|giai thich|cam on|tom tat)\b")
# What normal chat and the reading steps answer: questions, summaries, totals and texts to write.
_ASKS = re.compile(
    r"\?$|^(?:hi|hello|hey|yes|no|ok|okay|great|nice|good|sure|continue|go on|chao|vang|da|u|duoc|tiep)\b|"
    r"\b(?:what|which|who|whose|why|how|when|where|total|sum|average|mean|median|top|counts?|most|least|highest|lowest|best|worst|"
    r"find|search|look (?:for|at|up)|check|review|analy[sz]e|analysis|list|describe|explain|tell|summar\w+|outline|key points|main points|"
    r"write|draft|poem|story|think|opinion|thanks?|thank you|translate|"
    r"gi|nao|ai|sao|co may|bao nhieu|the nao|o dau|tong|trung binh|cao nhat|thap nhat|nhieu nhat|it nhat|dem|tim|kiem tra|xem|doc|phan tich|"
    r"liet ke|giai thich|mo ta|cho (?:biet|minh biet|toi biet|em biet)|noi ve|tom tat|y chinh|viet|soan|cam on)\b")
_UNSHOWN = re.compile(r"\b(?:don['’]?t|do not|no need to|đừng|dung|không (?:cần|muốn)|khong (?:can|muon)) (?:show|display|hiện|hien)\b", re.I)
_LEAVE = re.compile(r"\b(?:don['’]?t|do not|without|never|dung|khong(?: can| duoc)?) (?:change|chang|edit|modify|touch|sav|save|overwrite|"
                    r"sua|doi|thay|dung vao|luu)")
_DISCUSSED = re.compile(r"\b(?:if (?:i|we)|should (?:i|we)|neu (?:minh|toi|em)|co nen|would it be|what happens|dieu gi xay ra)\b")


def plain(text):
    """Lower case, without Vietnamese accents."""
    flat = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(c for c in flat if unicodedata.category(c) != "Mn")


def wants_change(text, reads=False, attached=False):
    """A request to do something with a file, as far as words can tell. The model decides which action, if any.

    reads: a rule already found a step that only reads the file, so the words must be clear.
    attached: the file came with this message, so anything that is not plainly a question may be about changing it.
    Otherwise the words must also name a part of a file."""
    text = _UNSHOWN.sub("hide", unicodedata.normalize("NFC", text))    # a change, not a refusal
    if not action_text(text):
        return False
    _, current = request_parts(text)
    current = " ".join(mask_literals(LINK.sub(" ", current)).casefold().split())
    flat = plain(current)
    if _QUESTION.match(flat) or _LEAVE.search(flat) or _DISCUSSED.search(flat) or office_scope.PREVIEW.search(flat):
        return False
    if _CHANGE[reads].search(current):
        return attached or bool(_PARTS.search(current))
    return attached and not reads and " " in flat and not _ASKS.search(flat)


def offered(files, tools, request=""):
    """The actions that fit these files and the request, and that this account may use."""
    types = {ext(f) for f in files}
    counts = {t: sum(ext(f) == t for f in files) for t in types}
    menu = {}
    for name, action in ACTIONS.items():
        if action.op not in tools or not action.files & types:
            continue
        if name == "compare_documents" and counts.get("docx", 0) < 2 or name == "join_pdfs" and counts.get("pdf", 0) < 2:
            continue
        menu[name] = action
    # Asked to "filter out the cancelled orders", the 4B kept them alone. With "except", either one can be meant.
    text = mask_literals(request).casefold()
    if not EXCEPT.search(text):
        if re.search(rf"\b(?:{TAKES_OUT})\b", text):
            menu.pop("keep_rows", None)
        elif re.search(rf"\b(?:{PICKS_ROWS})\b", text):
            menu.pop("drop_rows", None)
    if text and named_order(request) is None and not re.search(r"\b(?:top|first|last|bottom|đầu|cuối)\b", text):
        menu.pop("top_rows", None)      # "over 5 million" is no rank
    if _ADDS_SLIDE.search(text):
        menu.pop("edit_slide", None)    # no step adds one, and the 4B changed another slide
    return menu


_ADDS_SLIDE = re.compile(r"\b(?:add|insert|create|make|append|thêm|chèn|tạo|bổ sung)\b(?:\s+(?:an?|one|two|another|more|new|một|hai|\d+|cho|mình|tôi))*\s+(?:slides?|trang chiếu)\b")
_ELSEWHERE = re.compile(r"\b(?:pdf|word|docx|csv|tsv|charts?|biểu đồ|slides?|powerpoint|pptx|zip|e-?mails?|pivot|sort(?:ed)?|sắp xếp|highlight|colou?r|tô|new (?:work)?sheet|(?:sheet|trang tính) mới)\b")


def plain_choice(request, menu):
    """keep_rows or drop_rows for "the orders over 5 million", where the 4B sometimes chose none. None if the words don't settle it."""
    text = mask_literals(request).casefold()
    both = {"keep_rows", "drop_rows"} & menu.keys()
    if len(both) == 1 and not EXCEPT.search(text) and not _ELSEWHERE.search(text) and re.search(rf"\b(?:{TAKES_OUT}|{PICKS_ROWS})\b", text):
        return next(iter(both))


def pick(backend, messages, question, files, menu, cancel, charge):
    """The name of one action, or None if normal chat should answer."""
    lines = [f"- {name}: {action.label} ({VIETNAMESE[name]})" for name, action in menu.items()]
    schema = {"type": "object", "additionalProperties": False, "required": ["action"],
              "properties": {"action": {"type": "string", "enum": [*menu, "none"]}}}
    spec = {"type": "function", "function": {"name": "choose_action", "parameters": schema,
                                             "description": "Choose what to do with the attached file."}}
    system = ("The user attached files and wrote a request, in English or in Vietnamese with or without accents. "
              "Choose the one action that does what they ask. Choose none if no action does exactly that, or if they ask a "
              "question, want text in the chat, or only talk about the file.\nActions:\n" + "\n".join(lines) + "\n- none: anything else")
    ask = [{"role": "system", "content": system},
           {"role": "user", "content": "Files: " + ", ".join(f["name"] for f in files[:10]) + "\nRequest: " + question[-2000:]}]
    calls = []
    for piece in backend.stream(ask, cancel, tools=[spec], tool_choice="required", parallel_tool_calls=False, temperature=0,
                                max_tokens=64, template_kwargs={"enable_thinking": False}):
        if isinstance(piece, dict):
            calls.extend(piece.get("tool_calls") or [])
            charge(piece)
    try:
        name = arguments(calls[0]["function"].get("arguments", "{}"), schema)["action"]
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    return name if name in menu else None


def named_color(request):
    """The one color a request names, in English or Vietnamese. "xanh" alone can be blue or green."""
    names = {"red": "red|(?:to|mau|nen|boi) do", "orange": "orange|(?:to|mau|nen|boi) cam", "yellow": "yellow|vang", "pink": "pink|hong",
             "green": "green|xanh la(?: cay)?", "blue": "blue|xanh (?:duong|lam|bien|da troi)", "purple": "purple|violet|tim",
             "gray": "gr[ae]y|xam"}
    text = plain(mask_literals(request))
    found = [color for color, words in names.items() if re.search(rf"\b(?:{words})\b", text)]
    return found[0] if len(found) == 1 else None


def named_order(request):
    """True for largest or newest first, False for smallest or oldest first, None if the request does not say."""
    text = mask_literals(request)
    if re.search(r"\b(?:last|bottom|end|cuoi|duoi)\b", plain(text)):
        return None
    found = office_sorting.order(text, time=True)
    return found == "desc" if found else None


def spec(action, sheets, request=""):
    """The fields the model fills in, with the file's real headers, and what is already known."""
    from openpyxl.utils import get_column_letter
    headers = list(dict.fromkeys(h for s in sheets for h in s.get("first_30_headers", []) if h.strip()))
    letters = [get_column_letter(i) for i in range(1, min(100, max((s.get("columns") or 0 for s in sheets), default=0)) + 1)]

    def real(field):
        if field == HEADER:
            return {"type": "string", "enum": headers} if headers else _text("Exact column header")
        if field == COLUMN:
            return {"type": "string", "enum": list(dict.fromkeys(headers + letters))} if letters else _text("Column letter or header")
        if "properties" in field:
            return {**field, "properties": {k: real(v) for k, v in field["properties"].items()}}
        return {**field, "items": real(field["items"])} if "items" in field else field

    props, required = {}, []
    for key, field in action.fields.items():
        optional = isinstance(field, dict) and "optional" in field
        props[key] = real(field["optional"] if optional else field)
        if not optional:
            required.append(key)
    bound = {"sheet": sheets[0]["sheet"]} if len(sheets) == 1 else {}
    for key, named in (("color", named_color), ("descending", named_order)):
        if key in props and (value := named(request)) is not None:
            bound[key] = value
            del props[key]
            required.remove(key)
    if len(sheets) > 1:
        props["sheet"] = {"type": "string", "enum": [s["sheet"] for s in sheets]}
        required.append("sheet")
    return {"type": "object", "properties": props, "additionalProperties": False, "required": required}, bound


def build(action, args, sheets):
    """The operation's own arguments from the model's fields and the known ones."""
    from openpyxl.utils import get_column_letter
    args = dict(args)
    name = args.pop("sheet", "")
    sheet = next((s for s in sheets if s["sheet"] == name), sheets[0] if sheets else {})
    if action is ACTIONS["replace_value"]:
        args["used"] = f"A1:{get_column_letter(max(1, sheet.get('columns') or 1))}{max(1, sheet.get('rows') or 1)}"
    return {"sheet": sheet.get("sheet", "") if action.files == XLSX or len(sheets) > 1 else "", **action.build(args)}


def summary(args):
    """The fields the model filled in, for the message under the new file."""
    if conditions := args.get("conditions"):
        args = {**args, "conditions": [f"{c['column']} {'is' if c['comparison'] == 'equal' else c['comparison']} {c['value']}" for c in conditions]}
    shown = [f"{key.replace('_', ' ')}: {', '.join(map(str, value)) if isinstance(value, list) else value}"
             for key, value in args.items() if isinstance(value, (str, int, float, list)) and str(value)
             and key not in ("file_id", "file_ids", "filename")]
    return f" ({'; '.join(shown)[:300]})" if shown else ""
