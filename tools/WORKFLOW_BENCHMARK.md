# Spreadsheet workflow benchmark

Run from the repository root with the server dependencies installed.

```sh
python tools/benchmark_workflows.py --output workflows-replay.json
python tools/benchmark_workflows.py --port 8000 --seed 42 --output live.json
```

Without a port the probe supplies reference calls and text. The replay checks
the fixture, validation, real tool dispatch and scoring. Expect 72 successful cases, including six verified exports, and zero errors. Its answer score cannot
measure a model. A live run sends requests to the local chat endpoint and counts
toward usage. It uses temperature 0, thinking off and up to 512 generated tokens
per round. Use an instruction model and keep the model, seed, engine and script
fixed for comparisons. Change the seed for new values and identifiers.

The client runs this checkout's server tool loop. The endpoint receives the
shortlisted schemas, the question, a file manifest and subsequent tool results.
Two generated XLSX workbooks stay in memory. The catalog is restricted to the
bundled analyzer, workbook inspector, table transformer, calculator and unit
converter. The context captures exports in memory and never saves them to an
account. There are no web calls or user documents. Reports include prompts,
reference and predicted calls, tool status events and model responses.

## Cases

There are 72 prompts. Each of 12 tasks runs in English, Vietnamese and mixed
English/Vietnamese on two datasets. The two attachments have similar names,
different numbers and two worksheets each. The order of attachments reverses
between datasets. The model sees column names but no data rows in the manifest.

| Task | What must happen |
|---|---|
| select_file | Use the specified current workbook and sheet despite an older file. |
| filter | Sum only the East rows. |
| group | Aggregate by region and return two totals in the requested order. |
| top | Return exactly the two IDs with highest Net, in descending order. |
| range | Include the header and only the first three records. |
| two_files | Obtain both workbook totals in the requested order. |
| discover_sheet | Inspect the workbook to learn the hidden sheet name, then sum Net on it. |
| follow_up | Carry forward file and sheet, replacing the column from a previous turn. |
| export | Filter, sort numerically, project columns and create a new XLSX. |
| ask_file | Ask which workbook to use. |
| ask_sheet | Ask which sheet to use. |
| ask_column | Ask whether the sales amount means Net or Gross. |

## Interpreting the report

Scores are pairs of passes and evaluated cases. The JSON includes per-language
and per-task breakdowns. Strict success requires every applicable check.

- `selected` requires the exact ordered tool names, including no calls on ambiguous
  requests. `arguments` also checks the proposed fields against the reference.
  Normalization allows an explicit default sum, default descending order and an
  ID-only projection for top queries, the default XLSX format and spacing around
  filter operators. Extra actions or unsupported arguments still fail.
- `executed` checks the number of completed tool events and the absence of tool
  errors. Zero events are expected for clarification. This check alone cannot
  show that the correct operation ran.
- `answer_ok` checks the independently computed answer as text, ignoring spaces
  around list separators. Clarification uses a heuristic requiring a question
  mark and both alternative names. The scripted system instruction explicitly
  requests this behavior. A natural but differently formatted reply can fail.
- `export_ok` requires exactly one XLSX with one worksheet and all expected
  header and data values in order. The scorer reopens the generated workbook.
  Unexpected saved files also block success on other tasks.

Scores measure strict completion on this suite. A valid alternate sequence,
a successful retry or a correct answer with extra explanation can miss the
reference. Repeated task variants are related observations. Review individual
misses before generalizing. HTTP errors count separately and make the command
exit unsuccessfully. Model misses are descriptive in live mode.
