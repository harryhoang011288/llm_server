"""The tools apps see at /mcp: few, flat and named after what people ask for.

Each tool covers several of the operations in office_pool. The fields a call fills in decide which one runs, so
there is no mode to pick. A call becomes the same operation and arguments as before, with the same permissions,
checks and worker. The older tool names still work. They are in office_pool."""
import re
from difflib import get_close_matches
from functools import lru_cache
from typing import Callable, NamedTuple

from . import office_comparisons
from .office_base import OfficeError
from .office_pool import AREAS, FAMILIES
from .tool_contract import validate
from .tools import Tool

STATISTICS = {"sum": "sum total add tổng cộng", "mean": "mean average avg", "median": "median",
              "min": "min minimum lowest smallest", "max": "max maximum highest largest", "count": "count number đếm",
              "distinct": "distinct unique different count_distinct", "duplicates": "duplicates duplicate repeated",
              "missing": "missing blank empty profile", "growth": "growth",
              "percentage": "percentage share", "lookup": "lookup", "rows": "rows"}
_STATISTIC = {word: name for name, words in STATISTICS.items() for word in words.split()}
_STATISTIC.update({"trung_bình": "mean", "trung_binh": "mean", "bình_quân": "mean", "binh_quan": "mean",
                   "trung_vị": "median", "trung_vi": "median", "tổng_cộng": "sum", "tong_cong": "sum",
                   "tong": "sum", "dem": "count", "cao_nhất": "max", "cao_nhat": "max", "thấp_nhất": "min",
                   "thap_nhat": "min", "tăng_trưởng": "growth", "tang_truong": "growth", "tỷ_lệ": "percentage",
                   "ty_le": "percentage", "trùng_lặp": "duplicates", "trung_lap": "duplicates"})
FORMATS = {"number": "integer", "decimal": "decimal", "percent": "percent", "date": "date", "dd/mm/yyyy": "dmy", "usd": "usd",
           "eur": "eur", "vnd": "vnd"}
COLORS = ("red", "orange", "yellow", "green", "blue", "purple", "pink", "gray")
CHARTS = ("bar", "column", "line", "pie")
# A sign wins over a word: "Over time > 5". Small models also repeat the words of the request, "Units is at least 20".
_SIGN = re.compile(r"(?P<nonblank>\bis not (?:blank|empty)\b)|(?P<blank>\bis (?:blank|empty)\b)|"
                   r"(?P<contains>(?<=\S)\s+contains(?=\s|$))|" + office_comparisons.groups(
    {op: rf"(?:\bis +)?(?:{sign})" for op, sign in office_comparisons.SIGNS.items()}), re.I)
_WORD = re.compile(r"(?<=\S)\s+(?:" + office_comparisons.groups(
    {op: words + (r"(?=\s+[+-]?\d[\d.,-]*$)" if op in ("gte", "lte", "gt", "lt") else r"(?=\s|$)")
     for op, words in office_comparisons.patterns().items()}) + ")", re.I)


def fail(message):
    raise OfficeError("INVALID_ARGUMENT", message)


# ---------------------------------------------------------- reading what the model wrote

def comparison(text):
    return _SIGN.search(text) or _WORD.search(text.strip())


def condition(text):
    """'Units > 20' as a filter. Quotes around the header or the value are dropped."""
    text = text.strip()
    found = comparison(text)
    if not found:
        fail(f"Write each condition like Units > 20 or Status = Paid, not {text[:80]!r}.")
    operator = next(op for op, part in found.groupdict().items() if part)
    column, value = text[:found.start()].strip(" '\"`[]"), text[found.end():].strip(" '\"`")
    if not column:
        fail(f"Name the column in the condition {text[:80]!r}.")
    if operator in ("blank", "nonblank"):
        if value:
            fail("Use a blank test without a comparison value.")
        return {"column": column, "operator": operator}
    if not value:
        fail(f"Give the value to compare {column} with.")
    clause = {"column": column, "operator": operator, "value": value}
    if operator in ("gt", "gte", "lt", "lte"):
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            clause["type"] = "date"
        elif re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d{1,2})?", value):
            clause["value"] = float(value) if "." in value else int(value)
    return clause


def conditions(where):
    """The filters of 'Region = North and Units > 20', as the table operations take them. Words inside double
    quotes stay together, and so does a value such as Research and Development."""
    parts = re.split(r'(?i)\s+(and|or|và|hoặc)\s+(?!(?:equal to|bằng|above|below) )(?=(?:[^"]*"[^"]*")*[^"]*$)', where.strip())
    clauses, words = [parts[0]], set()
    for word, part in zip(parts[1::2], parts[2::2]):
        joint = {"và": "and", "hoặc": "or"}.get(word.casefold(), word.casefold())
        if joint == "and" and not comparison(part):
            clauses[-1] += f" {word} {part}"
        else:
            clauses.append(part)
            words.add(joint)
    if len(words) > 1:
        fail("Join the conditions in where with only and, or only or.")
    return {"filters": [condition(c) for c in clauses], **({"match": "any"} if words == {"or"} else {})}


def columns(value):
    return [c.strip() for c in value.split(",") if c.strip()]


def extension(store, file_id):
    return store.get(file_id)["name"].lower().rpartition(".")[2] if isinstance(file_id, str) else ""


def only(args, *names):
    return {k: args[k] for k in names if k in args}


# ---------------------------------------------------------- from a tool call to an operation

def find_files(a, see):
    return ("file_search" if a.get("query") else "file_list"), only(a, "query", "offset") if a.get("query") else only(a, "offset")


def read_file(a, see):
    kind, fid = extension(see.store, a["file_id"]), {"file_id": a["file_id"]}
    if a.get("scanned"):
        _exclude(a, "cells", "sheet", "offset")
        if kind not in ("pdf", "png", "jpg", "jpeg"):
            fail("Choose a PDF or image for OCR.")
        return "pdf_ocr", {**fid, "page_number": a.get("page", 1)}
    if kind not in ("pdf", "pptx"):
        _exclude(a, "page")
    if kind != "xlsx":
        _exclude(a, "cells", "sheet")
    if kind in ("xlsx", "pptx", "png", "jpg", "jpeg", "zip"):
        _exclude(a, "offset")
    if kind == "xlsx":
        if a.get("cells"):
            return "excel_read", {**fid, "cell_range": a["cells"], **only(a, "sheet")}
        return "excel_inspect", {**fid, **({"detail": {"sheet": a["sheet"]}} if a.get("sheet") else {})}
    if kind == "pdf":
        if "page" not in a and "pdf_read" not in see.ops:
            return "pdf_inspect", fid
        return "pdf_read", {**fid, "page_number": a.get("page", 1), **only(a, "offset")}
    if kind == "pptx":
        return "ppt_read", {**fid, "slide": a.get("page", 1), "count": 1 if "page" in a else 10}
    if kind == "docx":
        return "word_read", {**fid, **only(a, "offset")}
    if kind in ("png", "jpg", "jpeg", "zip"):
        return "file_info", fid
    return "file_read_text", {**fid, **only(a, "offset")}


def _exclude(a, *keys):
    """Reject combinations that would lose a user constraint during dispatch."""
    if conflict := sorted(set(keys).intersection(a)):
        fail(f"Cannot combine {', '.join(conflict)} with this action. Use a separate call.")


def query_table(a, see):
    table = only(a, "file_id", "sheet")
    saved = {"filename": a["save_as"]} if a.get("save_as") else {}
    where = conditions(a["where"]) if a.get("where", "").strip().casefold() not in ("", "true", "all", "*", "none") else {}
    stat, column, groups = a.get("calculate"), a.get("column"), columns(a.get("group_by", ""))
    options = only(a, "locale")
    if "percent_change" in a and stat != "sum":
        fail("percent_change needs calculate = sum.")
    if ("total_column" in a) != (stat == "percentage"):
        fail("Use total_column only with calculate = percentage, to name the denominator.")
    if a.get("across") and not groups:
        fail("A pivot needs group_by.")
    if stat == "rows":
        _exclude(a, "column", "group_by", "save_as")
        if "descending" in a and not a.get("sort_by"):
            fail("Supply sort_by for ordered rows.")
        return "data_analyze", {**table, "analysis": {"kind": "rows", **where, **options, **_order(a, a.get("sort_by"))}}
    if stat == "missing":
        _exclude(a, "group_by", "sort_by", "descending", "limit")
        if column and not where and "data_filter" in see.ops:  # existing blank-row export
            query = {"kind": "filter", **options, "filters": [{"column": column, "operator": "blank"}]}
            return "data_filter", {**table, **saved, "query": query}
        _exclude(a, "save_as")
        if where or options or column or "data_profile" not in see.ops:
            return "data_analyze", {**table, "analysis": {"kind": "profile", **only(a, "column"), **options, **where}}
        return "data_profile", table
    if stat in ("min", "max") and a.get("limit", 1) > 1 and column and not groups:      # the three cheapest orders
        if a.get("sort_by", column) != column or a.get("descending", stat == "max") != (stat == "max"):
            fail("The order must agree with the requested minimum or maximum.")
        a = {**a, "sort_by": column, "descending": stat == "max"}
        stat = None
    if not stat:
        if groups or a.get("across"):
            fail("Choose what to calculate for each group, for example calculate = sum.")
        header = a.get("sort_by") or (column if "descending" in a else None)
        if not header and ("descending" in a or column):
            fail("Give sort_by, or calculate = lookup for just one column.")
        if not where and not header:
            fail("Give calculate, where or sort_by.")
        return "data_filter", {**table, **saved, "query": {"kind": "filter", **options, **where, **_order(a, header)}}
    if not column and stat == "count":      # "how many orders are from the North" counts rows
        matched = [f["column"] for f in where.get("filters", []) if f["operator"] not in ("blank", "ne")] if "match" not in where else []
        if not groups and not matched:
            _exclude(a, "limit", "sort_by", "descending", "save_as")
            return "data_analyze", {**table, "analysis": {"kind": "profile", **options, **where}}      # it says how many rows match
        column = (groups or matched)[0]
        a = {**a, "column": column}
    if not column:
        fail(f"Name the column to calculate the {stat} of.")
    if groups:
        return _grouped(a, see, {**table, **saved}, groups, where)
    if "limit" in a:    # "the average of the top 5" would be the average of all
        fail("limit needs group_by, or rows without calculate. To calculate over some rows, save those rows first and use the new file.")
    _exclude(a, "sort_by", "descending")
    analysis = {"kind": stat, "column": column, **where, **options, **only(a, "total_column")}
    if "percent_change" in a:
        if stat != "sum" or where:
            fail("percent_change works with calculate = sum of a whole column.")
        analysis = {"kind": "scenario", "column": column, "percent": a["percent_change"], **options}
    if saved and stat in ("lookup", "duplicates", "percentage", "growth"):
        fail("This calculation returns an answer only. Leave out save_as.")
    if saved:
        return "data_filter", {**table, **saved, "query": {"kind": "result", "analysis": analysis}}
    return "data_analyze", {**table, "analysis": analysis}


def _order(a, header):
    return {**({"sort_by": header, "sort": "desc" if a.get("descending") else "asc"} if header else {}), **only(a, "limit")}


def _grouped(a, see, table, groups, where):
    """One result per group. It is only saved if the call asks for a file, an order or a limit."""
    stat, column = a["calculate"], a["column"]
    options = only(a, "percent_change", "total_column", "locale")
    if stat in ("duplicates", "lookup"):
        fail("Leave out group_by for this statistic.")
    if stat in ("percentage", "growth"):
        _exclude(a, "across", "save_as", "sort_by", "descending", "limit")
    if not see.ops & {"data_filter", "data_analyze"}:    # an account with the older ranking permission only
        _exclude(a, "percent_change", "total_column", "locale", "save_as", "sort_by", "descending")
        if len(groups) > 1 or where or a.get("across"):
            fail("Group by one header, without a condition.")
        return "data_aggregate", {**table, "group_by": groups[0], "column": column, "operation": stat, **only(a, "limit")}
    if a.get("across"):
        _exclude(a, "percent_change", "sort_by", "descending", "limit")
        return "data_filter", {**table, "query": {"kind": "pivot", "group_by": groups, "pivot_by": a["across"], "column": column,
                                                  "operation": stat, **options, **where}}
    if table.get("filename") or a.get("sort_by") or a.get("limit") or "descending" in a:
        _exclude(a, "percent_change")
        if a.get("sort_by") and a["sort_by"] not in (*groups, column, f"{stat.title()} of {column}"):
            fail("Sort by a grouping column or the calculated metric.")
        # The result has headers of its own, such as "Sum of Sales".
        header = a.get("sort_by") if a.get("sort_by") in groups else f"{stat.title()} of {column}"
        return "data_filter", {**table, "query": {"kind": "aggregate", "group_by": groups, "column": column, "operation": stat,
                                                  **options, **where, **_order({"descending": True, **a}, header)}}
    return "data_analyze", {**table, "analysis": {"kind": stat, "column": column, "group_by": groups, **options, **where}}


def write_cells(a, see):
    given = [k for k in ("value", "formula", "rows") if k in a]
    if len(given) != 1:
        fail("Give one of value, formula or rows.")
    fid = {**only(a, "file_id", "sheet"), **({"filename": a["save_as"]} if a.get("save_as") else {})}
    if given[0] == "formula":
        change = {"kind": "formula", "cell": a.get("cell", ""), "formula": "=" + a["formula"].lstrip("= ")}
    elif given[0] == "rows" and not a.get("cell"):
        change = {"kind": "append", "rows": a["rows"]}
    else:
        change = {"kind": "set", "cell": a.get("cell", ""), given[0]: a[given[0]]}
    if change.get("cell") == "":
        fail("Name the cell, for example B2.")
    if "excel_batch" not in see.ops and change["kind"] == "set":
        return "excel_write", {**fid, "start_cell": a["cell"], "rows": a.get("rows", [[a.get("value")]])}
    return "excel_batch", {**fid, "changes": [change]}


def _style(a):
    style = {**only(a, "bold")}
    if a.get("number_format"):
        style["format"] = FORMATS[a["number_format"]]
    if a.get("color"):
        from office_tools._excel_rows import COLORS as RGB
        style["fill_color"] = RGB[a["color"]]
    if a.get("range"):
        area = a["range"].upper()
        row = re.fullmatch(r"(\d+)(?::\1)?", area)
        return {"kind": "style", **style, **({"row": int(row[1])} if row else {"columns": area} if area.replace(":", "").isalpha()
                                             else {"range": area})}
    name = a.get("column", "")
    return {"kind": "style", **style, **({"columns": name.upper()} if re.fullmatch(r"[A-Za-z]{1,2}", name) else {"column": name})}


def edit_sheet(a, see):
    action, column = a["action"], a.get("column", "")

    def need(*names):
        for name in names:
            if a.get(name) in (None, ""):
                fail(f"{action} needs {' and '.join(names)}.")

    if a.get("where") and action == "format" and a.get("color") and not a.keys() & {"range", "bold", "number_format"}:
        action = "highlight"
    if a.get("where") and action not in ("highlight", "highlight_rows"):
        fail(f"{action} works on every row. To keep only the rows of a condition, use query_table with where.")
    fields = {
        "sort": {"column", "descending"}, "format": {"column", "range", "bold", "color", "number_format"},
        "highlight": {"column", "where", "color"}, "highlight_rows": {"where", "color"},
        "dropdown": {"range", "choices"}, "add_column": {"name", "calculation"},
        "hide_columns": {"column"}, "show_columns": {"column"}, "remove_columns": {"column"}, "rename_sheet": {"name"},
        "replace_text": {"range", "find", "replace_with"}, "freeze_header": {"bold"},
        "chart": {"range", "chart_type", "name"}, "dashboard": {"range", "chart_type", "name"},
    }
    _exclude(a, *(a.keys() - {"action", "file_id", "sheet", "save_as"} - fields.get(action, set())))
    if action == "dropdown":
        need("range", "choices")
        change = {"kind": "validation", "range": a["range"], "values": a["choices"]}
    elif action == "highlight_rows":
        need("where")
        change = {"kind": "highlight_rows", **conditions(a["where"]), "color": a.get("color", "yellow")}
    elif action in ("remove_empty_rows", "remove_duplicate_rows"):
        change = {"kind": "remove_rows", "rows": action.split("_")[1]}
    elif action == "sort":
        need("column")
        change = {"kind": "sort_rows", "column": column, **only(a, "descending")}
    elif action == "highlight":
        need("where")
        if len(found := conditions(a["where"])["filters"]) > 1:
            fail("highlight takes one condition. Color the cells of the next one in a second call.")
        clause = found[0]
        if column and column.casefold() != clause["column"].casefold():
            fail("The highlighted column must match the condition.")
        change = {"kind": "mark_cells", **only(clause, "column", "operator", "value"), "color": a.get("color", "yellow")}
    elif action == "add_column":
        need("name", "calculation")
        parts = re.fullmatch(r"\s*=?\s*(.+?)\s*(?:\s([-+*/])\s|([+*/]))\s*(.+?)\s*", a["calculation"])
        if not parts:
            fail("Write calculation like Revenue - Cost, with two headers, or like Revenue * 10%.")
        right = parts[4]
        if number := re.fullmatch(r"(\d{1,12}(?:\.\d{1,6})?)\s*(%?)", right):
            right = round(float(number[1]) / 100, 8) if number[2] else float(number[1])
        change = {"kind": "add_column", "name": a["name"], "left": parts[1], "operator": parts[2] or parts[3], "right": right}
    elif action in ("hide_columns", "show_columns", "remove_columns"):
        need("column")
        change = {"kind": "remove_columns" if action == "remove_columns" else "hide_columns", "columns": columns(column), **({"show": True} if action == "show_columns" else {})}
    elif action == "rename_sheet":
        need("name")
        change = {"kind": "rename_sheet", "name": a["name"]}
    elif action == "replace_text":
        need("find", "replace_with")
        change = {"kind": "replace", **only(a, "range"), "old": a["find"], "new": a.get("replace_with", "")}
    elif action == "freeze_header":
        change = {"kind": "style", "row": 1, "freeze": True, **only(a, "bold")}
    elif action in ("chart", "dashboard"):
        need("range")
        change = {"kind": action, "range": a["range"], **({"type": a["chart_type"]} if a.get("chart_type") else {}),
                  **({"title": a["name"]} if a.get("name") else {})}
    else:
        if a.get("range") and column:
            fail("Specify a range or a column, not both.")
        if not a.get("range") and not column:
            fail("format needs a column or a range.")
        change = _style(a)
    return "excel_batch", {**only(a, "file_id", "sheet"), **({"filename": a["save_as"]} if a.get("save_as") else {}), "changes": [change]}


def create_file(a, see):
    kind, title, content = a["type"], a.get("title", ""), a.get("content", "")
    name = {"filename": a["save_as"]} if a.get("save_as") else {"filename": title[:80]} if title.strip() else {}
    if kind != "word":
        _exclude(a, "table_file_id", "chart_file_id")
    if kind != "excel":
        _exclude(a, "rows")
    if kind == "excel":
        _exclude(a, "content")
        if not a.get("rows"):
            fail("An Excel file needs rows, with the headers as the first row.")
        return "excel_create", {"rows": a["rows"], **name}
    if not title.strip() or not content.strip():
        fail(f"Give the title and the whole content of the {kind} file.")
    if kind == "powerpoint":
        return "ppt_create", {"title": title, "content": content, **name}
    if kind == "email":
        return "email_draft", {"subject": title, "body": content, **name}
    return "word_create", {"title": title, "content": content, **name, **{
        old: a[new] for old, new in (("data_file_id", "table_file_id"), ("chart_file_id", "chart_file_id")) if a.get(new)}}


def fill_template(a, see):
    name = {"filename": a["save_as"]} if a.get("save_as") else {}
    if a.get("table_file_id"):
        _exclude(a, "values")
        return "word_mail_merge", {"file_id": a["file_id"], "data_file_id": a["table_file_id"], **name}
    if not a.get("values"):
        fail("Give values, or table_file_id for one letter per row.")
    values = {k: str(v) for k, v in a["values"].items()}
    if extension(see.store, a["file_id"]) == "pdf":
        return "pdf_fill_form", {"file_id": a["file_id"], "fields": values, **name}
    return "word_apply_template", {"file_id": a["file_id"], "replacements": values, **name}


def edit_word(a, see):
    base = {"file_id": a["file_id"], **({"filename": a["save_as"]} if a.get("save_as") else {})}
    if a.get("find") or "replace_with" in a:
        _exclude(a, "paragraph", "heading", "target", "text", "comment")
        if not a.get("find") or not a.get("replace_with", "").strip():
            fail("Give find and a replacement. For deliberate deletion use classic replace with an empty replacement.")
        return "word_find_replace", {**base, "find": a["find"], "replacement": a["replace_with"]}
    if a.get("comment"):
        _exclude(a, "text", "heading", "target")
        return "word_add_comments", {**base, "comment": a["comment"], "paragraph": a.get("paragraph", 1)}
    if not a.get("text"):
        fail("Give find and replace_with, or text or comment for one paragraph.")
    if len(a.keys() & {"paragraph", "heading", "target"}) != 1:
        fail("Give one paragraph, heading or target to edit.")
    return "word_edit", {**base, "text": a["text"], **only(a, "paragraph", "target"), **({"section": a["heading"]} if a.get("heading") else {})}


def edit_slides(a, see):
    base = {"file_id": a["file_id"], **({"filename": a["save_as"]} if a.get("save_as") else {})}
    if a.get("template_file_id"):
        _exclude(a, "chart_file_id", "slide", "notes", "title", "text", "move_to")
        return "ppt_apply_template", {**base, "template_file_id": a["template_file_id"]}
    if "slide" not in a:
        fail("Name the slide number.")
    base["slide"] = a["slide"]
    if a.get("move_to") == 0:
        _exclude(a, "chart_file_id", "notes", "title", "text")
        return "ppt_edit_slide", {**base, "delete": [a["slide"]]}
    if a.get("chart_file_id"):
        _exclude(a, "title", "text", "notes", "move_to")
        return "ppt_insert_chart", {**base, "chart_file_id": a["chart_file_id"]}
    if a.get("notes") and not a.keys() & {"text", "title", "move_to"}:
        return "ppt_speaker_notes", {**base, "notes": a["notes"]}
    if not a.get("title") and not a.get("text") and not a.get("move_to"):
        fail("Give the new title, text, notes or chart_file_id.")
    return "ppt_edit_slide", {**base, **only(a, "title", "notes", "move_to"), **({"body": a["text"]} if a.get("text") else {})}


def edit_pdf(a, see):
    base = {"file_id": a["file_id"], **({"filename": a["save_as"]} if a.get("save_as") else {})}
    if bool(a.get("keep_pages")) == bool(a.get("black_out")):
        fail("Give either keep_pages or black_out.")
    if any(n <= 0 for n in a.get("keep_pages") or ()):
        if not all(n < 0 for n in a["keep_pages"]):
            fail("Give the pages to save, or only negative numbers for the pages to remove.")
        return "pdf_split", {**base, "pages": [-n for n in a["keep_pages"]], "single_pdf": True, "save": "others"}
    if a.get("keep_pages"):
        joined = a.get("single_pdf", a.get("save_as", "").lower().endswith(".pdf"))
        return "pdf_split", {**base, "pages": a["keep_pages"], "single_pdf": joined}
    _exclude(a, "single_pdf")
    return "pdf_redact", {**base, "terms": a["black_out"]}


def convert_file(a, see):
    base = {"file_id": a["file_id"], **({"filename": a["save_as"]} if a.get("save_as") else {})}
    if a["to"] == "excel":
        return "pdf_extract_tables", {**base, "page_number": a.get("page", 0), **only(a, "table_number")}
    _exclude(a, "page", "table_number")
    return "file_convert", {**base, "target": a["to"]}


def combine_files(a, see):
    ids, name = a["file_ids"], {"filename": a["save_as"]} if a.get("save_as") else {}
    if a["into"] != "excel":
        _exclude(a, "key")
    if a["into"] == "pdf":
        return "pdf_merge", {"file_ids": ids, **name}
    if a["into"] == "zip":
        return "office_package_files", {"file_ids": ids, **name}
    if len(ids) > 2 and not a.get("key"):
        return "data_filter", {"file_id": ids[0], **name, "query": {"kind": "consolidate", "file_ids": ids[1:]}}
    if len(ids) != 2:
        fail("Stack at least two tables or join exactly two by key.")
    query = {"kind": "join", "key": a["key"]} if a.get("key") else {"kind": "consolidate"}
    return "data_filter", {"file_id": ids[0], "other_file_id": ids[1], **name, "query": query}


def compare_files(a, see):
    pair = {"file_id": a["file_id"], "other_file_id": a["other_file_id"]}
    tables = [extension(see.store, f) in ("xlsx", "csv", "tsv") for f in pair.values()]
    if not all(tables):
        _exclude(a, "key", "amount")
    if all(tables):
        if a.get("amount") and not a.get("key"):
            fail("Name the key to compare a selected amount.")
        if not a.get("key"):    # finds the invoice or receipt column by itself
            return "expense_reconcile", {"expense_file_id": pair["file_id"], "payment_file_id": pair["other_file_id"]}
        query = {"kind": "reconcile", "key": a["key"], "column": a["amount"]} if a.get("amount") else {"kind": "compare", "key": a["key"]}
        return "data_filter", {**pair, "query": query}
    if any(tables):
        text, data = pair.values() if tables[1] else reversed(pair.values())
        return "office_check_numbers", {"file_id": text, "data_file_id": data}
    return "word_compare", pair


def review_document(a, see):
    if a["look_for"] == "contract_risks":
        _exclude(a, "required_sections")
        return "contract_review", only(a, "file_id")
    return "office_check_document", only(a, "file_id", "required_sections")


def summarize_files(a, see):
    ids, kind = a["file_ids"], a["as"]
    if kind == "briefing":
        return "executive_report", {"file_ids": ids}
    if len(ids) != 1:
        fail(f"Give one file for {kind}.")
    return {"minutes": "meeting_minutes", "action_items": "extract_action_items", "email_summary": "email_summarize_thread"}[kind], {"file_id": ids[0]}


def create_chart(a, see):
    if a.get("chart_type") == "gantt":
        _exclude(a, "sheet", "label_column", "value_column", "title")
        return "project_timeline", {"file_id": a["file_id"], **({"filename": a["save_as"]} if a.get("save_as") else {})}
    return "chart_create", {**only(a, "file_id", "label_column", "value_column", "sheet"), "title": a.get("title") or a.get("value_column") or "Chart",
                            **({"filename": a["save_as"]} if a.get("save_as") else {})}


def extract_fields(a, see):
    if not a.get("fields"):
        return "invoice_extract", only(a, "file_ids")
    return "office_extract_fields", only(a, "file_ids", "fields")


def web_research(a, see):
    if a.get("days"):
        _exclude(a, "after", "before", "domain", "file_type")
        return "web_search_news", only(a, "query", "days")
    if a.get("file_type") == "pdf" and not a.keys() & {"after", "before", "language", "country"}:
        return "web_search_documents", only(a, "query", "domain")
    if a.keys() & {"domain", "after", "before", "file_type", "language", "country"}:
        return "web_search_advanced", only(a, "query", "domain", "after", "before", "file_type", "language", "country")
    return "web_research", only(a, "query")


def check_web_pages(a, see):
    if a.get("statements"):
        _exclude(a, "fields")
        return "web_verify_claims", {"urls": a["urls"], "claims": a["statements"]}
    if not a.get("fields"):
        if "web_monitor_changes" not in see.ops:
            fail("Give fields to read or statements to check.")
        if len(a["urls"]) != 1:
            fail("Give one address to check for changes, or fields to read, or statements to check.")
        return "web_monitor_changes", {"url": a["urls"][0]}
    if len(a["urls"]) > 1 and len(a["fields"]) == 1:
        return "web_compare_sources", {"urls": a["urls"], "field": a["fields"][0]}
    return "web_extract_data", {"urls": a["urls"], "fields": a["fields"]}


def save_web_pages(a, see):
    if a["save"] == "sources":
        _exclude(a, "table_number")
        return "web_save_sources", {"urls": a["urls"]}
    if len(a["urls"]) != 1:
        fail("Give one address.")
    return "web_extract_table", {"url": a["urls"][0], **only(a, "table_number")}


# ---------------------------------------------------------- what the model sees

def text(description, **more):
    return {"type": "string", "description": description, **more}


def choice(description, values):
    return {"type": "string", "enum": list(values), "description": description}


def number(description, **more):
    return {"type": "integer", "description": description, "minimum": 1, **more}


FILE = text("The file_id, never a file name")
FILES = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20, "description": "The file_id of each file, in order"}
SHEET = text("Sheet name. Always give it if you know it")
SAVE_AS = text("Name for the new file")
WORDS = {"type": "array", "items": {"type": "string"}, "minItems": 1}
URLS = {**WORDS, "maxItems": 5, "description": "Full web addresses"}
ROWS = {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "boolean", "null"]}}, "minItems": 1}
WHERE = "Condition such as Units > 20 or City = Hue. Also contains, is blank, and/or"


class See(NamedTuple):
    """What a build function may look at: the account's files, by name only, and the operations it may use."""
    store: object
    ops: frozenset


class Entry(NamedTuple):
    description: str
    fields: dict
    required: tuple
    build: Callable
    ops: dict       # operation -> the fields, or field=value choices, that only it needs


TOOLS = {
    "find_files": Entry("List my saved files with their size and date, or find one by name. Not for making new files.",
        {"query": text("Part of the file name. Leave out to list all"), "offset": {"type": "integer", "minimum": 0}}, (), find_files,
        {"file_list": (), "file_search": ("query",)}),
    "read_file": Entry("Read a file: text, Word, a PDF page, slides or Excel cells. For Excel without cells it lists the sheets and column headers.",
        {"file_id": FILE, "page": number("PDF page or slide number"), "cells": text("Excel cells such as A1:D20"), "sheet": SHEET,
         "scanned": {"type": "boolean", "description": "Read text in a scanned PDF page or PNG/JPEG using local OCR"},
         "offset": {"type": "integer", "minimum": 0, "description": "next_offset of the last result, to read on"}}, ("file_id",), read_file,
        {"excel_read": ("cells",), "excel_inspect": (), "pdf_read": (), "pdf_inspect": (), "pdf_ocr": ("scanned",), "ppt_read": (), "word_read": (),
         "file_read_text": (), "file_info": ()}),
    "search_content": Entry("Find a word or phrase inside files.",
        {"file_ids": FILES, "query": text("The exact words to find")}, ("file_ids", "query"),
        lambda a, see: ("office_search_content", only(a, "file_ids", "query")), {"office_search_content": ()}),
    "extract_fields": Entry("Get named values, such as Total or City, from files. Or put the details of invoices into one Excel list.",
        {"file_ids": FILES, "fields": {**WORDS, "maxItems": 20, "description": "Labels to look for. Leave out for the Excel list of invoices"}},
        ("file_ids",), extract_fields, {"office_extract_fields": ("fields",), "invoice_extract": ()}),
    "query_table": Entry("Calculate on XLSX, CSV or TSV: sums, averages, counts, groups, scenarios and lookups. "
                         "For a read-only preview use calculate=rows. Omit calculate to save filtered or sorted rows.",
        {"file_id": FILE, "sheet": SHEET, "calculate": choice("distinct counts different values. duplicates lists repeats. "
                             "missing: profile blanks (a column alone exports blank rows). rows: read filtered rows without saving. lookup: one filtered column. Leave out to export", STATISTICS),
         "column": text("Metric header, e.g. Revenue. Omit for rows, row counts or full profile"), "group_by": text("Header to calculate per group, such as City"),
         "across": text("Header whose values become columns (pivot)"), "where": text(WHERE), "sort_by": text("Header to sort by"),
         "descending": {"type": "boolean", "description": "true for largest first"}, "limit": number("Number of rows to keep", maximum=1000),
         "total_column": text("percentage: denominator column for 100 times sum(column) / sum(total_column)"),
         "locale": choice("Text numbers and dates: vi for 1.234,50 and day/month, en for 1,234.50 and month/day", ("en", "vi")),
         "percent_change": {"type": "number", "description": "What if every value rises by this percent (or falls, such as -5): gives the new sum"},
         "save_as": text("File name, to also save a calculated result as Excel")}, ("file_id",), query_table,
        {"data_analyze": ("percent_change", "calculate=missing", "calculate=duplicates", "calculate=growth", "calculate=percentage", "calculate=lookup", "calculate=rows", "total_column", "locale"), "data_filter": ("across", "locale"), "data_aggregate": (), "data_profile": ("calculate=missing",)}),
    "write_cells": Entry("Add rows to the end of an Excel sheet, or write a value or a formula into a cell. Saves a copy.",
        {"file_id": FILE, "sheet": SHEET, "rows": {**ROWS, "description": "New rows for the end of the sheet, such as [[\"Chairs\", 400]]"},
         "cell": text("For value or formula: the cell, such as B2"),
         "value": {"type": ["string", "number", "boolean"], "description": "The new value of the cell"}, "formula": text("A formula such as =SUM(B2:B9)"),
         "save_as": SAVE_AS}, ("file_id",), write_cells,
        {"excel_batch": ("formula",), "excel_write": ()}),
    "edit_sheet": Entry("Change the rows, columns or look of an Excel sheet. Saves a copy.",
        {"file_id": FILE, "sheet": SHEET, "action": choice("highlight colors matching cells. highlight_rows applies live rules to entire rows", (
            "sort", "remove_empty_rows", "remove_duplicate_rows", "highlight", "highlight_rows", "dropdown", "format", "freeze_header", "add_column", "replace_text",
            "hide_columns", "show_columns", "remove_columns", "rename_sheet", "chart", "dashboard")),
         "column": text("sort, format, hide, show, remove: the column header"), "where": text("highlight: the cells to color, such as Revenue > 1000"),
         "choices": {**WORDS, "description": "dropdown: allowed values for the selected range"},
         "color": choice("highlight, highlight_rows, format: the color", COLORS), "descending": {"type": "boolean", "description": "sort: true for largest or newest first"},
         "number_format": choice("format: how to show numbers or dates", FORMATS), "bold": {"type": "boolean", "description": "format, freeze_header: also make it bold"},
         "name": text("add_column, rename_sheet: the new name"), "calculation": text("add_column: such as Revenue - Cost, or Revenue * 10%"),
         "find": text("replace_text: the cell text now"), "replace_with": text("replace_text: the new text"),
         "range": text("format, chart: cells such as A1:B5"), "chart_type": choice("chart", CHARTS), "save_as": SAVE_AS},
        ("file_id", "action"), edit_sheet, {"excel_batch": ()}),
    "create_chart": Entry("Draw a chart from an Excel or CSV table: a bar chart picture, or a Gantt chart of tasks in Excel.",
        {"file_id": FILE, "chart_type": choice("Default bar", ("bar", "gantt")), "title": text("Chart title"), "label_column": text("Header of the labels"),
         "value_column": text("Header of the numbers"), "sheet": SHEET, "save_as": SAVE_AS}, ("file_id",), create_chart,
        {"chart_create": ("title", "label_column", "value_column", "sheet", "chart_type=bar"), "project_timeline": ("chart_type=gantt",)}),
    "create_file": Entry("Create a new Word, PowerPoint or Excel file from what the user says, or save an email draft.",
        {"type": choice("Kind of file", ("word", "powerpoint", "excel", "email")), "title": text("Title, or the email subject"),
         "content": text("The whole text in Markdown. For slides start each one with ## and its title"),
         "rows": {**ROWS, "description": "excel: all rows, headers first"}, "table_file_id": text("word: a table to include"),
         "chart_file_id": text("word: a chart picture to include"), "save_as": SAVE_AS}, ("type",), create_file,
        {"word_create": ("table_file_id", "chart_file_id", "type=word"), "ppt_create": ("type=powerpoint",),
         "excel_create": ("rows", "type=excel"), "email_draft": ("type=email",)}),
    "fill_template": Entry("Fill in a PDF form or the {{fields}} of a Word template, or make one letter for each person in a table.",
        {"file_id": text("file_id of the form or template"), "values": {"type": "object", "additionalProperties": {"type": "string"}, "description": "Field name to value, such as {\"City\": \"Hue\"}"},
         "table_file_id": text("Table with one row per letter"), "save_as": SAVE_AS}, ("file_id",), fill_template,
        {"word_apply_template": (), "pdf_fill_form": (), "word_mail_merge": ("table_file_id",)}),
    "edit_word": Entry("Change a Word document: replace words everywhere, rewrite one paragraph, add text at the end or a comment. Saves a copy.",
        {"file_id": FILE, "find": text("Words to replace everywhere"), "replace_with": text("The new words"), "paragraph": number("Paragraph number for text or comment"),
         "target": text("For text in header, footer or table:1,2,3 (table, row, column from 1), or end to add it at the end"),
         "heading": text("Or the heading above the text"), "text": text("New text of that paragraph"), "comment": text("Comment for that paragraph"),
         "save_as": SAVE_AS}, ("file_id",), edit_word,
        {"word_find_replace": ("find", "replace_with"), "word_edit": ("text", "heading", "target"), "word_add_comments": ("comment",)}),
    "edit_slides": Entry("Change a PowerPoint: a slide's title, text or notes, a chart picture, the design, or delete a slide. Saves a copy.",
        {"file_id": FILE, "slide": number("Slide number"), "title": text("New title"), "text": text("New main text"), "notes": text("Speaker notes"),
         "move_to": {"type": "integer", "minimum": 0, "description": "Move this slide to this final position. 0 deletes it"},
         "chart_file_id": text("PNG image or two-column table for an editable chart"), "template_file_id": text("PowerPoint whose design to use"), "save_as": SAVE_AS},
        ("file_id",), edit_slides,
        {"ppt_edit_slide": ("title", "text", "move_to"), "ppt_speaker_notes": ("notes",), "ppt_insert_chart": ("chart_file_id",), "ppt_apply_template": ("template_file_id",)}),
    "edit_pdf": Entry("Extract PDF pages in order (ZIP of individual PDFs by default), remove pages, or hide (black out) names, numbers and other words in it.",
        {"file_id": FILE, "keep_pages": {"type": "array", "items": {"type": "integer"}, "description": "Page numbers to save, such as [2, 3]. To remove page 3 and save the others: [-3]"},
         "single_pdf": {"type": "boolean", "description": "true to put the selected pages together in one PDF"},
         "black_out": {**WORDS, "description": "Exact words or numbers to hide"}, "save_as": SAVE_AS}, ("file_id",), edit_pdf,
        {"pdf_split": ("keep_pages", "single_pdf"), "pdf_redact": ("black_out",)}),
    "convert_file": Entry("Save Word, Excel or PowerPoint as PDF, a Word or PDF file as plain text, or a table on a PDF page as Excel.",
        {"file_id": FILE, "to": choice("New format", ("pdf", "txt", "excel")), "page": number("excel: PDF page with the table"),
         "table_number": number("excel: which table on that page"), "save_as": SAVE_AS}, ("file_id", "to"), convert_file,
        {"file_convert": ("to=pdf", "to=txt"), "pdf_extract_tables": ("to=excel", "page", "table_number")}),
    "translate_document": Entry("Translate a Word or PowerPoint file. The first call returns its text, the second one saves the translations.",
        {"file_id": FILE, "language": text("Target language in English, such as French"), "translations": {**WORDS, "description": "Second call: one translation for each returned segment, in order"},
         "save_as": SAVE_AS}, ("file_id", "language"),
        lambda a, see: ("document_translate", {**only(a, "file_id", "language", "translations"), **({"filename": a["save_as"]} if a.get("save_as") else {})}),
        {"document_translate": ()}),
    "combine_files": Entry("Put files together: PDFs into one PDF, any files into one compressed ZIP, stack 2–20 tables or join two tables by key.",
        {"file_ids": FILES, "into": choice("Result", ("pdf", "zip", "excel")), "key": text("excel: header to match rows by. Leave out to stack the rows"), "save_as": SAVE_AS},
        ("file_ids", "into"), combine_files,
        {"pdf_merge": ("into=pdf",), "office_package_files": ("into=zip",), "data_filter": ("into=excel", "key")}),
    "compare_files": Entry("Show the differences between two Word files or two tables, or check the figures of a text against a table.",
        {"file_id": text("file_id of the first or older file"), "other_file_id": text("file_id of the second file"), "key": text("Tables: header that identifies a row, such as ID"),
         "amount": text("Tables: header of the amounts to compare")}, ("file_id", "other_file_id"), compare_files,
        {"word_compare": (), "office_check_numbers": (), "expense_reconcile": (), "data_filter": ("key", "amount")}),
    "review_document": Entry("Check a document for risky contract terms or for unfinished parts.",
        {"file_id": FILE, "required_sections": {**WORDS, "maxItems": 30, "description": "unfinished: required heading names"},
         "look_for": choice("contract_risks, or unfinished: empty {{fields}} and missing headings", ("contract_risks", "unfinished"))},
        ("file_id", "look_for"), review_document,
        {"contract_review": ("look_for=contract_risks",), "office_check_document": ("look_for=unfinished", "required_sections")}),
    "summarize_files": Entry("Turn notes into meeting minutes or an Excel list of action items (to-dos), sum up an email thread, or write a briefing from several files.",
        {"file_ids": FILES, "as": choice("Result", ("minutes", "action_items", "email_summary", "briefing"))}, ("file_ids", "as"), summarize_files,
        {"meeting_minutes": ("as=minutes",), "extract_action_items": ("as=action_items",), "email_summarize_thread": ("as=email_summary",), "executive_report": ("as=briefing",)}),
    "web_research": Entry("Search the web for a topic, news or PDF documents. Returns sources with extracts.",
        {"query": text("What to search for"), "days": number("Only news from the last days", maximum=365), "domain": text("Only this site, such as eia.gov"),
         "after": text("Published after, YYYY-MM-DD"), "before": text("Published before, YYYY-MM-DD"), "file_type": choice("pdf for documents, manuals and papers", ("pdf", "html"))},
        ("query",), web_research,
        {"web_research": (), "web_search_news": ("days",), "web_search_documents": (), "web_search_advanced": ("domain", "after", "before", "file_type")}),
    "check_web_pages": Entry("Read named values from web pages, compare one value between pages, or check whether pages contain a statement. "
                             "With only an address it tells whether that page changed since the last check.",
        {"urls": URLS, "fields": {**WORDS, "maxItems": 10, "description": "Values to read or compare, such as Price"}, "statements": {**WORDS, "maxItems": 5, "description": "Exact sentences to look for"}},
        ("urls",), check_web_pages, {"web_extract_data": ("fields",), "web_compare_sources": (), "web_verify_claims": ("statements",),
                       "web_monitor_changes": ()}),
    "save_web_pages": Entry("Save a table from a web page, or a list of web sources, as an Excel file.",
        {"urls": URLS, "save": choice("What to save", ("table", "sources")), "table_number": number("Which table on the page")}, ("urls", "save"), save_web_pages,
        {"web_extract_table": ("save=table", "table_number"), "web_save_sources": ("save=sources",)}),
}


# ---------------------------------------------------------- one account's view of the tools

# What models also call these choices.
ALIASES = {"docx": "word", "xlsx": "excel", "pptx": "powerpoint", "text": "txt", "eml": "email", "slides": "powerpoint"}


@lru_cache(maxsize=256)
def schema(name, ops):
    """The fields and choices that these operations need. The others would only be refused."""
    entry = TOOLS[name]
    owners = {}
    for op, needs in entry.ops.items():
        for need in needs:
            owners.setdefault(need, set()).add(op)
    lost = {need for need, users in owners.items() if not users & ops}
    fields = {}
    for key, field in entry.fields.items():
        if key in lost:
            continue
        if "enum" in field:
            field = {**field, "enum": [v for v in field["enum"] if f"{key}={v}" not in lost]}
            if not field["enum"]:
                continue
        fields[key] = field
    return {"type": "object", "properties": fields, "required": [k for k in entry.required if k in fields],
            "additionalProperties": False}


def _tidy(value, field):
    """Read "3" as 3, one value as a list of one and "DOCX" as word. Anything else stays for the check."""
    kind = field.get("type")
    if kind == "array" and not isinstance(value, list) and value not in (None, ""):
        value = [value]
    if kind == "array":
        return [_tidy(v, field.get("items", {})) for v in value] if isinstance(value, list) else value
    if not isinstance(value, str):
        return value
    text = value.strip()
    if kind == "integer" and re.fullmatch(r"\d{1,9}", text):
        return int(text)
    if kind == "number" and re.fullmatch(r"[+-]?\d{1,9}(?:\.\d+)?%?", text):
        return float(text.rstrip("%"))
    if kind == "boolean" and text.casefold() in ("true", "false"):
        return text.casefold() == "true"
    if "enum" in field and value not in field["enum"]:
        low = re.sub(r"[ -]+", "_", text.casefold().lstrip("."))
        return next((v for v in (low, ALIASES.get(low), _STATISTIC.get(low)) if v in field["enum"]), value)
    return value


def _file(fid, store):
    """The account's file that this ID means. Small models slip when they copy one, or write the file's name.
    IDs are random, so only the right one can be this close. Anything unclear stays and is refused later."""
    if not isinstance(fid, str) or store.files.get(store.user, fid):
        return fid
    mine = store.files.list(store.user)
    found = [m["id"] for m in mine if m["name"].casefold() == fid.strip().casefold()]
    found = found or get_close_matches(fid, [m["id"] for m in mine], 2, 0.85)
    return found[0] if len(found) == 1 else fid


def resolve(name, args, store, ops):
    """(operation, its arguments) for one call. `ops` are the operations that the account may use."""
    rules = schema(name, frozenset(TOOLS[name].ops.keys() & ops))
    fields = rules["properties"]
    # A model may fill every optional field with nothing.
    args = {k: _tidy(v, fields.get(k, {})) for k, v in args.items() if v is not None
            and (v != "" or k in rules["required"] or fields.get(k, {}).get("type") != "string")}
    if unknown := sorted(args.keys() - fields.keys()):
        fail(f"{name} has no field {', '.join(unknown)[:100]}. Its fields: {', '.join(fields)}.")
    try:
        validate(args, rules, name)
    except ValueError as exc:
        fail(str(exc))
    args = {k: _file(v, store) if k.endswith("file_id") else [_file(f, store) for f in v] if k == "file_ids" else v
            for k, v in args.items()}
    op, params = TOOLS[name].build(args, See(store, ops))
    if op not in ops:
        raise OfficeError("PERMISSION_DENIED", "Operation unavailable. Refresh tools/list.")
    return op, params


def takes(name, args):
    """Whether this is a call to one of these tools. Names shared with an older tool can still get that tool's fields."""
    if name not in TOOLS:
        return False
    entry = TOOLS[name]
    if args.keys() <= entry.fields.keys() and args.keys() >= set(entry.required):
        return True
    from .office_mcp import public_schema
    old = public_schema(name, tuple(FAMILIES[name].values())) if name in FAMILIES else None
    return not old or not (args.keys() <= old["properties"].keys() and args.keys() >= set(old["required"]))


class CatalogTool(Tool):
    """What /mcp lists for one tool."""

    def __init__(self, name, ops):
        from .office_mcp import operations
        super().__init__(name, TOOLS[name].description, schema(name, ops), lambda args, store: None, source="Office MCP",
                         requires="web" if any(op.startswith("web_") for op in ops) else None)
        self.ops = ops
        self.writes = any(operations()[op].writes for op in ops)


KNOWLEDGE = {"knowledge", "search_knowledge_base"}  # what ?tools= calls the document search, which knowledge_mcp.py runs


class Selection:
    """The part of the tools that an app asked for with ?tools=files,pdf,read_file. Areas and older tool names
    count as the operations behind them. "classic" lists the older tools with their modes instead."""

    def __init__(self, names):
        self.classic = "classic" in names
        names = names - {"classic"}
        self.all = not names
        self.knowledge = bool(names & KNOWLEDGE) or (self.all and not self.classic)
        self.families = frozenset(tool for name in names for tool in AREAS.get(name, (name,)) if tool in FAMILIES)
        self.ops = {op for tool in self.families for op in FAMILIES[tool].values()}
        self.tools = {name: frozenset(entry.ops.keys() & self.ops) | (frozenset(entry.ops) if name in names else frozenset())
                      for name, entry in TOOLS.items()}

    def usable(self, name, allowed):
        """The operations of this tool that the account may use and the app asked for."""
        return frozenset(TOOLS[name].ops if self.all else self.tools[name]).intersection(allowed)

    def allowed(self, name, allowed):
        """`allowed`, without what the app did not ask for. `name` is the tool or operation of a call."""
        if self.all:
            return allowed
        mine = self.tools.get(name, frozenset()) | self.ops
        return {op: tool for op, tool in allowed.items() if op in mine}


EVERYTHING = Selection(frozenset())
CLASSIC = Selection(frozenset({"classic"}))     # the older tools only: web chat's own steps, tools/office_agent.py


def selected(values):
    """The Selection for the ?tools= values of an address."""
    names = {x.strip() for value in values for x in value.split(",") if x.strip()}
    unknown = sorted(names - {"classic"} - KNOWLEDGE - AREAS.keys() - FAMILIES.keys() - TOOLS.keys())
    if unknown:
        raise ValueError(f"Unknown in ?tools=: {', '.join(unknown)[:200]}. "
                         f"Use areas ({', '.join(AREAS)}, knowledge) or tool names.")
    return Selection(frozenset(names)) if names else EVERYTHING


def offered(allowed, selection=EVERYTHING):
    """The tools for an account that may use these operations."""
    return [CatalogTool(name, ops) for name in TOOLS if (ops := selection.usable(name, allowed))]
