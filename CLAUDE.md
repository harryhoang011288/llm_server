# CLAUDE.md — llm_server

A self-hosted LLM server around the official llama.cpp `llama-server`, for a machine with an NVIDIA
GPU or CPU only. **Main target: a cloud GPU VM running Windows Server at a public HTTPS address**
(server mode). Also: a Windows 10/11 PC (RTX 3070, 8 GB) shared over the home network or Tailscale,
and Linux (Ubuntu 22.04/24.04, server or desktop mode). Ships as single-file installers
(`dist/install.ps1`, `dist/install.sh`; built, not in Git).

> Current source uses data format 2. The v1.0.0 tag uses format 1.
> Review [upgrade and recovery](INSTALL.md#updates-and-recovery) before testing with old data.
> Sections 24–27 of TECHNICAL.md record historical tests and development plans.

This file is the map and the rules. Details live in **TECHNICAL.md** (repo root; the installers
don't ship it): API reference §7, streaming §8, tools §9, layout §6.1, config keys §16, Linux §23,
cleanup history §26, historical roadmap §27, GitHub history §29. Update it with the code it describes.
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
  attached xlsx/csv), opt-in `transform_table` and `compare_tables` (full file exports),
  opt-in `merge_tables`, `pivot_table` and `validate_table` (Excel reports),
  opt-in `edit_workbook` (XLSX copies, safe templates and formatting),
  opt-in `excel_dashboard` and `excel_template` (business reports and blank templates),
  opt-in `inspect_workbook` (8J),
  opt-in `preserve_workbook` (8K),
  opt-in `audit_formulas` (8L),
  opt-in `table_insights` (8M),
  opt-in `workbook_charts` (8N),
  `convert_units` (pint), `convert_currency` (free rates feed, needs web).
- **Web search** (Brave with a key, else DuckDuckGo) and **knowledge base** (embeddings + FTS5, RRF),
  both as tools the model chooses to call; cited as [n].
- **Accounts**: the PC is admin without login; members with passwords, private chats, daily limits.
- **APIs**: OpenAI-compatible `/v1/*`, Ollama-compatible `/api/*`; per-app keys owned by a user.
- **Server mode**: Windows services via WinSW (or systemd on Linux) + Caddy HTTPS, proxy port 8001,
  VRAM/RAM presets, separate data folder, daily backups, 12-char passwords, persisted lockouts.
- **CPU mode**: no `nvidia-smi` (or `--cpu`) → CPU engine build, `device: "cpu"`, `CPU_PRESETS`.
- **Ops**: model manager (HF search, fit labels, resumable downloads), 1–4 inference slots (default 2), usage stats,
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

## File structure

```
llm_server.py            Entry point the installers run (serve, chat, set-password, measure, ...). Imports llmserver/ and
                         re-exports every name, so `llm_server.<name>` (tests, scripts) keeps working.
llmserver/               The application, one module per area:
  backends.py              Backend, Echo, LlamaServer + _ENGINES, ModelHolder (bg load + engine watchdog)
  draft.py                 Draft model: GGUF header reading, plan() (use it or why not), engine flags
  selfcheck.py             The self-check's checks (engine, model, draft, embeddings, disk, backups, HTTPS)
  websearch.py             Brave/DuckDuckGo, safe_get + public_ip (SSRF guard)
  knowledge.py             KnowledgeBase
  library.py               Library: read_document and analyze_table over the knowledge base in a chat (whole files, exact totals)
  scans.py                 ScanReader: the chat model reads scanned pages of the knowledge base, as background work
  folders.py               FolderWatch: keeps a collection in step with a folder on the server's machine
  passages.py              splits a document for the knowledge base: headings and column names stay with each passage (raise LAYOUT
                           when that changes)
  knowledge_mcp.py         search_knowledge_base, the document search offered on /mcp beside the Office tools
  grounding.py             bounded document ranking, local follow-ups, excerpt filtering and compact evidence
  tools.py                 Tool limits, Tool, ToolContext, AttachedFile
  chat_tools.py            What plans, checks, retries and the registry know about each chat tool: one row a tool
  lookups.py               The tools that find sources (web_search, search_documents, read_document): one class a tool
  tool_files.py            FileStore (files tools read and write)
  builtin_tools.py         calculator, get_datetime, read_url
  tool_registry.py         plugin loading (data folder + office_tools/), ToolRegistry
  tool_loop.py             stream_with_tools (server + app tool rounds): class Reply, one method per step of a reply
  office_route.py          Which Office steps a request asks for, by its words (rules)
  office_menu.py           Requests no rule knows: the model picks one action from a short menu
  office_inputs.py         The inputs of a step: what the host knows, what the model fills in, one function per operation
  office_chat.py           OfficeChat: runs those steps in a chat and writes the answer
  office_catalog.py        The flat tools that /mcp lists: each call becomes one Office operation and its arguments
  scheduler.py             Workflow admission and per-round model permits
  admission.py             Weighted rotation and shared context estimates
  workers.py, worker_job.py  Disposable document and plugin workers
  chat_context.py          Saved memory ranking and prompt budgets
  generation.py            Typed events and shared execution for all chat protocols
  chat_service.py          Shared chat policy, tool selection and plan preparation
  api_app.py               First-party chat and background generation
  conversations.py         Model transcript from a saved conversation revision
  runs.py                  Owner-scoped replay journal and background tasks
  turns.py                 Atomic saved turns, attachments, independent assistant results
  app_events.py            Versioned event envelope and task outcomes
  quota.py                 Daily credits, per-round accounting and key limits
  scopes.py                App key grants and request checks
  routing.py               Model capabilities and optional text inference peer
  overflow.py              further engines that take what the first has no room for: second GPU, peer; Place = their books
  extract.py               extract_text (PDF/DOCX/XLSX/text)
  models.py                hardware, VRAM/CPU presets, engine release picking, ModelManager (HF)
  accounts.py              passwords, Accounts, Auth (sessions, keys, cross-site/proxy checks)
  second_step.py           codes from an authenticator app and recovery codes for sign-in
  audit.py                 the admin log: a new endpoint that changes something for admins needs a name in ACTIONS
  chat_store.py, chat_search.py  saved chats as one row per message, and the words a search reads
  backups.py, stats.py, embeddings.py (EmbedHolder), ollama.py (format helpers)
  api.py                   build_app(): puts the app together from the parts
  api_guard.py             who may call what (guard), request size, other websites
  api_usage.py             Usage: daily limits and accounting of each request
  api_requests.py, api_engines.py  what a request names (files, tools); waiting for a loading model, embeddings
  api_monitor.py           /health, live numbers, /metrics
  api_errors.py            OpenAI and Ollama error responses, including authorization and validation failures
  api_responses.py         OpenAI-compatible /v1/responses, including streams and saved responses
  response_items.py, response_store.py, response_tools.py  input history, retention and function calls
  api_accounts.py          sign-in, /api/me, chats, users, API keys, stats, the page itself
  api_second_step.py       turning the second sign-in step on and off
  api_kb.py, api_files.py  knowledge base endpoints; /v1/files/extract and each account's files
  api_chat.py              OpenAI-compatible /v1/chat/completions, /v1/models, /v1/embeddings
  api_ollama.py            Ollama-compatible /api/*
  api_admin.py             admin areas: tools, settings (incl. draft), self-check, connect/remote, backups, model manager
                           (each api_*.py has register(app, deps); deps = the shared objects and helpers)
  settings.py              every setting once; cli.py, supervise.py, takeover.py and the page's settings read this table
  cli.py                   terminal chat, set-password, main() and the CLI modes
  server.py                uvicorn's part: handing the port to an update, stopping without cutting replies off
  takeover.py              keeps the engines running during an update (Windows PC): offer, wish/recipe (same engine?), take
  handover.py              keeps the port open during an update: Door (accepts connections), the installers' helper
  state.py                 objects set at start (KB, TOOLS, FILES, SETTINGS, READ_URL_ANY):
                           always `from . import state as shared` and `shared.KB`, never `from .state import KB`
  setup_info.py            engine-pick, recommend, hardware, vision for the installers (standard library only)
  install_settings.py      config.json as both installers write it: what an update keeps is decided only here
  paths.py                 HERE = the app folder (static/, office_tools/, default data paths)
office_tools/*.py        Bundled server tools in plugin format, loaded as built-ins (make_file, analyze_table, spreadsheets, reports, workbook, dashboard, inspection, preserve, audit, insights, charts, convert)
                         _numbers.py: whether a dot marks thousands (25.000 in Vietnamese) and what separates the cells of a CSV file;
                         read numbers in tables only through it
static/index.html        Chat page markup with all panels (Settings, Models, Knowledge, Users, Connect, Usage, Assistants)
static/app.css           The chat page's styles; it and the scripts are served with Cache-Control: no-cache
static/app-*.js          The chat page's script, one classic script per area, loaded in the order index.html lists:
                         core (storage, state, helpers, api()), sheets (sheets, menus, questions, icons), experience, organize, messages, memory, send, voice (speech input), export
                         (Markdown/PDF), settings, knowledge, tools, connect, usage, selfcheck, models, accounts,
                         main (start-up). One global scope: code that runs
                         while a file loads may only use names from files above it (tools/check_page.js checks)
static/login.html        Username/password sign-in, with the second step's code when the account asks for one
static/app.webmanifest, sw.js, icon-*.png, apple-touch-icon.png   Home-screen app; served as /manifest.webmanifest
                         and /sw.js (public, no-cache); sw.js only answers page loads and caches nothing
static/vendor/           Bundled JS/CSS (replace from npm, don't edit)
windows/install.template.ps1  Installer source (payload placeholder); PC mode + server mode (Install-ServerParts: Caddy, WinSW, ACLs, firewall)
windows/build.py         Embeds app files as base64 zip → dist/install.ps1 (ASCII + CRLF enforced)
windows/supervise.py     Outer watchdog (both OSes): starts llm_server.py from config.json, restarts on crash;
                         POSIX: server in its own process group, leftovers (engines of a crashed server) killed
windows/tray.py          Tray: open/start/stop/restart, tooltip, notifications, engine updater, boot checkmark
windows/run.ps1          Starts supervise.py if the server isn't up; -OpenBrowser
windows/stop.ps1         Kills supervisor first, then server, then engines; -All also the tray
windows/enable-boot.ps1  Registers/removes the S4U boot task (self-elevates); sets start_at_boot
windows/enable-phone.ps1 Tailscale setup + `tailscale serve --bg <port>`; -Off
windows/enable-lan.ps1   host 0.0.0.0 + firewall rule (Private); -Off
windows/set-password.ps1 Admin password via CLI
windows/measure.ps1      Stops the server, runs `llm_server.py measure`, starts it again; -Save
windows/uninstall.ps1    Removes services/task/firewall/serve/shortcuts; asks before deleting data (both folders)
linux/install.template.sh  Linux installer source (payload placeholder): desktop + server mode (systemd, Caddy, users)
linux/build.py           Embeds app files (tar.gz, base64 here-doc) -> dist/install.sh (LF, 0755)
linux/run.sh, stop.sh    Start/stop for every Linux mode (systemctl / setpriv fallback / user unit / background)
linux/set-password.sh, measure.sh, uninstall.sh   As on Windows; server: runs as llmserver / removes units, keeps data unless asked
dist/                    Built installers; ignored by Git. GitHub offers them as downloads (newest.yml, release.yml)
tests/conftest.py        Server fixture (real processes, temp folders), fakes, sample docs (incl. a tiny PDF writer)
tests/fakes/             fake_llama_server.py, fake_hf.py, fake_search.py, fake_tailscale.py
tests/test_chat.py       Chat, files, queue/parallel, Ollama, embeddings, engine flags, settings
tests/test_shared_context.py  Booking context by the usual reply length, paused replies
tests/test_long_waits.py  Signs of life for waiting apps, apps that stop reading, estimated wait
tests/test_overflow.py    Second GPU or second server takes the overflow
tests/test_auth.py       PC-only default, sessions, lockout (slow), keys, members, limits, private chats
tests/test_access.py     Which addresses are for everybody; all others must refuse members and app keys
tests/test_search_models_kb.py  Web search loop, model manager, knowledge base
tests/test_library.py    Whole documents in a chat: what is offered, long ones in parts, figures from spreadsheets, names
tests/test_scans.py      Scanned pages: read by the chat model or Windows OCR, giving way to chats, old databases
tests/test_folders.py    Watched folders, collections shared with members, links to replaced files, notes on rows left out
tests/test_passages.py   How documents are split: headings, tables, PDF pages, index upgrade
tests/test_knowledge_mcp.py  Document search on /mcp: what a real MCP client finds, and who may search what
tests/test_ops.py        Watchdogs, supervisor, tray logic + engine updater, installer build, PowerShell parse
tests/test_ui.py         Playwright smoke tests (marker: browser)
tests/test_backups.py    Documents shared by all backups, restore, damage, space
tests/test_server_mode.py  Proxy port, password rules, lockout persistence, VRAM presets, backups/restore, service supervisor
tests/test_chat_tools.py  Every tool is described wherever it has to be, and each lookup works in a plan
tests/test_tools.py      App tools pass-through (OpenAI, Ollama, OpenAI SDK), server tools, plugins, permissions, calculator, read_url
tests/test_spreadsheets.py  Retained file transforms, reconciliation, safety and API tests
tools/benchmark_requests.py  Everyday Office requests (tests/office_requests.py) from start to finish with a real model
tools/benchmark_mcp.py   How often a real model picks the right /mcp tool and fields (tests/mcp_requests.py), new or --classic
tests/test_office_catalog.py  The /mcp tools: one working call per request, near misses, older names, limited members
tools/benchmark_office.py  Deterministic exports and optional bilingual tool selection
tests/test_workbook.py      XLSX tool regression checks. Generated cases live in tools/workbook_cases.py
tests/test_office_tools.py  Office tools (files read back), FileStore, downloads owner-only end to end
tests/test_number_styles.py  Amounts like 25.000 in every tool, Office step and the calculator
tests/test_vision_file.py  Which vision file belongs to a model (server and both installers)
tests/test_install_settings.py  What an update keeps in config.json: the rules and each installer's own step
tests/test_office_split.py  Which chat requests run Office steps and which ones normal chat answers (page-like requests)
tests/test_draft_selfcheck.py  Draft model (when/why not, flags, Settings, fallback) and every self-check
tests/test_takeover.py   Engines passed on to the next server, loaded again when something changed, never left behind
tests/test_handover.py   Port kept open while servers are replaced, closed installer, apps wait for a loading model
tests/test_robustness.py Hostile or slow web pages, page policy, indexing, embedding engine, backup and service recovery
tests/test_throughput.py Embedding queue (combining, splitting, limits, hang-ups), prompt cache budget, database work off the loop
tests/test_units.py      Fast unit tests for helpers (no servers): think splitting, file extraction, chunking,
                         DuckDuckGo parsing, host/origin checks, sessions, passwords
tests/test_linux_cpu.py  CPU engine flags, CPU presets/fit labels, engine-pick (release names), tray CPU build,
                         install.sh payload + shellcheck, full desktop install/update/uninstall with a fake engine (slow),
                         supervisor kills a crashed server's engines
tools/packages.py        Installs requirements.txt in the versions of constraints.txt for both installers (get before the stop,
                         then install; restore)
tools/lock.py            Writes constraints.txt (exact versions, uv); --upgrade raises them
tools/rollback.py        Trial start, backup before an update, app swap, undo, waiting for idle/healthy (both installers)
tools/check.py           One command for "done": ruff, PowerShell rules, both builds, page script load order
                         (node), bash/shellcheck, tests
tools/check_page.js      Loads the page scripts in index.html's order with a stub DOM; fails on load errors
tools/check_ps.py        ASCII + bracket checks for .ps1 files
ruff.toml                Style check config (pyflakes + syntax errors only)
.github/workflows/check.yml  GitHub check on every pull request and push to main: tools/check.py + browser tests
.github/workflows/install-tests.yml  Real installs on GitHub: Linux server mode under systemd and Windows Server
                         mode (services + Caddy), CPU engine + tiny model, then tools/smoke_test.py. Manual,
                         weekly, and on pull requests that touch windows/, linux/, the packages or the smoke test
.github/workflows/newest.yml  After the checks pass on main: both installers as the prerelease "newest"
.github/workflows/packages.yml  Mondays: tools/lock.py --upgrade as a pull request, with its checks started
tools/smoke_test.py      Checks an installed server from outside (health, chat, stream, Ollama, sign-in over HTTPS)
.claude/                 settings.json (allowed commands) + commands/ (check, test, build-installer, verify-*)
README.md                User-facing docs for every feature
```

## Architecture notes

- **Request path**: middleware `guard` → `Auth.allowed()` sets `request.state.user/client/via`
  (`local` = loopback without forwarding headers and not cross-site = admin; `key`; `session`) → admin-only check
  (`ADMIN_PATHS`, KB mutations; keys never pass) → endpoint → `enforce()` member limits →
  `GenerationService` → scheduler (`max_queue` 64 → 503) → worker thread runs the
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
- **Web search page fetches** go through `safe_get()`: http(s) only, every DNS answer must pass
  `public_ip()` (no loopback/private/link-local/CGNAT-Tailscale/…, incl. IPv6-wrapped), the
  connection is pinned to the checked IP (Host + SNI kept), redirects followed by hand (≤5) and
  re-checked, no system proxy. Never fetch a URL from the web with plain `httpx.get`.
- Other env overrides (used by tests): `HF_ENDPOINT`, `BRAVE_ENDPOINT`, `DDG_ENDPOINT`,
  `LLM_TAILSCALE`, `LLM_INSTALL_DIR` (supervise.py), `LLM_GITHUB_API` (tray), `LLM_NEW_PASSWORD`,
  `LLM_FETCH_ALLOW_PRIVATE` (`ip:port` list that `safe_get` may fetch although private; tests only).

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
- **Limits are enforced server-side**; knowledge-base edits are admin-only; keys never manage keys/users.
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
- **A new chat tool** has a row in `TOOLS` (`chat_tools.py`): when a plan runs it, what is expected of it, how long its result
  holds, whether it saves a file. The tool itself is a `Tool` in `builtin_tools.py` or a file in `office_tools/`. One that
  finds sources for the answer to cite is a class in `lookups.py` instead, with its words for the page in `lookupWords`
  (`static/app-tools.js`). No other file needs its name. `tests/test_chat_tools.py` fails when a place is missing.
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
