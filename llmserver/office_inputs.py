"""The inputs of one Office step: which fields the model fills in, and what the host already knows and keeps to itself.

spec() is the way in. INPUTS names the function for each operation that needs more than its files."""
import csv
import re

from . import (office_actions, office_cells, office_drafts, office_excel, office_excel_filters, office_excel_router, office_plan,
               office_queries, office_sorting, office_workflows)
from .office_intent import LITERAL, action_text, mask_literals, selection_text
from .office_mcp import ranking_text
from .office_pool import PUBLIC
from .office_queries import row_comparison
from .office_route import _select, declared_columns, ext
from .office_steps import STEPS
from office_tools import _details
from office_tools._numbers import separator
from office_tools.make_file import literal as exactly

EXACT_PAGE = re.compile(r"\b(?:word for word|verbatim|(?:full|entire|exact) (?:text|wording)|"
                         r"transcribe|nguyên văn|toàn bộ nội dung)\b", re.I)


def preview_headers(file, body):
    """Use a bounded first record from a matched CSV/TSV attachment as header choices only."""
    suffix = ext(file)
    if suffix not in {"csv", "tsv"}:
        return ()
    preview = file.get("preview")
    if not preview and isinstance(body, str):
        tag = f'<file name="{file["name"]}">\n'
        if body.count(tag) == 1:
            preview = body.partition(tag)[2].partition("</file>")[0]
    if not preview or "\n" not in preview[:2000]:
        return ()
    try:
        sign = separator(preview) if suffix == "csv" else "\t"
        header = next(csv.reader([preview.partition("\n")[0]], delimiter=sign, strict=True))
    except csv.Error:
        return ()
    names = [s.strip() for s in header]
    if not 2 <= len(names) <= 30 or any(not h or len(h) >= 100 for h in names) or len(set(names)) != len(names):
        return ()
    return names


def ranking_constraints(question):
    """Lock unambiguous ranking instructions so 'top by total' cannot become MAX."""
    text = mask_literals(question.casefold())
    bound = {}
    operations = {"sum": "sum|total|add up|tổng|cộng", "mean": "mean|average|trung bình",
                  "count": "count|đếm", "max": "maximum|max|lớn nhất", "min": "minimum|min|nhỏ nhất"}
    explicit = [op for op, words in operations.items() if re.search(r"\b(?:" + words + r")\b", text)]
    if len(explicit) > 1:  # "tổng nhỏ nhất" is the smallest total
        explicit = [op for op in explicit if op not in ("max", "min")]
    if len(explicit) == 1:
        bound["operation"] = explicit[0]
    counts = "one two three four five six seven eight nine ten".split()
    number = r"((?!(?:19|20)\d\d\b)\d+|" + "|".join(counts) + ")"
    chosen = f"(?:{office_sorting.MOST}|{office_sorting.LEAST})"
    count = (re.search(rf"\b(?:top|bottom|which|first|{chosen}) {number}\b", text) or
             re.search(rf"\b{number} (?:{chosen}\b|(?:[^\W\d_]+ ){{1,3}}(?:with|having) the {chosen}\b)", text))
    if not count:  # "2 dòng đầu", but not "3 tháng đầu năm"
        counts = "một hai ba bốn năm sáu bảy tám chín mười".split()
        count = re.search(r"\b(\d{1,3}|" + "|".join(counts) + r")(?: (?!(?:tháng|ngày|tuần|quý|năm|giờ|phút)\b)[^\W\d_]+){1,3} "
                          r"đầu(?: tiên)?\b(?! (?:năm|tháng|quý|tuần|kỳ))", text)
    if not count and re.search(r"\b(?:(?:cao|thấp|lớn|nhỏ|nhiều|ít|bé|kém|tốt|đắt|rẻ|dài|ngắn) nhất|đứng đầu)\b", text):
        # Require a category before nào so a year (năm 2025) isn't a limit.
        counts = "một hai ba bốn năm sáu bảy tám chín mười".split()
        count = re.search(r"\b(\d{1,3}|" + "|".join(counts) + r")(?: [^\W\d_]+){1,4} (?:nào|có|theo|đứng đầu)\b", text)
        if not count:
            count = re.search(r"\b(?:top|xếp hạng|lấy|chọn)(?: giúp (?:mình|tôi))? (\d{1,3}|"
                              + "|".join(counts) + r")\b(?! \d)", text)
    if count:
        token = count[1]
        bound["limit"] = counts.index(token)+1 if token in counts else int(token[:4])
    if order := office_sorting.order(text, choosing=bool(count)):
        bound["order"] = order
    return bound


def requested_rows(rows, question):
    """Preserve explicit headers even when a model omits them or adds row numbers."""
    match = re.search(r"\b(?:headers|columns):?\s+([^.;\n]{1,300}?)"
                      r"(?=\s+(?:and |with )?(?:a |one |the )?(?:data )?rows?\b|[.;\n]|$)", question, re.I)
    if not match or re.search(r"\b(index|numbered|row numbers?)\b", question, re.I):
        return rows
    headers = re.split(r",\s*(?:and )?| and ", match[1], flags=re.I)
    if len(headers) < 2 or not all(re.fullmatch(r"[\w -]+", h) for h in headers):
        return rows
    # Some small models transpose a literal row into an index/value table.
    literal = re.fullmatch(r"\s*(?:and |with )?(?:a |one |the )?(?:data )?row:?\s+"
                           r"([\w -]+(?:,\s*[\w -]+)+)\.?\s*", question[match.end():], re.I)
    if literal:
        values = [v.strip() for v in literal[1].split(",")]
        if len(values) == len(headers) and all(values):
            rows = [headers, values]
    if rows[0][1:] == headers and all(str(row[0]) == str(i) for i, row in enumerate(rows, 1)):
        rows = [row[1:] for row in rows]
    if any(len(row) != len(headers) for row in rows):
        raise ValueError("Each row must match the requested column count.")
    if rows[0] != headers:
        if [str(v).casefold() for v in rows[0]] == [h.casefold() for h in headers]:
            rows[0] = headers
        else:
            rows.insert(0, headers)
    # Restore unquoted integer literals in explicit comma-separated input rows.
    # Keep quoted codes, leading zeros and long identifiers as text.
    for row in rows[1:]:
        if all(isinstance(v, (str, int)) for v in row):
            literal = ", ".join(map(str, row))
            if literal and literal in question[match.end():]:
                for i, value in enumerate(row):
                    if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9]\d{0,14})", value):
                        row[i] = int(value)
    return rows


_TOTALS = re.compile(r"\btotals? (?:row|line)\b|\b(?:add|include|with|plus) (?:a |the )?(?:grand )?totals?(?= (?:at|in|below)\b|[.,;!]|$)|"
                     r"\b(?:dòng|hàng) tổng\b|\b(?:thêm|có|kèm) tổng cộng\b", re.I)


def real_totals(rows, question):
    """Whether the total row of a new workbook gets real sums: the request asks for one, or the model wrote one. It adds up
    in its head and is often a bit off. A total that the request itself gives stays as it is."""
    if _TOTALS.search(question):
        return True
    own = _details.own_total(rows[1:], lambda _, v: v if type(v) in (int, float) else None)[1]
    if own is None:
        return False
    given = re.sub(r"(?<=\d)[.,\s](?=\d{3}\b)", "", question)
    return not all(f"{v:.15g}" in given for v in rows[own + 1] if type(v) in (int, float))


class Step:
    """One step while its inputs are worked out. `fields` are the ones the model may fill in, `bound` the known values."""

    def __init__(self, chat, name):
        self.chat, self.name, self.tool = chat, name, chat.tools[name]
        self.question, self.results = chat.question, chat.results
        self.instruction = mask_literals(self.question)
        self.fields = dict(self.tool.parameters["properties"])
        self.required = list(self.tool.parameters.get("required", []))
        self.bound, self.files, self.description = {}, [], self.tool.description
        self.names_sheet = re.search(r"\b(?:work)?sheet(?:s|\d+)?\b|\b(?:tab|trang tính)\b|![a-z]{1,3}\d+",
                                     self.instruction, re.I)

    def says(self, pattern):
        """In the request, outside quotes."""
        return re.search(pattern, self.instruction, re.I)

    def bind_files(self):
        if STEPS[self.name].rules == "office_workflows":
            self.bound.update(office_workflows.bindings(self.chat, self.name))
        elif STEPS[self.name].rules == "office_actions":
            self.bound.update(office_actions.bindings(self.chat, self.name))
        elif "file_id" in self.fields or "file_ids" in self.fields:
            self.files = self.chat.sources(self.name)
            ids = [f.get("file_id") or f["id"] for f in self.files]
            if self.name == "pdf_merge":
                if len(ids) < 2:
                    raise ValueError("Attach at least two PDF files to merge.")
                self.bound["file_ids"] = ids
                return
            if not ids:
                raise ValueError("Attach the required file again. It may have expired.")
            if len(ids) > 1:
                raise ValueError("Which file should I use? Please specify one filename.")
            self.bound["file_id"] = ids[0]

    def constrain_columns(self, sheet):
        # Marginal tool callers can swap two valid headers. If a numeric metric is
        # explicitly named after the operation, bind it before asking for a group.
        headers, bound = sheet["first_30_headers"], self.bound
        if not headers or not sheet["columns"] or sheet["columns"] > len(headers):
            return
        if "filter" in bound:
            bound["filter"] = row_comparison(self.question, headers)
        if group := office_queries.named_column(self.question, headers, "group_by"):
            bound["group_by"] = group
        if bound.get("operation") in ("sum", "mean", "min", "max") and (
                metric := office_queries.named_column(self.question, headers, "column")):
            if metric == bound.get("group_by"):
                raise ValueError("Choose separate group and metric columns.")
            bound["column"] = metric
            groups = [h for h in headers if h and h != metric]
            if groups:
                self.fields["group_by"] = {"type": "string", "enum": groups}


def spec(chat, name):
    """The tool offered for a step, with only the fields the model fills in, and the inputs that are already known."""
    question = chat.question
    if chat.unclear:
        raise ValueError(chat.unclear)
    refuse_unclear(chat, name)
    if chat.advanced and chat.advanced[0] == name:
        schema = {"type": "object", "properties": {}, "additionalProperties": False, "required": []}
        return offer(name, chat.tools[name].description, schema), office_excel.bind(chat.advanced, chat.files)
    if name in ("excel_batch", "data_analyze"):
        raise ValueError("Specify the exact Excel action and target.")
    if name in ("chart_create", "word_create", "file_convert", "office_package_files"):
        need_earlier_output(chat, name)
    step = Step(chat, name)
    step.bind_files()
    # Only explicitly requested structural edits are allowed. Speaker notes are a separate step with their own grant.
    if name == "ppt_edit_slide":
        step.fields.pop("notes", None)
        step.fields.pop("move_to", None)
        step.fields.pop("delete", None)
    if name == "word_edit":
        step.fields.pop("target", None)
    if name == "pdf_split":
        step.fields.pop("rotate", None)
        step.fields.pop("save", None)
    if name == "pdf_extract_tables":
        step.fields.pop("end_page", None)
    # An empty worksheet is resolved by the MCP reader only for single-sheet
    # workbooks. For multiple sheets it returns the names for clarification.
    if "sheet" in step.fields and name != "excel_create" and not step.names_sheet:
        step.bound["sheet"] = ""
    if "filename" in step.fields and not re.search(r"\b(named|called|save as|tên(?! phòng ban\b)|lưu thành)\b", question, re.I):
        step.bound["filename"] = step.fields["filename"]["default"]
    if name in INPUTS:
        INPUTS[name](step)
    for key in step.bound:
        step.fields.pop(key, None)
    schema = {"type": "object", "properties": step.fields, "additionalProperties": False,
              "required": [k for k in step.required if k in step.fields]}
    return offer(name, re.sub(r"\b\w+_\w+\b", lambda m: PUBLIC.get(m[0], m[0]), step.description), schema), step.bound


def offer(name, description, schema):
    return {"type": "function", "function": {"name": PUBLIC[name], "description": description, "parameters": schema}}


def refuse_unclear(chat, name):
    """Requests that name a number or a condition in a way that could be read twice."""
    question = chat.question
    writing = name in ("excel_write", "excel_batch") or bool(
        chat.advanced and chat.advanced[1].get("analysis", {}).get("kind") == "preview")
    if (chat.advanced or name in ("excel_write", "data_filter", "data_aggregate")) and (
            office_excel.ambiguous_number(question, writing)):
        raise ValueError("Specify a number without thousands separators or quote literal text.")
    if chat.advanced and chat.advanced[0] == name:
        return
    if name == "data_filter" and any(ext(f) == "xlsx" for f in chat.files) and (
            office_excel_filters.unsupported(question) or
            office_excel_router.classify(question, []) == "data_filter" and
            ("data_filter",) not in (_select(question, selection_text(action_text(question.casefold())), {"xlsx"}, None) or [])):
        raise ValueError("Please specify the worksheet, column, comparison and value for each condition.")


def need_earlier_output(chat, name):
    """A missing intermediate output must never redirect the next stage to an unrelated upload,
    including on a resumed or shortened plan."""
    for group in chat.stages:
        if name in group:
            break
        if len(group) == 1 and chat.tools[group[0]].writes and not chat.results.get(group[0], {}).get("file_id"):
            raise ValueError("The preceding Office output is unavailable. Check the saved files.")


# ---------------------------------------------------------------------- one function per operation
def _document_translate(step):
    step.fields.pop("translations")
    step.description = "Translate the attached document into the requested language. The host processes its paragraphs."


def _data_profile(step):
    if step.names_sheet:
        match = office_cells.SHEET_LOCATION.search(step.instruction)
        if match and match[3] and match[3].casefold() == step.files[0]["name"].casefold():
            step.bound["sheet"] = match[1] or match[2]


def _file_search(step):
    literal = re.search(r'\b(?:contain(?:ing|s)?|include[sd]?|named|matching|chứa|có chữ)\s+'
                        r'["“]?([\w.-]+?)["”]?(?: trong tên(?: tệp)?)?[.!?]?\s*$',
                        step.question, re.I)
    if not literal:
        literal = re.search(r'\b(?:have|with)\s+["“]?([\w.-]+)["”]?\s+in (?:the |their )?(?:file)?names?\b',
                            step.question, re.I)
    if literal:
        step.bound["query"] = literal[1]
    elif len(quoted := LITERAL.findall(step.question)) == 1:
        step.bound["query"] = quoted[0][1:-1]


def _word_apply_template(step):
    pairs = re.findall(r'\{\{([^{}]+)\}\}\s+(?:with|to|bằng)\s+(?:"([^"]+)"|([\w-]+)(?=[,.!?]|$))', step.question, re.I)
    if pairs and len(pairs) == step.question.count("{{") == len({key for key, _, _ in pairs}):
        step.bound["replacements"] = {key: quoted or value for key, quoted, value in pairs}


def _excel_inspect(step):
    # This option requires a fully bound advanced request, as `query` and `other_file_id` of a filter do.
    # A model completing a simple step cannot introduce a second source or query.
    step.fields.pop("detail", None)


def _excel_create(step):
    step.fields.pop("totals")       # see real_totals
    if "data_profile" in step.results:
        columns = step.results["data_profile"]["columns"]
        step.bound["rows"] = [["Column", "Missing", "Numeric"], *[[c["name"], c["missing"], c["numeric"]] for c in columns]]
        step.bound["sheet"] = "Profile"
    step.description += LITERAL_CELLS


def _word_create(step):
    chat, bound, results = step.chat, step.bound, step.results
    step.fields.pop("include_heading")
    if office_drafts.NO_HEADING.search(step.instruction):
        # Keep a metadata title without duplicating a literal body in the document.
        bound.update(include_heading=False, title="Tài liệu" if "tiêu đề" in step.instruction.casefold() else "Document")
    summary, filtered = results.get("data_aggregate"), results.get("data_filter")
    bound.update(data_file_id=summary["file_id"] if summary else "",
                 chart_file_id=results.get("chart_create", {}).get("file_id", ""))
    if summary:
        bound["content"] = exactly(ranking_text(summary))
    elif filtered is not None:
        bound["content"] = f'{filtered["saved_rows"]} rows saved from {filtered["matched_rows"]} matches.'
        if filtered["saved_rows"] <= 100 and 1 <= len(filtered.get("columns", ())) <= 8:
            bound["data_file_id"] = filtered["file_id"]
    elif (literal := office_drafts.literal_body(step.question)) is not None:
        bound["content"] = exactly(literal)
    elif not (chat.files or results or chat.attached or chat.background.strip()):
        bound.update(office_drafts.opening_notice(step.question) or office_drafts.event_notice(step.question))
    if (summary or filtered is not None) and (title := office_plan.result_title(step.question, "word_create")):
        bound["title"] = title
    step.description = ("Supply a short title. The host has the document body." if "content" in bound else
                        "Write a Word document. Use a short title. Put the complete final text for the reader "
                        "in content (Markdown: ## headings, - lists, | tables |), including all requested facts. "
                        "Do not describe the task or add claims.")


def _chart_create(step):
    bound, results = step.bound, step.results
    summary, filtered = results.get("data_aggregate"), results.get("data_filter")
    if "pdf_extract_tables" in results or "web_extract_table" in results:
        bound.update(sheet="Data", label_column="", value_column="", title="Extracted table")
    if summary:
        bound.update(sheet="Data", label_column=summary["columns"][0], value_column=summary["columns"][1])
    if "label_column" not in bound:
        if filtered is not None:
            bound["sheet"] = "Data"
            headers = filtered.get("columns", [])
        else:
            headers = preview_headers(step.files[0], step.chat.body)
        # Bind an explicit "metric by category" to the actual filtered headers.
        for split in re.finditer(r" (?:by|theo) ", step.question, re.I):
            before, after = step.question[:split.start()], step.question[split.end():]
            metrics = [h for h in headers if re.search(r"(?<!\w)" + re.escape(h) + "$", before, re.I)]
            labels = [h for h in headers if re.match(re.escape(h) + r"(?!\w)", after, re.I)]
            if len(metrics) == len(labels) == 1 and metrics != labels:
                bound.update(value_column=metrics[0], label_column=labels[0])
    if summary or filtered is not None:
        if title := office_plan.result_title(step.question, "chart_create"):
            bound["title"] = title
        elif filtered is not None and "value_column" in bound and not re.search(
                r"\b(?:title[ds]?|call(?:ed)?|nam(?:e|ed)|tiêu đề|tên)\b", step.question, re.I):
            joiner = " theo " if step.says(r"\bbiểu đồ\b") else " by "
            bound["title"] = bound["value_column"] + joiner + bound["label_column"]


def _file_convert(step):
    if step.files and ext(step.files[0]) in ("docx", "xlsx", "pptx"):
        # Converting a partial request could disclose private parts of a file.
        # Apply restrictions to the resolved source, outside literals and filenames.
        text = step.instruction.casefold()
        text = re.sub(r"(?<![\w.-])" + re.escape(step.files[0]["name"].casefold()) + r"(?![\w-]|\.\w)", " ", text)
        if office_actions.EXCLUSION.search(text) or not step.results and re.search(
                r"\b(?:just (?:the|my|this|these|a)|summary|subset|excerpt|portion|records?|entries|sections?|"
                r"chapters?|appendi(?:x|ces)|(?:first|last|top|bottom) \d+|phụ lục|bản ghi|tóm tắt|một phần|"
                r"chỉ riêng|trích đoạn)\b", text):
            raise ValueError("Export supports the whole source file only.")
        if ext(step.files[0]) == "docx" and not step.results and re.search(
                r"\b(?:only|selected|selection|pages?|paragraphs?|"
                r"chỉ|trang|đoạn|mục|chương)\b", text):
            raise ValueError("Export supports the whole document only.")
    if step.files and ext(step.files[0]) in ("xlsx", "pptx"):
        # One slide per page and original sheet order describe the renderer's
        # default output. A subset after one of these phrases is still rejected.
        text = re.sub(r"\b(?:all (?:the )?(?:sheets|slides|worksheets|tabs)|slide deck|"
                      r"(?:one|1) slide per page|mỗi (?:trang (?:một|1) slide|slide (?:một|1) trang)|"
                      r"moi trang mot slide|(?:the )?sheets in (?:their )?(?:current|original) order|"
                      r"tất cả (?:các )?(?:trang tính|sheet|slide|trang chiếu)|"
                      r"theo thứ tự (?:các )?(?:sheet|trang tính) hiện tại)\b", " ", text)
        if re.search(r"\b(?:only|range|rows?|columns?|cells?|sheets?|worksheets?|tabs?|slides?|pages?|"
                     r"selected|selection|filter|chỉ|chọn|vùng|ô|cột|hàng|dòng|trang|"
                     r"lọc|chi|vung|hidden|ẩn)\b|\b[a-z]{1,3}[1-9]\d{0,6}\b", text):
            raise ValueError("PDF export supports the whole workbook or presentation only.")
    step.bound["target"] = "txt" if re.search(r"\b(txt|plain text|văn bản thuần)\b", step.question, re.I) else "pdf"
    step.fields.pop("layout", None)
    if step.bound["target"] == "pdf" and step.says(
            r"\b(?:(?:keep|preserve|retain|match) (?:the |original )*(?:layout|pagination|formatting)|"
            r"giữ (?:nguyên )?(?:bố cục|định dạng|ngắt trang))\b"):
        step.bound["layout"] = True


def _data_filter(step):
    fields, bound = step.fields, step.bound
    fields.pop("query", None)
    fields.pop("other_file_id", None)
    headers = preview_headers(step.files[0], step.chat.body)
    clause = step.chat.condition or row_comparison(step.question, headers)
    sorting = step.says(r"\b(sort|sorted by|alphabetically by|sắp xếp)\b")
    if headers:
        for key in ("sort_by", "column"):
            fields[key] = {"type": "string", "enum": list(headers)}
    if not clause and step.says(r"\b(where|whose|filter out|loại bỏ)\b"):
        raise ValueError("Specify one filter column, comparison and value.")
    if not sorting or clause or step.says(r"\b(filter|lọc)\b"):
        step.required.extend(("column", "operation", "value"))
        if clause:
            bound.update(operation=clause["operator"], value=clause["value"])
            if headers or step.chat.condition:
                bound["column"] = clause["column"]
    else:
        for key in ("column", "operation", "value"):
            fields.pop(key)
    if sorting:
        step.required.append("sort_by")
        if headers and (key := office_queries.named_column(step.question, headers, "sort_by")):
            bound["sort_by"] = key
        if re.search(r"\blast (?:\d+|two|three|four|five|ten) \w+|\b(?:\d+|hai|ba|bốn|năm|mười) (?:dòng|hàng|đơn|bản ghi)(?: hàng)? cuối\b", step.question, re.I):
            raise ValueError("Ask for the first rows in the opposite order instead of the last ones.")
        constraints = ranking_constraints(step.question)
        bound["sort"] = constraints.get("order", "asc")
        if "limit" in constraints:
            bound["limit"] = constraints["limit"]
        else:
            fields.pop("limit")
    else:
        for key in ("sort_by", "sort", "limit"):
            fields.pop(key)
    step.description = "Use exact column headers for the requested filter or sort."


def _data_aggregate(step):
    fields, bound, charted = step.fields, step.bound, ("chart_create",) in step.chat.stages
    fields.pop("filter")
    if threshold := row_comparison(step.question):
        bound["filter"] = threshold
    elif step.says(r"\b(filter(?:ed)?|lọc|where)\b"):
        raise ValueError("Specify one filter column, comparison and value before ranking.")
    bound.update({"order": "desc", "limit": 20 if charted else 100, **ranking_constraints(step.question)})
    step.required.append("operation")
    if "excel_inspect" in step.results:
        sheets = step.results["excel_inspect"]["sheets"]
        if chosen := office_plan.sheet_choice(step.question, sheets):
            bound["sheet"] = chosen["sheet"]
            step.constrain_columns(chosen)
        elif not step.names_sheet or office_plan.SHEET.search(step.question):
            raise ValueError("Specify one sheet from " + str([s["sheet"] for s in sheets[:20]]) + ".")
        else:
            step.required.append("sheet")
    elif headers := preview_headers(step.files[0], step.chat.body) or declared_columns(step.question):
        # Do not infer roles from the order in which columns were listed.
        for key in ("column", "group_by"):
            fields[key] = {"type": "string", "enum": list(headers)}
        step.constrain_columns({"columns": len(headers), "first_30_headers": headers})
        if "column" in bound and "group_by" not in bound and len(headers) == 2:
            other = next(h for h in headers if h != bound["column"])
            if step.says(r"(?<!\w)" + re.escape(other) + r"(?:s|es)?(?!\w)"):
                bound["group_by"] = other
    if charted:
        if bound["limit"] > 20:
            raise ValueError("Choose at most 20 groups for a chart.")
        fields["limit"] = {"type": "integer", "minimum": 1, "maximum": 20}
    step.description = "Group by a category header (group_by) and aggregate a numeric header (column)."


def _ppt_create(step):
    fields, bound = step.fields, step.bound
    if references := office_workflows.references(step.results):
        # No model-authored citations. Strip markup from titles, quotes and source URLs.
        def clean(value):
            return " ".join(re.sub(r"[#*<>]", "", value).split())
        bound["content"] = "\n\n".join(
            f'## {clean(s["title"]) or "Source"}\n{clean(s["quote"])}\n\n{clean(s["url"])}' for s in references.values())
    fields.pop("expected_slide_count")
    if count := office_plan.slide_count(step.instruction):
        bound["expected_slide_count"] = count
    if "content" not in bound and (count or step.says(r"\b(?:slides|trang chiếu)\b")):
        # A single free-form paragraph becomes only a subtitle in the PPTX renderer.
        fields.pop("content")
        slide = {"type": "object", "required": ["heading", "body"], "additionalProperties": False,
                 "properties": {k: {"type": "string", "minLength": 1} for k in ("heading", "body")}}
        fields["slides"] = {"type": "array", "items": slide, "minItems": 2, "maxItems": 20}
        if count:
            fields["slides"].update(minItems=count-1, maxItems=count-1)
        step.required.append("slides")
        step.description = ("The title slide is automatic. Provide only content slides, one per topic "
                            "with a heading and a short explanation. Omit any additional cover.")


def _excel_read(step):
    step.fields.pop("arithmetic", None)
    if office_excel_router.calculated_values(step.question):
        step.bound["arithmetic"] = True
    step.bound.update(office_cells.bindings(step.question, step.files[0]["name"], False, step.chat.correction, step.fields))


def _excel_write(step):
    question = office_actions.edit_before_zip(step.question) or step.question
    step.bound.update(office_cells.bindings(question, step.files[0]["name"], True, step.chat.correction, step.fields))
    step.description += LITERAL_CELLS


def _read_text(step):
    first = step.says(r"\b(?:first (\d{1,5}) characters?|(\d{1,5}) ký tự đầu(?: tiên)?)\b")
    if first and not step.says(r"\boffset\b"):
        step.bound.update(offset=0, limit=int(first[1] or first[2]))
    elif not step.says(r"\b(?:characters?|offset|limit|ký tự)\b"):
        step.bound.update(offset=0, limit=8000 if step.name == "pdf_read" and EXACT_PAGE.search(step.instruction) else 4000)


def _pdf_read(step):
    _read_text(step)
    page = office_actions.page_number(step.instruction)
    if page is not None:
        step.bound["page_number"] = page


LITERAL_CELLS = " Use only the requested cells. Never prepend row numbers or column letters."
INPUTS = {
    "document_translate": _document_translate, "data_profile": _data_profile, "file_search": _file_search,
    "word_apply_template": _word_apply_template, "excel_inspect": _excel_inspect, "excel_create": _excel_create,
    "word_create": _word_create, "chart_create": _chart_create, "file_convert": _file_convert, "data_filter": _data_filter,
    "data_aggregate": _data_aggregate, "ppt_create": _ppt_create, "excel_read": _excel_read, "excel_write": _excel_write,
    "word_read": _read_text, "file_read_text": _read_text, "pdf_read": _pdf_read,
}
