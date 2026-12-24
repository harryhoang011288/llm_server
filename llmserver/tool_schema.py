"""Request-local schemas for bundled tools."""
import io
import re
import zipfile
from copy import deepcopy

from .tool_routing import _EXPORT, _FILTER, _VIEW, _latest
from .table_scope import sheet_mentions, resolve


def _metadata(file, current="", prior=""):
    """Only inspect small originals. Never expand a whole workbook for a hint."""
    from office_tools import analyze_table as table

    data = file.read()
    if file.name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl

        table._check_zip(file.name, data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 4_000_000:
                return [], [], []
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheets = [ws.title for ws in book.worksheets]
            selected = sheet_mentions(sheets, current) or sheet_mentions(sheets, prior)
            if len(sheets) != 1 and len(selected) != 1:
                return sheets, [], []
            ws = book[selected[0]] if selected else book.worksheets[0]
            ws.reset_dimensions()
            rows = list(ws.iter_rows(max_row=11, max_col=25, values_only=True))
        finally:
            book.close()
    else:
        sheets = []
        rows, _ = table._rows_from_csv(table._decode(data))
    if not rows or table._header(rows) != 0:
        return sheets, [], []
    header = list(rows[0])
    while header and header[-1] is None:
        header.pop()
    if (not header or len(header) > 24 or any(not isinstance(v, str) or not v.strip() for v in header)
            or any(any(v is not None for v in row[len(header):]) for row in rows[1:11])):
        return sheets, [], []
    columns = [v.strip() for v in header]
    if len(set(v.casefold() for v in columns)) != len(columns):
        return sheets, [], []
    numeric = [name for i, name in enumerate(columns)
               if any(table._num(row[i], eu) is not None for row in rows[1:11] if i < len(row) for eu in (False, True))]
    return sheets, columns, numeric


def _enum(field, names):
    if (names and len(names) <= 24 and len({v.casefold() for v in names}) == len(names)
            and sum(map(len, names)) <= 320 and all(v.isprintable() and len(v) <= 80 for v in names)):
        field["enum"] = names


def _operation(text):
    if re.search(r"\b(range|headers?|pivot|period|month|year|vùng|tiêu đề|tháng|năm)\b|[a-z]+\d+:[a-z]+\d+", text):
        return None
    # Inspection is a separate tool. Only specialize the analysis step.
    parts = re.split(r"\b(?:then|rồi|sau đó)\b", text, maxsplit=1)
    if len(parts) == 2 and re.search(r"\b(inspect|list sheets|cấu trúc|trang tính)\b", parts[0]):
        text = parts[1]
    if re.search(r"\b(then|rồi|sau đó)\b", text):
        return None
    group = re.search(r"\b(group by|nhóm theo|theo từng)\b", text)
    top = re.search(r"\btop \d+\b", text)
    total = re.search(r"\b(sum|total|average|count|tổng|trung bình|đếm)\b", text)
    if _FILTER.search(text) and _VIEW.search(text) and not _EXPORT.search(text):
        return None if group or top or total else "rows"
    if group and not top:
        return "group"
    if top and not (total or group):
        return "top"
    if total and not top and not re.search(r"\b(by|per|theo|each|mỗi|and|và)\b", text):
        return "total"
    return None


def _inspection_spec(spec, text, files):
    """Keep a later step's sheet name out of a whole-workbook inspection."""
    parts = re.split(r"\b(?:then|rồi|sau đó)\b", text, maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        return spec
    first = parts[0].strip(" ,;.")
    for file in files:
        if not file.name.lower().endswith(".xlsx"):
            continue
        name = re.escape(" ".join(file.name.casefold().split()))
        # Match the whole clause. A sheet qualifier or an unclear request
        # leaves both fields available to the model.
        if re.fullmatch(r"(?:(?:first )?inspect (?:the workbook )?|xem cấu trúc (?:tệp )?)"
                        rf'["\x27]?{name}["\x27]?(?: trước)?', first):
            fn = spec["function"]
            schema = fn["parameters"] = deepcopy(fn["parameters"])
            schema["properties"].pop("sheet", None)
            fn["description"] = "Inspect the entire XLSX workbook. Return the structure of all sheets."
            break
    return spec


def _template_spec(spec):
    fn = spec["function"]
    schema = fn["parameters"] = deepcopy(fn["parameters"])
    props = schema.get("properties", {})
    if "language" not in props:
        return spec
    props["language"]["description"] = (
        "Language of the workbook labels. Use the requested output language, even if the user "
        "writes in another language. Otherwise match the request (English=en, tiếng Việt=vi)."
    )
    if "format" in props:
        props["format"]["description"] = "Number format. Omit unless the user specifies one."
    return spec


def _calculator_spec(spec, text):
    fn = spec["function"]
    schema = fn["parameters"] = deepcopy(fn["parameters"])
    field = schema.get("properties", {}).get("expression")
    if field is None:
        return spec
    schema["additionalProperties"] = False
    field["description"] = (
        "Copy the requested expression. Preserve all operands, their order, decimals and parentheses. "
        "Do not send a computed answer or an equation."
    )
    if expression := literal_expression(text):
        field["description"] += " Expression from the request: " + expression
    return spec


def literal_expression(text):
    """A short, literal arithmetic request can be copied without interpreting prose."""
    literal = re.fullmatch(r"(calculate|tính)\s+([0-9(). +*/×÷-]{3,120})[?]?", text)
    if not literal or not re.search(r"\d\s*[+*/×÷-]\s*\d", literal[2]):
        return ""
    expression = literal[2].replace("×", "*").replace("÷", "/")
    if literal[1] == "tính":  # 25.000 is 25 thousand in Vietnamese
        expression = re.sub(r"(?<![\d.])[1-9]\d{0,2}(?:\.\d{3})+(?![\d.])", lambda m: m[0].replace(".", ""), expression)
    return expression


def tool_hint(plugins, fitting, messages):
    """What a shorter tool list would have said, for the end of the last message. "" if every tool fits."""
    if len(fitting) == len(plugins):
        return ""
    names = sorted(n for n, t in fitting.items() if t.source == "built-in")
    if not names:
        return "" if fitting else "(No tool is needed for this.)"
    expression = literal_expression(_latest(messages)) if names == ["calculator"] else ""
    return f"(Use {' or '.join(names)} for this{': ' + expression if expression else ''}.)"


def _files(ctx):
    return [f for f in getattr(ctx, "files", ()) if f.name.lower().endswith(
        (".xlsx", ".xlsm", ".csv", ".tsv", ".txt"))]


def analysis_scope(messages, ctx):
    return resolve(messages, _files(ctx), _metadata)


def server_spec(tool, messages, ctx, scope=None):
    spec = tool.spec()
    if tool.source != "built-in":
        return spec
    if tool.name == "excel_template":
        return _template_spec(spec)
    if tool.name == "calculator":
        return _calculator_spec(spec, _latest(messages))
    if tool.name == "inspect_workbook":
        return _inspection_spec(spec, _latest(messages), getattr(ctx, "files", ()))
    if tool.name != "analyze_table":
        return spec
    files = _files(ctx)
    if not files:
        return spec
    fn = spec["function"]
    schema = fn["parameters"] = deepcopy(fn["parameters"])
    props = schema.get("properties", {})
    if not {"operation", "file", "sheet", "column", "function"}.issubset(props):
        return spec
    _enum(props["file"], [f.name for f in files])
    text = _latest(messages)
    op = _operation(text)
    if scope:
        required = set(schema.get("required", [])) | scope.required
        schema["additionalProperties"] = False
        if not scope.ranges:
            props.pop("range", None)
        else:
            props["range"]["enum"] = scope.ranges
            required.add("range")
        if not scope.header_hint:
            props.pop("header_rows", None)
        if not op and not scope.header_hint and not re.search(r"\b(pivot|top|count|đếm|period|month|year|tháng|năm)\b", text):
            if re.search(r"\b(group by|nhóm theo)\b", text):
                op = "group"
            elif re.search(r"\b(sum|total|average|tổng|trung bình)\b", text) and not re.search(
                    r"\b(by|per|group|nhóm|theo từng|mỗi|then|rồi|sau đó)\b", text):
                op = "total"
        for field in ("file", "sheet", "column"):
            _enum(props[field], scope.choices.get(field, []))
        if "by" in props:
            _enum(props["by"], scope.choices.get("column", []))
        if op == "group":
            required.add("by")
            # Numeric sorting cannot express a requested sequence of named groups.
            if not re.search(r"\b(sort|rank|asc|desc|ascending|descending|lowest|highest|smallest|largest|"
                             r"top|bottom|sắp xếp|tăng dần|giảm dần|cao nhất|thấp nhất)\b", text):
                props.pop("order", None)
        if op in ("total", "group") and not re.search(r"\b(count|đếm)\b", text):
            required.add("column")
            _enum(props["column"], scope.choices.get("measure", []))
        schema["required"] = sorted(required)
    if op:
        keys = {"total": "function", "group": "function by period across order limit",
                "top": "limit order columns", "rows": "limit order columns"}
        keep = set(("file sheet column where operation " + keys[op]).split())
        if scope:
            keep.update(("range", "header_rows"))
        if op == "rows" and not re.search(r"\b(sort|order|ascending|descending|sắp xếp|tăng dần|giảm dần)\b", text):
            # Passing a column to the rows operation sorts the result.
            keep.difference_update(("column", "order"))
        props = schema["properties"] = {k: v for k, v in props.items() if k in keep}
        schema["additionalProperties"] = False
        props["operation"]["enum"] = [op]
        fn["description"] = f"Analyze the attached table with operation={op}. Use exact identifiers."
        if op == "total":
            fn["description"] += " For a sum use function=sum (default)."
        elif op == "group":
            fn["description"] += (" Match each requested label to its aggregate, not the row count. "
                                  "Report values in the user's requested order and format, even if the table is sorted differently.")
        elif op == "rows":
            fn["description"] += " Use where for filters. Return matching rows without exporting a file."
    if not scope and len(files) == 1 and 0 < getattr(files[0], "size", 0) <= 512_000:
        try:
            sheets, columns, _ = _metadata(files[0])
        except Exception:
            # Hints are optional. The actual tool reports unreadable or expired files.
            return spec
        _enum(props["sheet"], sheets)
        if op:
            if "column" in props:
                _enum(props["column"], columns)
            if "columns" in props:
                _enum(props["columns"]["items"], columns)
            if "by" in props:
                _enum(props["by"], columns)
    return spec
