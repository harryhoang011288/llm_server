---
description: Run every check (style, scripts, both installer builds, tests) before calling work done
argument-hint: [--fast | --all] [-- pytest args]
---
Run `python tools/check.py $ARGUMENTS` from the repository root. The default skips browser tests.
Use `--fast` to skip slow and browser tests, `--all` to include browser tests or
`--serial` to run without parallel test workers. Pass pytest filters after `--`.

- Work is done only when it ends with ALL CHECKS PASSED. Skipped steps (Node page checks, shellcheck or bash not
  installed, browser tests without Chromium) are fine; say which were skipped.
- For a failure, fix the cause (see /test for test failures), re-run that step's command alone,
  then run the whole check once more.
- The builds rewrite dist/install.ps1 and dist/install.sh on purpose; never edit those by hand.
