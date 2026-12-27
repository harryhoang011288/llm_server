# Answer plans

In **Settings → Answers → Answer plan**, choose **On** or **Off**. The choice applies to new answers and retries, including background replies.

- **On** is the default. Every answer gets a plan. For simple requests, the server builds the steps locally so it can start writing without an extra model call. More involved requests may need a draft review or one correction. Turn on **Edit and approve before running** to review the steps first.
- **Off** skips planning, approval, specialist roles and checkpoints. You can still use permitted tools, local checks and background replies. Earlier plans stay in chat history. Turn planning back on to resume one.

Your browser remembers this setting. On upgrade, a saved Fast preference becomes Off. Auto, Standard and Deep become On. Continuing an existing answer or reconnecting to an active run does not start a new plan.

## Checking the requested output

The last step shows what the server will check. For example, a request for three bullet points gets a count check. The server chooses the depth of review automatically. Three or more listed questions normally receive a more detailed review. Automatic preparation and verification labels stay out of the writing prompt. Approved instructions and tool guidance still reach the writer.

If you change an exact bullet count in the Answer or Check step, the approval button shows the new total. Approving applies it to writing, checking and recovery. API clients confirm the change by submitting the edited `approved_plan`. Use the same new total in both steps if you edit both. Descriptions never grant permission to use a tool.

Expand the last step for details. **Needs review** on a completed plan means the reviewer still has concerns. The report identifies missing sections, fields and parts by their position in the request. A correction that fixes one omission but drops a different part is rejected.

- For English or Vietnamese requests, specify bullet counts with digits. Ranges and minimum or maximum counts are not treated as exact totals. For named sections, list the headings after `Sections:` or `Các mục:`. The reviewer looks for headings or labels at the start of a line.
- For structured data, try `Return JSON only with keys id (string), qty (integer).` or `Chỉ trả về JSON với khóa id (chuỗi), qty (số nguyên).` Keys are case-sensitive. Use `with only the keys` to exclude other fields. The check covers up to 12 simple top-level fields. More complex descriptions get a syntax check. The server flags duplicate keys and non-JSON numbers.
- For a specific value, end with a direct instruction such as `Return JSON only with key shipped set to false.` or `Chỉ trả về JSON với khóa price có giá trị null.` The check compares a single explicit null, boolean or integer of up to 18 digits. It distinguishes `null` from `"null"` and `false` from `0`. Values inferred from the surrounding text still need human review.
- For two to twelve short, listed requirements, the reviewer prefers words unique to each part. This can still miss paraphrases or give credit for a mere mention. The checks cannot establish factual correctness.

## What runs

- Each planned action has a request-local ID. Lookups, web pages and input analysis precede calculations and conversions, which precede exports. A model call cannot use another result from the same turn as an input. The worker defers that call until the model can supply new arguments. An approved plan still limits the available tools.
- Up to three independent, validated reads from the same turn can overlap. The allowlist covers web and document searches, the built-in calculator, unit converter and clock. Writes, unknown plugins and client tools stay out of the pool. Source numbers and tool messages follow request order. Setting `parallel_tool_calls=false` retains the single-call contract.
- For a first request such as `Calculate (91 - 13) * 3` or `Đổi 3 km sang mét. Chỉ trả lời bằng chữ số.`, the server can send the exact inputs to an enabled built-in tool. The plan shows the calculation, result and check. A successful calculation or conversion can finish without a model call. Ambiguous units, exchange rates and requests for explanations still use the usual routing.
- If you supply a short code and ask for an exact copy, the server can return it directly, preserving case and punctuation. For example, `Reply with exactly the code Sky-123 and nothing else.` returns `Sky-123`.
- For a single request with a clear output format, a plan can copy a supplied value, sort or filter labels, compare counts or assemble typed JSON locally. Ties, ambiguous quantities and extra instructions can require the writer. If you request a conversion followed by an addition or subtraction in the same unit, the calculator receives the checked conversion result.
- For simple totals, grouped totals, rankings and single-row lookups, the plan can select the attachment and columns from your instructions and return checked results from the spreadsheet tool. A missing column can lead to a clarification. A preview alone cannot establish the result.
- A narrow request for a numeric setting in your documents can return the values and source numbers directly. If you specify a fallback such as `UNKNOWN`, a search with no matching evidence can return it. A web lookup for regular hours can cite hours stated in the results. Check the location and dates, especially for holidays and venues with multiple branches.
- For a self-contained request such as `Return JSON only with key ready set to false.`, the writer can answer without seeing unrelated tool definitions. Adding a lookup or using a custom assistant keeps the usual tool selection.
- Explicit web exclusions in English and Vietnamese apply to planning, tools and review. You can still request citations from documents.
- Search retries keep the step ID when the query terms match after removing common search instructions. A changed subject leaves the original lookup unresolved. Whole-document reads report covered part ranges and the next unread part. Partial reads and table previews keep dependent exports blocked. Choose **Resume plan** to continue a partial read using fresh coverage. A search whose results have expired keeps its subject when it runs again.
- A missing lookup or export can receive one focused follow-up within the existing three-round tool budget. A failed or ambiguous file write cannot be automatically replayed. Missing results stay visible even if a revised plan omits the failed step.
- Local checks cover simple arithmetic, JSON, requested headings, files, citation IDs, numeric evidence and conflicts in matching key/value lines. These are heuristics. A text correction gets one attempt without tool access. A revised draft must clear at least one finding without introducing new findings. Some drafts are held for these checks. Web chat shows them as drafts meanwhile; apps get the checked answer.
- Web chat sends `task_plan: true`, `planning_mode: "on"` and `verify_answers: true` for planned replies. With Off, it sends `task_plan: false` and `planning_mode: "off"`. Existing `plan` and `plan_tools` fields remain available. Structured `steps` include IDs and dependencies. Tool events include step IDs, elapsed milliseconds and result counts. Expand a step in chat for evidence.

## Measure quality

Open **Settings → Usage** as an admin for the live table. The table groups planned replies under On and direct replies under Off. Each column uses the latest 128 samples and resets on restart. Samples contain only numeric measurements and outcomes. An extra review still counts under On. Completion counts finished replies without outstanding checks. Corrections count accepted text repairs per attempt. Evidence flags are warnings per checked reply. First token measures the first visible draft or answer. First draft measures web drafts only. First final text measures the delivered answer on either interface. All three include queueing and exclude thinking text. The table shows medians and the 95th percentile (p95) for final text and total time. Planning time includes planner passes in the streamed request and excludes a separate interactive preview.

For a matched accuracy comparison, run this against an idle local server.

```sh
python tools/benchmark_plans.py --output plans.json
```

For comparison with earlier releases, the benchmark uses the four legacy API strategies. It sends 112 English and Vietnamese prompts per strategy (448 requests), rotating the order. Use --quick for the original eight prompts or --modes auto to evaluate just Auto. It checks fixed targets across paired tasks including exact copying, arithmetic, unit conversion, JSON types, percentage changes, corrections, filtering, missing fields and Unicode. The JSON report includes each synthetic answer, initial and final modes, escalation, review status, generated tokens, median and p95 timings. Use `--web-chat` to measure draft latency, `--json-cases` for the 18 JSON cases, or `--role-cases` for the 14 paired role cases. Duplicate JSON keys fail scoring. It uses normal inference capacity and usage counters. This small suite measures specific tasks and cannot estimate general model accuracy.

### Answer plan On scenarios

Run `python -m pytest -q tests/test_plan_scenarios.py` for deterministic checks. These use scripted model replies and search results, real local tool handlers, a temporary document index and a streaming HTTP test.

For a live run, set `ENGINE` to a llama.cpp server executable and `MODEL` to a local instruction GGUF. Run from the repository root with the test dependencies installed.

```sh
for suite in reference everyday tables documents web
do
  python -m tools.benchmark_plan_on --engine "$ENGINE" --model "$MODEL" \
    --suite "$suite" --output "$suite.json"
done
```

The 200 cases cover the 126 paired reference and role prompts, 42 everyday requests, 13 CSV and workbook tasks, 10 document lookups and 9 web scenarios. Only the web suite enables live internet search. It includes ambiguous venues and explicit requests to avoid search. All files and document collections are synthetic. To rerun a subset, add `--only filtered group` to the tables command. To bound extra answer segments, add `--continuations 1` and record that change when comparing results. Use `--seconds 1200` for a 20-minute plan budget per request. A budget stop counts as a failure.

The runner warms the local CPU engine, then calls the server's tool loop with the On policy, verification enabled and no prior feedback. It measures the whole turn including retries and continuations, excluding model startup, indexing, HTTP and UI overhead. Each row records an answer, plan events, the model call count, dispatched tool calls and tool attempts including rejected requests. One web call may contain several searches.

Score `passed: null` rows against their rubric and the recorded evidence. Check current facts against independent sources. A clarification may be correct without a completed plan. A server assessment of `done` does not guarantee accuracy. The command exits unsuccessfully on execution errors. Review quality results separately.

For repeatable timing comparisons, add `--record-web search.json` to the live web command. Use `--replay-web search.json` with a different output file for each subsequent run. This replaces the search provider response for the same case and exact queries. Planning, dispatch, citation checks and other tools still run. A new query fails the replay. Keep the capture local since it contains search queries and page excerpts. Time fresh searches separately. To compare revisions, keep the model, seed, threads, time budget and input order fixed and alternate which revision runs first over at least three pairs.

### 1,000 additional Answer Plan On scenarios

`tools.plan_challenge` exercises new requests in English, Vietnamese and mixed language. Each case supplies an independent expected value or a review rubric. The inventory rejects duplicate names and prompts after normalizing Unicode, whitespace and case, including matches to the 200 earlier prompts. Related prompts can still share a task or dataset. This is a development benchmark.

| Suite | Cases | Examples |
| --- | ---: | --- |
| math | 180 | Signed arithmetic, conversions, prices, remainders and rounding up |
| comparison | 100 | Ranking, ties, strict and inclusive bounds, rates and two totals |
| formats | 140 | Identifier fidelity, nested JSON, escaping, CSV and TSV |
| workflow | 60 | Independent reads, ordered calculations, corrections and tool restrictions |
| conversation | 200 | Decisions, summaries, translation, multi-turn state and missing context |
| tables | 180 | CSV and Excel, ordered groups, ranges, competing sources and follow-ups |
| documents | 120 | Numeric settings, stale and conflicting records, references and missing facts |
| web | 20 | Public fact checks, cited calculations, ambiguous places and explicit exclusions |

Run the offline checks and export the complete challenge without starting a model.

```sh
python -m pytest -q tests/test_plan_challenge.py
python -m tools.plan_challenge --export cases.jsonl
```

Set `ENGINE` and `MODEL` as above, then run each suite on an idle server host. The last command enables live public search. For an offline run omit that command and specify the other seven suites when scoring.

```sh
mkdir -p raw
for suite in math comparison formats workflow conversation tables documents
do
  python -m tools.plan_challenge --engine "$ENGINE" --model "$MODEL" \
    --suites "$suite" --output "raw/$suite.jsonl" --resume || exit 1
done
python -m tools.plan_challenge --engine "$ENGINE" --model "$MODEL" \
  --suites web --live-web --output raw/web.jsonl --resume
python -m tools.plan_challenge.score raw --out graded.json
```

The runner uses four CPU threads, seed 42, temperature zero, 8,192 tokens of context, 256 tokens per output segment and a 90-second request budget. It records each turn immediately. Resume checks the engine settings and input fingerprint. Use a separate directory for each model or server revision. File fixtures are base64-encoded in the export. Each document case gets a separate synthetic collection.

Review rows where `label` is null against the prompt, history, source data, tool trace and answer. Never infer success from the server's own assessment. Save judgments in a JSON object keyed by case name. Each entry needs the row's `digest`, a `label` and a brief `reason`. Run `python -m tools.plan_challenge.score raw --reviews reviews.json --out graded.json` to validate the observations and report the final counts. An altered response invalidates its judgment.

- `pass` requires the correct content, output contract and evidence, including any restrictions on tool use.
- `format` and `citation` count toward core accuracy only. The intended content must be clear and correct. A changed identifier, incorrect source claim or contradictory answer fails both measures.
- Use `wrong`, `partial`, `scope`, `unsupported` or `tool` for substantive misses. Incomplete generations and execution errors count as `truncated` and `error`.

### Results by implementation phase

One Answer Plan On run per revision used the same 1,000 requests, local Qwen2.5-0.5B-Instruct Q4_K_M, llama.cpp b13528 and the settings above. Each suite warmed the engine first. Timings cover the planned turn through the final result, including tool work. Zero model calls means the server could resolve the task or ask for missing input locally. Those turns can still use tools.

| Revision | Full / 1,000 | Core / 1,000 | Mean | p95 | Model calls | Tool calls | Zero model calls | Original full / 200 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 554 | 674 | 3.326 s | 16.018 s | 1,143 | 545 | 462 | 190 |
| 1. Restrictions and corrections | 588 | 705 | 3.087 s | 16.627 s | 1,041 | 525 | 499 | 190 |
| 2. Tool inputs and dependencies | 605 | 716 | 2.923 s | 14.544 s | 981 | 531 | 514 | 190 |
| 3. Decisions and calculations | 723 | 802 | 2.285 s | 14.181 s | 758 | 536 | 643 | 191 |
| 4. Format and sources | 853 | 884 | 1.167 s | 6.289 s | 387 | 526 | 781 | 190 |
| 5. Bounded retries | 873 | 904 | 0.834 s | 4.624 s | 345 | 526 | 797 | 190 |

The final run gained 319 full passes and lost none against the challenge baseline. Of 928 requests marked done, 70 had substantive errors, down from 219 of 837. The 17 requests that originally continued generation took 20.24 seconds together, down from 713.80 seconds. Two cases lost core credit, one for missing table evidence and one for a wrong distance calculation using a web result. A separate long-writing probe still repeated checklist items before stopping as incomplete.

The original 200 used a 1,200-second per-request budget throughout. One conversion follow-up gained full credit and one two-venue web schedule lost it. Core passes fell from 193 to 192 and mean latency rose from 1.540 to 1.588 seconds. Live results vary. The challenge informed these changes and contains related cases, so its gains should be checked on fresh prompts before estimating production impact.

### Tool-free JSON requests

With Answer plan On, the server builds plan labels locally for an explicit JSON request when it selects a standard review with verification enabled and no tools. The legacy Auto API strategy also uses this optimization. Previews, approvals and resumes keep their existing paths. Set `LLM_LOCAL_JSON_PLANS=0` before starting the server to restore the model planner.

For a direct final instruction that names the fields of one object, the local engine can constrain the answer as it writes. Give each field a simple scalar type to constrain both keys and types. With untyped or nested fields the engine uses JSON object mode. The reviewer still checks the result. It can escalate and attempt a correction if a check fails.

This applies to the same verified requests with thinking off. The writer skips inference for ambiguous instructions, such as a request for a list of records. Any explicit API `response_format` takes precedence, including `{"type":"text"}`. The planner switch above only changes how labels are produced.

Run the paired CPU comparison from the repository root. By default it compares planner labels using the same writer. Add `--writer` to compare generation with and without native constraints while keeping local labels enabled. The first run isolates every prompt from feedback. The second gives each variant its own rolling history. Both alternate the order of the variants, fix the seed on every model call and disable prompt caching.

```sh
python -m tools.compare_json_plans --engine /path/to/llama-server --model /path/to/model.gguf --output isolated.json
python -m tools.compare_json_plans --engine /path/to/llama-server --model /path/to/model.gguf --learned --output learned.json
python -m tools.compare_json_plans --engine /path/to/llama-server --model /path/to/model.gguf --writer --output writer.json
python -m pytest -q tests/test_plan_final.py tests/test_plan_goals.py tests/test_plan_workflows.py tests/test_plan_json_writer.py
```

The offline workflow tests use scripted engines and synthetic evidence for English and Vietnamese scenarios, including conflicting citations, long continuations and interrupted writes. The CPU comparison uses independent exact answer keys. Require one fewer call per eligible Standard case, lower median time to final text, no higher p95 for final text or total time and no accuracy loss in either language.

For `--writer`, require more correct answers, no loss of a previously correct answer, no extra calls on any prompt and the same latency targets. Use `--writer --learned` to include routing history. An improvement in early answers can keep later requests on Standard.

#### Local labels before writer constraints

On one AMD EPYC 7763 CPU allocation with four threads, llama.cpp b13528 and Qwen2.5-0.5B-Instruct Q4_K_M (embedded template, 4,096 context, seed 42), the 18 prompts gave these times to first final text. Each variant scored 7/9 in English and 6/9 in Vietnamese. All paired answers were identical. With only 18 prompts p95 is the slowest observation.

| History | Eligible Standard cases | Model planner median / p95 | Local labels median / p95 |
| --- | ---: | ---: | ---: |
| Isolated | 18 | 4.01 s / 4.56 s | 2.23 s / 2.91 s |
| Learned | 15 | 3.96 s / 6.33 s | 2.35 s / 4.66 s |

Every eligible case used two calls instead of three. All 18 isolated requests escalated to Deep review and the model left unresolved checks even on independently correct answers. With learning enabled, three requests started in Deep and kept all three calls. These timings exclude the gateway and queue. Repeat the comparison on your deployment model and hardware.

#### Native JSON constraints

A second paired run compared commit `0e70590` with the constrained writer on the same CPU and model configuration. Both used local labels. On the same 18 prompts, exact matches rose from 7/9 to 9/9 in English and from 6/9 to 9/9 in Vietnamese. Every constrained request passed the local review in one model call, including with routing history enabled.

| History | Earlier final median / p95 | Constrained final median / p95 | Earlier draft median / p95 | Constrained draft median / p95 |
| --- | ---: | ---: | ---: | ---: |
| Isolated | 2.03 s / 2.80 s | 0.56 s / 0.84 s | 240 ms / 347 ms | 309 ms / 477 ms |
| Learned | 2.10 s / 4.70 s | 0.51 s / 0.75 s | 280 ms / 2,303 ms | 300 ms / 435 ms |

The web draft started a little later at the median. Avoiding a second model call brought the checked answer forward. These are times to first visible text for each stage, measured without the gateway or queue. A valid schema can still contain an incorrect name, number or identifier.

## Long answers

With Answer plan On, the server automatically continues a reply that reaches the per-call output limit until the model signals that it has finished. There is no default limit on the number of continuations.

During a continuation the chat shows **Continuing the answer…**. The server sends the visible draft back to the writer, with tools and thinking disabled. If thinking used the whole first segment, the writer can start again with thinking off. When verification is enabled, it runs on the joined answer after the model finishes.

For streaming API requests, use `task_plan: true` with `planning_mode: "on"`. Omit `plan_continuations` or send `null` for automatic completion. A positive integer caps extra calls across the plan. Zero disables them. Each call respects `max_tokens` or `max_completion_tokens`. Use `plan_tokens` for a single limit across the entire plan. All calls count toward usage, time and quota limits.

Direct replies, client tool calls and engine-enforced JSON formats skip automatic continuation. The server stops if the draft no longer fits the context, the model stalls or repeats a cycle, or a budget prevents further writing. An unfinished answer keeps its `length` finish reason. You can stop generation at any time.

For short prose, a repeated passage can also stop generation when recent phrases add no new words or numbers. This check is a heuristic. Requests for long writing, deliberate repetition, translation, lists or code keep the usual continuation rules.

## Recovery and limits

With Answer plan On, you can pause a planned reply in the chat. Expand a step to see its completion criterion and actions. Pause stops generation and releases the inference slot. Use **Resume plan** on the latest reply after stopping or reopening a chat. A restart never triggers an unattended tool call.

- **Cancel step** skips a tool step that is running or waiting. It stays cancelled when the plan resumes, and steps that depend on it stay blocked. Resuming runs failed lookups and calculations again and regenerates the answer and its verification. To start over, use **Retry** on the reply.
- A tool already running may finish after a stop. File writes and unknown plugins are marked before dispatch. If interrupted they cannot be replayed by recovery. Check downloads before starting another request.
- Web chat saves recovery checkpoints automatically unless you previously turned recovery off in this browser. The server stores step labels, tool events and bounded tool results in plan-checkpoints.db beside stats.db. It keeps the latest 32 checkpoints per account. Entries expire after 24 hours and are removed on the next database access. This is independent of chat history. The checkpoint excludes raw messages and private reasoning. An input fingerprint, account and current tool permissions guard reuse. Changed files, conversation, profile or access may require a fresh plan.
- Search evidence older than five minutes refreshes on resume. The clock always refreshes. Completed exports are checked for availability. Deterministic calculator and unit results have a separate five-minute in-memory cache, scoped by account, model, task type and exact arguments. Resumed plans and repeated attempts bypass it.
- Web chat ignores old per-plan time and token limits. Per-call limits still apply. API clients can set `plan_seconds` to limit worker time after queue admission and `plan_tokens` to cap generated tokens across planning, tool rounds, writing, continuations and review. Each resume has a fresh budget. The interactive preview is separate.
- API clients can set plan_checkpoint to true on a streaming planned request. Save plan_id from the plan event. Resend the same input with its selected standard or deep mode and resume_plan containing id and action (resume or cancel). To cancel, include the step's id as step. Do not resubmit approved_plan with resume_plan.

## Feedback and evidence

With planning enabled, the server uses the last 32 outcomes for the same account, model and task category. After at least five standard reviews, fewer than 70% clean completions can trigger a trial of deeper review. After three such trials, the deeper review must perform better for that escalation to continue. Comparable lookup histories prioritize the more reliable tool, breaking ties by time. An estimate appears after three successful runs in a category and mode. These local, bounded statistics reset when the process restarts.

Expand the check step to review individual citation matches, possible contradictions, conflicting values, missing requested parts and confidence in the available evidence. Matching words, numbers and units cannot establish truth. These checks can miss paraphrases, indirect claims and complex calculations. File checks confirm ownership, presence and size and look for expected Office package entries.

## Specialist roles

With Answer plan On, web chat uses specialist roles automatically for complex requests unless you previously turned them off in this browser. Expand a plan to see which roles ran. A label marked “local” indicates a server check. For streaming API calls, opt in with `task_plan: true`, `planning_mode: "on"`, `plan_specialists: true` and `verify_answers: true`. Existing API clients default to roles off.

The roles share one model, the existing tool permissions and a single time and token allowance. Each model round acquires an inference slot. While a tool runs, another chat can use that slot. See [request scheduling](README.md#replies-at-once). The Planner separates evidence gathering from calculations. The Researcher guides existing lookup rounds when a complex research request has search tools available. The Writer follows the requested format and retains references. The Reviewer uses the existing local checks and a deeper audit when needed. Previewing a plan never runs these additional actions.

One search may cover two planned lookups. Automatic plans credit both only when the two queries distinguish the subjects and two distinct result URLs match their terms. The steps share one evidence record. When it expires, both lookups run again. Cancelling one runs the other again. This matching is heuristic. The reviewer may flag uncited derived quantities even when the inputs are cited.

For multi-part comparisons the Analyst can add one tool-free model pass of up to 144 generated tokens. It can suggest source IDs and arithmetic operations. The server filters IDs, checks that numeric operands occur in the supplied data and recomputes results with decimal arithmetic. The Writer still has to check relevance, direction and units. The server discards free-form suggestions and never streams the intermediate model text. The extra pass is skipped for approved or resumed work, missing evidence, or when fewer than 512 tokens or 12 seconds remain. These thresholds reserve room for writing and review.

For a short list of named numeric values followed by an explicit sort or minimum/maximum request, the server can use a local comparison. The check can correct a labels-only answer without another model call. Tied values, repeated labels, units, additional instructions and edited plans are excluded.

Run a paired comparison on an idle local server with the following command. It alternates the order of roles on and off, uses 14 English and Vietnamese requests and records separate scores, role events and timings.

```sh
python tools/benchmark_plans.py --role-cases --modes auto --output roles.json
```

Use `--specialists --modes auto` for the existing 112 prompts with selective roles enabled. Both suites use normal inference capacity and usage counters. No external search is involved.

## Four-domain holdout

The [separate holdout](tools/plan_holdout/README.md) exercises 250 advanced spreadsheet tasks, 250 conversations, 250 live two-fact web calculations and 250 long-form writing tasks. It uses the same On runner. Run `python -m tools.plan_holdout --export inputs.jsonl` for the prompts, histories, attachments, keys and rubrics. Keep this evaluation separate from the earlier challenge because task difficulty, tool requirements and grading differ.
