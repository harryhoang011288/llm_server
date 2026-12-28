"""Independent cases for the Answer Plan On challenge."""
from dataclasses import dataclass

from tools.benchmark_plan_on import Case


@dataclass(frozen=True)
class Scenario(Case):
    """The answer contract is independent of the planner's own verdict."""

    check: str = "exact"
    required: tuple = ()
    forbidden: tuple = ()
    evidence: tuple = ()
