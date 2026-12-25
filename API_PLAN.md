# OpenAI Responses rollout plan

Adopt `POST /v1/responses` one client at a time. The endpoint uses the same
base URL, API keys, model queue and budgets as Chat Completions. Each phase
below can be enabled in the client independently of the next. Existing
Chat Completions and Ollama clients can keep their current URLs.

| Phase | First client to try | Checks before expanding use |
|---|---|---|
| 7 · Text and JSON | A single-turn client with a `generation:create` key | Read `output_text` and usage. Parse a typed result. Check that a token limit reports `incomplete` and a read-only key receives 403. |
| 8 · Streaming | An interactive text client | Compare the joined text deltas to the final answer. Disconnect during generation and confirm the slot becomes available. Check one recorded request per answer. |
| 9 · Client functions | A client with one read-only lookup function | Match the result by `call_id`. Check missing and duplicate IDs are refused. Then test parallel calls with results returned in reverse order. |
| 10 · Saved responses | A client that needs to retrieve an answer briefly | Set `store=true` on one request. Retrieve it with the same key and confirm a second key receives 404. Delete the response and check it is gone. |
| 11 · Follow-up turns | A client that sends a short conversation | Continue a saved turn with `previous_response_id`. Check that the model receives the prior messages, new instructions and matching function outputs. Account for the full input token count. |
| 12 · Input history | A client that reviews the context sent to a model | List input items one page at a time. Verify their IDs and order across pages. Delete the saved turn and confirm the listing returns 404. |

## Client responsibilities

- Keep your own history for recovery. Storage is opt-in, private to the
  credential and limited to 30 minutes or less. A restart clears it.
- Inspect the terminal status before parsing JSON or acting on a function.
  A stream can fail after the HTTP 200 response. A partial answer can still
  consume tokens.
- Validate each function name, arguments and permission in your app. The
  server returns proposed calls. Only the client executes them. Keep a record
  of completed actions so a retry cannot repeat a write.
- If a client needs to switch back, send its next request through Chat
  Completions using the original chat message format. Finish or reconcile
  pending calls first. Both endpoints share the day's usage.

## Verification

Run each group against the local test engines with the development dependencies
and an OpenAI SDK with Responses support.

```sh
python -m pytest -q tests/test_responses.py
python -m pytest -q tests/test_response_stream.py
python -m pytest -q tests/test_response_tools.py
python -m pytest -q tests/test_response_storage.py tests/test_response_store.py
python -m pytest -q tests/test_response_history.py
python -m pytest -q tests/test_response_items.py
```

Before enabling structured output or functions for a particular model, check
the same examples with that model and its chat template. The test engines
verify protocol behavior. Output quality and JSON conformance depend on the model.

[Quick start](README.md#openai-responses) · [Request and event reference](TECHNICAL.md#stateless-responses) · [Saved Responses](TECHNICAL.md#saved-responses)
