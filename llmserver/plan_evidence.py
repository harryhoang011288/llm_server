"""Conservative local evidence checks. Lexical overlap alone never proves a fact."""
from decimal import Decimal, InvalidOperation
import os
import re
from zipfile import ZipFile, BadZipFile

from . import state as shared
from .plan_facts import single_word, stated_value
from .plan_requirements import requirements


def missing_input(question, ctx, messages):
    """Ask only for a clearly required, absent input. Never inspect attachment instructions."""
    if len(question) > 1500 or not question:
        return None
    text = question.casefold()
    if re.match(r"(?:how |example|explain |cách |hướng dẫn |ví dụ)", text):
        return None
    vi = re.search(r"[đăâêôơưạ-ỹ]", text)
    attached = bool(ctx.files or any("<file " in str(m.get("content")) or isinstance(m.get("content"), list)
                                     for m in messages if m.get("role") == "user"))
    if (not attached and re.fullmatch(r"(?:please )?(?:convert|đổi|chuyển)\s+[-+]?\d+(?:[.,]\d+)?(?:\s+(?:to|into|sang)\s+[\w°]+)?[?.]?", text)):
        return "Bạn muốn đổi từ đơn vị nào sang đơn vị nào?" if vi else "Which units should I convert from and to?"
    if not attached and re.search(
            r"\b(?:the attached (?:file|report|spreadsheet|document|pdf)|my uploaded (?:file|report)|"
            r"(?:tệp|bảng tính|tài liệu|file|báo cáo) (?:đã tải lên|đính kèm))\b", text):
        return "Bạn có thể đính kèm tệp cần dùng không?" if vi else "Could you attach the file you want me to use?"
    if not attached and re.fullmatch(r"(?:please )?(?:compare|so sánh)(?: these| the two| hai lựa chọn)[.?!]?", text):
        if all(m["role"] == "system" for m in messages[:-1]):
            return "Bạn muốn so sánh những gì?" if vi else "Which two things should I compare?"


def valid_output(ctx, meta):
    if not meta.get("name") or not meta.get("url"):
        return False
    if not shared.FILES or getattr(ctx, "_user_id", None) is None:
        return True  # Embedders may supply a separate file store.
    row = shared.FILES.get(ctx._user_id, meta.get("id"))
    if (not row or row.get("kind") != "made" or row["name"] != meta["name"]
            or meta["url"] != "/api/files/" + row["id"]):
        return False
    try:
        if not row["size"] or row["size"] != os.path.getsize(row["path"]):
            return False
        part = {"pptx": "ppt/presentation.xml", "docx": "word/document.xml",
                "xlsx": "xl/workbook.xml"}.get(row["name"].rsplit(".", 1)[-1].lower())
        if part:
            with ZipFile(row["path"]) as archive:
                return {"[Content_Types].xml", part}.issubset(archive.namelist())
        return True
    except (OSError, BadZipFile):
        return False


_CONVERSION = re.compile(
    r"(?:(?:please|hãy)\s+)?(?:convert|đổi|chuyển|quy đổi)\s+(-?\d+(?:[.,]\d+)?)\s*([\w°]+)"
    r"\s+(?:to|into|sang|thành)\s+([\w°]+)"
    r"(?:[.,?!]\s+((?:reply|respond) only with (?:the )?(?:digits|number)|"
    r"(?:return|give|output) only (?:the )?(?:digits|number)|"
    r"chỉ (?:trả lời|trả về|ghi)(?: kết quả)? bằng (?:chữ )?số))?[?.!]?", re.I)

# Only bind common, unambiguous pairs. Preserve the spelling the tool will echo.
_UNIT_GROUPS = (
    "km m cm mm metres metre meters meter miles mile mi ft feet foot inches inch yards yard yd mét".split(),
    "kg g mg lb lbs oz kilograms kilogram grams gram pounds pound".split(),
    "l L ml mL liter liters litre litres lít".split(),
    "h min s hours hour minutes minute seconds second giờ phút giây".split(),
    "°C °F K celsius fahrenheit kelvin".split(),
)
_QUANTITY = re.compile(r"(-?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?) ([\w°]+)")


def _measurement(question):
    if len(question) <= 180:
        return _CONVERSION.fullmatch(question.strip())


def conversion_args(question):
    """Copy a single fully specified quantity without interpreting thousands separators."""
    direct = _measurement(question)
    if not direct or not any(direct[2] in units and direct[3] in units for units in _UNIT_GROUPS):
        return None
    if not re.fullmatch(r"-?[0-9]{1,9}(?:\.[0-9]{1,6})?", direct[1]) or re.fullmatch(
            r"-?[1-9][0-9]{0,2}\.[0-9]{3}", direct[1]):
        return None
    return dict(value=float(direct[1]), from_unit=direct[2], to_unit=direct[3])


def converted_answer(question, result):
    """The built-in reports 'quantity unit = quantity unit'. Strip grouping only for number-only answers."""
    direct = _measurement(question)
    left, _, right = result.partition(" = ")
    source, value = _QUANTITY.fullmatch(left), _QUANTITY.fullmatch(right)
    if (not direct or not source or not value or source[2] != direct[2] or value[2] != direct[3]
            or Decimal(source[1].replace(",", "")) != Decimal(direct[1].replace(",", "."))):
        return None
    return value[1].replace(",", "") if direct[4] else right


def valid_measurement(question, args, result):
    direct = _measurement(question)
    if not direct:
        return True
    try:
        return (Decimal(direct[1].replace(",", ".")) == Decimal(str(args.get("value"))) and
                direct[2].casefold() == str(args.get("from_unit")).casefold() and
                direct[3].casefold() == str(args.get("to_unit")).casefold() and
                result.casefold().endswith(" " + direct[3].casefold()))
    except InvalidOperation:
        return False


def words(text):
    return set(re.findall(r"[^\W\d_]{3,}", text.casefold())) - {
        "the", "this", "that", "was", "are", "and", "from", "with", "for", "has", "had", "which",
        "các", "của", "cho", "trong", "những", "này", "với", "một", "được", "có", "hay",
    }


def coverage(prompt, answer):
    """Prefer terms that distinguish the parts over a repeated topic in every question."""
    rows = requirements(prompt).parts if isinstance(prompt, str) else prompt.parts
    if not rows:
        return []
    visible = words(answer)
    result = []
    ignore = {"explain", "include", "give", "list", "compare", "what", "describe",
              "nêu", "liệt", "giải", "thích", "trình", "bày"}
    topics = [words(row) - ignore for row in rows]
    for i, terms in enumerate(topics):
        if terms:
            distinct = terms.difference(*topics[:i], *topics[i+1:])
            result.append({"part": i + 1, "matched": bool(visible & (distinct or terms))})
    return result


def numeric(text):
    return set(re.findall(r"(?<![\w.])[-+]?\d+(?:[.,]\d+)*%?(?!\w)", text))


def _claim_context(evidence, terms, figures):
    """An unrelated sentence may negate something else. Keep all ambiguous mentions together."""
    if not figures or len(terms) < 2 or re.search(
            r"\b(?:correction|instead|actually|wrong|disputed|contradict|incorrect|false|not true|not so|đính chính|sai|không đúng)\b",
            evidence, re.I):
        return evidence
    matches = [s for s in re.split(r"(?<=[.!?])\s+|\n+", evidence)
               if terms & words(s) or figures & numeric(s)]
    if len(matches) == 1 and terms <= words(matches[0]) and figures <= numeric(matches[0]):
        return matches[0]
    return evidence


def claims(text, sources, question=""):
    """Check each cited statement separately, including conflicting key/value pairs."""
    if not sources:
        return []
    rows = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+|;\s+", text[:12000]):
        ids = sorted({int(i) for i in re.findall(r"\[(\d{1,6})\]", sentence)})
        body = re.sub(r"\[\d+\]", "", sentence).strip(" *#")
        if len(rows) == 48:
            break
        if not body:
            continue
        terms, figures = words(body), numeric(body)
        if not ids:
            if (figures and len(terms) >= 2) or (len(terms) >= 4 and re.search(
                    r"\b(?:is|are|was|were|has|reported|includes|là|gồm|đạt|tăng|giảm)\b", body, re.I)):
                rows.append({"claim": body[:180], "sources": [], "status": "uncited"})
            continue
        evidence = " ".join(sources.get(n, "") for n in ids)
        # Matching the subject alone (for example the name of a city)
        # cannot support an answer value absent from the cited passages.
        value = question and (single_word(body) or stated_value(question, body))
        if set(ids) - sources.keys():
            status = "unknown citation"
        elif not evidence.strip():
            status = "unavailable"
        elif figures - numeric(evidence):
            status = "number missing"
        elif value and not re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", evidence, re.I):
            status = "weak match"
        elif len(terms) >= 3 and not (terms & words(evidence)):
            status = "weak match"
        elif len(terms) >= 2 and (terms & words(evidence)) and (
                bool(re.search(r"\b(?:not|never|không)\b", body, re.I)) !=
                bool(re.search(r"\b(?:not|never|không)\b", _claim_context(evidence, terms, figures), re.I))):
            status = "possible contradiction"
        else:
            status = "matched" if terms & words(evidence) or figures else "unassessed"
        rows.append({"claim": body[:180], "sources": ids[:12], "status": status})
    return rows


def evidence_report(check, text):
    calc = check.web_calculation
    if calc and text.strip() == calc.answer:
        rows = [{"claim": value, "sources": [n], "status": "matched" if check.sources.get(n) else "unavailable"}
                for value, n in ((calc.left, calc.first), (calc.right, calc.second))]
    elif check.projection is not None and text.strip() == check.projection and check.sources:
        # All returned passages were consumed by the document resolver. A
        # bare field can contain numbers that look like citation syntax.
        rows = [{"claim": text[:180], "sources": list(check.sources), "status": "matched"}]
    else:
        rows = claims(text, check.sources, check.fact)
    parts = coverage(check.requirements, text)
    problems = {r["status"] for r in rows} - {"matched", "unassessed"}
    notes = []
    for row in parts:
        if not row["matched"]:
            notes.append(f"Requested part {row['part']} may be missing.")
    for problem in sorted(problems - {"unknown citation", "number missing", "unavailable"}):
        notes.append("Evidence flag for a claim (" + problem + ").")
    if "number missing" in problems:
        notes.append("A number was not found in the cited passages. Check the source or calculation.")
    conflicts = []
    for values in check.conflicts():
        paired = all(re.search(r"(?<!\d)" + re.escape(v) + r"(?!\d)\s*(?:\*\*)?\s*\[" + str(n) + r"\]",
                               text) or any(r["sources"] == [n] and v in numeric(r["claim"]) for r in rows)
                     for n, v in values.items())
        conflicts.append({"values": values, "attributed": paired})
        if not paired:
            notes.append("Sources disagree. Report each conflicting value with its own citation.")
    level = ("limited" if problems or any(not c["attributed"] for c in conflicts)
             else "mixed" if conflicts else "matched" if rows and all(r["status"] == "matched" for r in rows)
             else "unassessed")
    return dict(claims=rows, parts=parts, conflicts=conflicts[:8], confidence=level), notes
