# Reproduce and verify a change

Run from the repository root in an activated Python 3.10+ virtual environment.
CI uses Python 3.12. For a fresh environment install the pinned dependencies with
`python -m pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt`.
The two skill helpers use the standard library. Running the server tests needs the project packages.

## Check skill discovery

Use `$llm-server-dev` in Codex or `/llm-server-dev` in Claude Code. Both tools can select
the skill automatically when a request matches its description. The [Claude Code entry](../../../../.claude/skills/llm-server-dev/SKILL.md)
points to the [shared instructions](../SKILL.md). Keep both entries' frontmatter in sync.
Check the project skill in Claude Code with `/skills` or validate its files locally with
`claude plugin validate .claude/skills` on Claude Code 2.1.233 or newer.

## Select focused tests

```sh
python .agents/skills/llm-server-dev/scripts/select_tests.py
python .agents/skills/llm-server-dev/scripts/select_tests.py llmserver/web_ranking.py static/app-websearch.js
python .agents/skills/llm-server-dev/scripts/select_tests.py --run tests/test_docs.py tests/test_imports.py
```

With no paths, the first command previews tests for local changes relative to HEAD plus
untracked, non-ignored files. For a committed patch, pass the affected repository-relative
paths explicitly. The helper combines matching rows of the [area map](../../../../CLAUDE.md#where-things-are),
same-name tests and additional checks for shared behavior. It never selects live benchmarks.
Use `--run` to execute the selected pytest files. An empty selection runs nothing.

Review unmapped files and check for other clients of the same code. Narrow a large selection
with `python -m pytest -q tests/test_tools.py -k ollama` or an exact `file.py::test_name`.
Use `python tools/code_map.py tests/ queue` to find related tests by subject. When changing
the skill itself, run the first command under **Verify the result** below.

## Reproduce safely

- Prefer [make_server](../../../../tests/conftest.py) for API regressions. Each instance
  gets a fresh temporary directory and free port. Use `s = make_server("--model", "echo")`
  for the gateway or `FAKE_ENGINE` and `s.engine_requests()` to inspect backend requests.
  Compare `s.chat()` and `s.stream()`. Check terminal events, errors and usage as well as text.
- For manual reproduction, choose an unused loopback port and a fresh directory under
  ignored `dev/`. Use a shell without inherited `LLM_*` overrides. Substitute the same new
  directory for every occurrence of `dev/repro`. Accounts live beside the config. Logs
  and the knowledge base have separate defaults. Stop this instance after the check.

```sh
python -c "from pathlib import Path; Path('dev/repro').mkdir(parents=True)"
python llm_server.py serve --host 127.0.0.1 --port 8765 --model echo --mcp-worker-port 0 --config dev/repro/config.json --log-dir dev/repro/logs --kb-dir dev/repro/knowledge --models-dir dev/repro/models
```

Check `GET /health` and a synthetic `POST /v1/chat/completions` before investigating the
specific failure. Use [performance](performance.md) or [answer quality](answer-quality.md)
for experiments that require real inference.

## Verify the result

```sh
python .agents/skills/llm-server-dev/scripts/project_check.py --skill-only
python .agents/skills/llm-server-dev/scripts/project_check.py
```

The first checks skill metadata, links and test selection without building or starting
services. The second includes those checks and forwards arguments and exit status to
[tools/check.py](../../../../tools/check.py). The default builds both installers, runs style
and script checks and runs non-browser tests. Use the following options as needed.

| Option | Coverage |
|---|---|
| `--fast` | Skip slow and browser tests during iteration |
| `--all` | Include browser tests. Install Chromium with `python -m playwright install chromium` or point `PLAYWRIGHT_CHROMIUM` to a compatible local executable |
| `--no-tests` | Style, scripts and builds only |
| `--serial` | Avoid parallel workers when diagnosing timing or resource issues |
| `-- -k ollama` | Forward a filter to pytest |

### Linux containers

If `test_supervisor_cleans_up_engines_of_a_crashed_server` fails, check the engine PID
with `ps -o pid,ppid,stat,comm -p <pid>`. A live engine needs investigation. A process
in state `Z` has exited. If PID 1 leaves these children behind, run the helper with
`--subreaper` first. This Linux option collects orphaned children of the test run.
It leaves the server, test assertions and system configuration unchanged.

```sh
python .agents/skills/llm-server-dev/scripts/project_check.py --subreaper
```

### Report coverage

Reproduce failures in isolation, then repeat the relevant complete check. Report the
command, result, test counts and any skipped tools or platforms. Reserve a full project
pass for an unfiltered default or `--all` run ending in `ALL CHECKS PASSED`. Check the
summary for skips even on success. Use the [release guide](release.md) for installed systems.
