# CLAUDE.md — llm_server

A self-hosted LLM server for a machine with an NVIDIA GPU, or CPU only. **Main target: a cloud GPU VM
running Windows Server at a public HTTPS address** (server mode: Windows services, Caddy, backups).
Also supported: a Windows 10/11 PC (built for an RTX 3070, 8 GB) shared over the home network or
Tailscale (PC mode), and **Linux** (Ubuntu 22.04/24.04: server mode with systemd + Caddy, or desktop
mode for one user). **CPU mode** (no NVIDIA GPU, `-ngl 0`) on both. Written from scratch around the
official llama.cpp server binary; ships as single-file installers (`dist/install.ps1`, `dist/install.sh`).

> **Status: feature-complete, never run on real Windows, Windows Server or a real GPU.** Tested against
> fakes (`tests/fakes/`). The Linux installer (server mode, as root, in a container without systemd)
> was run end to end with the real llama.cpp CPU engine (b13528), real Caddy 2.11.9 with `tls internal`,
> and the real CPU preset (Qwen3.5-4B Q4_K_M + mmproj-BF16 + nomic-embed Q8): docs/web tool calls,
> thinking, images, embeddings/KB all work; ~8 tok/s on 4 vCPUs. All 17 preset file names exist on HF. Expect first-run
> issues in the PowerShell scripts, tray app, scheduled task, systemd itself and anything
> model-specific. Start with `/verify-windows` (see "What's left to do").

## Commands

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m playwright install chromium            # once, for browser tests
python -m pytest                                 # everything (~3.5 min): 89 API + 5 browser tests
python -m pytest -m "not browser and not slow"   # fast subset
python -m pytest tests/test_units.py             # helper unit tests only (~1 s)
python windows/build.py                          # REQUIRED after any change -> dist/install.ps1
python linux/build.py                            # REQUIRED after any change -> dist/install.sh
python tools/check_ps.py                         # PowerShell 5.1 static checks
shellcheck -S warning linux/*.sh                 # Linux scripts (the tests run it too if installed)
python llm_server.py serve --model echo --config ./dev/config.json   # dev server, no GPU
# Real engine without GPU: --llama-server <llama.cpp CPU build>/llama-server --model x.gguf --device cpu
```

Slash commands (`.claude/commands/`): `/test [pytest args]`, `/build-installer`, `/verify-windows`, `/verify-server`, `/verify-linux`.
Always use a separate `--config` per dev/test server: `accounts.db` lives next to it.

## What it does

- **Chat web app** (`/`): streaming chat, Markdown/code highlighting, reasoning panel
  (`<think>`), Thinking toggle, image input (vision), file attachments (PDF/DOCX/XLSX/text →
  text in context), edit/retry/copy/continue, read-aloud (browser voices), long-chat memory
  (summarizes old messages at ~75 % of context), assistants (saved presets), usage meter.
- **Tools** (Tools toggle, on by default; `server_tools` in the API): server tools run in-process:
  built-in `calculator` (AST, no eval), `get_datetime` (user's time zone from the browser),
  `read_url` (only links the user wrote; SSRF-safe `safe_get`), plus plugins = `*.py` files in
  `<data>/tools` (NAME/DESCRIPTION/PARAMETERS/run(args, ctx)); admin switches each on/off
  (`tool_settings`), members get `limits.tools`. **App tools**: OpenAI `tools`/`tool_choice` (and
  Ollama `/api/chat` `tools`) pass through to llama-server; calls go back with
  `finish_reason: "tool_calls"`.
- **Web search** (Web toggle): model decides via a `web_search` tool; Brave API if a key is set,
  else DuckDuckGo HTML scraping; top pages fetched; cited as [n] with sources.
- **Knowledge base** (Docs toggle): admin uploads files into collections; chunked (~900 chars,
  PDF pages kept), indexed by embeddings (numpy cosine) + SQLite FTS5, fused with RRF; model
  calls `search_documents`; citations link to the file/page.
- **Accounts**: one admin (the PC itself is always admin, no login) + members with
  username/password, private server-side chat history, per-member limits (messages/day,
  tokens/day, Web, Docs + allowed collections, uploads, Thinking).
- **API for apps**: OpenAI-compatible `/v1/*` (chat, models, embeddings, `web_search` and
  `knowledge_base` extensions, `/v1/kb/search`); Ollama-compatible `/api/chat|generate|tags|
  show|ps|embed|embeddings|version`. Per-app keys owned by a user; CORS on.
- **Server mode** (`install.ps1 -ServerMode -Domain x`): LLMServer + LLMCaddy Windows services
  (WinSW wrappers, virtual accounts `NT SERVICE\<id>`), Caddy HTTPS with automatic certificates,
  server on 127.0.0.1 only with a second **proxy port** (8001) for Caddy, Python/VC++ runtime from
  official installers (no winget), model/ctx/slots from VRAM (`recommend`), separate data folder
  (`-DataDir`, `data-dir.txt`), daily zip backups (`Backups`), 12-char passwords, lockouts in SQLite.
- **Linux** (`dist/install.sh`): server mode = systemd units `llm-server` (user `llmserver`, runs
  `supervise.py` with `LLM_SERVICE=1`) + `llm-caddy` (user `llmcaddy`, only CAP_NET_BIND_SERVICE),
  `/opt/llm-server` + `/var/lib/llm-server` (or `--data-dir`); desktop mode = systemd user unit or
  `run.sh`. Same config.json, presets, backups, passwords. No tray.
- **CPU mode**: no `nvidia-smi` (or `-Cpu`/`--cpu`) -> llama.cpp CPU build, config `device: "cpu"`
  (-> `--device cpu` = `-ngl 0`), optional `threads`; presets from RAM + physical cores (`CPU_PRESETS`).
- **Ops**: model manager (search Hugging Face, VRAM fit labels, resumable downloads,
  switch/delete), parallel replies (default 2 slots, 16K unified KV), usage stats (SQLite),
  watchdog (engine + server process), start-before-login scheduled task, tray icon
  (status, GPU memory, notifications, engine updater), Tailscale phone access, home-network
  access with firewall rule.

## Tech stack

- **Python 3.10+**: FastAPI + uvicorn, httpx, sqlite3 (FTS5), numpy; pypdf, python-docx,
  openpyxl; pystray + Pillow (tray). Tests: pytest + Playwright.
- **Engine**: official llama.cpp `llama-server(.exe)` (CUDA or CPU build from GitHub releases; Linux:
  `llama-<tag>-bin-ubuntu-cuda-<12.8|13.5>-x64.tar.gz` + `cudart-...` next to it via `$ORIGIN`, or
  `...-bin-ubuntu-x64.tar.gz`; names in `engine_asset_names`, verified against b13528), child
  process on a free localhost port, spoken to via its OpenAI API. A second instance with
  `--embeddings` runs nomic-embed-text-v1.5 (Q8). `.py` engine paths are run with Python
  (used by the test fake).
- **Default model**: `unsloth/Qwen3.5-9B-GGUF` → `Qwen3.5-9B-Q4_K_M.gguf` + `mmproj-BF16.gguf`
  (fallback `mmproj-F16.gguf`). Qwen3.5 small models default to thinking **off**.
- **Frontend**: vanilla JS, no build step: `static/index.html` + `static/login.html`; vendored
  offline libs in `static/vendor/` (marked, DOMPurify, highlight.js, qrcode-generator).
- **Windows glue**: PowerShell 5.1, Task Scheduler (S4U), WScript.Shell shortcuts, winget /
  python.org for Python, curl.exe downloads.
- **Linux glue**: bash, systemd, setpriv (no-systemd fallback), the system Python 3.10+ + venv, curl.
- Only the llama.cpp engine (plus `echo` for tests) is supported. The old llama-cpp-python and
  transformers backends were removed in the Dec 2026 cleanup; `--model x.gguf` without
  `--llama-server` now fails to load with a message that says so.

## File structure

```
llm_server.py            The whole server (~4.4k lines). Sections, in order:
                           backends (Echo, LlamaServer + _ENGINES) · ModelHolder (bg load + engine watchdog)
                           web search + safe_get · knowledge base · tools (Tool, starter tools, ToolRegistry, stream_with_tools)
                           Scheduler (slots/queue) · file extraction · VRAM presets + model manager (HF) · Backups · Stats · EmbedHolder · Ollama helpers · Accounts + Auth
                           build_app() (middleware + all endpoints) · terminal chat · main()/CLI
static/index.html        Chat UI with all panels (Settings, Models, Knowledge, Users, Connect, Usage, Assistants)
static/login.html        Username/password sign-in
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
windows/uninstall.ps1    Removes services/task/firewall/serve/shortcuts; asks before deleting data (both folders)
dist/install.ps1         Generated — never edit by hand
linux/install.template.sh  Linux installer source (payload placeholder): desktop + server mode (systemd, Caddy, users)
linux/build.py           Embeds app files (tar.gz, base64 here-doc) -> dist/install.sh (LF, 0755)
linux/run.sh, stop.sh    Start/stop for every Linux mode (systemctl / setpriv fallback / user unit / background)
linux/set-password.sh, uninstall.sh   As on Windows; server: runs as llmserver / removes units, keeps data unless asked
dist/install.sh          Generated — never edit by hand
tests/conftest.py        Server fixture (real processes, temp folders), fakes, sample docs (incl. a tiny PDF writer)
tests/fakes/             fake_llama_server.py, fake_hf.py, fake_search.py, fake_tailscale.py
tests/test_chat.py       Chat, files, queue/parallel, Ollama, embeddings, engine flags, settings
tests/test_auth.py       PC-only default, sessions, lockout (slow), keys, members, limits, private chats
tests/test_search_models_kb.py  Web search loop, model manager, knowledge base
tests/test_ops.py        Watchdogs, supervisor, tray logic + engine updater, installer build, PowerShell parse
tests/test_ui.py         Playwright smoke tests (marker: browser)
tests/test_server_mode.py  Proxy port, password rules, lockout persistence, VRAM presets, backups/restore, service supervisor
tests/test_tools.py      App tools pass-through (OpenAI, Ollama, OpenAI SDK), server tools, plugins, permissions, calculator, read_url
tests/test_units.py      Fast unit tests for helpers (no servers): think splitting, file extraction, chunking,
                         DuckDuckGo parsing, host/origin checks, sessions, passwords (~1 s)
tests/test_linux_cpu.py  CPU engine flags, CPU presets/fit labels, engine-pick (release names), tray CPU build,
                         install.sh payload + shellcheck, full desktop install/update/uninstall with a fake engine (slow),
                         supervisor kills a crashed server's engines
tools/check_ps.py        ASCII + bracket checks for .ps1 files
.claude/                 settings.json (allowed commands) + commands/ (test, build-installer, verify-windows)
README.md                User-facing docs for every feature
```

**Installed layout**: program folder (`%LOCALAPPDATA%\LLMServer` PC, `C:\LLMServer` server) and data
folder (`-DataDir`; same folder by default on a PC, `C:\LLMData` on a server; named in `data-dir.txt`
when separate; `supervise.py`/`tray.py`/every `.ps1` read it). Program: `app\`, `venv\`, `engine\`,
`caddy\` + `llmserver-service.exe/.xml` (server). Data: `models\`, `knowledge\`, `logs\`, `config.json`,
`accounts.db`, `backups\`, `caddy\` (server). Original single-folder layout: `app\` (server, static, tray, supervise),
`venv\`, `engine\` (+ `VERSION.txt`), `models\` (+ `<owner>__<repo>\`, `embeddings\`),
`knowledge\` (`files\<collection>\`, `knowledge.db`), `logs\` (`stats.db`, `llama-server*.log`,
`server.*.log`, `watchdog.log`, `watchdog-state.json`, `tray.log`), `config.json`,
`accounts.db`, `*.ps1`.

**config.json keys**: host, port, ctx, parallel, max_tokens, llama_server, model, mmproj,
embed_model, api_key (legacy), api_keys[] (id, name, prefix, sha256 hash, user, created),
password_hash (mirror of the admin's, read by setup scripts), session_secret, brave_api_key,
start_at_boot; server mode: server_mode, domain, public_url, proxy_port; backup_dir, backup_keep,
backup_hour; device (gpu | cpu), threads, gpu_layers (optional); tool_settings {name: {enabled}},
read_url_any_link.

**Linux layout**: server `/opt/llm-server` (root-owned: `app/`, `venv/`, `engine/`, `caddy/caddy` +
`Caddyfile`, `*.sh`, `server-mode` marker, `data-dir.txt`), data `/var/lib/llm-server` (0711, llmserver;
everything inside 0700/0600; `caddy/` owned by llmcaddy), units in `/etc/systemd/system/`. Desktop:
`~/.local/share/llm-server` (data in the same folder unless `--data-dir`), unit in `~/.config/systemd/user/`.

## Architecture notes

- **Request path**: middleware `guard` → `Auth.allowed()` sets `request.state.user/client/via`
  (`local` = loopback without forwarding headers and not cross-site = admin; `key`; `session`) → admin-only check
  (`ADMIN_PATHS`, KB mutations; keys never pass) → endpoint → `enforce()` member limits →
  `Scheduler.stream()` (semaphore = slots, `max_queue` 16 → 503) → worker thread runs the
  backend (or `stream_with_tools` when Web/Docs/Tools or app tools are on) → SSE; `rec()` logs usage per user.
- Backends yield **str** pieces plus **dict** metadata (`usage`, `tokens_per_second`,
  `finish_reason`, `tool_calls`, `search`). Reasoning is normalized to `<think>…</think>`;
  the UI's `splitThink` handles one think block per tool round.
- **Tool loop** (`stream_with_tools`): up to 3 server tool rounds, the 4th must answer; results
  numbered globally; SSE `{"search": {...}}` events (kind `web` | `docs` | `tool`). A call to an app
  tool ends the request (only the app's calls of that round are returned, `finish_reason
  tool_calls`); app tool with a server tool's name wins; pure pass-through leaves messages alone.
  `tool_choice` required/named → only app tools, plus a system line (llama.cpp b13528 doesn't force
  the call with Qwen3.5). Last message `role: tool` → endpoint `tool result`, not counted as a message.
- **Plugins** (`ToolRegistry`): imported at start and on `POST /api/tools/reload`; any failure is a
  `problems` entry, never a crash; run in a daemon thread with `join(timeout)` (a stuck call keeps
  running), output capped; no `__pycache__` written into the data folder. No shell/code tool on purpose.
- **Engines**: every llama-server process is in `_ENGINES` from Popen until close, and
  `stop_all_engines()` runs in the lifespan shutdown (uvicorn re-raises SIGTERM, so atexit is
  unreliable). `ModelHolder.switch()` = deliberate restart (resets watchdog); `_respawn()` =
  watchdog restart (status flips to "loading" immediately). `/health` exposes `engine_pid`.
- **Watchdogs** (engine in ModelHolder, process in supervise.py): max 5 restarts / 10 min,
  backoff 5,15,30,60,120 s, then give up (supervisor exits 0 so Task Scheduler won't loop).
  Test knobs: `LLM_WATCHDOG_INTERVAL`, `LLM_WATCHDOG_MISSES`, `LLM_WATCHDOG_BACKOFF`.
- **Chats**: JSON blob per (user, chat id) in `accounts.db`; UI saves whole chats with
  `PUT /api/chats/{id}` (promise-chained per chat; `_`-prefixed keys are client-only).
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
- **Backups** (`Backups`): zip per run (`config.json`, `accounts.db`, `stats.db`, knowledge db +
  files), SQLite online backup API, daily at `backup_hour`, catch-up at start if >26 h old,
  keep newest N by mtime. CLI `backup`, `GET/POST /api/backups`. KB paths stored absolute but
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

## Key decisions (and why)

- **Wrap the official llama-server binary** instead of llama-cpp-python: prebuilt CUDA wheels
  lag new architectures (Qwen3.5); no compiler or CUDA toolkit on the user's PC.
- **One-file installer, no admin rights** (boot task and firewall rule self-elevate once).
  Re-running = update: it merges all existing config keys and only overrides port/ctx/parallel
  when passed explicitly.
- **PC = admin without login**; other devices need a session or key; until a password or key
  exists, only the PC can use the server. Web pages on the PC aren't "the PC": cross-site
  requests and DNS rebinding never get admin trust (browser apps there use a key).
- **Tailscale Serve for remote access** (PC): server stays on 127.0.0.1, HTTPS, no port forwarding.
- **Server mode = Caddy + WinSW** (user chose a public address over Tailscale-only): Caddy for
  automatic HTTPS; WinSW because NSSM is unmaintained and pywin32 services are fragile in venvs.
  Each service runs as a virtual account; data folder ACL'd to it only. Cloud firewall is the
  user's job (docs: 443/80 open, RDP from own IP only).
- **Defaults from VRAM** (`VRAM_PRESETS`): 8 GB 9B Q4 16K×2, 12 GB 9B Q4 32K×2, 16 GB 9B Q8
  32K×4, 24 GB 27B Q4 32K×4, 40 GB+ 35B-A3B Q4 64K×4. Installer options win; updates keep model.
- **Model decides when to search** (Web and Docs) — user's choice; small models may under-use it.
- **Tools (user chose items 1–3 of the proposal; MCP later)**: app tools pass through (agent apps,
  n8n, Home Assistant, Open WebUI); server tools are Python plugins in the data folder, admin-only,
  in-process, on/off + per-member; starter tools calculator / get_datetime / read_url. Only enabled,
  permitted tools are offered (small models get confused by long lists). `read_url` only opens
  sites the user wrote (a page can't make the model exfiltrate the chat via a URL). Tools button
  on by default: with the real 4B, plain chats didn't trigger tool calls (§25 of TECHNICAL.md).
- **Defaults: 2 parallel replies, 16K context, unified KV** (`-np 2 --kv-unified`) so one
  conversation can still use the whole context; queue is first-come-first-served.
- **Limits enforced server-side**; hiding buttons in the UI is cosmetic.
- **Knowledge base edits admin-only**; keys can search but never modify, nor manage keys/users.
- **Chat history on the server per account** (privacy on shared browsers, PC↔phone sync).
- **Offline-capable** (vendored JS; DuckDuckGo fallback needs no key).
- Docker support was **removed** earlier; Linux is supported natively (install.sh), not via Docker.
- **Linux CUDA route: official prebuilt `ubuntu-cuda` tarballs** from llama.cpp releases (CUDA 13.5 with
  driver >= 580, else 12.8; driver >= 525 needed). No build from source, no Docker, no CUDA toolkit;
  the release's `cudart-*` tarball supplies libcudart/libcublas next to llama-server.
- **CPU presets favour small models** (2B/4B; 9B only with 12+ cores and 24 GB+): CPU speed is
  roughly memory bandwidth / model size (real Qwen3.5-4B Q4_K_M: ~8 tok/s on 4 vCPUs; 9B ~4.5).
- **Prompt cache capped** (`prompt_cache_mb`): llama-server's `--cache-ram` default (8 GB) grew the 4B
  engine from 9 to 12 GB RAM in a 12-minute load test; now RAM/8 (max 2 GB) on CPU, RAM/4 (max 8 GB)
  with a GPU, 0 for the embedding engine.
- **A failed web search drops the web tool** for the next round and tells the model not to guess;
  small models otherwise retried and invented "news". (They can still guess; see TECHNICAL §24.)

## Conventions and gotchas

- **PowerShell must run on Windows PowerShell 5.1**: ASCII only (BOM-less files are read as
  ANSI), CRLF (build.py enforces), no `?:`/`??`, native commands under
  `$ErrorActionPreference = "Continue"` (stderr otherwise becomes terminating errors),
  `ConvertTo-Json -Depth 10`, edit nested config.json via `python -c` rather than PowerShell.
- After changing anything in `windows/`, `static/` or `llm_server.py`: `python windows/build.py`.
- Ollama endpoints parse JSON without requiring a Content-Type (clients omit it).
- CSS needs `[hidden] { display:none !important }` (flex rules override `hidden`).
- Phone header is two rows below 800 px; Models moves into Settings on mobile.
- httpx won't send `Secure` cookies over http; tests copy the session cookie explicitly.
- Never log or return plaintext keys/passwords (keys: SHA-256; passwords: PBKDF2).

## What's left to do

**Linux verification done here (2026-12-20, container, no systemd/GPU, Hugging Face blocked):** server-mode
install as root with real llama.cpp CPU b13528 + Caddy v2.11.9 (`--tls-internal`), service users and
permissions, HTTPS streaming with gzip, sign-in, keys, embeddings, knowledge base, limits, lockout,
backup CLI + restore, engine/server crash recovery, update keeps model/embeddings, uninstall keeps data;
the CUDA 12.8 tarball path with a fake nvidia-smi (libs resolve except the driver's libcuda; CPU fallback).
**Still to verify on Linux**: systemd itself (units pass `systemd-analyze verify`), a real GPU + CUDA under
the `llmserver` user, Let's Encrypt certificates, Brave (no key), page fetching of search results
(this sandbox has no direct internet; DuckDuckGo results themselves worked), the 5 browser tests
(this workspace disables Playwright's browser download and has no browser).

**0. Real-world verification of server mode on a Windows Server GPU VM** (not yet done): WinSW
XML + stop path (Ctrl+C to supervisor, Ctrl+Break to server), `sc.exe config obj= "NT SERVICE\…"`,
CUDA under a virtual account, icacls, Caddy cert issuance + streaming through Caddy, VC++ runtime
install, all-users Python, 27B/35B-A3B GGUF file names and VRAM fit, WinSW SHA-256 to pin.

**1. Real-world verification on the target PC — run `/verify-windows`**
- Installer end-to-end on Windows 10/11 + RTX 3070; PowerShell has only been statically checked
  (the real-parser test runs automatically on Windows).
- File names/URLs from memory or inference: `mmproj-BF16.gguf`, `nomic-embed-text-v1.5.Q8_0.gguf`,
  llama.cpp release asset patterns, `--kv-unified`.
- Qwen3.5 9B behaviour: per-request `enable_thinking`, tool-calling quality (Web/Docs), VRAM fit
  with vision + 16K + 2 slots, real embeddings search quality (tests use hash vectors).
- Tray on Windows, S4U boot task + CUDA in a non-interactive session, tray stop/restart of a
  session-0 server, Tailscale Serve flow, firewall/UAC flows, live DuckDuckGo HTML, real HF API.

**2. Known gaps / tech debt**
- `llm_server.py` (~4.4k lines) and `index.html` (~2.2k) are big single files; split once the
  Windows behaviour is confirmed (cleanup item 3: package split, item 5: page into CSS/JS files).
- Ollama-only apps on other devices must send a key header (many can't).
- No UI for backups yet (API + CLI only); no restore command (manual copy, see README).
- No similarity floor in KB search (always returns top-k).
- Chats stored as whole JSON blobs (fine at home scale; images inflate them).
- Windows: a server that crashes hard (killed) can leave its engines running until the next stop
  (stop.ps1 / service stop cleans them); POSIX kills them through the process group.

**Tools, later**: MCP client connections (admin-configured servers such as Home Assistant, GitHub,
files; per-member permissions), `reasoning_content` as a separate field for API clients (today
`<think>` is inline in `content`, also next to app tool calls), a tool-use count in Usage.

**3. Suggested, not built** (user has seen these): restore command/UI, GPU guard
(pause while gaming), keep-awake, self-check report, prompt library, pinned/folder chats,
compare models, share chat link, memory about you, code runner, scheduled prompts, folder
watcher, webhooks, voice input, home-screen app (PWA), export chats.

## Working with the user

Always **recommend options and ask before building anything** (mark the recommended choice,
then build what they pick). The user writes briefly ("next", "ok") and often reads on a phone —
keep replies short. They run the installer and approve UAC prompts themselves.
