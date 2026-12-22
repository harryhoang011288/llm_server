"""Shared Office execution policy. Only the host chooses file identities and recovery paths."""
import re

from .office_pool import MODE, PUBLIC

OUTPUTS = {
    "xlsx": "excel_create excel_write data_filter data_aggregate pdf_extract_tables web_extract_table "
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
    "excel_inspect": "Resolve worksheet names and headers before analysis.",
    "web_verify_claims": "Check each claim against its cited excerpts.",
    "expense_reconcile": "Check reference counts and reconciliation status.",
    "file_convert": "Reopen the converted file in the requested format.",
    "document_translate": "Check translated content against the supplied segments.",
}
SHEET = re.compile(r'\b(?:worksheet|sheet|tab|trang tính)\b\s*(?:named\s+)?["“]?([^"”.,;!?\n]+)', re.I)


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


def slide_count(text):
    """Interpret an explicit total, not a content-only slide count."""
    match = re.search(r"\b(\d{1,2})\s+(?:slides|trang chiếu)\b", text, re.I)
    if match and re.search(r"\b(?:including|includes?|total|exactly|bao gồm|tổng cộng)\b", text, re.I):
        count = int(match[1])
        if not 2 <= count <= 21:
            raise ValueError("Choose 2–21 slides including the cover.")
        return count
    return None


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
