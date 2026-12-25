"""Shared Office execution policy. Only the host chooses file identities and recovery paths."""
import json
import re
import unicodedata

from .office_intent import LITERAL, action_text, mask_literals
from .office_base import artifact_path
from .office_pool import MODE, PUBLIC

OUTPUTS = {
    "xlsx": "excel_create excel_write excel_batch data_filter data_aggregate pdf_extract_tables web_extract_table "
            "web_save_sources extract_action_items invoice_extract expense_reconcile project_timeline",
    "docx": "word_create word_apply_template word_edit word_find_replace word_add_comments meeting_minutes executive_report",
    "pptx": "ppt_create ppt_edit_slide ppt_speaker_notes ppt_insert_chart ppt_apply_template",
    "pdf": "pdf_merge pdf_fill_form pdf_redact",
    "zip": "office_package_files word_mail_merge pdf_split",
    "png": "chart_create",
    "txt": "email_draft web_monitor_changes",
    "converted copy": "file_convert",
    "translated copy": "document_translate",
}
FORMAT = {op: ext for ext, ops in OUTPUTS.items() for op in ops.split()}
CHECKS = {
    "xlsx": "Reopen the spreadsheet and check its cells and dimensions.",
    "docx": "Reopen the document and check its requested content.",
    "pptx": "Check the saved slides and requested edits.",
    "pdf": "Reopen the PDF and check pages and requested fields.",
    "zip": "Check member names, count and integrity.",
    "png": "Check the chart image and bar count.",
    "data_aggregate": "Recalculate the group values and compare the saved ranking.",
    "data_profile": "Count missing and numeric values in each column.",
    "data_analyze": "Check the selected data and calculate a read-only result.",
    "excel_inspect": "Resolve worksheet names and headers before analysis.",
    "web_verify_claims": "Check each claim against its cited excerpts.",
    "expense_reconcile": "Check reference counts and reconciliation status.",
    "file_convert": "Reopen the converted file in the requested format.",
    "document_translate": "Check translated content against the supplied segments.",
}
SHEET = re.compile(r'\b(?:worksheet|sheet|tab|trang tính)\b\s*(?:named\s+)?["“]?([^"”.,;!?\n]+)', re.I)


def valid_output(op, result, used, target=None):
    """Require a new, verified file before passing an MCP result to another operation."""
    data = result.get("data")
    checks = result.get("verification")
    if (result.get("success") is not True or not isinstance(data, dict) or not artifact_path(data) or data["file_id"] in used
            or not isinstance(checks, list) or not checks or not all(isinstance(c, str) and c for c in checks)
            or type(data.get("size")) is not int or data["size"] <= 0 or not isinstance(data.get("name"), str)):
        return False
    stem, _, suffix = data["name"].rpartition(".")
    expected = target if op in {"file_convert", "document_translate"} else FORMAT[op]
    if op == "pdf_split" and target == "pdf":
        expected = "pdf"
    if not stem or suffix.casefold() != expected:
        return False
    if op == "data_filter":
        # The report uses these counts and the chart can bind saved headers.
        # Very wide tables legitimately omit the optional column preview.
        saved, matched = data.get("saved_rows"), data.get("matched_rows")
        columns = data.get("columns")
        return (type(saved) is int and type(matched) is int and 0 <= saved <= matched and
                ("columns" not in data or isinstance(columns, list) and 1 <= len(columns) <= 100
                 and all(isinstance(h, str) and h.strip() for h in columns) and len(set(columns)) == len(columns)))
    if op == "data_aggregate":
        cols, rows = data.get("columns"), data.get("rows")
        saved, groups = data.get("saved_rows"), data.get("groups")
        return (data.get("sheet") == "Data" and isinstance(cols, list) and len(cols) == 2
                and all(isinstance(h, str) and h for h in cols)
                and type(saved) is int and type(groups) is int and 0 < saved <= groups
                and data.get("preview_truncated") is (saved > 10)
                and isinstance(rows, list) and len(rows) == min(saved, 10)
                and all(isinstance(row, list) and len(row) == 2 and isinstance(row[0], str)
                        and type(row[1]) in (int, float) for row in rows))
    return True


def result_title(question, name):
    """Resolve separate chart and report titles without taking a quoted filter value."""
    start = 0
    labels = []
    for literal in LITERAL.finditer(question):
        prefix = question[start:literal.start()].rstrip()
        start = literal.end()
        if not re.search(r"\b(?:titled|with (?:the )?title|(?:có |với )?tiêu đề(?: là)?)\s*:?$", prefix, re.I):
            continue
        subjects = re.findall(r"\b(chart|graph|plot|biểu đồ|report|báo cáo)\b", prefix, re.I)
        if subjects:
            chart = subjects[-1].casefold() in ("chart", "graph", "plot", "biểu đồ")
            if chart == (name == "chart_create"):
                labels.append(literal[0][1:-1])
    if len(labels) > 1:
        raise ValueError("Specify one title per chart or report.")
    return labels[0] if labels else None


def describe(step, operation, tools):
    """Only display metadata. Approval is still matched to the original ordered stages."""
    if operation not in tools:
        return step
    tool = tools[operation]
    output = FORMAT.get(operation, "evidence")
    criterion = CHECKS.get(operation) or CHECKS.get(output)
    if not criterion:
        criterion = ("Check source links and returned evidence." if tool.requires == "web" else
                     "Check the saved copy." if tool.writes else "Validate the requested records or excerpt.")
    inputs = [k for k in tool.parameters["properties"] if k.endswith(("_file_id", "file_ids")) or k == "file_id"]
    return dict(step, tool=PUBLIC[operation], mode=MODE[operation], inputs=inputs, output=output,
                criterion=criterion, recovery="never replay a write" if tool.writes else "bounded read recovery")


_NUMBERS = {word: n for words in ("one two three four five six seven eight nine ten",
                                  "một hai ba bốn năm sáu bảy tám chín mười")
            for n, word in enumerate(words.split(), 1)}
_COUNT = r"(\d{1,3}|" + "|".join(_NUMBERS) + r")"


def slide_count(text):
    """Interpret an explicit deck size separately from a count of content slides."""
    text = mask_literals(text.casefold())
    match = re.search(r"\b" + _COUNT + r"[- ]slide (?:powerpoint|presentation|deck)\b", text)
    if not match:
        match = re.search(r"\b(?:powerpoint|bản trình chiếu|bài thuyết trình) (?:gồm |dài |có )?"
                          + _COUNT + r" (?:trang(?: chiếu)?|slides?)\b", text)
    if not match and re.search(r"\b(?:including|includes?|total|exactly|bao gồm|tổng cộng)\b", text):
        match = re.search(r"\b" + _COUNT + r"\s+(?:slides|trang chiếu)\b", text)
    if match:
        count = int(match[1]) if match[1].isdecimal() else _NUMBERS[match[1]]
        if 2 <= count <= 21:
            return count
    return None


def inspection_answer(question, sheets):
    """Answer structure questions from metadata. Leave content-dependent questions to the model."""
    text = action_text(unicodedata.normalize("NFC", question.casefold()))
    if re.search(r"\b(?:(?:work)?sheets?|tabs?|trang tính)(?: nào)? "
                 r"(?:has|have|contains?|include[sd]?|chứa|có(?! tên)|with(?:out)?(?! (?:their )?headers))\b", text):
        return None
    count = re.search(r"\b(?:(?:how many|number of|count(?: the)?|bao nhiêu|mấy|số(?: lượng)?) "
                      r"(?:(?:work)?sheets?|tabs?|trang tính)|(?:work)?sheet count)\b", text)
    names = re.search(r"\b(?:(?:work)?sheet names?|(?:work)?sheets? (?:are )?(?:called|named)|"
                      r"(?:what|which|list|show|inspect|names? of|inventory of|list of) "
                      r"(?:all |the |workbook )*(?:(?:work)?sheets|tabs)|"
                      r"tên (?:tất cả )?(?:các )?(?:trang tính|sheet|tab)|(?:trang tính|sheet) (?:nào|có tên gì)|"
                      r"(?:liệt kê|xem) (?:các )?(?:trang tính|sheet))\b", text)
    headers = re.search(r"\b(?:headers?|column (?:names?|headings?|titles?)|structure|inspect (?:the |this )?(?:workbook|spreadsheet)|"
                        r"tiêu đề|tên (?:các )?cột|các cột .{1,60}có tên|cấu trúc)\b", text)
    if not (count or names or headers):
        return None
    vi = re.search(r"\b(?:trang tính|bao nhiêu|mấy|số|liệt kê|tên|tiêu đề|cấu trúc|bảng tính|nào|tiếng việt)\b", text)
    lines = []
    if count:
        n = len(sheets)
        lines.append(f"Có {n} trang tính." if vi else f"The workbook has {n} sheet" + ("." if n == 1 else "s."))
        if not (names or headers or re.search(r"\b(?:names?|called|tên)\b", text)):
            return lines[0]
    # Quote metadata as data. Embedded newlines, Markdown and chat tags cannot open a new block.
    if headers:
        lines.append("Tên trang tính và tiêu đề ở hàng đầu tiên" if vi else "Sheet names and first-row headers")
        if SHEET.search(question) and (sheet := sheet_choice(question, sheets)):
            sheets = [sheet]
        values = {s["sheet"]: s["first_30_headers"] for s in sheets}
        if any((s["columns"] or 0) > len(s["first_30_headers"]) or any(len(h) == 100 for h in s["first_30_headers"])
               for s in sheets):
            lines.append("Chỉ hiển thị tối đa 30 cột và 100 ký tự mỗi tiêu đề." if vi else
                         "Showing up to 30 columns and 100 characters per header.")
    else:
        lines.append("Tên trang tính" if vi else "Sheet names")
        values = [s["sheet"] for s in sheets]
    literal = json.dumps(values, ensure_ascii=False).replace("<", r"\u003c")
    lines.append("```json\n" + literal + "\n```")
    return "\n\n".join(lines)


def exact(value, choices):
    if value in choices:
        return value
    matches = [c for c in choices if isinstance(c, str) and c.casefold() == str(value).casefold()]
    return matches[0] if len(matches) == 1 else None


def sheet_choice(question, sheets, proposed=""):
    """Resolve explicit names first. Never guess between worksheets or discard an explicit name."""
    by_name = {s["sheet"]: s for s in sheets}
    match = SHEET.search(question)
    if match:
        suffix = match[1].strip().casefold()
        matches = [n for n in by_name if suffix == n.casefold() or suffix.startswith(n.casefold() + " ")]
        if len(matches) == 1:
            return by_name[matches[0]]
        return None
    if proposed:
        return by_name.get(exact(proposed, by_name))
    if len(sheets) == 1:
        return sheets[0]
    # An explicit column can disambiguate only when the complete header sets are available.
    if any(not s["columns"] or s["columns"] > len(s["first_30_headers"]) for s in sheets):
        return None
    hits = [s for s in sheets if any(isinstance(h, str) and h and len(h) < 100 and
            re.search(r"(?<!\w)" + re.escape(h) + r"(?!\w)", question, re.I) for h in s["first_30_headers"])]
    return hits[0] if len(hits) == 1 else None


def align_columns(args, sheet):
    headers = sheet["first_30_headers"]
    if not sheet["columns"] or sheet["columns"] > len(headers):
        return
    for target in (args, args.get("filter") or {}):
        for field in ("column", "group_by", "sort_by", "label_column", "value_column"):
            if target.get(field):
                name = exact(target[field], headers)
                if name is None:
                    raise ValueError("Use exact column names from first_30_headers.")
                target[field] = name


def recover_read(name, args, result, question, allowed, dispatch, cancel):
    """One repair per step. Resolve only a unique, authorized input. Never replay a write."""
    if cancel.is_set():
        return None
    code = (result.get("error") or {}).get("code")
    data = result.get("data") or {}
    if (name == "pdf_read" and "pdf_ocr" in allowed and result.get("success")
            and not data.get("characters") and not data.get("text", "").strip()
            and not args.get("offset") and not re.search(r"\b(?:limit|characters?|offset|ký tự)\b", question, re.I)):
        return "pdf_ocr", {"file_id": args["file_id"], "page_number": args.get("page_number", 1)}, "Empty PDF text"
    if name in ("data_profile", "excel_read") and code == "SHEET_NOT_FOUND" and "excel_inspect" in allowed:
        meta = dispatch("excel_inspect", {"file_id": args["file_id"]})
        if meta.get("success"):
            selected = sheet_choice(question, meta["data"]["sheets"], args.get("sheet"))
            if selected and selected["sheet"] != args.get("sheet"):
                return name, dict(args, sheet=selected["sheet"]), "Resolved worksheet from workbook headers"
    return None
