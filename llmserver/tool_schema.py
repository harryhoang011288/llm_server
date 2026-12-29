"""Request-local schemas for bundled tools."""
import io
import re
import zipfile
from copy import deepcopy

from . import office_sorting
from .sql_turn import wants_file
from .tool_routing import _EXPORT, _FILTER, _VIEW, _latest
from .raw_files import check_zip, decode_text
from .table_scope import _TOTAL, DELIMITED, sheet_mentions, resolve

# These ask for a result per group, a comparison or an order. One total can't answer them.
_GROUPS = re.compile(r"\b(?:by|per|each|every|across|among|between|versus|vs|than|which|who|whose|compar\w+|rank\w*|split|"
                     r"break ?down|broken down|share|proportion|percent\w*|highest|lowest|largest|smallest|biggest|most|"
                     r"least|best|worst|above|below|theo|từng|mỗi|các|giữa|nào|ai|hơn|so sánh|so với|xếp hạng|nhất|"
                     r"t[ỷỉ] trọng|t[ỷỉ] lệ|phần trăm|chiếm|trên mức|dưới mức)\b|%")
# Nobody adds up the numbers of rows or codes.
_NUMBERING = re.compile(r"(?i)stt|tt|số thứ tự|no\.?|#|id|(?:mã|code)\b.*|.*[ _]id")


def _metadata(file, current="", prior=""):
    """(sheets, columns and numeric columns of the sheet in question, column names of all sheets).
    Only inspect small originals. Never expand a whole workbook for a hint."""
    from office_tools import _area, analyze_table as table

    data = file.read()
    if file.name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl

        check_zip(file.name, data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 4_000_000:
                return [], [], [], []
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheets = [ws.title for ws in book.worksheets]
            selected = sheet_mentions(sheets, current) or sheet_mentions(sheets, prior)
            tops, headers = {}, []
            for ws in book.worksheets[:20]:
                ws.reset_dimensions()
                tops[ws.title] = top = list(ws.iter_rows(max_row=11, max_col=25, values_only=True))
                headers += _names(top)
            if len(sheets) != 1 and len(selected) != 1:
                return sheets, [], [], headers
            rows = tops.get(selected[0] if selected else sheets[0], [])
        finally:
            book.close()
    else:
        sheets = []
        rows, _ = table._rows_from_csv(decode_text(data))
        headers = _names(rows[:11])
    if not rows or _area.header(rows) != 0:
        return sheets, [], [], headers
    header = list(rows[0])
    while header and header[-1] is None:
        header.pop()
    if (not header or len(header) > 24 or any(not isinstance(v, str) or not v.strip() for v in header)
            or any(any(v is not None for v in row[len(header):]) for row in rows[1:11])):
        return sheets, [], [], headers
    columns = [v.strip() for v in header]
    # Labels are untrusted file content. Don't copy control tokens or markup
    # into the model's tool definitions, even if one such column is numeric.
    if (len(set(v.casefold() for v in columns)) != len(columns)
            or any(not v.isprintable() or re.search(r"[<>|\x60]", v) for v in columns)):
        return sheets, [], [], headers
    numeric = [name for i, name in enumerate(columns) if not _NUMBERING.fullmatch(name)
               and any(table._num(row[i], eu) is not None for row in rows[1:11] if i < len(row) for eu in (False, True))]
    return sheets, columns, numeric, headers


def _names(rows):
    from office_tools._area import area

    found = area(rows)
    return [name for name in found.names if len(name) > 1] if found else []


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
    group = re.search(r"\b(group by|nhóm theo|theo từng(?! cột))\b", text)
    top = re.search(r"\btop \d+\b", text)
    total = _TOTAL.search(text) or re.search(r"\b(count|đếm)\b", text)
    if _FILTER.search(text) and _VIEW.search(text) and not _EXPORT.search(text):
        return None if group or top or total else "rows"
    if group and not top:
        return "group"
    if top and not (total or group):
        return "top"
    if total and not top and not _GROUPS.search(text) and not re.search(r"\b(and|và)\b", text):
        return "total"
    return None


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


def _file_fields(schema, names):
    """Excel coordinates never apply to a CSV or TSV, including on a mixed upload."""
    props = schema["properties"]
    flat = [n for n in names if n.casefold().endswith(DELIMITED)]
    if not flat:
        return
    required = set(schema.get("required", []))
    if len(flat) == len(names):
        schema["additionalProperties"] = False
        for key in ("sheet", "range"):
            props.pop(key, None)
            required.discard(key)
    elif "enum" in props["file"]:
        # A request can need a sheet on the workbook and a second call on the
        # CSV. Require workbook fields only on the former, never on the latter.
        required.add("file")
        others = [n for n in names if n not in flat]
        for key in ("sheet", "range"):
            if key not in props:
                continue
            rule = {"if": {"required": [key]}, "then": {"properties": {"file": {"enum": others}}}}
            if key in required:
                rule["else"] = {"properties": {"file": {"enum": flat}}}
                required.remove(key)
            schema.setdefault("allOf", []).append(rule)
    schema["required"] = sorted(required)


def _column_fields(props, columns):
    for key in ("column", "by", "across"):
        if key in props:
            _enum(props[key], columns)
    if "columns" in props:
        _enum(props["columns"]["items"], columns)


def server_spec(tool, messages, ctx, scope=None):
    spec = tool.spec()
    if tool.source != "built-in":
        return spec
    if tool.name == "calculator":
        return _calculator_spec(spec, _latest(messages))
    if tool.requires == "database" and messages:
        fn = spec["function"]
        if wants_file(_latest(messages)):
            fn["description"] = "For this export set excel=true on the first rows, top or group call. " + fn["description"]
        else:
            fn["parameters"] = {**fn["parameters"], "properties": {k: v for k, v in fn["parameters"]["properties"].items() if k != "excel"}}
        return spec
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
    names = (scope and scope.choices.get("file")) or [f.name for f in files]
    _enum(props["file"], names)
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
            elif _TOTAL.search(text) and not _GROUPS.search(text) and not re.search(
                    r"\b(group|nhóm|then|rồi|sau đó)\b", text):
                op = "total"
        _enum(props["sheet"], scope.choices.get("sheet", []))
        _column_fields(props, scope.choices.get("column", []))
        if op == "group":
            required.add("by")
            # Numeric sorting cannot express a requested sequence of named groups.
            if not re.search(r"\b(sort|rank|sắp xếp|xếp hạng)\b", text) and not office_sorting.named(text):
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
        if op == "rows" and not re.search(r"\b(sort|order|sắp xếp)\b", text) and not office_sorting.named(text):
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
    _file_fields(schema, names)
    if not scope and len(files) == 1 and 0 < getattr(files[0], "size", 0) <= 512_000:
        try:
            sheets, columns, _, _ = _metadata(files[0])
        except Exception:
            # Hints are optional. The actual tool reports unreadable or expired files.
            return spec
        if "sheet" in props:
            _enum(props["sheet"], sheets)
        if op or ("range" not in props and not re.search(r"\b(headers?|multi[- ]row|tiêu đề)\b", text)):
            _column_fields(props, columns)
    return spec
