# Answer plans

Select Auto, Fast, Standard or Deep in chat. Auto routes short requests directly, uses Standard for tasks such as strict JSON and arithmetic, and chooses Deep for more complex work. With verification enabled, an Auto request routed to Standard can move to Deep when a held draft has unresolved evidence or format issues. Explicit Fast skips planning. Deep checks a draft before displaying it.

## What runs

- Each planned action has a request-local ID. Lookups and input analysis precede calculations, which precede exports. A model call cannot use another result from the same turn as an input. The worker defers that call until the model can supply new arguments. An approved plan still limits the available tools.
- Up to three independent, validated reads from the same turn can overlap. The allowlist covers web and document searches, the built-in calculator, unit converter and clock. Writes, unknown plugins and client tools stay out of the pool. Source numbers and tool messages follow request order. Setting `parallel_tool_calls=false` retains the single-call contract.
- A missing lookup or export can receive one focused follow-up within the existing three-round tool budget. A failed or ambiguous file write cannot be automatically replayed. Missing results stay visible even if a revised plan omits the failed step.
- Local checks cover simple arithmetic, JSON, requested headings, files, citation IDs, numeric evidence and conflicts in matching key/value lines. These are heuristics. A text correction gets one attempt without tool access. A revised draft must clear at least one finding without introducing new findings. Some drafts are buffered for these checks.
- Stream requests use `task_plan: true`, `planning_mode` and `verify_answers: true`. Existing `plan` and `plan_tools` fields remain available. Structured `steps` include IDs and dependencies. Tool events include step IDs, elapsed milliseconds and result counts. Expand a step in chat for evidence.

## Measure quality

Open **Settings → Usage** as an admin for the live table. The admin monitor holds up to 128 samples per requested mode in memory and resets on restart. It retains only numeric measurements and outcomes in these samples. An Auto escalation counts under Auto. Completion counts finished replies without outstanding checks. Corrections count accepted text repairs per attempt. Evidence flags are warnings per checked reply. The median first-token time includes queueing and any draft buffering. Planning time includes planner passes in the streamed request and excludes a separate interactive preview.

For a matched accuracy comparison, run this against an idle local server.

```sh
python tools/benchmark_plans.py --output plans.json
```

The benchmark sends 112 English and Vietnamese prompts in each mode (448 requests), rotating the order. Use --quick for the original eight prompts or --modes auto to evaluate just Auto. It checks fixed targets across paired tasks including exact copying, arithmetic, unit conversion, JSON types, percentage changes, corrections, filtering, missing fields and Unicode. The JSON report includes each synthetic answer, selected mode, review status, and median timings. It uses normal inference capacity and usage counters. This small suite measures specific tasks and cannot estimate general model accuracy.

## Recovery and limits

Open **Settings → Answer planning → Recovery and limits**. Standard, Deep and planned Auto replies can be paused. Expand a step to see its completion criterion and actions. Pause stops generation and releases the inference slot. Use **Resume plan** on the latest reply after stopping or reopening a chat. Recovery is deliberate, so a restart never triggers an unattended tool call.

- Editing a step changes its instructions and invalidates dependent work. Retrying a read refreshes its result. Cancelling a prerequisite leaves dependent steps blocked. The answer and its verification are regenerated on resume.
- A tool already running may finish after a stop. File writes and unknown plugins are marked before dispatch. If interrupted they cannot be replayed by recovery. Check downloads before starting another request.
- The web chat enables recovery by default. Disable it before sending to omit the extra checkpoint. The server stores step labels, tool events and bounded tool results in plan-checkpoints.db beside stats.db. It keeps the latest 32 checkpoints per account. Entries expire after 24 hours and are removed on the next database access. This is independent of chat history. The checkpoint excludes raw messages and private reasoning. An input fingerprint, account and current tool permissions guard reuse. Changed files, conversation, profile or access may require a fresh plan.
- Search evidence older than five minutes refreshes on resume. The clock always refreshes. Completed exports are checked for availability. Deterministic calculator and unit results have a separate five-minute in-memory cache, scoped by account, model, task type and exact arguments. Explicit retries bypass it.
- Seconds bound worker time after queue admission. Tokens cap generated tokens shared across planning, tool rounds and review. Each resume has a fresh budget. The interactive preview is separate. Existing per-call token limits still apply. Leave the fields empty for normal operation.
- API clients can set plan_checkpoint to true on a streaming planned request. Save plan_id from the plan event. Resend the same input with its selected standard or deep mode and resume_plan containing id and action (resume, edit, retry or cancel). Include step for a step action and label for edit. Do not resubmit approved_plan with resume_plan.

## Feedback and evidence

Auto uses the last 32 outcomes for the same account, model and task category. After at least five Standard observations, fewer than 70% clean completions can trigger a trial of Deep. Once three Deep results exist, Deep must outperform Standard for that escalation to continue. Explicit modes stay fixed. Comparable lookup histories prioritize the more reliable tool, breaking ties by time. An estimate appears after three successful runs in a category and mode. These local, bounded statistics reset when the process restarts.

Expand the check step to review individual citation matches, possible contradictions, conflicting values, missing requested parts and confidence in the available evidence. Matching words, numbers and units cannot establish truth. These checks can miss paraphrases, indirect claims and complex calculations. File checks confirm ownership, presence and size and look for expected Office package entries.

## Specialist roles

**Settings → Answer planning → Use specialist roles for complex requests** is on by default in chat. The choice is saved in this browser. Expand a plan to see which roles ran. A label marked “local” indicates a server check. Fast mode stays direct. For streaming API calls, opt in with `task_plan: true`, `planning_mode: "auto"`, `plan_specialists: true` and `verify_answers: true`. Existing API clients default to roles off.

The roles share one model, the existing tool permissions and a single time and token allowance. Each model round acquires an inference slot. While a tool runs, another chat can use that slot. See [request scheduling](README.md#replies-at-once). The Planner separates evidence gathering from calculations. The Researcher guides existing lookup rounds when a complex research request has search tools available. The Writer follows the requested format and retains references. The Reviewer uses the existing local checks and Deep audit. Previewing a plan never runs these additional actions.

One search may cover two planned lookups. Automatic plans credit both only when the two queries distinguish the subjects and two distinct result URLs match their terms. The steps share one evidence record. A retry, edit or expiration refreshes the pair. This matching is heuristic. The reviewer may flag uncited derived quantities even when the inputs are cited.

For multi-part comparisons the Analyst can add one tool-free model pass of up to 144 generated tokens. It can suggest source IDs and arithmetic operations. The server filters IDs, checks that numeric operands occur in the supplied data and recomputes results with decimal arithmetic. The Writer still has to check relevance, direction and units. The server discards free-form suggestions and never streams the intermediate model text. The extra pass is skipped for approved or resumed work, missing evidence, or when fewer than 512 tokens or 12 seconds remain. These thresholds reserve room for writing and review.

For a short list of named numeric values followed by an explicit sort or minimum/maximum request, Auto can select Standard for a local comparison. The check can correct a labels-only answer without another model call. Tied values, repeated labels, units, additional instructions and edited plans are excluded.

Run a paired comparison on an idle local server with the following command. It alternates the order of roles on and off, uses 14 English and Vietnamese requests and records separate scores, role events and timings.

```sh
python tools/benchmark_plans.py --role-cases --modes auto --output roles.json
```

Use `--specialists --modes auto` for the existing 112 prompts with selective roles enabled. Both suites use normal inference capacity and usage counters. No external search is involved.
