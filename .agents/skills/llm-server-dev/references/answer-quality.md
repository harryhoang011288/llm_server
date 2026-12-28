# Diagnose a wrong or unsupported answer

Reproduce the smallest failing turn with synthetic data. Record the API,
language, prior turns, model, context size, sampling, plan mode, enabled
tools, grants and expected result. Include one nearby request that should
still work and one ambiguous request that should trigger clarification.

## Find the first incorrect step

| Symptom | Trace in `llmserver/` | Focused tests in `tests/` |
|---|---|---|
| Lost correction or stale context | Inspect the selected notes and turns in `chat_context.py` and `conversations.py`. Check whether the corrected value reached the model. | `test_generation_policy.py`, `test_app_runs.py`, `test_ui.py -k memory` |
| Tool skipped, repeated or used unnecessarily | Compare allowed tools, `tool_routing.shortlist`, `tool_loop.Reply.choose_tools`, actual arguments, handler result and `tool_recovery.py`. Distinguish app calls returned to the caller from tools the server executes. | `test_tool_routing.py`, `test_tool_recovery.py`, `test_chat_tools.py` |
| Weak web results | Follow `websearch.plan_queries`, `web_ranking.py`, `web_answers.enough` and the backup setting. Check dated queries, top pages, snippets and the source numbers the model received. | `test_web_index.py`, `test_plan_web.py` |
| Missing document or wrong citation | Check collection access, indexing, `knowledge.py`, `grounding.select_evidence` and `lookups.SearchDocuments`. Match each claim with its numbered passage, including after truncation. | `test_search_models_kb.py`, `test_grounding.py`, `test_passages.py` |
| Wrong file, sheet, total or edit | Trace `office_route.py`, `office_scope.py`, `office_inputs.py` and `office_verify.py`. Reopen the saved copy and verify both changed and untouched cells. | `test_excel_followup.py`, `test_number_styles.py`, `test_office_bilingual_files.py` |
| Excess steps, bad JSON or unsupported final claim | Inspect `planning.choose_mode`, `plan_requirements.py`, `plan_evidence.py` and `verification.AnswerCheck`. Check the visible answer and terminal events. | `test_adaptive_plans.py`, `test_plan_final.py`, `test_verification.py` |

For Office arithmetic use `office_tools/_tables.py`'s `data_rows()` to omit
existing totals. Use `_numbers.py` and `_dates.py` for locale rules. Pair
English and Vietnamese examples, including accents, mixed language and
ambiguous separators. See [Office MCP](../../../../OFFICE_MCP.md) and
[Answer Plans](../../../../ANSWER_PLANS.md) for the expected behavior.

## Replay without a model

From the repository root, create a fresh report directory such as
`dev/quality/`. Choose the relevant runs below, keeping distinct filenames
for the original and candidate builds. No running gateway is needed.

```sh
python tools/benchmark_tools.py --output dev/quality/tools.json
python tools/benchmark_workflows.py --seed 42 --output dev/quality/workflows.json
python tools/benchmark_grounding.py --output dev/quality/grounding.json
```

- Tool replay scripts the choices. Inspect `selected`, `arguments`, `abstain`
  and recovery separately. Some handlers return fixed result codes.
- Spreadsheet replay uses generated attachments and real handlers.
  Compare `executed`, `answer_ok`, `by_task` and `by_language`.
- Grounding replays 250 searches against a temporary knowledge base. Inspect
  `hit`, `first` and `mapped` by group. A missing case succeeds with no results.
  Add `--baseline dev/quality/grounding.json` to a second run with a new output path.

## Check model decisions

Use an idle, isolated instruction model on loopback. Substitute its port
for `8765`. These requests count toward usage. Adding `--port 8765` to the
replays above enables model decisions for tools and spreadsheets, and
answer scoring plus a small tool-selection probe for grounding. Compare
`correct`, `supported`, `invalid` and `echoed` only on model runs.

```sh
python tools/quality.py --port 8765 --profile balanced --output dev/quality/profile.json
python tools/benchmark_plans.py --port 8765 --quick --output dev/quality/plans.json
python tools/benchmark_memory.py --port 8765 --output dev/quality/memory.json
```

- `quality.py` compares the selected profile with the same model's defaults.
- `benchmark_plans.py` compares plan modes on matched English and Vietnamese cases.
- `benchmark_memory.py` needs Playwright, Chromium and at least 4096 context tokens.
  Check whether updated facts were stored, reached the prompt and were answered correctly.

For Office MCP tool selection, `tools/benchmark_mcp.py` launches its own engine
with `--engine /path/llama-server --model /path/model.gguf`. Develop on
`--split tune` and reserve `--split held` for final scoring. It checks only
the arguments for web and OCR calls.

For web changes, start with the fake sites in `tests/test_web_index.py`.
Only use `tools/benchmark_search.py visit` or `ask` for live network work.
Use a disposable index folder. Both can contact external sites and change
index state, and model runs write `config.json` there. Separate retrieval
hits from answer correctness and record the date and provider.

Compare per-case failures even when a benchmark exits successfully. Report
counts by language and task, retries, latency, remaining misses and whether
the evidence came from replay or real inference. Keep a regression test for
the original failure and preserve the same scoring rules across runs.
