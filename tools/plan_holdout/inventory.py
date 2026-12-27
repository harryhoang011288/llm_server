"""Validate the holdout against both earlier suites before sending any requests."""
from importlib import import_module
import re

from tools.benchmark_plan_on import SUITES as ORIGINAL
from tools.plan_challenge.inventory import generate as challenge, normalized

SUITES = ("dialog", "sheets", "web", "writing")


def shape(text):
    """Also catch exact copies with changed numbers, punctuation, whitespace or letter case."""
    return " ".join(re.findall(r"[^\W\d_]+|#", re.sub(r"\d+(?:[.,]\d+)*", "#", normalized(text))))


def prior():
    for factory in ORIGINAL.values():
        yield from factory()
    for _, case in challenge():
        yield case


def generate(suites=SUITES):
    old = list(prior())
    names = {c.name for c in old}
    prompts = {normalized(c.prompt) for c in old}
    used = {shape(c.prompt) for c in old}
    for suite in suites:
        if suite not in SUITES:
            raise ValueError(f"Unknown suite {suite}")
        cases = list(import_module("." + suite, __package__).cases())
        if len(cases) != 250:
            raise ValueError(f"{suite} must supply 250 cases")
        for c in cases:
            if c.name in names or not re.fullmatch("[a-z0-9-]{1,56}", c.name):
                raise ValueError(f"Invalid or repeated name {c.name}")
            if not c.prompt.strip() or normalized(c.prompt) in prompts or shape(c.prompt) in used:
                raise ValueError(f"Repeated prompt or number-only variation at {c.name}")
            if not c.rubric or c.expected is None or c.check not in {"exact", "number", "json", "web", "writing"}:
                raise ValueError(f"Incomplete grading contract for {c.name}")
            if (suite == "web") != c.web or (suite == "sheets") != bool(c.files):
                raise ValueError(f"Unexpected tool configuration at {c.name}")
            names.add(c.name)
            prompts.add(normalized(c.prompt))
            used.add(shape(c.prompt))
            yield suite, c
