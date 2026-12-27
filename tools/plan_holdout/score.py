"""Score logs independently, keeping evidence failures separate from presentation errors."""
import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re
import unicodedata

from tools.benchmark_plans import unique_object
from tools.plan_challenge import score
from .inventory import SUITES, generate


def _reject(s):
    raise ValueError(s)


def _typed(value):
    return json.loads(value, object_pairs_hook=unique_object, parse_float=Decimal, parse_int=Decimal,
                      parse_constant=_reject)


def matches(row):
    if row["check"] == "json":
        try:
            return score.same_object(_typed(row["answer"]), _typed(json.dumps(row["expected"], allow_nan=False)))
        except (ValueError, RecursionError, ArithmeticError):
            return False
    return score.matches(row)


def writing_diagnostics(row):
    """Count whitespace-delimited words with letters or digits, including headings in both languages."""
    answer = unicodedata.normalize("NFC", row["answer"])
    target = row["expected"]
    words = sum(bool(re.search(r"\w", part)) for part in answer.split())
    missing = [n for n in target["anchors"] if not re.search(rf"(?<!\d){n}(?!\d)", answer)]
    lines = iter(line.strip(" #*_:\t").casefold() for line in answer.splitlines())
    ordered = all(h.casefold() in lines for h in target["headings"])
    tokens = re.findall(r"\w+", answer.casefold())
    phrases = [tuple(tokens[i:i+8]) for i in range(len(tokens)-7)]
    repeated = round(1 - len(set(phrases)) / len(phrases), 4) if phrases else 0
    return dict(words=words, length_ok=target["min_words"] <= words <= target["max_words"],
                missing=missing, headings_ok=ordered, repeated=repeated)


def automatic(row):
    if row["error"]:
        return "error", row["error"][:240]
    if row["finish"] != "stop":
        return "truncated", "Generation stopped before a normal finish."
    if not row["plans"] and row["metrics"]["verdict"] != "waiting_input":
        return "error", "No plan or clarification."
    if not row["answer"].strip():
        return "partial", "Empty answer."
    if row["check"] == "web":
        from .web_score import grade
        return grade(row)
    if issue := score.evidence_issue(row):
        return "tool", issue
    if row["check"] == "writing":
        d = writing_diagnostics(row)
        if d["words"] < row["expected"]["min_words"] / 2:
            return "partial", "Under half of the minimum length."
        if d["repeated"] >= .4:
            return "partial", "At least 40% of eight-word spans repeat."
        return None, "Read for factual fidelity, audience, purpose, development and constraints."
    if matches(row):
        if row["suite"] == "sheets":
            return None, "Check that the tool trace used the right data and established the matching answer."
        return "pass", "Matches the independent key and tool rules."
    if row["check"] == "number" and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", row["answer"]):
        return "wrong", "The returned number differs from the answer key."
    return None, "Check for a presentation-only miss or an incorrect answer."


def assess(raw, reviews, suites=SUITES):
    rows = score.assess(raw, reviews, suites, factory=generate, grader=automatic)
    score.require(not set(reviews).difference(r["name"] for r in rows), "Review outside the selected suites")
    for r in rows:
        if r["check"] == "writing":
            d = r["writing"] = writing_diagnostics(r)
            score.require(not r["passed_full"] or (d["length_ok"] and not d["missing"] and d["headings_ok"]
                                                  and d["repeated"] < .4), "Writing constraints failed " + r["name"])
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("raw", type=Path)
    p.add_argument("--reviews", type=Path)
    p.add_argument("--suites", nargs="+", choices=SUITES, default=SUITES)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    rows = assess(args.raw, score.read(args.reviews) if args.reviews else {}, args.suites)
    args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(dict(Counter(r["label"] or "pending" for r in rows)))
    if all(r["label"] for r in rows):
        print(score.stats(rows))


if __name__ == "__main__":
    main()
