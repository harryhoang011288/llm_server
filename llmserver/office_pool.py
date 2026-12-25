"""Public Office tool vocabulary and reversible bindings to the private operations."""

# Keep this module independent of optional Office libraries and the registry.
FAMILIES = {
    "find_files": {"list": "file_list", "search": "file_search"},
    "inspect_file": {"metadata": "file_info", "excel": "excel_inspect", "pdf": "pdf_inspect"},
    "read_file": {"text": "file_read_text", "word": "word_read", "excel": "excel_read",
                  "pdf": "pdf_read", "ocr": "pdf_ocr", "slides": "ppt_read"},
    "search_content": {"search": "office_search_content"},
    "extract_fields": {"extract": "office_extract_fields"},
    "convert_file": {"convert": "file_convert"},
    "package_files": {"zip": "office_package_files"},
    "write_excel": {"create": "excel_create", "update": "excel_write", "batch": "excel_batch"},
    "query_data": {"filter": "data_filter", "aggregate": "data_aggregate"},
    "profile_data": {"profile": "data_profile", "analyze": "data_analyze"},
    "create_chart": {"chart": "chart_create"},
    "create_report": {"word": "word_create", "executive": "executive_report"},
    "edit_word": {"edit": "word_edit", "replace": "word_find_replace", "comment": "word_add_comments"},
    "fill_word_template": {"fill": "word_apply_template", "mail_merge": "word_mail_merge"},
    "compare_documents": {"compare": "word_compare"},
    "review_document": {"structure": "office_check_document", "numbers": "office_check_numbers",
                        "contract": "contract_review"},
    "translate_document": {"translate": "document_translate"},
    "organize_pdf": {"merge": "pdf_merge", "split": "pdf_split"},
    "extract_pdf_tables": {"extract": "pdf_extract_tables"},
    "fill_pdf_form": {"fill": "pdf_fill_form"},
    "redact_pdf": {"redact": "pdf_redact"},
    "create_slides": {"create": "ppt_create"},
    "edit_slides": {"edit": "ppt_edit_slide", "notes": "ppt_speaker_notes", "chart": "ppt_insert_chart"},
    "apply_slide_template": {"apply": "ppt_apply_template"},
    "web_research": {"research": "web_research", "advanced": "web_search_advanced",
                     "news": "web_search_news", "documents": "web_search_documents"},
    "web_extract": {"fields": "web_extract_data", "compare": "web_compare_sources"},
    "web_verify_claims": {"verify": "web_verify_claims"},
    "web_export": {"table": "web_extract_table", "sources": "web_save_sources"},
    "web_monitor_changes": {"monitor": "web_monitor_changes"},
    "process_meeting": {"minutes": "meeting_minutes", "actions": "extract_action_items"},
    "draft_email": {"draft": "email_draft"},
    "summarize_email": {"summarize": "email_summarize_thread"},
    "extract_invoices": {"extract": "invoice_extract"},
    "reconcile_expenses": {"reconcile": "expense_reconcile"},
    "create_project_timeline": {"timeline": "project_timeline"},
}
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
    "knowledge": ("search_knowledge_base",),  # not an Office tool: knowledge_mcp.py
}
PUBLIC = {op: name for name, modes in FAMILIES.items() for op in modes.values()}
MODE = {op: mode for modes in FAMILIES.values() for mode, op in modes.items()}

DESCRIPTIONS = {
    "find_files": "List saved files or search filenames by query.",
    "inspect_file": "Metadata, Excel headers (detail: sheet, header_row, offset, limit) or PDF pages.",
    "read_file": "Read text, Word, slides, Excel cell_range or PDF page. Use ocr for scans.",
    "search_content": "Search inside local documents and tables.",
    "extract_fields": "Extract labelled fields from local files.",
    "convert_file": "Convert Word to PDF or Word/PDF to text.",
    "package_files": "Bundle selected files in a ZIP.",
    "write_excel": "Create XLSX rows or update a copy at start_cell. Batch changes: set, append, replace, "
                   "update_by_key, formula, style, chart, dashboard, or alone: remove_rows, sort_rows, add_column, mark_cells, "
                   "hide_columns, rename_sheet. Require explicit formula requests.",
    "query_data": "Filter or sort_by a header, or group_by and rank a metric. Filter mode also accepts query.kind "
                  "filter, aggregate, pivot, join, compare, consolidate, reconcile or result. Saves XLSX.",
    "profile_data": "Count missing/numeric cells. Analyze without saving: analysis.kind sum, mean, median, min, max, "
                    "count, distinct, unique, duplicates, percentage, growth, lookup, profile, formulas, preview or scenario (range or column, percent).",
    "create_chart": "Chart 1–20 table rows as PNG.",
    "create_report": "Write a Word title and content or an executive brief from file_ids.",
    "edit_word": "Edit a paragraph or section, replace text or add a comment in a copy.",
    "fill_word_template": "Fill placeholders or mail merge with a table.",
    "compare_documents": "Compare text of two Word documents in order.",
    "review_document": "Check sections, verify figures against data_file_id or flag contract terms.",
    "translate_document": "Translate Word or slides using supplied segment translations.",
    "organize_pdf": "Merge ordered file_ids or split pages of one PDF.",
    "extract_pdf_tables": "Export one PDF table to XLSX.",
    "fill_pdf_form": "Fill PDF form fields in a copy.",
    "redact_pdf": "Redact matching PDF text in a copy. Check images manually.",
    "create_slides": "Create PPTX. Start each content slide with ## heading.",
    "edit_slides": "Edit slide text, set notes or insert a PNG chart.",
    "apply_slide_template": "Apply a PowerPoint template to a copy.",
    "web_research": "Research public topics with citations. Advanced filters use ISO dates.",
    "web_extract": "Extract fields or compare one field across public URLs.",
    "web_verify_claims": "Check exact statements against public pages.",
    "web_export": "Save an HTML table or source register as XLSX.",
    "web_monitor_changes": "Compare a public page to its saved snapshot.",
    "process_meeting": "Turn meeting notes into minutes or action items.",
    "draft_email": "Save an unsent email draft.",
    "summarize_email": "Summarize an email thread.",
    "extract_invoices": "Export PDF invoice details to XLSX.",
    "reconcile_expenses": "Match expenses against payments.",
    "create_project_timeline": "Build a weekly Gantt workbook from tasks.",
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
