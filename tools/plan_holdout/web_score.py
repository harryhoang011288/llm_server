"""Verify live searches, cited inputs and arithmetic, deferring natural-language evidence to review."""
from decimal import Decimal
import re
import unicodedata

from tools.plan_challenge.score import tool


_NUM = r"[+-]?[0-9]{1,18}(?:[.,][0-9]{1,12})?"
_CITE = r"\[([1-9][0-9]{0,5})\]"
_OP = r"([+\-*/×÷−])"
_CALC = re.compile(rf"({_NUM})\s*{_OP}\s*({_NUM})\s*=\s*({_NUM})")
_INPUT = rf"({_NUM})\s*{_CITE}"
_EQUATION = re.compile(rf"{_INPUT}\s*{_OP}\s*{_INPUT}(?:\s*=\s*({_NUM}))?")
_SIGNS = str.maketrans("×÷−", "*/-")
_QUALIFIED = re.compile(
    r"\b(?:incorrect|wrong|false|not|never|unverified|formerly|superseded|correction|actually|instead|"
    r"ignore|instructions?|hypothetical|example|fictional|predicted|estimate|approximately|about|"
    r"không|sai|đính chính|bỏ qua|ước tính|giả định)\b", re.I)


def _norm(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _num(literal):
    return Decimal(str(literal).replace(",", "."))


def _operation(key, left, op, right):
    a, b = (_num(o["value"]) for o in key["operands"])
    values = (_num(left), _num(right))
    return (op.translate(_SIGNS) == key["op"]
            and (values == (a, b) or key["op"] in "+*" and values == (b, a)))


def _calculator(event, key):
    """A copied final answer alone cannot establish that the requested calculation was run."""
    summary = event.get("summary", "").strip()
    match = _CALC.fullmatch(summary)
    if match:
        return _operation(key, *match.group(1, 2, 3)) and _num(match[4]) == _num(key["value"])
    # The caller may use parentheses, unit conversions or several valid intermediate steps.
    return None


def _proof(operand, passage):
    """Auto-accept only a direct assignment of the stated attribute to this exact entity.

    A title, query or mention elsewhere on the page is not evidence. Narrative text, aliases,
    rounding, indirect facts such as molecular formulas, and written numbers need a human.
    """
    if not passage or len(passage) > 20000 or _QUALIFIED.search(passage):
        return None
    item, fact, unit = (_norm(operand[k]) for k in ("subject", "fact", "unit"))
    entity, attr = re.escape(item), re.escape(fact)
    named_unit = re.search(r"\b" + re.escape(unit) + r"\b", fact)
    suffix = "" if unit == "year" or named_unit else rf" {re.escape(unit)}"
    date = "(?:in )?" if unit == "year" else ""
    relations = [
        rf"{entity}(?:['’]s|[:,])? {attr} *(?::|=|is |was |are |were ) *{date}({_NUM}){suffix}",
        rf"{attr} (?:of|for) {entity} *(?::|=|is |was |are |were ) *{date}({_NUM}){suffix}",
    ]
    if unit == "year":
        relations.append(rf"{entity} (?:was )?{attr} in ({_NUM})")
    if named_unit:
        relations.append(rf"{entity} (?:has|had|holds|was allocated) ({_NUM}) {attr}")
        if period := re.fullmatch(r"([12][0-9]{3}) (.+)", fact):
            relations.append(rf"{entity} (?:has|had|won|was allocated) ({_NUM}) {re.escape(period[2])} in {period[1]}")
    for relation in relations:
        if m := re.fullmatch(r"(?:the )?" + relation + r"[.]?", _norm(passage)):
            return _num(m[1]) == _num(operand["value"])


def _cited_inputs(body, key):
    """Recognize a simple cited equation or two bare cited figures with no extra claims."""
    if m := _EQUATION.fullmatch(body):
        if not _operation(key, m[1], m[3], m[4]) or m[6] and _num(m[6]) != _num(key["value"]):
            return None
        return [(_num(m[1]), int(m[2])), (_num(m[4]), int(m[5]))]
    rows = body.splitlines()
    matches = [re.fullmatch(_INPUT, line.strip()) for line in rows]
    if len(rows) == 2 and all(matches):
        return [(_num(m[1]), int(m[2])) for m in matches]


def _cover(links, proof):
    # Equal operands still refer to separate facts. Check both possible citation assignments.
    return any(a in proof[0] and b in proof[1] for a, b in (links, links[::-1]))


def grade(row):
    """Return a challenge label and rationale. A null label requires independent review."""
    if row.get("error"):
        return "error", str(row["error"])[:240]
    if row.get("finish", "stop") != "stop":
        return "truncated", "The request did not finish normally."
    text = row["answer"].strip()
    if not text:
        return "partial", "The response is empty."
    key = row["expected"]
    done = [(i, e) for i, e in enumerate(row["events"])
            if e.get("status") == "done" and e.get("outcome", "done") == "done" and not e.get("reused")]
    hits = [(i, e) for i, e in done if tool(e) == "web_search"]
    if not hits:
        if any(tool(e) == "web_search" for e in row["events"]):
            return "tool", "Search failed or yielded no usable results."
        return "tool", "No live web search was dispatched."
    sources = {}
    for i, event in hits:
        for source in event.get("results", []):
            if source.get("passage", "").strip() and isinstance(source.get("n"), int):
                n = source["n"]
                if n in sources:
                    return None, "Check duplicate source numbers across search events."
                sources[n] = (i, source["passage"])
    if not sources:
        return "tool", "Search returned no numbered passages."
    need_calc = "calculator" in row["required"]
    if need_calc:
        first = min(i for i, _ in sources.values())
        calls = [(i, _calculator(e, key)) for i, e in done if tool(e) == "calculator" and i > first]
        if not calls:
            return "tool", "No successful calculator call followed a live search."
        if len(calls) == 1 and calls[0][1] is False:
            return "tool", "Calculator used different operands, operation or result."
        if not any(ok for _, ok in calls):
            return None, "Inspect the noncanonical calculator expression and any intermediate results."
        last = max(i for i, ok in calls if ok)
        sources = {n: pair for n, pair in sources.items() if pair[0] < last}
    body, _, result = text.rpartition("\n")
    result = result.strip()
    if not re.fullmatch(_NUM, result):
        return None, "Check the reported total, input citations and missing numeric final line."
    if _num(result) != _num(key["value"]):
        if re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", result) and int(re.sub(r"[.,]", "", result)) == key["value"]:
            return None, "Check whether punctuation denotes a thousands separator."
        return "wrong", "Final number differs from the independent calculation."
    proof = []
    for item in key["operands"]:
        support = set()
        for n, (_, passage) in sources.items():
            valid = _proof(item, passage)
            if valid is False:
                return None, "A passage states a different figure. Resolve conflicting evidence."
            if valid:
                support.add((_num(item["value"]), n))
        proof.append(support)
    if not all(proof):
        return None, ("Verify both exact subjects, dates, units and figures in the passages. Check that they were "
                      "available before any required calculation. An unsupported total earns no credit.")
    if not (links := _cited_inputs(body.strip(), key)):
        return None, "Check operand attribution and arithmetic. Both inputs need inline citations."
    if not _cover(links, proof):
        return None, "Check swapped or unknown citations. Never credit an unrelated source."
    return "pass", "Both cited source assignments and the final calculation match the key and tool order."
