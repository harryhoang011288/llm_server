# Four-domain Answer Plan On evaluation

This is a separate evaluation of the server using the real llama.cpp backend and the server's first-turn On policy. Generate or check the inputs before testing a build. The inventory rejects normalized final prompts repeated within this set or from the older 200 and 1,000 cases, including changes only to numbers or punctuation. Related cases share topics or task families. The term *unseen* refers to these earlier benchmarks and development runs. Model pretraining exposure cannot be tested here.

## Run from the repository root

Use the project dependencies, including the spreadsheet reader, and a compatible llama-server and GGUF. Set ENGINE and MODEL to those two paths. The web suite sends public search queries to the configured provider. It deliberately uses checkable facts with stable answers. No archived response or test oracle is supplied to the engine.

```bash
python -m pytest -q tests/test_plan_holdout.py tests/test_holdout_*.py
python -m tools.plan_holdout --export inputs.jsonl
mkdir -p raw
for suite in dialog sheets web writing; do
  python -m tools.plan_holdout --engine "$ENGINE" --model "$MODEL" \
    --threads 4 --seed 42 --seconds 90 --suites "$suite" --live-web \
    --output "raw/$suite.jsonl" --resume || break
done
python -m tools.plan_holdout.score raw --out provisional.json
python -m tools.plan_holdout.score raw --reviews reviews.json --out graded.json
```

The runner regenerates cases from the same source, hashes each request with its key, history and attachments and checks prior observations when resuming. Workbook timestamps and author metadata are ignored in the fingerprint. Run a single process per output file. Each suite warms a fresh engine. Timing covers planning through verification, including live tool execution, retries and continuations. Model calls count backend stream invocations, excluding warm-up. Tool calls count dispatches, including failed jobs. A search may involve multiple HTTP requests. A local plan can legitimately avoid inference. A skipped required lookup is a failure.

## Frozen grading policy

Review the visible answer and evidence independently of the planner's verdict. No normal finish means a truncation or error. Never excuse missing required actions. Keep all cases in the denominator.

* **Dialogue** checks the last request in the supplied context. Match the exact text after Unicode normalization, a decimal value, or typed JSON as requested. JSON object key order and numeric spelling are immaterial. Repeated keys, extra fields, booleans substituted for numbers and extra commentary fail strict matching.
* **Spreadsheets** require a successful live table analysis. Inspect matching answers against the trace for the correct file, sheet, filters and scope. Related tool failures and scope mistakes are distinct from final arithmetic mistakes. Ordinary equivalent decimal spellings are accepted.
* **Web** requires live evidence for both operands and their subjects, correct arithmetic, the requested citation and final-line layout, and a subsequent calculator call where requested. Check dates, units and entity identity. Never give substance credit for an unsupported guess. Search availability and end-to-end success are separate measures.
* **Writing** requires the requested language, purpose, audience and genre, meaningful treatment of each subtask, a coherent ending, faithful use of both quantities, no invented outside facts, and the stated length and headings. Hypotheses, suggestions and fictional scenes are allowed in their assigned roles. Count whitespace-delimited words containing letters or digits, headings included. Ignore Markdown on heading lines and compare case-insensitively. Under half the minimum length or at least 40% repeated eight-word spans is a substantive failure. Review all remaining candidates against the brief. A coherent, fully developed piece missing only the word band, numeral style or headings can receive presentation-only credit. A checklist alone cannot earn a writing pass.

After a run, use the provisional file to resolve every null label. Record decisions keyed by case name in a JSON object, with fields `digest` copied from that provisional row, `label` and a concrete `reason`. Digests bind decisions to the exact run. Recheck ambiguous cases and preserve the final review file. A new run needs its own reviews.

`pass` meets the entire contract. `format` and `citation` also count toward the secondary substance score only if the underlying content and required actions are established. Other grades are `wrong`, `partial`, `tool`, `scope`, `unsupported`, `truncated` and `error`. Report strict passes first. Give call counts, median and nearest-rank p95 including failures. Inspect completed assessments that are substantively wrong. This challenge measures a specific deployment and workload. It has no matched Off arm.
