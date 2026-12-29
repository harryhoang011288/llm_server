# Trace a request through llm_server

Start with the exact route, caller (page, session or app key), model, stream flag and enabled tools.
Use `python tools/code_map.py tests/ stream` from the repo root to find related tests. All search terms must match.
Bare Python filenames below live in `llmserver/`. See [CLAUDE.md](../../../../CLAUDE.md#where-things-are) for the full area map and [TECHNICAL.md](../../../../TECHNICAL.md) sections 7–9 for wire formats and tool behavior.

## Startup and shutdown

- Follow the root `llm_server.py` into `cli.py` → `main()` → `serve()`. Inspect `make_app()` for engine selection, account and data paths, optional inference peer and shared services.
- In `api.py`, `build_app()` constructs the scheduler, router, usage hooks, run manager and dependencies passed to each `register(app, deps)`. Check `lifespan()` for background tasks, cleanup and engine shutdown.
- For port handover or draining, follow `server.py` and `handover.py`. For model loading, switching or engine restarts, follow `backends.py` → `ModelHolder`. The outer process supervisor on both platforms is `windows/supervise.py`.

## Identify the client

Inspect `api_guard.py` → `one_address()` first. Most `/app/v1/` paths map to `/api/` before authorization and routing. Check `accounts.py` → `Auth.allowed()`, then `scopes.py` and the guard's admin rules.

| Request | Entry point | What to compare |
| --- | --- | --- |
| `/v1/chat/completions` | `api_chat.py` → `complete()` | JSON message or SSE chunks with `choices`, optional usage and `[DONE]` |
| `/v1/responses` | `api_responses.py` → `ResponseRequest.turn()` | Output items, numbered `response.*` events and terminal response status |
| `/api/chat`, `/api/generate` | `api_ollama.py` → `ollama_run()` | JSON or NDJSON, thinking split and final `done` record |
| `/app/v1/chat/completions`, `/app/v1/runs`, conversation turns | `api_app.py` → `submit()` → `api_chat.py` | Page events in `app_events.py`, consumed by `static/app-send.js` and `static/app-progress.js` |
| Embeddings | `api_chat.py` or `api_ollama.py` → `api_engines.py` | Model availability, batching and vector shape in `embeddings.py` |

## Follow generation

1. `api_generation.prepare()` supplies caller context and deadlines. `chat_service.py` → `GenerationService.prepare()` validates the request, checks member limits, selects a route through `routing.py`, resolves files and tools through `api_requests.py`, builds plan options and reserves quota.
2. `generation.py` creates an `admission.Ticket`. Follow `scheduler.py` → `slot()`, `_claim()` and `_fits()` for queue order and shared context. Inspect `overflow.py` for extra engines. A tool round can release the model and return for a continuation.
3. `Scheduler.generate()` runs the blocking backend in a thread. Trace direct replies through `_Rounds.stream()`, and plans or tool calls through `tool_loop.stream_with_tools()`. Both return text pieces and metadata through the same bounded handoff.
4. `Generation.events()` parses pieces into `Event` values and records usage once in `finally`, including partial output. Follow `api_usage.py`, `quota.py` and `stats.py` for charges. Compare `Generation.collect()` with the adapter's stream renderer for discrepancies.
5. For a broken stream inspect `api_generation.py` → `GenerationResponse` and `until_disconnect()`. An overload before headers can send HTTP 503. Once a keep-alive or queue update has sent 200, check the stream for the error.

## Find saved state

| Symptom | Where to trace it |
| --- | --- |
| Missing or stale chat | `conversations.py` builds the transcript. `accounts.py` and `chat_store.py` manage revisions and ordered messages in `accounts.db`. `chat_search.py` maintains search terms. |
| Duplicate turn or partial reply | Check owner, idempotency key and expected revision in `api_app.py`. `runs.py` journals events in `runs.db` and attaches the accounts database. `turns.py` commits message changes with run transitions. A background run survives a follower disconnect. |
| Incorrect resume | `plan_store.py` stores checkpoints in `plan-checkpoints.db` beside the usage database. Check owner, input fingerprint, allowed tools and result freshness before reusing evidence. |
| Missing Responses history | `response_store.py` holds opt-in snapshots in process memory. Check the credential identity in `api_responses.owner()`, expiration and gateway restarts. |

## Trace a missing tool or source

- **Selection** — Compare the permitted tools with `tool_loop.py` → `Reply.choose_tools()` and `offer()`. Inspect `check_calls()` for unoffered names and `tool_contract.py` for argument validation. App calls return to the caller through `hand_back()`. Server calls go through `use_tools()` and `_dispatch()`.
- **Web** — Follow `lookups.WebSearch` into `websearch.py`. `search_one()` asks Brave or DuckDuckGo, `read_pages()` opens the results, and `web_parts.py` picks the pieces that the model reads. Check `search_counts.py` for refusals and page fetches when a top result cannot be read.
- **Documents** — Check allowed collections before tracing `lookups.SearchDocuments` or `ReadDocument`. Inspect `passages.py` for splitting, `knowledge.py` for full-text and embedding retrieval, and `grounding.py` for reranking.
- **Office and MCP** — Chat enters through `office_chat.py`. Native `POST /mcp` enters through `office_endpoint.py`, with `knowledge_mcp.py` handling document search. For Office operations follow `office_mcp.py`, `office_worker.py` and `office_verify.py`. Check file ownership and expiry in `tool_files.py`.
