"""Check the long-form briefs and the independent measurement and review rules."""
from collections import Counter
import re

from tools.plan_holdout.score import automatic, writing_diagnostics
from tools.plan_holdout.writing import cases, LENGTHS


def test_commissions():
    items = list(cases())
    assert Counter(c.lang for c in items) == {"en": 150, "vi": 100}
    assert len({c.group for c in items}) == 15
    assert Counter(c.expected["min_words"] for c in items) == {low: 50 for low, _ in LENGTHS}
    assert all(count == 5 for count in Counter(c.name.split("-")[1] for c in items).values())
    for c in items:
        t = c.expected
        assert len(set(t["anchors"])) == 2 and all(k in c.prompt for k in t["headings"])
        assert sorted(re.findall(r"\d+", c.prompt)) == sorted(t["anchors"] + [str(t["min_words"]), str(t["max_words"])])
        assert not c.tools and not c.history and not c.web and c.forbidden == ("*",)


def test_writing_findings_do_not_substitute_for_a_review():
    r = dict(vars(next(cases())), events=[], tool_calls=0, error=None, finish="stop", plans=[["write"]])
    r["answer"] = "### Options\nNorthpier 1380 71\nReview\nRecommendation"
    d = writing_diagnostics(r)
    assert d["words"] == 6 and d["missing"] == ["380"] and not d["headings_ok"]
    assert automatic(r)[0] == "partial"
    r["answer"] = "### Options\nNorthpier 380 71\n**Recommendation**\nReview\n" + " ".join(map(str, range(244)))
    d = writing_diagnostics(r)
    assert d["words"] == 250 and not d["missing"] and d["headings_ok"] and d["length_ok"]
    assert automatic(r)[0] is None
    r["answer"] = "nội dung " * 150
    assert automatic(r)[0] == "partial"
    r["finish"] = "length"
    assert automatic(r)[0] == "truncated"
