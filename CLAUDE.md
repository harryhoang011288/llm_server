# CLAUDE.md — llm_server

A self-hosted LLM server around the official llama.cpp `llama-server`, for a machine with an NVIDIA
GPU or CPU only. **Main target: a cloud GPU VM running Windows Server at a public HTTPS address**
(server mode). Also: a Windows 10/11 PC (RTX 3070, 8 GB) shared over the home network or Tailscale,
and Linux (Ubuntu 22.04/24.04, server or desktop mode). Ships as single-file installers
(`dist/install.ps1`, `dist/install.sh`; built, not in Git).

> Current source uses data format 2. The v1.0.0 tag uses format 1.
> Review [upgrade and recovery](INSTALL.md#updates-and-recovery) before testing with old data.

This file is the map and the rules. Details live in **TECHNICAL.md** (repo root; the installers
don't ship it): API reference §7, streaming §8, tools §9, layout §6.1, config keys §16, Linux §23,
measurements §22 and §24–26, reasons and ideas §27. Update it with the code it describes.
Start with [README](README.md), [installation](INSTALL.md), [answer plans](ANSWER_PLANS.md) and [Office MCP](OFFICE_MCP.md).

## Commands

```bash
pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
python tools/check.py                            # THE check before calling work done
python tools/check.py --fast                     # no slow/browser tests
python -m pytest tests/test_units.py             # helper unit tests only
python -m pytest tests/test_tools.py -k ollama   # any subset (add -n auto to run it side by side)
python -m playwright install chromium            # once, for browser tests (check.py --all)
python llm_server.py serve --model echo --config ./dev/config.json   # dev server, no GPU
# Real engine: --llama-server <llama.cpp build>/llama-server --model x.gguf [--device cpu]
```

Slash commands (`.claude/commands/`): `/check`, `/test [pytest args]`, `/build-installer`,
`/verify-windows`, `/verify-server`, `/verify-linux`. Always use a separate `--config` per dev/test
server: `accounts.db` lives next to it.

## What it does (one line each; details in README / TECHNICAL)

- **Chat web app** (`/`): streaming, Markdown, `<think>` panel, images, file attachments, edit/retry,
  read-aloud, voice input, save a chat as Markdown/PDF, long-chat summary, assistants, usage meter.
  Installable on a phone's home screen (manifest + a service worker that caches nothing, §14.5).
- **Tools**: gateway tools (`calculator`, `get_datetime`, `read_url`, isolated plugins in
  `<data>/tools/*.py`), admin on/off + per-member; **app tools** (OpenAI `tools`, Ollama `tools`) pass
  through and come back as `tool_calls`. **Office tools** bundled in `office_tools/`: `make_file`
  (docx/xlsx/pptx from Markdown, download button), `analyze_table` (exact sums/group/pivot over an
  attached xlsx/csv),
  `convert_units` (pint), `convert_currency` (free rates feed, needs web).
- **Web search** (the server's own index of websites that it visits, once an admin starts it; when that finds too little,
  Brave with a key, else DuckDuckGo) and **knowledge base** (embeddings + FTS5, RRF),
  both as tools the model chooses to call; cited as [n].
- **Accounts**: the PC is admin without login; members with passwords, private chats, daily limits of their own or from a named role.
- **APIs**: OpenAI-compatible `/v1/*`, Ollama-compatible `/api/*`; per-app keys owned by a user.
- **Server mode**: Windows services via WinSW (or systemd on Linux) + Caddy HTTPS, proxy port 8001,
  VRAM/RAM presets, separate data folder, daily backups, 12-char passwords, persisted lockouts.
- **CPU mode**: no `nvidia-smi` (or `--cpu`) → CPU engine build, `device: "cpu"`, `CPU_PRESETS`.
- **Ops**: model manager (HF search, fit labels, resumable downloads), 1–8 replies at once (default 2), usage stats,
  watchdogs, boot task, tray (Windows), Tailscale / LAN access, self-check page (`/api/selfcheck`).
- **Draft model** (speculative decoding): Qwen3.5 0.8B guesses ahead for the main model; installed on
  12 GB+ GPU presets, used only where it helps (`draft.plan()` says why not).

## Tech stack

Python 3.10+ (FastAPI, uvicorn, httpx, sqlite3/FTS5, numpy, pypdf, python-docx, openpyxl, pystray);
engine = official llama.cpp release binaries (CUDA or CPU; names in `engine_asset_names`), run as
child processes on free localhost ports plus a second `--embeddings` instance (bekko-embedding-v1-a25m Q8);
default model Qwen3.5-9B Q4_K_M + mmproj; frontend vanilla JS,
no build step, vendored libs; Windows glue PowerShell 5.1; Linux glue bash + systemd. Only the
llama.cpp engine (and `echo` for tests) is supported.

## Where things are

`python tools/code_map.py` prints every source file with what it says about itself, and `python tools/code_map.py draft model`
only the lines with those words. So a new file starts with one sentence on what it is for. The areas, and the tests to run after
a change there (names in `llmserver/` stand without the folder):

| Area | Files | Tests |
|---|---|---|
| Start and settings | `llm_server.py` (entry point), `cli.py`, `settings.py`, `state.py`, `paths.py`, `server.py`, `measure.py` | `test_settings.py`, `test_units.py`, `test_reading_steps.py` |
| Addresses (each `api_*.py` has `register(app, deps)`) | `api.py` (puts the app together), `api_*.py`, `app_events.py`, `ollama.py`, `response_*.py` | `test_api_*.py`, `test_access.py`, `test_response*.py`, `test_chat.py` |
| Desktop sharing | `server.py`, `api_admin.py`, `tailscale.py` | `test_lan.py`, `test_tailscale.py`, `test_ui.py` |
| Accounts and limits | `accounts.py`, `roles.py`, `second_step.py`, `scopes.py`, `quota.py`, `audit.py`, `stats.py` | `test_auth.py`, `test_roles.py`, `test_role_managers.py`, `test_second_step.py`, `test_key_usage.py`, `test_quota.py` |
| One reply and saved chats | `chat_service.py`, `generation.py`, `runs.py`, `turns.py`, `conversations.py`, `chat_*.py`, `verification.py`, `quality.py` | `test_chat*.py`, `test_generation*.py`, `test_app_runs.py`, `test_durability.py` |
| The line for the model | `scheduler.py`, `admission.py`, `overflow.py`, `routing.py`, `workers.py`, `worker_job.py` | `test_load_policy.py`, `test_fair_line.py`, `test_shared_context.py`, `test_overflow.py`, `test_long_waits.py` |
| Chat tools | `chat_tools.py`, `lookups.py`, `tool_*.py`, `tools.py`, `builtin_tools.py`, `table_scope.py`, `accents.py`, `office_tools/*.py` | `test_chat_tools.py`, `test_tool*.py`, `test_office_tools.py`, `test_number_styles.py`, `test_loose_accents.py` |
| SQL Server tables | `sql_server.py` (connection, login, rights), `sql_tool.py` (what the model is offered), `sql_lookup.py` (the answer), `api_database.py` | `test_sql_server.py`, `test_question.py`; `test_sql_server_real.py` needs LocalDB (Windows) |
| Answer plans | `planning.py`, `plan_*.py` | `test_plan_*.py`, `test_adaptive_plans.py`, `test_task_plan.py`, `test_verification.py` |
| Web search | `websearch.py` (queries, the backup engines, `safe_get`), `plan_facts.py` (which questions the server looks up itself), `citations.py` (source numbers in the answer), `web_answers.py` (what the own index says, and if that is enough), `web_wanted.py` (whether a text has the price or the year that was asked for), `web_parts.py` (which pieces of the pages the model reads), `web_index.py` (the file), `web_crawler.py` (visits), `robots.py`, `web_pages.py`, `web_text.py` and `web_scripts.py` (read a page), `web_first.py` (which websites come first, and which never), `web_topics.py` (ready lists of websites to read in depth), `web_head_start.py` (the pages that a new index reads first; made by `tools/make_head_start.py`), `web_ranking.py`, `web_wikipedia.py` and `wikitext.py` (Wikipedia from its monthly files), `web_settings.py`, `api_search.py` | `test_web_index.py`, `test_web_first.py`, `test_wikipedia.py`, `test_web_parts.py`, `test_web_visits.py`, `test_backup_search.py`, `test_web_order.py`, `test_web_long_use.py`, `test_plan_facts.py`, `test_web_wanted.py`, `test_search_models_kb.py`, `test_units.py`; `tools/benchmark_search.py` asks real websites |
| Knowledge base | `knowledge.py`, `knowledge_mcp.py`, `library.py`, `passages.py`, `grounding.py`, `folders.py`, `scans.py`, `windows_ocr.py`, `extract.py`, `raw_files.py`, `embeddings.py` | `test_search_models_kb.py`, `test_library.py`, `test_passages.py`, `test_folders.py`, `test_scans.py`, `test_knowledge_mcp.py`, `test_throughput.py`, `test_robustness.py` |
| Office steps and `/mcp` | `office_*.py`, `office_tools/_*.py` | `test_office_*.py`, `test_excel_*.py`, `test_workbook.py` |
| Engine and models | `backends.py`, `draft.py`, `tuning.py`, `models.py`, `takeover.py` | `test_ops.py`, `test_linux_cpu.py`, `test_draft_selfcheck.py`, `test_vision_file.py`, `test_takeover.py`, `test_tuning.py` |
| Keeping it running | `selfcheck.py`, `monitoring.py`, `db_metrics.py`, `backups.py`, `releases.py`, `handover.py`, `windows/supervise.py` (the outer watchdog, on Linux too), `windows/tray.py` | `test_ops.py`, `test_backups.py`, `test_releases.py`, `test_handover.py`, `test_monitoring.py` |
| Installers | `setup_info.py`, `install_settings.py`, `windows/*`, `linux/*`, `tools/packages.py`, `tools/rollback.py`, `tools/lock.py` | `test_installer_checks.py`, `test_install_settings.py`, `test_server_mode.py`, `test_linux_cpu.py`, `test_ops.py` |
| Chat page | `static/index.html`, `static/app.css`, `static/app-*.js`, `static/login.html`, `static/sw.js`; `static/vendor/` comes from npm, don't edit it | `test_ui.py` (browser) |

`tests/conftest.py` starts real servers in temporary folders, and `tests/fakes/` stands in for the engine, Hugging Face, web search
and Tailscale. `python tools/code_map.py tests/` says what each test file covers. `tools/benchmark*.py` and `tools/load_peak.py` measure a running
server, and `tools/office_agent.py` is a sample client of `/mcp` that several Office tests use. Workflows in `.github/workflows/`: `check.yml` (every pull request and push), `install-tests.yml` (real installs on Linux
and Windows Server: weekly, and when installer files change), `newest.yml` and `release.yml` (the installers as downloads),
`packages.yml` (newer package versions as a pull request on Mondays), `sql-server.yml` (questions to a real SQL Server, when its files change; started by hand, a real 4B model asks them).

## Architecture notes

- **Request path**: middleware `guard` → `Auth.allowed()` sets `request.state.user/client/via`
  (`local` = loopback without forwarding headers and not cross-site = admin; `key`; `session`) → admin-only check
  (`ADMIN_PATHS`, KB mutations; keys never pass) → endpoint → `enforce()` member limits →
  `GenerationService` → scheduler (`max_queue` 96 → 503) → worker thread runs the
  backend (or `stream_with_tools` when Web/Docs/Tools or app tools are on) → SSE; `rec()` logs usage per user.
- Backends yield **str** pieces plus **dict** metadata (`usage`, `tokens_per_second`,
  `finish_reason`, `tool_calls`, `search`). Reasoning is normalized to `<think>…</think>`;
  the UI's `splitThink` handles one think block per tool round.
- **Tool loop** (`stream_with_tools`): up to 3 server tool rounds and 10 server calls per reply, then
  it must answer; long results are cut to fit the context; results numbered globally; SSE `{"search": {...}}` events (kind `web` | `docs` | `tool`). A call to an app
  tool ends the request (only the app's calls of that round are returned, `finish_reason
  tool_calls`); app tool with a server tool's name wins; pure pass-through leaves messages alone.
  `tool_choice` required/named → only app tools, plus a system line (llama.cpp b13528 doesn't force
  the call with Qwen3.5). Last message `role: tool` → endpoint `tool result`, not counted as a message.
- **Plugins** (`ToolRegistry`): imported at start and on `POST /api/tools/reload`; any failure is a
  `problems` entry. Installed plugins run in disposable workers with deadlines and capped output.
  Only install trusted code. Workers retain the service account's privileges.
- **Files for tools** (`FileStore`, `<data>/files/<sha256(user id)[:16]>/`): `/v1/files/extract`
  with `keep=true` keeps the original (kind `upload`); chat requests name them in `file_ids` →
  `ctx.files`. `ctx.save_file()` → kind `made`, listed in the tool's `done` event `files` (and the
  non-streaming reply's `files`); download `GET /api/files/{id}` owner-only, always an attachment
  with nosniff + sandbox CSP. Expiry `files_keep_days` (7), `files_quota_mb` (200, oldest go first).
  Not in backups. Excel cells are values only (text that starts with `=` stays text); the only
  formulas are the Total row's SUMs.
- **Engines**: every llama-server process is in `_ENGINES` from Popen until close, and
  `stop_all_engines()` runs in the lifespan shutdown (uvicorn re-raises SIGTERM, so atexit is
  unreliable). On Windows every engine is also in a kill-on-close job object held only by the server (and an update's helper)
  (`_tie_to_this_process`), so a killed server takes its engines with it (POSIX: the supervisor's
  process group). Chat engine KV cache `q8_0` by default (`--kv-cache`, config `kv_cache`; no `-fa`
  flag: llama.cpp's auto turns flash attention on); an engine that won't start with it is retried with `f16`. `ModelHolder.switch()` = deliberate restart (resets watchdog); `_respawn()` =
  watchdog restart (status flips to "loading" immediately). `/health` exposes `engine_pid`.
- **Watchdogs** (engine in ModelHolder, process in supervise.py): max 5 restarts / 10 min,
  backoff 5,15,30,60,120 s, then give up (supervisor exits 0 so Task Scheduler won't loop).
  The holder's `status` follows the engine's process: `loading` right after a crash, so requests wait.
  A hung engine still answers `/health`; `LlamaServerBackend.stuck()` compares `/slots` while a chat waits.
  The supervisor also asks the server's `/health` (`answers()`).
  Test knobs: `LLM_WATCHDOG_INTERVAL`, `LLM_WATCHDOG_MISSES`, `LLM_WATCHDOG_BACKOFF`.
- **Chats**. Data format 2 stores ordered messages per account and chat in `accounts.db`.
  The first write migrates a legacy snapshot. `PUT /app/v1/conversations/{id}` checks
  revisions. Turn submission appends messages and finalization updates the reply.
  Legacy IndexedDB chats are imported once into the first signed-in account, then deleted.
- **Proxy port** (server mode): `Auth.proxied()` = the request arrived on `--proxy-port`
  (`request.scope["server"]`), decided by socket, never headers; proxied is never local. Client IP
  (`Auth.client_ip`): last `X-Forwarded-For` entry on the proxy port (Caddy sets it to the peer),
  first entry on the normal port only from loopback and not in server mode, else the peer. uvicorn
  runs with `proxy_headers=False`, two sockets via `Server.run(sockets=…)`. `--proxy-port` refuses
  a non-loopback `--host`.
- **Passwords**: `MIN_PASSWORD = 12` for all new passwords. Older shorter ones still work on a PC;
  on a public server, sign-in sets `users.must_change` and the guard allows only `/api/me`,
  `/api/me/password`, `/health` (403 + `X-Password-Change: 1`; `/` → `/login?change=1`).
  Lockout counts live in `accounts.db` `login_failures`.
- **Backups** (`Backups`): zip per run (`config.json`, `accounts.db`, `stats.db`, knowledge db). The documents are stored
  once for all zips in `llm-backup-documents/` beside them (`documents.json` in the zip lists them; `--complete` puts them in). SQLite online backup API, daily at `backup_hour`, catch-up at start if >26 h old,
  keep newest N by mtime. On by default (config `backup_dir`; `""` = turned off). CLI `backup`, `GET/POST /api/backups`. KB paths stored absolute but
  `KnowledgeBase._locate` re-finds files after a move/restore.
- **Service** (`LLM_SERVICE=1`): supervisor stops the server cleanly on SIGINT/SIGTERM/SIGBREAK
  (Ctrl+Break to its process group), exits 1 when it gives up so WinSW restarts it later
  (10 s, 1 min, 5 min).
- **Sessions**: cookie `uid.token_version.exp.hmac`; bumping `token_version` (password change,
  disable) signs a user out everywhere. Cookies are `Secure` when forwarded (Tailscale HTTPS);
  delete with matching flags. `/` and `/login` are `Cache-Control: no-store`.
- **Cross-site guard** (`Auth.cross_site_reason`, part of `Auth.is_local`): a loopback request
  only gets admin trust if `Host` is `localhost`/`127.x`/`::1` (stops DNS rebinding), `Origin`
  (when sent) is the server's own origin (`null` never), and `Sec-Fetch-Site` isn't
  cross-site/same-site (except GET/HEAD navigations). Otherwise it falls through to key/session,
  else `403`. CORS stays `*` without credentials, for key-based browser apps. Keep every GET
  endpoint free of side effects: cross-site navigations still count as local.
- **Web search page fetches** go through `safe_get()`, those of the web index too: http(s) only, every DNS answer must pass
  `public_ip()` (no loopback/private/link-local/CGNAT-Tailscale/…, incl. IPv6-wrapped), the
  connection is pinned to the checked IP (Host + SNI kept), redirects followed by hand (≤5) and
  re-checked, no system proxy. Never fetch a URL from the web with plain `httpx.get`.
- Other env overrides (used by tests): `HF_ENDPOINT`, `BRAVE_ENDPOINT`, `DDG_ENDPOINT`,
  `LLM_TAILSCALE`, `LLM_INSTALL_DIR` (supervise.py), `LLM_GITHUB_API` (tray), `LLM_NEW_PASSWORD`,
  `LLM_FETCH_ALLOW_PRIVATE` (`ip:port` list that `safe_get` may fetch although private; tests only),
  `LLM_CRAWL_PAUSE`, `LLM_TOP_LIST` (the web index).
- **The web index keeps to each website's robots.txt** and never works around a bot check, a sign-in or a refusal (§9.3).

## Key decisions (why it is this way)

- **Official llama-server binary**, not llama-cpp-python: CUDA wheels lag new architectures; no
  compiler or CUDA toolkit needed.
- **One-file installers, no admin rights**; re-running = update that keeps config (only explicit
  options override).
- **PC = admin without login**, but cross-site requests and DNS rebinding never get admin trust.
- **Remote access**: Tailscale Serve on a PC; on a server Caddy + WinSW/systemd (user chose a public
  address). Cloud firewall is the user's job.
- **Defaults from VRAM/RAM presets** (`VRAM_PRESETS`, `CPU_PRESETS`); installer options win;
  updates keep the model. CPU presets favour small models (speed ≈ memory bandwidth / model size).
- **The model decides when to search or call tools**; only enabled, permitted tools are offered
  (small models get confused by long lists). `read_url` only opens sites the user wrote.
- **2 parallel replies, 16K unified KV at 8 bits** (`q8_0`: about half of f16's memory); weighted queue,
  prompt cache capped (`prompt_cache_mb`).
- **The service worker caches nothing** (no stale app.js/app.css after an update, no private data on
  phones); it only adds an offline page for page loads.
- **Limits are enforced server-side**; knowledge-base edits are admin-only; keys never manage keys/users. A named role holds limits, never admin rights.
- **Chats on the server per account**; offline-capable (vendored JS, DuckDuckGo needs no key).
- **No Docker**; Linux CUDA uses the official prebuilt ubuntu-cuda tarballs + cudart.
- **A failed web search drops the web tool** for the next round (small models otherwise invent news).

## Conventions and gotchas

- **PowerShell must run on Windows PowerShell 5.1**: ASCII only (BOM-less files are read as
  ANSI), CRLF (build.py enforces), no `?:`/`??`, native commands under
  `$ErrorActionPreference = "Continue"` (stderr otherwise becomes terminating errors),
  `ConvertTo-Json -Depth 10`, edit nested config.json via `python -c` rather than PowerShell.
- **The code lives in the public GitHub repo `harryhoang011288/llm_server`.** Nothing private goes into it. Work on a branch and
  open a pull request; the `check` workflow runs on it. Never push straight to `main` unless asked.
- **Done means `python tools/check.py` ends with ALL CHECKS PASSED** (it also builds both
  installers into `dist/`, which stays out of Git). A new module in `llmserver/` is picked up by both builds automatically.
- **A new address is open to every member until the guard knows it.** For admins, start it with a prefix in `ADMIN_PATHS`
  (`api_guard.py`). For everybody, add it to the list in `tests/test_access.py`, which fails for an address in neither.
- **A new change that admins can make** needs a name in `ACTIONS` (`audit.py`) for the admin log.
- **A new limit** for members goes into `NUMBERS`, `SWITCHES` or `LISTS` (`roles.py`), into the fields in `static/app-roles.js` and the
  table in TECHNICAL.md §5.3. Check it where the server acts, from the `limits` of the account that asks: a role's limits are there too.
  `tests/test_roles.py` tries each limit at every way in.
- **Something else that a role can manage** goes into `MANAGES` (`roles.py`) and `MANAGER_PATHS` (`api_guard.py`). The endpoint checks
  which one it is, and `tests/test_role_managers.py` tries to reach the others (TECHNICAL.md §5.3).
- **A new setting** is one line in `SETTINGS` (`settings.py`); use `args.<name>`. The command line, `config.json`, the supervisor
  and, with `page=True`, the Settings page read that line. Describe it in TECHNICAL.md §16.
- **A new Office step** is a function with `@tool` in `office_tools/_mcp_*.py`, whose signature and docstring apps see, and a row in
  `STEPS` (`office_steps.py`): its tool, label, files and what it saves. The tool that offers it to apps is in `TOOLS`
  (`office_catalog.py`), the words that ask for it in `office_route.py`. What a request itself tells it, such as a slide number, is
  read by its own function in `INPUTS` (`office_actions.py`, `office_inputs.py`). One that saves a file also needs its words in
  `_EDIT_CUES` (`office_scope.py`) and its own check in the table for that format in `office_verify.py`. `tests/test_office_*.py`
  fail when a row or a tool is missing.
- **A new way to say a comparison**, such as "at least" or "không quá", or to leave rows out goes into `office_comparisons.py`
  and into the list in its test. One for an order, such as "largest first", goes into `office_sorting.py` and its test.
  Everything that reads a request uses them.
- **Files must not import each other in a circle**, also not inside functions. What two of them need goes into a file below both,
  as in `office_base.py`. `tests/test_imports.py` fails for a new circle and lists the old ones.
- **A new chat tool** has a row in `TOOLS` (`chat_tools.py`): when a plan runs it, what is expected of it, how long its result
  holds, whether it saves a file. The tool itself is a `Tool` in `builtin_tools.py` or a file in `office_tools/`. One that
  finds sources for the answer to cite is a class in `lookups.py` instead, with its words for the page in `lookupWords`
  (`static/app-tools.js`). No other file needs its name. `tests/test_chat_tools.py` fails when a place is missing.
- **SQL Server**: every statement goes through `Session.rows()`, which sends nothing but a `SELECT`. Names in it come from the
  catalog, never from the model, and values are parameters. `Session.writes()` lists what a login may do besides reading.
- Shared objects (`KB`, `TOOLS`, `FILES`, `DATABASE`): always `from . import state as shared` and `shared.KB`, never `from .state import KB`.
- Read numbers in tables only through `office_tools/_numbers.py`: it knows that 25.000 is 25 thousand in Vietnamese. Read dates
  only through `_dates.py`, which knows that 5/1/2026 is in January there, and sort rows with `in_order()` (`_tables.py`).
- Calculate only with `data_rows()` (`_tables.py`): it leaves out a table's own total rows, which `table()` still has.
- The page's scripts share one global scope and load in the order of `index.html`. Code that runs while a file loads may only use
  names from files above it (`tools/check_page.js` checks).
- Ollama endpoints parse JSON without requiring a Content-Type (clients omit it).
- CSS needs `[hidden] { display:none !important }` (flex rules override `hidden`).
- The chat page follows Apple's guidelines: read TECHNICAL.md §14.1 before you add a control. Colors come from the variables at
  the top of `app.css`, icons from the sprite in `index.html`; ask with `ask()`/`say()`, never `confirm()`/`prompt()`/`alert()`.
- httpx won't send `Secure` cookies over http; tests copy the session cookie explicitly.
- Never log or return plaintext keys/passwords (keys: SHA-256; passwords: PBKDF2).

## Verification

Use `/verify-server`, `/verify-windows` and `/verify-linux` for platform checks.
Record the build ID, hardware, test mode and skipped checks with each result.
Test changes to scheduling and worker capacity with `tests/test_load_policy.py`
and `tests/test_document_queue.py`. Check request validation with
`tests/test_api_params.py` and recovery with `tests/test_robustness.py`.

## Working with the user

Always **recommend options and ask before building anything** (mark the recommended choice,
then build what they pick). The user writes briefly ("next", "ok") and often reads on a phone —
keep replies short. They run the installer and approve UAC prompts themselves.
