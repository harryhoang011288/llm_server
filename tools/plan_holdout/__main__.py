"""Export four new holdout suites or run them with the same Answer Plan On runner as the earlier challenge."""
from tools.plan_challenge.__main__ import main
from .inventory import SUITES, generate


if __name__ == "__main__":
    main(suites=SUITES, factory=generate, description=__doc__)
