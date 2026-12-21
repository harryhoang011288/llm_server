# Tool calling benchmark

Run `python tools/benchmark_tools.py --output replay.json` for deterministic CI replay.
The scripted backend supplies the expected calls and final response, exercising
dispatch and scoring. This is a fixture check and cannot measure model accuracy.

For natural-language decisions, start an isolated instruction model with at least
4096 tokens of context. Run `python tools/benchmark_tools.py --port 8000 --output off.json`
and repeat with `--thinking --output on.json`. These requests count toward usage.
Use the same model, engine, settings and script when comparing builds.

The local loop applies server routing and builds request-specific schemas before
offering them as client functions to the model endpoint. Each language has 14
templates with ten variations. Nothing is uploaded, fetched or written by a tool.
Spreadsheet totals run the real analyzer against a two-row in-memory workbook.
The calculation score checks its output against the known sum. Other handlers
return synthetic result codes. Selection measures exact tool order. Arguments
must match the reference object, allowing an explicit default sum. Extra fields
such as unrequested ranges and filters fail even if the resulting number matches.
This strict comparison can also penalize harmless extra fields such as a template
language. Reports include the predicted calls for inspection. The final answer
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
