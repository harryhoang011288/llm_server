---
description: Run every check (style, scripts, both installer builds, tests) before calling work done
argument-hint: [--fast | --all] [-- pytest args]
---
Run `python tools/check.py $ARGUMENTS` (no arguments: everything except browser tests, about 1.5 minutes with tests side by side;
`--fast`: no slow or browser tests, about a minute; `--all`: browser tests too).

- Work is done only when it ends with ALL CHECKS PASSED. Skipped steps (shellcheck or bash not
  installed, browser tests without Chromium) are fine; say which were skipped.
- For a failure, fix the cause (see /test for test failures), re-run that step's command alone,
  then run the whole check once more.
- The builds rewrite dist/install.ps1 and dist/install.sh on purpose; never edit those by hand.
