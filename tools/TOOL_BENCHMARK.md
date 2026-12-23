# Tool calling benchmark

For multi-file XLSX analysis, clarification, bilingual follow-ups and verified
exports, see the [spreadsheet workflow benchmark](WORKFLOW_BENCHMARK.md).

From the repository root, run `python tools/benchmark_tools.py --output tools-replay.json` for deterministic CI replay.
The scripted backend supplies the expected calls and final response, exercising
dispatch and scoring. A full scripted run should report `success: [280, 280]` and zero errors. This is a fixture check and cannot measure model accuracy.

For natural-language decisions, start an isolated instruction model with at least
4096 tokens of context. Run `python tools/benchmark_tools.py --port 8000 --output off.json`
and repeat with `--thinking --output on.json`. These requests count toward usage.
Use the same model, engine, settings and script when comparing builds.

For the 40 standard calculator and template prompts plus 16 targeted cases, run
`python tools/benchmark_tools.py --arguments-only --port 8000 --output arguments.json`.
The additional cases cover workbook language overrides, large operands,
parentheses, decimals and Unicode operators. Omit the port for scripted replay.
Use the same scorer for both runs. Older reports rejected explicit language
choices and harmless spaces in expressions.

The local loop applies server routing and builds request-specific schemas before
offering them as client functions to the model endpoint. Each language has 14
templates with ten variations. No external data is fetched and no workbook
is published or saved to the user's account.
Spreadsheet totals run the real analyzer against a two-row in-memory workbook.
The calculation score checks its output against the known sum. The calculator
executes the supplied expression and checks the result (`calculator_output`).
Templates are generated in memory and reopened to check the requested kind and
label language (`excel_template_output`). Other handlers return synthetic codes.
Selection measures exact tool order. Argument matching ignores padding around
arithmetic operators and accepts × and ÷ for multiplication and division. A
different expression with the same value still fails. Template cases expect
labels in the prompt language. Missing language defaults to English, as in the
generator. An explicit default sum is accepted. Extra fields such as unrequested
ranges, formats and filters fail even if the resulting number matches.
Reports include the predicted calls for inspection. The final answer
must exactly echo the last result code. Recovery starts with a failed call in
history. Multi-step cases require inspection before a total. No-tool cases need
a nonempty response without a call. Scores are [passes, evaluated cases].
Inspect errors and individual misses before drawing conclusions. This measures
instruction following on a small synthetic catalog and simple sums. It does not
measure general spreadsheet accuracy. Transport errors fail the run. Live scores are descriptive.

CI splits each live suite into five disjoint groups with `--shard 0` through
`--shard 4`. Sum numerators and denominators across all five reports. Each
group contains 56 prompts and both languages. An explicit invalid_tool_call
response is a failed prediction. Other HTTP errors fail the benchmark.
Reports include short examples of synthetic misses.

`answer` is strict exact output. `result_present` counts a standalone numeric
code anywhere in the response only after the expected sequence, arguments and
handler dispatch. It allows extra words and cannot detect a contradictory claim.

Each of the 20 recovery prompts is also tested with an injected invalid operation
inside the running server loop. The initial invalid call is scripted and excluded
from scoring. The model receives the actual validation feedback. `corrected_call`
requires the exact expected sequence and fields on retry. `corrected_result`
also requires successful dispatch and the numeric result in the response.
These additional probes leave the original history-based recovery score intact.
