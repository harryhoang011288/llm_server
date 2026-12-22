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

The benchmark sends eight English and Vietnamese prompts in each mode, rotating the order. It checks answers against fixed targets for exact copying, arithmetic, JSON types and percentage change. The JSON report includes each synthetic answer, selected mode, review status, and median timings. It uses normal inference capacity and usage counters. This small suite measures specific tasks and cannot estimate general model accuracy.
