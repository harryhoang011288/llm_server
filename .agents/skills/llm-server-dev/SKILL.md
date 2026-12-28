---
name: llm-server-dev
description: Develop, diagnose, review and verify changes in this llm_server checkout, the self-hosted llama.cpp gateway. Use for its web chat, OpenAI and Ollama APIs, streaming, inference speed and queues, accounts, tools, search, knowledge base, answer plans, Office MCP, installers and releases. Use also to propose improvements or select regression tests for a change.
---

# LLM Server development

Work from the checkout containing `llm_server.py`, `llmserver/` and `tools/check.py`.
Run commands from its root using the project's Python environment. Keep explanations short
and lead with the recommendation or result.

## Establish the task

1. Check `git status --short --branch` and the relevant diff. Preserve existing work.
   Read the applicable rules in [CLAUDE.md](../../../CLAUDE.md). Search the current
   source and tests to confirm the behavior. Use `python tools/code_map.py <words>`
   to find files by purpose, for example `python tools/code_map.py tests/ queue`.
2. For a question or review, trace the behavior and give findings with file locations.
   For a new feature or open-ended improvement, describe the problem, offer practical
   options with trade-offs, recommend one and **wait for approval before editing**.
   Once the user approves a proposal, carry it through verification without asking again.
   Follow any explicit instruction to proceed directly. Return for a decision if the
   scope changes materially.
3. Define a concrete success condition. For bugs, capture the smallest failing example.
   For performance or quality, record the starting result and hold the workload fixed.

## Choose a guide

Read only the guides relevant to the task. Paths start at the repository root. Look for
unqualified server modules in `llmserver/` and test files in `tests/`.

| Task | Guide |
|---|---|
| Follow an API request, stream, tool call or saved turn | [Architecture](references/architecture.md) |
| Change settings, features, model tools or the web client | [Development](references/development.md) |
| Diagnose slow first tokens, memory pressure or concurrent requests | [Performance](references/performance.md) |
| Investigate wrong answers, missing citations, plans or spreadsheet errors | [Answer quality](references/answer-quality.md) |
| Change permissions, private data, external requests or SQL access | [Security](references/security.md) |
| Reproduce failures, choose tests or verify a patch | [Testing](references/testing.md) |
| Build installers, verify upgrades or prepare a release | [Release](references/release.md) |

## Implement and verify

- Follow one request from the caller through the shared implementation and back.
  Check adjacent clients, permission checks, persisted state and error paths. Keep the
  patch focused and add a regression test that distinguishes the old and new behavior.
- Use synthetic data and an isolated test directory. Keep real logins, keys, chats,
  documents and databases out of reports and commits. Use fakes for local tests.
  Reserve live benchmarks and installation changes for authorized targets.
- Update the relevant user and technical documentation. For a new module, add a
  purpose sentence and update the area map in `CLAUDE.md` if its patterns miss the file.
- Preview affected tests with [select_tests.py](scripts/select_tests.py). Review any
  unmatched files and add checks for behavior that crosses areas. Finish with
  [project_check.py](scripts/project_check.py), which runs the repository's usual
  `tools/check.py` after checking this skill. Include `--all` for browser work. In Linux
  containers where PID 1 leaves exited children behind, see [the container option](references/testing.md#linux-containers).

```sh
python .agents/skills/llm-server-dev/scripts/select_tests.py
python .agents/skills/llm-server-dev/scripts/project_check.py
```

Review the final diff. Report what changed, the observable result, checks run, failures,
skips and remaining uncertainty. Distinguish fake-engine, browser, hardware and installed
system results. Keep generated installers in ignored `dist/`. Publish only when requested.
