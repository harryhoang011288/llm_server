---
description: Run the test suite (all, or a subset) and fix failures
argument-hint: [pytest args, e.g. -m "not browser" or tests/test_auth.py]
---
Run the tests: `python -m pytest $ARGUMENTS` (no arguments = everything, about 2.5 minutes).

- If browser tests are skipped because Chromium is missing, say so and suggest
  `python -m playwright install chromium`; don't count that as a failure.
- For each failure, find out whether the code or the test is wrong (the fakes in tests/fakes/
  only imitate the real llama.cpp / Hugging Face / search / tailscale). Fix it, re-run just that
  test, then re-run the whole suite once at the end.
- If you changed anything under windows/, linux/, static/, llmserver/ or llm_server.py, finish with /build-installer.
- Report: passed/failed/skipped counts and what you changed, briefly.
