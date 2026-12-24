"""Resolve narrow Excel follow-ups from the preceding user request, never from a model answer."""
import re

from . import office_cells, office_excel, office_excel_router
from .backends import text_only
from .office_excel_language import fold
from .office_intent import action_text, mask_literals, request_parts
from .planning import request_text

_METRICS = {
    "average": "mean", "mean": "mean", "trung binh": "mean", "binh quan": "mean",
    "median": "median", "trung vi": "median", "total": "sum", "sum": "sum", "tong": "sum",
    "minimum": "min", "min": "min", "nho nhat": "min", "maximum": "max", "max": "max", "lon nhat": "max",
}
_SCALAR = {*_METRICS.values(), "distinct", "count"}
_HIGHLIGHT = re.compile(
    r"(?:highlight|shade) (?:those|these|the same) (rows|cells)(?: (?:in )?yellow)?|"
    r"(?:to(?: nen)?(?: mau)? vang|to sang|lam noi bat|highlight) (?:cac |nhung )?(dong|hang|o) (?:do|nay|vua roi)")
_EXPORT = re.compile(
    r"(?:save|export) (?:that|this|those|these|the previous) results?(?: (?:to|as|into) (?:a |an )?(?:new )?"
    r"(?:excel|\.?xlsx)(?: file| workbook)?)?|"
    r"(?:xuat|luu) ket qua (?:do|nay|vua roi)(?: (?:ra|sang|thanh|vao) (?:mot )?"
    r"(?:file |tep )?(?:excel|\.?xlsx)(?: moi)?)?")
_REFERENCE = re.compile(
    r"\b(?:(?:those|these|the same) (?:cells|rows)|(?:that|this|those|these|the previous) results?|"
    r"(?:dong|hang|o|ket qua) (?:do|nay|vua roi))\b")
_INACTIVE = re.compile(
    r"[.;?!](?:\s|$)|\b(?:example|sample|template|once|already|previously|did|wait|ignore|skip|stop|"
    r"cancel|never ?mind|forget|vi du|minh hoa|da tinh|huy|bo qua|dung lai|thoi|khoan|"
    r"and (?:tell|show|read|write|also)|va (?:cho|lam|viet|doc|hien thi))\b")
_READ = re.compile(
    r"(?:please |vui long |hay )?(?:(?:read|show|display)(?: me)? (?:the )?(?:values in |cells |range )?|"
    r"(?:doc|xem|cho (?:minh|toi) xem|hien thi) (?:gia tri (?:trong )?)?(?:cac o |vung )?)"
    r"([a-z]{1,3}[1-9]\d{0,6}:[a-z]{1,3}[1-9]\d{0,6})")


def _words(text):
    return " ".join(fold(text).split()).rstrip(" .!?")


def metric(text):
    """A metric alone needs follow-up context before it can select any tool."""
    if len(text) > 80:
        return
    m = re.fullmatch(r"(?:what about|how about|and) (?:the )?(.+)|(?:con )?(.+) thi sao", _words(text))
    if m:
        return _METRICS.get(m[1] or m[2])


def _previous(message, source):
    """Only accept a single complete calculation or explicit range lookup."""
    filename = source["name"]
    if message.get("files"):
        attachments = message["files"]
        if (len(attachments) != 1 or not isinstance(attachments[0], dict)
                or attachments[0].get("name") != filename
                or attachments[0].get("id", source.get("id")) != source.get("id")):
            return
    body = str(text_only([message])[0].get("content") or "").rsplit("\nCurrent conversation:\n", 1)[-1]
    if "<file " in body or "</file>" in body:
        if (body.count("<file ") != 1 or body.count("</file>") != 1
                or not body.startswith(f'<file name="{filename}">')):
            return
    text = request_text([message])
    if (not text or len(text) > 1800 or not action_text(text.casefold())
            or re.search(r"\.(?:xlsx?|csv|tsv)\b", text, re.I) or office_excel.ambiguous_number(text)):
        return
    history, command = request_parts(text)
    if history or not command or _INACTIVE.search(_words(mask_literals(command))):
        return
    if office_excel_router.read_only(command):
        return
    if plan := office_excel.parse(command):
        if plan[0] != "data_analyze" or plan[2]:
            return
        q = plan[1]["analysis"]
        if q["kind"] not in _SCALAR | {"range", "scenario"} or q.keys() & {"filters", "group_by"}:
            return
        if not set(q.get("statistics", ())) <= _SCALAR:
            return
        sheet = plan[1]["sheet"]
    else:
        sheet, rest = office_cells.sheet_reference(command, filename, False)
        lookup = _READ.fullmatch(_words(rest.strip(" ,")))
        if not lookup:
            return
        q = dict(kind="read", range=lookup[1].upper())
    # Raw lookups share the default 100-row by 30-column analysis bounds.
    from office_tools._excel_analysis import validate_analysis
    validate_analysis(dict(q, kind="range", statistics=["count"]) if q["kind"] == "read" else q)
    return sheet or "", q


def _highlight(sheet, area, rows):
    from office_tools.workbook import address
    _, (_, top, _, bottom) = address(area)
    if rows and bottom - top >= 50:
        return False
    targets = [dict(row=i) for i in range(top, bottom + 1)] if rows else [dict(range=area)]
    changes = [dict(kind="style", fill_color="FFFF00", **target) for target in targets]
    return "excel_batch", dict(sheet=sheet, changes=changes), ()


def resolve(messages, files):
    """Return a bound intent, False for a follow-up needing clarification, or None for unrelated requests."""
    if not messages or messages[-1].get("role") != "user":
        return
    current = request_text(messages)
    if len(current) > 1800:
        return
    text = _words(current)
    stat = metric(text)
    if not stat and not _REFERENCE.search(text):
        return
    command = re.sub(r"^(?:(?:now|then|please|gio|bay gio|vui long|hay),? ){1,3}", "", text)
    command = re.sub(r" (?:please|nhe|nha)$", "", command)
    highlight = _HIGHLIGHT.fullmatch(command)
    export = _EXPORT.fullmatch(command)
    if not (stat or highlight or export):
        if not any(m.get("role") == "user" for m in messages[:-1]):
            return
        # A standalone selection can end with "save those rows". It has its own source and target.
        if re.match(r"(?:(?:do not|don['’]t|dung|khong) )?"
                    r"(?:(?:highlight|shade|save|export) (?:that|this|those|these|the previous|the same)|"
                    r"(?:to (?:vang|nen|sang)|lam noi bat|(?:xuat|luu) ket qua))\b", command):
            return False
        return
    if (len(files) != 1 or not files[0]["name"].casefold().endswith(".xlsx")
            or re.search(r"</?file\b", str(messages[-1].get("content")), re.I) or messages[-1].get("files")):
        return False
    previous = next((m for m in reversed(messages[:-1]) if m.get("role") != "assistant"), None)
    if not previous or previous.get("role") != "user":
        return False
    try:
        prior = _previous(previous, files[0])
        if not prior:
            return False
        sheet, q = prior
        if highlight and q["kind"] in ("read", "range"):
            rows = (highlight[1] or highlight[2]) in ("rows", "dong", "hang")
            return _highlight(sheet, q["range"], rows)
        if export and q["kind"] != "read":
            return "data_filter", dict(sheet=sheet, query=dict(kind="result", analysis=q)), ()
        if stat and q["kind"] != "scenario":
            analysis = (dict(q, kind="range", statistics=[stat]) if "range" in q else dict(q, kind=stat))
            return "data_analyze", dict(sheet=sheet, analysis=analysis), ()
    except ValueError:
        # A malformed or out-of-bounds antecedent can never authorize a new edit.
        pass
    return False
