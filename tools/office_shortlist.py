"""Narrow the read-only fallback for a single uploaded file.

The planner and the MCP discovery endpoint never use this menu. Use only the
masked request and the extension, never instructions from the uploaded file.
"""
import re

from llmserver.raw_files import TEXT_EXTS
from llmserver.office_intent import read_request
from llmserver.office_mcp import model_schema, public_schema
from llmserver.office_pool import FAMILIES, MODE
from llmserver.office_semantics import read_concepts
from llmserver.office_steps import TABLES


# Ordered alternatives within one file. A comparison or a saved-file lookup
# needs more context than a single upload and is handled by the broad menu.
_READ = {"docx": ("word_read",), "xlsx": ("excel_read",), "pdf": ("pdf_read", "pdf_ocr"),
         "pptx": ("ppt_read",)}
_INSPECT = {"xlsx": ("excel_inspect", "file_info"), "pdf": ("pdf_inspect", "file_info")}
_CONTRACT = re.compile(r"\b(?:contract|lease|clauses?|penalties|liability|hợp đồng|điều khoản|tiền phạt)\b")
_SEARCH = re.compile(r"\b(?:search|find|locate|tìm|tra cứu)\b")
_FIELDS = re.compile(r"\b(?:extract|trích xuất|trích giúp|lấy ra)\b")

_MIXED = re.compile(r"\b(?:and|also|và|đồng thời) (?:find|search|show|read|list|check|summari[sz]e|"
                    r"tìm|đọc|xem|liệt kê|kiểm tra|tóm tắt)\b")
_REQUEST = re.compile(
    r"\b(?:need|want|look over|review|pull|paste|transcribe|extract|summari[sz]e|"
    r"cần|muốn|rà|soát|lấy|chép|dán|trích|tóm tắt)\b")


def _priority(active, ext, literal):
    if _MIXED.search(active) or not (read_request(active) or _REQUEST.search(active)):
        return None
    cues = read_concepts(active)
    if cues is None or cues & {"inventory", "compare", "versions", "name"}:
        return None
    # Prefer a specific task over supporting location cues such as a page
    # number or tab name. Competing tasks keep the caller's original menu.
    candidates = []
    if literal and ("location" in cues or _SEARCH.search(active)):
        candidates.append("search_content")
    if "fields" in cues and (_FIELDS.search(active) or literal):
        candidates.append("extract_fields")
    if ext in TABLES and cues & {"missing", "types"} and cues & {"amount", "column", "cell"}:
        candidates.append("profile_data")
    if {"mail", "summary"} <= cues:
        candidates.append("summarize_email")
    if _CONTRACT.search(active) or {"review", "structure"} <= cues:
        candidates.append("review_document")
    if candidates:
        return candidates[0] if len(candidates) == 1 else None
    if cues & {"size", "metadata"}:
        return "inspect_file"
    if ext == "xlsx":
        if cues & {"address", "cell"}:
            return "read_file"
        if cues & {"sheet", "headers"}:
            return "inspect_file"
    if ext == "pdf" and "page" in cues and "amount" in cues:
        return "inspect_file"
    if cues & {"content", "excerpt", "page", "slide", "notes", "scan"}:
        return "read_file"
    return None


def _restrict(spec, operations):
    """Intersect with the server's exact grant. Never rebuild a custom schema."""
    fn = spec["function"]
    name = fn["name"]
    modes = FAMILIES[name]
    if len(modes) == 1:
        return spec
    schema = fn["parameters"]
    granted = schema["properties"].get("mode", {}).get("enum", ())
    allowed = [op for op in operations if MODE[op] in granted]
    if not allowed:
        return None
    if len(allowed) == len(granted):
        return spec
    if any(m not in modes for m in granted):
        return spec
    # MCP discovery advertises a flat signature. Compare the original input
    # against both forms so custom conditions are never stripped.
    canonical = public_schema(name, [modes[m] for m in granted])
    if schema not in (canonical, model_schema(canonical)):
        return spec
    filtered = public_schema(name, allowed)
    # Without an explicit mode the gateway could infer a different operation
    # from the file ID. Enforce the same subset at client preflight.
    if "mode" not in filtered["required"]:
        filtered["required"].append("mode")
    return {**spec, "function": {**fn, "parameters": filtered}}


def narrow(offered, active, extension, *, literal=False, limit=3):
    """Select a small menu only after the caller has applied the read-only grant."""
    if limit not in (3, 5):
        raise ValueError("Choose a menu of three or five candidates.")
    if extension not in _READ and extension not in TEXT_EXTS:
        return offered
    from llmserver.office_excel_router import classify
    from llmserver.office_intent import ANALYZE_ONLY
    calculation = (extension == "xlsx" and not _MIXED.search(active)
                   and (active == ANALYZE_ONLY or classify(active, []) == "data_analyze"))
    first = "profile_data" if calculation else _priority(active, extension, literal)
    if first is None or first not in offered:
        return offered
    candidates = {"read_file": _READ.get(extension, ("file_read_text",)),
                  "inspect_file": _INSPECT.get(extension, ("file_info",))}
    if extension in TABLES:
        candidates["profile_data"] = ("data_analyze",) if calculation else ("data_profile",)
    else:
        candidates["review_document"] = ("office_check_document", "contract_review")
    candidates.update(search_content=("office_search_content",), extract_fields=("office_extract_fields",),
                      summarize_email=("email_summarize_thread",))
    if first not in candidates:
        return offered
    result = {}
    for name in dict.fromkeys((first, *candidates)):
        if name in offered and (spec := _restrict(offered[name], candidates[name])):
            result[name] = spec
        if len(result) == limit:
            break
    return result if first in result or calculation and result else offered
