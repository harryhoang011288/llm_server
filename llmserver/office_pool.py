"""Public Office tool vocabulary and reversible bindings to the private operations."""

# Keep this module independent of optional Office libraries and the registry.
from .office_steps import STEPS

FAMILIES = {}  # {tool: {mode: step}}
for _op, _step in STEPS.items():
    FAMILIES.setdefault(_step.tool, {})[_step.mode] = _op
# Groups an MCP app can ask for with /mcp?tools=..., as listed in OFFICE_MCP.md.
AREAS = {
    "files": ("find_files", "inspect_file", "read_file", "search_content", "extract_fields", "convert_file",
              "package_files"),
    "data": ("write_excel", "query_data", "profile_data", "create_chart"),
    "documents": ("create_report", "edit_word", "fill_word_template", "compare_documents", "review_document",
                  "translate_document"),
    "pdf": ("organize_pdf", "extract_pdf_tables", "fill_pdf_form", "redact_pdf"),
    "slides": ("create_slides", "edit_slides", "apply_slide_template"),
    "web": ("web_research", "web_extract", "web_verify_claims", "web_export", "web_monitor_changes"),
    "work": ("process_meeting", "draft_email", "summarize_email", "extract_invoices", "reconcile_expenses",
             "create_project_timeline"),
}
PUBLIC = {op: step.tool for op, step in STEPS.items()}
MODE = {op: step.mode for op, step in STEPS.items()}

DESCRIPTIONS = {
    "find_files": "List files or search by name.",
    "inspect_file": "Metadata, Excel headers (detail: sheet, header_row, offset, limit) or PDF page count.",
    "read_file": "Read text, DOCX, slides, cell_range or PDF page. OCR scans.",
    "search_content": "Find text inside files.",
    "extract_fields": "Read labelled fields.",
    "convert_file": "Office to PDF or Word/PDF to TXT.",
    "package_files": "Pack files into ZIP.",
    "write_excel": "Create XLSX rows or update a copy at start_cell. Batch set, append, replace, update_by_key, formula, style, chart, dashboard, "
                   "validation, highlight_rows. Alone remove_rows, sort_rows, add_row, add_column, remove_columns, mark_cells, hide_columns, rename_sheet. Require explicit formula requests.",
    "query_data": "Save XLSX. Filter, sort or rank. Filter query.kind supports filter, aggregate, pivot, join, compare, "
                  "consolidate, reconcile, validate, clean, result.",
    "profile_data": "Count missing/numeric cells. Read-only analysis.kind sum, mean, median, min, max, count, distinct, unique, duplicates, percentage, "
                    "growth, lookup, rows, profile, formulas, preview, scenario (range or column, percent).",
    "create_chart": "Plot 1–20 rows as PNG.",
    "create_report": "Write DOCX or brief from file_ids.",
    "edit_word": "Edit a Word target, replace text or comment.",
    "fill_word_template": "Fill template or mail merge.",
    "compare_documents": "Compare two Word files.",
    "review_document": "Check sections, verify figures against data_file_id or flag contract risks.",
    "translate_document": "Apply DOCX or PPTX translations.",
    "organize_pdf": "Merge PDFs or extract pages in order.",
    "extract_pdf_tables": "PDF table to XLSX.",
    "fill_pdf_form": "Fill PDF fields.",
    "redact_pdf": "Redact PDF text. Verify images manually.",
    "create_slides": "Create PPTX. Use ## per slide.",
    "edit_slides": "Move slides, edit text, add notes or charts.",
    "apply_slide_template": "Apply a PPTX theme.",
    "web_research": "Cited web search. Use ISO dates.",
    "web_extract": "Read or compare fields across URLs.",
    "web_verify_claims": "Check claims against public pages.",
    "web_export": "Web table or sources to XLSX.",
    "web_monitor_changes": "Compare URL to snapshot.",
    "process_meeting": "Draft minutes or list tasks.",
    "draft_email": "Save unsent email.",
    "summarize_email": "Summarize a thread.",
    "extract_invoices": "PDF or image invoices to XLSX.",
    "reconcile_expenses": "Match expenses to payments.",
    "create_project_timeline": "Weekly Gantt chart in XLSX.",
}


def encode(op, args):
    """Bind a selected chat step to the same wire representation used by MCP clients."""
    name = PUBLIC[op]
    if len(FAMILIES[name]) == 1:
        return args
    params = dict(args)
    if op == "data_filter" and "column" in params:
        params["filter"] = {("operator" if k == "operation" else k): params.pop(k)
                            for k in ("column", "operation", "value") if k in params}
    if op == "data_aggregate":
        for old, new in (("column", "metric"), ("operation", "aggregation"), ("order", "sort")):
            if old in params:
                params[new] = params.pop(old)
    return {**params, "mode": MODE[op]}
