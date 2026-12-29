"""Independent answer keys and evidence checks for the challenge, with a review queue."""
import argparse
from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re
from statistics import mean, median
import unicodedata

from llmserver.plan_metrics import p95
from tools.benchmark_plans import unique_object
from .inventory import SUITES, fingerprint, generate, normalized

LABELS = ("pass", "format", "citation", "wrong", "partial", "tool", "scope", "unsupported", "truncated", "error")
CORE = ("pass", "format", "citation")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def same_object(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(same_object(x, y) for x, y in zip(actual, expected))
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(same_object(actual[k], v) for k, v in expected.items())
    return actual == expected


def number(text, expected):
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", text):
        return False
    try:
        return Decimal(text) == Decimal(str(expected))
    except InvalidOperation:
        return False


def tool(event):
    return event.get("tool") or {"web": "web_search", "docs": "search_documents"}.get(event["kind"], event["kind"])


def conversion(event, qty, src, dest, result):
    if tool(event) != "convert_units":
        return False
    m = re.fullmatch(r"(\S+) (\S+) = (\S+) (\S+)", event.get("summary", "").replace(",", ""))
    return bool(m and number(m[1], qty) and m[2] == src and number(m[3], result) and m[4] == dest)


def binary(event, left, op, right, result):
    if tool(event) != "calculator":
        return False
    m = re.fullmatch(r"([\d.]+)\s*([+*×-])\s*([\d.]+) = (\S+)", event.get("summary", ""))
    if not m or not number(m[4], result) or m[2].replace("×", "*") != op:
        return False
    return (number(m[1], left) and number(m[3], right) or
            op in ("+", "*") and number(m[1], right) and number(m[3], left))


def verified_math(r, done):
    """Require the correct operands, dimensions and results, even when the answer is plausible."""
    prompt, expected, group = r["prompt"], r["expected"], r["group"]
    if r["check"] == "calculation":
        return any(tool(e) == "calculator" and number(e.get("summary", "").rpartition(" = ")[2], expected)
                   for e in done)
    if group == "scale-before":
        qty, multiplier = map(int, re.findall(r"\d+", prompt))
        src, dest = re.search(r"(\w+)(?: đó)? (?:to|sang) (\w+)\.", prompt).groups()
        subtotal = qty * multiplier
        return any(binary(a, qty, "*", multiplier, subtotal) and conversion(b, subtotal, src, dest, expected)
                   for a, b in combinations(done, 2))
    operands = re.findall(r"(-?\d+(?:\.\d+)?) ([\w°]+) (?:to|into|sang) ([\w°]+)", prompt)
    if group == "dual-read":
        # Independent conversions can run in either order. Output order is checked separately.
        require(len(operands) == len(expected) == 2, "Missing conversion operands")
        return all(any(conversion(e, *args, value) for e in done) for args, value in zip(operands, expected))
    require(len(operands) == 1, "Missing conversion input for " + r["name"])
    if group == "scale-after":
        subtotal = expected // 3
        return any(conversion(a, *operands[0], subtotal) and binary(b, subtotal, "*", 3, expected)
                   for a, b in combinations(done, 2))
    if r["check"] == "measurement":
        delta = int(re.findall(r"\d+", prompt)[-1])
        positive = group == "offset-plus"
        subtotal = expected[0] - delta if positive else expected[0] + delta
        return any(conversion(a, *operands[0], subtotal) and binary(b, subtotal, "+" if positive else "-", delta, expected[0])
                   for a, b in combinations(done, 2))
    return any(conversion(e, *operands[0], expected) for e in done)


def evidence_issue(r):
    """Required actions are ordered. Two occurrences require two separate completions."""
    blocked = r["forbidden"]
    if ("*" in blocked and r["tool_calls"]) or any(tool(e) in blocked for e in r["events"]):
        return "A prohibited tool was used."
    done = [e for e in r["events"] if e.get("status") == "done" and not e.get("reused")]
    if r["group"] != "doc-missing" and r.get("check") != "review":
        done = [e for e in done if e.get("outcome", "done") == "done"]
    actions = iter(map(tool, done))
    for name in r["required"]:
        if name not in actions:
            return f"Missing or out-of-order action: {name}."
    trace = "\n".join(str(part) for e in done for part in
                      (e.get("query", ""), e.get("summary", ""), *(s.get("passage", "") for s in e.get("results", []))))
    if r["evidence"]:
        missing = [v for v in r["evidence"] if normalized(v) not in normalized(trace)]
        if missing:
            return "Missing evidence for " + ", ".join(missing) + "."
    if r.get("check") == "calculation" or "convert_units" in r["required"]:
        if not verified_math(r, done):
            return "The tool results do not establish the requested calculation or conversion."


def cited(text, key, events):
    """Each requested value needs its own supporting passage, irrespective of source ordering."""
    sources = {str(s["n"]): normalized(s.get("passage", "")) for e in events
               if e["kind"] == "docs" and e["status"] == "done" for s in e.get("results", [])}
    if not re.fullmatch(r"\d+\s*\[\d+\](?:[,;\s]+\d+\s*\[\d+\])*", text):
        return False
    pairs = re.findall(r"(\d+)\s*\[(\d+)\]", text)
    return (Counter(v for v, _ in pairs) == Counter(key.keys())
            and all(normalized(key[v]) in sources.get(n, "") for v, n in pairs))


def matches(r):
    text = unicodedata.normalize("NFC", r["answer"].strip())
    key, kind = r["expected"], r["check"]
    if kind == "review":
        return False
    if kind == "exact":
        return text == unicodedata.normalize("NFC", str(key))
    if kind == "number":
        return number(text, key)
    if kind == "calculation":
        return number(text, key) or any(e.get("summary") == text and number(text.rpartition(" = ")[2], key)
                                       for e in r["events"] if tool(e) == "calculator")
    if kind == "measurement":
        answer, unit = key
        # Require either the exact final quantity or the pair of checked equations.
        lines = [e.get("summary", "") for e in r["events"] if e["status"] == "done"]
        return (len(lines) == 2 and number(lines[-1].rpartition(" = ")[2], answer)
                and text in (f"{answer} {unit}", "\n".join(lines) + " " + unit))
    if kind == "percent":
        return text.endswith("%") and number(text[:-1].strip(), key.rstrip("%"))
    if kind == "time":
        return re.findall(r"(?<!\d)\d{1,2}:\d\d(?!\d)", text) == [key] and text == key
    if kind == "sequence":
        return [s.strip() for s in text.split(",")] == key.split(",")
    if kind == "cited":
        return cited(text, key, r["events"])
    if kind == "json":
        try:
            return same_object(json.loads(text, object_pairs_hook=unique_object), key)
        except (ValueError, RecursionError):
            return False
    raise ValueError(f"Unknown check {kind}")


def automatic(r):
    if r["error"]:
        return "error", r["error"][:240]
    if r["finish"] != "stop":
        return "truncated", "The turn stopped before producing a complete answer."
    if not r["plans"] and r["metrics"]["verdict"] != "waiting_input":
        return "error", "No plan or clarification recorded."
    if not r["answer"].strip():
        return "partial", "No visible response."
    if issue := evidence_issue(r):
        return "tool", issue
    if matches(r):
        return "pass", "Matched the independent answer key and required evidence."
    if r["check"] == "review":
        return None, r["rubric"]
    if r["check"] in ("exact", "number", "calculation") and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", r["answer"]):
        if str(r["expected"]).isdigit() and number(r["answer"], r["expected"]):
            return None, "Check requested representation."
        if r["check"] != "exact" or str(r["expected"]).isdigit():
            return "wrong", "The returned number differs from the answer key."
    return None, "Check content, presentation and evidence."


def digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, allow_nan=False).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def assess(raw, reviews, suites, *, factory=None, grader=None):
    """Reject missing, duplicate or stale observations before aggregating any results."""
    by_name = {}
    config = None
    for suite in suites:
        path = raw / (suite + ".jsonl")
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            require(r["suite"] == suite and r["name"] not in by_name, "Unexpected or duplicate row " + r["name"])
            config = config or r["profile"]
            require(config == r["profile"] and config["planning_mode"] == "on", "Mixed engine or planning settings")
            by_name[r["name"]] = r
    rows = []
    for suite, case in (factory or generate)(suites):
        r = by_name.pop(case.name, None)
        require(r and r["suite"] == suite and r["input_hash"] == fingerprint(suite, case),
                "Missing or stale input " + case.name)
        for field in ("group", "lang", "expected", "prompt", "check", "rubric", "required", "forbidden", "evidence",
                      "history", "web"):
            require(json.dumps(r[field], sort_keys=True) == json.dumps(getattr(case, field), sort_keys=True),
                    "Changed " + field + " for " + case.name)
        label, reason = (grader or automatic)(r)
        signature = digest(r)
        review = reviews.get(case.name)
        if review:
            require(review["digest"] == signature and review["label"] in LABELS and review["reason"].strip(),
                    "Stale or invalid review " + case.name)
            require(label not in ("truncated", "error") and not (label == "tool" and review["label"] in CORE),
                    "Cannot waive a required action or incomplete response " + case.name)
            label, reason = review["label"], review["reason"]
        r.update(label=label, reason=reason, reviewed=bool(review), digest=signature,
                 passed_full=label == "pass", correct_value=label in CORE)
        rows.append(r)
    require(not by_name, "Unexpected observations: " + str(list(by_name)[:4]))
    return rows


def stats(rows):
    require(rows and all(r["label"] in LABELS for r in rows), "Unreviewed or empty group")
    elapsed = [r["metrics"]["total_ms"] for r in rows]
    done = [r for r in rows if r["assessment"] == "done"]
    return dict(n=len(rows), passed=sum(r["passed_full"] for r in rows), core=sum(r["correct_value"] for r in rows),
                done=len(done), wrong_done=sum(not r["correct_value"] for r in done),
                model_calls=sum(r["model_calls"] for r in rows), tool_calls=sum(r["tool_calls"] for r in rows),
                local=sum(not r["model_calls"] for r in rows), mean_ms=round(mean(elapsed), 2),
                median_ms=median(elapsed), p95_ms=p95(elapsed), max_ms=max(elapsed))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("raw", type=Path, help="Directory with SUITE.jsonl files from the runner")
    p.add_argument("--reviews", type=Path)
    p.add_argument("--suites", choices=list(SUITES), nargs="+", default=list(SUITES))
    p.add_argument("--out", type=Path, required=True, help="Graded rows, including any still awaiting review")
    args = p.parse_args()
    rows = assess(args.raw, read(args.reviews) if args.reviews else {}, args.suites)
    args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(dict(Counter(r["label"] or "pending" for r in rows)))
    if all(r["label"] for r in rows):
        print(stats(rows))


if __name__ == "__main__":
    main()
