"""Test the holdout inventory and strict structured answer grading without inference."""
from collections import Counter

from tools.plan_holdout.inventory import generate, prior, shape
from tools.plan_holdout.score import matches


def test_disjoint_holdout():
    assert len(list(prior())) == 1200
    cases = list(generate())
    assert Counter(s for s, _ in cases) == {"dialog": 250, "sheets": 250, "web": 250, "writing": 250}
    assert shape("The 130.4 SAMPLE!") == shape("the 8 sample")
    assert all(c.name not in c.prompt for _, c in cases)


def test_semantic_json():
    row = dict(expected=[1, {"amount": 4.2}], check="json")
    assert matches(dict(row, answer='[1.0, {"amount": 4.20}]'))
    for invalid in ('[true, {"amount": 4.20}]', '[1, {"amount": 4, "amount": 4.2}]', '[1, {"amount": NaN}]',
                    '[1, {"amount": "4.2"}]', '[1, {"amount": 4.2000000000000001}]', '[1, {"amount": 4.2}] ok'):
        assert not matches(dict(row, answer=invalid))
