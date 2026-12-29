"""Every Office step, one row each: the tool that offers it, what the chat shows, the files it takes and the file it saves.

The step itself is the function of the same name in office_tools/_mcp_*.py. Imports no other Office file and no Office library."""
from typing import NamedTuple

from .raw_files import TEXT_EXTS

TABLES = frozenset({"xlsx", "csv", "tsv"})


class Step(NamedTuple):
    tool: str                    # the tool that offers it to apps and in chat,
    mode: str                    # and its mode there
    label: str                   # what the chat shows while it runs and in a plan
    saves: str = ""              # the type of the file it makes. "converted copy" and "translated copy" depend on the request
    takes: set = frozenset()     # the types of files to look for in the chat. Without any: all, or its rules say
    rules: str = "office_inputs"  # the file that reads its inputs out of a request (bindings) and words its answer (readout)
    in_chat: str = ""            # normal chat's own tool for the same job, or "answer" where it needs none
    stored: bool = False         # needs the stored file itself, not its text
    check: str = ""              # how a plan says that the result is checked. Without: by the type of the file


STEPS = {
    "file_list": Step("find_files", "list", "List saved files", stored=True),
    "file_search": Step("find_files", "search", "Find matching files", stored=True),
    "file_info": Step("inspect_file", "metadata", "Check file details", stored=True),
    "excel_inspect": Step("inspect_file", "excel", "Inspect workbook sheets and headers", takes={"xlsx"},
                          check="Resolve worksheet names and headers before analysis."),
    "pdf_inspect": Step("inspect_file", "pdf", "Inspect the PDF", takes={"pdf"}),
    "file_read_text": Step("read_file", "text", "Read the text file", takes=TEXT_EXTS),
    "word_read": Step("read_file", "word", "Read the Word document", takes={"docx"}),
    "excel_read": Step("read_file", "excel", "Read spreadsheet cells", takes={"xlsx"}),
    "pdf_read": Step("read_file", "pdf", "Read the PDF", takes={"pdf"}),
    "pdf_ocr": Step("read_file", "ocr", "Recognize a scanned page", rules="office_actions", stored=True),
    "ppt_read": Step("read_file", "slides", "Read slides and notes", rules="office_actions"),
    "office_search_content": Step("search_content", "search", "Search document contents", rules="office_actions"),
    "office_extract_fields": Step("extract_fields", "extract", "Extract labelled fields", rules="office_actions"),
    "file_convert": Step("convert_file", "convert", "Convert the document", saves="converted copy", takes={"docx", "pdf"},
                         check="Reopen the converted file in the requested format."),
    "office_package_files": Step("package_files", "zip", "Package selected files", saves="zip", rules="office_actions"),
    "excel_create": Step("write_excel", "create", "Create the workbook", saves="xlsx", in_chat="make_file"),
    "excel_write": Step("write_excel", "update", "Update a workbook copy", saves="xlsx", takes={"xlsx"}),
    "excel_batch": Step("write_excel", "batch", "Apply the specified changes to a copy", saves="xlsx", takes={"xlsx"}),
    "data_filter": Step("query_data", "filter", "Filter the data", saves="xlsx", takes=TABLES),
    "data_aggregate": Step("query_data", "aggregate", "Calculate grouped results", saves="xlsx", takes=TABLES, in_chat="analyze_table",
                           check="Recalculate the group values and compare the saved ranking."),
    "data_profile": Step("profile_data", "profile", "Profile the data", takes=TABLES,
                         check="Count missing and numeric values in each column."),
    "data_analyze": Step("profile_data", "analyze", "Analyze the spreadsheet", takes=TABLES,
                         check="Check the selected data and calculate a read-only result."),
    "chart_create": Step("create_chart", "chart", "Create the chart", saves="png", takes=TABLES),
    "word_create": Step("create_report", "word", "Write the Word report", saves="docx", in_chat="make_file"),
    "executive_report": Step("create_report", "executive", "Prepare a management briefing", saves="docx", rules="office_workflows", in_chat="make_file"),
    "word_edit": Step("edit_word", "edit", "Edit the Word copy", saves="docx", rules="office_actions"),
    "word_find_replace": Step("edit_word", "replace", "Replace text in a copy", saves="docx", rules="office_actions"),
    "word_add_comments": Step("edit_word", "comment", "Add a Word comment", saves="docx", rules="office_actions"),
    "word_apply_template": Step("fill_word_template", "fill", "Fill the Word template", saves="docx", takes={"docx"}),
    "word_mail_merge": Step("fill_word_template", "mail_merge", "Create personalized letters", saves="zip", rules="office_actions"),
    "word_compare": Step("compare_documents", "compare", "Compare the Word documents", rules="office_actions"),
    "office_check_document": Step("review_document", "structure", "Check document structure", rules="office_actions"),
    "office_check_numbers": Step("review_document", "numbers", "Verify report figures", rules="office_actions"),
    "contract_review": Step("review_document", "contract", "Locate contract terms for review", rules="office_workflows"),
    "document_translate": Step("translate_document", "translate", "Translate a document copy", saves="translated copy", rules="office_workflows",
                               check="Check translated content against the supplied segments."),
    "pdf_merge": Step("organize_pdf", "merge", "Merge the PDFs", saves="pdf", takes={"pdf"}),
    "pdf_split": Step("organize_pdf", "split", "Export individual PDF pages", saves="zip", rules="office_actions"),
    "pdf_extract_tables": Step("extract_pdf_tables", "extract", "Extract a PDF table", saves="xlsx", rules="office_actions"),
    "pdf_fill_form": Step("fill_pdf_form", "fill", "Complete the PDF form", saves="pdf", rules="office_actions"),
    "pdf_redact": Step("redact_pdf", "redact", "Redact a PDF copy", saves="pdf", rules="office_actions"),
    "ppt_create": Step("create_slides", "create", "Build the slide deck", saves="pptx", in_chat="make_file"),
    "ppt_edit_slide": Step("edit_slides", "edit", "Edit the presentation", saves="pptx", rules="office_actions"),
    "ppt_speaker_notes": Step("edit_slides", "notes", "Set speaker notes", saves="pptx", rules="office_actions"),
    "ppt_insert_chart": Step("edit_slides", "chart", "Insert the chart", saves="pptx", rules="office_actions"),
    "ppt_apply_template": Step("apply_slide_template", "apply", "Apply the slide master", saves="pptx", rules="office_actions"),
    "web_research": Step("web_research", "research", "Research the topic and collect evidence", rules="office_workflows"),
    "web_search_advanced": Step("web_research", "advanced", "Search with the requested filters", rules="office_workflows"),
    "web_search_news": Step("web_research", "news", "Find recent dated news", rules="office_workflows"),
    "web_search_documents": Step("web_research", "documents", "Find public PDF documents", rules="office_workflows"),
    "web_extract_data": Step("web_extract", "fields", "Read the requested fields from the pages", rules="office_workflows"),
    "web_compare_sources": Step("web_extract", "compare", "Compare the published values", rules="office_workflows"),
    "web_verify_claims": Step("web_verify_claims", "verify", "Check statements against the sources", rules="office_workflows",
                              check="Check each claim against its cited excerpts."),
    "web_extract_table": Step("web_export", "table", "Export the public HTML table", saves="xlsx", rules="office_workflows"),
    "web_save_sources": Step("web_export", "sources", "Save the source register", saves="xlsx", rules="office_workflows"),
    "web_monitor_changes": Step("web_monitor_changes", "monitor", "Check for page changes and save a snapshot", saves="txt", rules="office_workflows"),
    "meeting_minutes": Step("process_meeting", "minutes", "Prepare meeting minutes", saves="docx", rules="office_workflows", in_chat="make_file"),
    "extract_action_items": Step("process_meeting", "actions", "Export action items", saves="xlsx", rules="office_workflows", in_chat="make_file"),
    "email_draft": Step("draft_email", "draft", "Prepare an unsent email", saves="txt", rules="office_workflows", in_chat="answer"),
    "email_summarize_thread": Step("summarize_email", "summarize", "Summarize the email thread", rules="office_workflows"),
    "invoice_extract": Step("extract_invoices", "extract", "Extract invoice details", saves="xlsx", rules="office_workflows"),
    "expense_reconcile": Step("reconcile_expenses", "reconcile", "Reconcile expenses and payments", saves="xlsx", rules="office_workflows",
                              check="Check reference counts and reconciliation status."),
    "project_timeline": Step("create_project_timeline", "timeline", "Create a weekly Gantt chart", saves="xlsx", rules="office_workflows"),
}


def saves(op, result, ext):
    """Whether this finished step saved a file of this type."""
    made = STEPS[op].saves
    return made == ext or made.endswith(" copy") and result["name"].casefold().endswith("." + ext)
