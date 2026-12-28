# llm_server — Technical Documentation

| | |
|---|---|
| **Source** | [v1.1.0](CHANGELOG.md) uses `DATA_FORMAT` 2. The v1.0.0 release used format 1. See [upgrade and recovery](INSTALL.md#updates-and-recovery). |
| **Target** | Main: Windows Server cloud GPU VM at a public HTTPS address (server mode). Also: Windows 10/11 PC with an NVIDIA GPU (PC mode, tuned for an 8 GB RTX 3070); Linux (Ubuntu 22.04/24.04) server or desktop; CPU-only machines on both systems |
| **Language** | Python 3.10+, vanilla JavaScript, Windows PowerShell 5.1, bash 5 |
| **Verification** | [Section 20](#20-known-limitations) says what hasn't been tried on real hardware. Sections 22 and 24–26 hold measurements. The workflows under `.github/workflows/` install both systems for real. |

Related documents: `README.md` (user guide), `CLAUDE.md` (developer/agent summary). This file lives in the
repository root next to them (github.com/harryhoang011288/llm_server); the installers don't include it.

---

## Contents

1. [Overview](#1-overview)
2. [System architecture](#2-system-architecture)
3. [Components](#3-components)
4. [Request lifecycle](#4-request-lifecycle)
5. [Security model](#5-security-model)
6. [Data model and storage](#6-data-model-and-storage)
7. [HTTP API reference](#7-http-api-reference)
8. [Streaming protocol](#8-streaming-protocol)
9. [Tool calling](#9-tool-calling)
10. [Knowledge base pipeline](#10-knowledge-base-pipeline)
11. [Model management](#11-model-management)
12. [Concurrency and performance](#12-concurrency-and-performance)
13. [Reliability: watchdogs](#13-reliability-watchdogs)
14. [Web client](#14-web-client)
15. [Windows integration](#15-windows-integration)
16. [Configuration reference](#16-configuration-reference)
17. [Testing](#17-testing)
18. [Build and release](#18-build-and-release)
19. [Troubleshooting](#19-troubleshooting)
20. [Known limitations](#20-known-limitations)
21. [Server mode: cloud VM setup guide](#21-server-mode-cloud-vm-setup-guide)
22. [CPU mode](#22-cpu-mode)
23. [Linux integration](#23-linux-integration)
24. [Measured: tool calls with the real Qwen3.5 4B](#24-measured-tool-calls-with-the-real-qwen35-4b)
25. [Measured: the 8-bit KV cache](#25-measured-the-8-bit-kv-cache)
26. [Draft model, self-check, voice input and engine tuning](#26-draft-model-self-check-voice-input-and-engine-tuning)
27. [Key decisions and ideas](#27-key-decisions-and-ideas)

---

## 1. Overview

llm_server turns one Windows or Linux machine, ideally with an NVIDIA GPU (CPU only works too,
slower: section 22), into a private, multi-user LLM service. On Windows it installs in one of two
modes (Linux has the same two, with systemd: section 23):

- **Server mode** (the main target): a cloud GPU VM running Windows Server, reached by everyone at
  a public `https://` address. The server runs as a Windows service behind **Caddy**, which gets
  and renews HTTPS certificates; data lives on a separate disk and is backed up daily.
- **PC mode**: a Windows 10/11 PC at home, shared over Tailscale or the home network, with a tray
  icon. Still fully supported, and the quickest way to test.

What it offers in both modes:

- a **web chat** for the household, usable from the PC, phones and laptops;
- an **OpenAI- and Ollama-compatible API** for other applications;
- **web search** and a **document knowledge base** the model can use as tools;
- **accounts** with private history and per-member limits;
- **operations tooling**: model manager, usage stats, watchdogs, tray icon, start-before-login.

The inference engine is the official **llama.cpp `llama-server`** binary (CUDA build, or the CPU
build without an NVIDIA GPU). llm_server
is a Python/FastAPI layer around it that adds everything else. The whole system installs from a
single self-contained PowerShell script (PC mode without administrator rights; server mode as
administrator, because it installs services).

### Design principles

| Principle | Consequence |
|---|---|
| Use the official engine binary | No compiler, CUDA toolkit or Python wheels for CUDA on the user's PC; new model architectures arrive with llama.cpp releases. |
| Secure by default | Server binds to `127.0.0.1`; only the machine itself is trusted; remote access requires a password session or API key and goes through HTTPS (Tailscale on a PC, Caddy on a server); proxied requests can never be the trusted local admin. |
| Self-contained and offline-capable | Vendored JavaScript, no CDN; web search from an index of its own (§9.3), and the DuckDuckGo fallback needs no key. |
| One installer, idempotent | Re-running updates the install and preserves all user data and settings. |
| Small footprint | One Python gateway, one or two engine processes (one more for each further GPU) and up to three Office workers; SQLite for all storage. |

---

## 2. System architecture

```mermaid
flowchart LR
  subgraph Clients
    B1[Browser on PC]
    B2[Phone / laptop]
    A1[Apps: OpenAI SDK, Ollama clients]
    A2["MCP clients (/mcp)"]
  end
  subgraph PC["Windows PC or server"]
    TS[PC: Tailscale Serve<br/>HTTPS :443]
    CAD[Server mode: Caddy<br/>HTTPS :443]
    FW[Windows Firewall<br/>optional LAN rule]
    subgraph LLM["llm_server (Python, FastAPI, port 8000; 8001 behind Caddy)"]
      MW[Auth middleware]
      API[REST + SSE endpoints]
      SCH[Scheduler<br/>slots + queue]
      TL[Tool loop<br/>web / docs]
      KB[(knowledge.db<br/>FTS5 + vectors)]
      ACC[(accounts.db<br/>users + chats)]
      ST[(stats.db)]
    end
    E1[llama-server<br/>chat model + vision]
    E2[llama-server<br/>embeddings]
    E3[llama-server<br/>one more per further GPU, optional]
    OFF[Office workers<br/>up to 3]
    WRK[Short-lived workers<br/>documents, plugins]
    SUP[supervise.py<br/>outer watchdog]
    TRAY[tray.py]
    TASK[Task Scheduler<br/>start before login]
  end
  WEB[(Web pages<br/>Brave / DuckDuckGo)]
  HF[(Hugging Face)]
  GH[(GitHub releases<br/>llama.cpp)]

  B1 --> MW
  B2 --> TS --> MW
  B2 --> CAD --> MW
  B2 -.LAN.-> FW --> MW
  A1 --> MW
  A2 --> MW
  MW --> API --> SCH --> E1
  SCH -.-> E3
  API --> TL --> E1
  TL --> WEB
  TL --> KB
  KB --> E2
  API --> OFF
  TL --> WRK
  KB --> WRK
  API --> ACC
  API --> ST
  API --> HF
  SUP --> LLM
  TASK --> SUP
  TRAY --> SUP
  TRAY --> GH
```

### Process model

| Process | Started by | Role |
|---|---|---|
| `pythonw supervise.py` | `run.ps1` (tray/shortcuts) or the boot task; in server mode the Windows service or systemd unit | Starts `llm_server.py`, restarts it on crash. Single instance via a file lock. |
| `python llm_server.py serve` | supervisor | HTTP server, auth, business logic, engine lifecycle. |
| `llama-server.exe` (chat) | llm_server | Chat model (+ `--mmproj` vision projector) on a random localhost port. |
| `llama-server.exe` (further GPUs) | llm_server | Optional (`gpus`): one more chat engine for each further GPU (§12). |
| `llama-server.exe` (embeddings) | llm_server | Embedding model, `--embeddings`, random localhost port. |
| Office workers (Python) | llm_server | One for every two processors, at least 1 and at most 3. They run the Office operations of the chat and of `/mcp`; only llm_server saves the files they make. |
| Document and plugin workers (Python) | llm_server | A fresh process for each job, at most 2 of each kind at once, with a time limit and 1.5 GiB of memory. They read uploaded documents and run installed plugins (`workers.py`). |
| `caddy` | a service of its own (server mode) | HTTPS on port 443, passed on to the proxy port (§5.1, §15.5, §23.2). |
| `pythonw tray.py` | Startup-folder shortcut / desktop shortcut | Tray icon, notifications, engine updates, boot-task toggle. |

The ports of the engines and the Office workers are bound to `127.0.0.1` and never exposed.

---

## 3. Components

### 3.1 `llm_server.py` and the `llmserver/` package

`llm_server.py` is the entry point the installers and scripts run (`serve`, `chat`, `set-password`, `measure`, …).
It also holds the names that the tests take from it. A script imports from the module in `llmserver/` itself.

| Module | Key classes / functions | Responsibility |
|---|---|---|
| `backends.py` | `Backend`, `EchoBackend`, `LlamaServerBackend`, `_ENGINES`, `ModelHolder` | Turn a chat into a stream of text pieces + metadata dicts (`Echo` fakes everything for development); track every llama-server process; background loading, status, switch, engine watchdog. |
| `websearch.py` | `web_search()`, `plan_queries()`, `search_brave()`, `search_ddg()`, `read_pages()`, `safe_get()` | Search providers, query planning (1–2 queries, dates for news), page reading behind the private-address guard. |
| `web_index.py`, `web_crawler.py`, `web_first.py`, `web_topics.py`, `web_head_start.py`, `robots.py`, `web_pages.py`, `web_scripts.py`, `web_ranking.py`, `web_answers.py`, `web_wikipedia.py`, `wikitext.py`, `web_settings.py`, `api_search.py` | `WebIndex`, `Crawler`, `CrawlerProcess`, `OwnSearch`, `score()` | The server's own web index: visits, storage, order, and whether its answer is enough (§9.3). |
| `web_wanted.py` | `wanted()`, `says()` | What kind of thing a question wants to know (a price, a year), and whether a text says it. |
| `web_text.py` | `html_to_text()`, `page_text()` | The readable text of a web page: no menus or scripts, one line for each row of a table. |
| `web_parts.py` | `choose()`, `compare()`, `model()` | Picks the pieces of the pages found that the model reads, by words and by meaning. |
| `plan_facts.py` | `fact_question()` | Knows a question about a fact, which is looked up before the model writes. |
| `citations.py` | `RealSources`, `real_sources()` | Takes out source numbers that no source has. |
| `grounding.py` | `rerank()`, `local_query()`, `select_evidence()` | Bounded evidence handling for document tools. |
| `knowledge.py` | `KnowledgeBase` | Collections, upload, background indexing, hybrid search. |
| `scans.py` | `ScanReader` | Has the chat model read scanned pages for the knowledge base, in the background. |
| `library.py` | `Library` | Whole documents and exact figures from the knowledge base for a chat: `read_document`, `analyze_table`. |
| `folders.py` | `FolderWatch`, `check()` | Keeps a collection in step with a folder on the server's machine. |
| `passages.py` | `blocks()`, `split()`, `passages()` | What a document is made of (headings, text, tables) and the passages the knowledge base searches. |
| `knowledge_mcp.py` | `search()`, `schema()` | Document search as a tool on `/mcp`. |
| `tools.py`, `tool_files.py`, `builtin_tools.py`, `tool_registry.py` | `Tool`, `ToolContext`, `AttachedFile`, `FileStore`, `ToolRegistry` | Tool limits and context, files tools read and write, calculator / get_datetime / read_url, plugin loading (data folder + `office_tools/`). |
| `chat_tools.py` | `TOOLS`, `about()`, `LOOKUPS` | What plans, checks, retries, saved plans and the registry know about each chat tool, one row a tool. |
| `lookups.py` | `WebSearch`, `SearchDocuments`, `ReadDocument` | The server's tools that find sources: definition, call, what the model reads, numbered sources, errors. |
| `sql_server.py`, `sql_tool.py`, `sql_lookup.py`, `api_database.py` | `SqlServer`, `Session`, `QueryDatabase`, `Lookup` | Read-only questions to the tables of a SQL Server: connection, login and its rights; what the model is offered; the `SELECT` and the answer; the settings (§9.5). |
| `accents.py` | `composed()` | Vietnamese letters whose accents are characters of their own, in texts and file names, as single letters. `office_tools/_accents.py` does it for Office files. |
| `tool_loop.py` | `stream_with_tools()` | Dispatches permitted server tools across rounds and returns app calls as `tool_calls`. |
| `scheduler.py` | `Scheduler`, `QueueFull` | Weighted admission, shared context, adaptive limit, thread bridge, cancellation. |
| `extract.py`, `raw_files.py` | `extract_text()`, `table_preview()`, `check_zip()`, `FileError` | PDF (pypdf), DOCX (python-docx), XLSX (openpyxl), text/code; first rows of big sheets; zip-bomb guard. Never trust the size a sheet gives (`<dimension>`): it is optional, and some programs always write `A1`. |
| `models.py` | `ModelManager`, `gpu_memory()`, `fit_label()`, presets, engine release picking | Hardware, VRAM/CPU presets, local models, Hugging Face search/files, resumable downloads. |
| `tailscale.py` | `remote_info()`, `set_sharing()` | Check the local Tailscale CLI and manage the desktop chat’s private HTTPS route. Preserve unrelated routes. |
| `accounts.py` | `Accounts`, `Auth`, `write_json()`, `update_json()` | Users, passwords, chats; identity (local/key/session), sessions, lockout; atomic settings writes. |
| `roles.py`, `api_roles.py` | `DEFAULT_LIMITS`, `clean_limits()`, `save()`, `limits_for()` | What a member may do, and named roles that set it for several members (§5.3). |
| `second_step.py`, `api_second_step.py` | `matching_step()`, `start()`, `check()` | The second sign-in step (§5.4). |
| `audit.py` | `ACTIONS`, `record()` | The admin log (§5.8). |
| `chat_store.py`, `chat_search.py` | `load()`, `write()`, `store()`, `MATCH` | Saved chats, one row per message, and the words a search reads. |
| `overflow.py` | `SecondEngine`, `Extra`, `Place` | An engine on each further GPU, and the scheduler's books for engines that take the overflow (§12). |
| `stats.py`, `embeddings.py`, `backups.py`, `ollama.py` | `Stats`, `EmbedHolder`, backups, `ollama_messages()`, `ThinkSplitter` | Usage log and daily usage; embeddings engine; daily backups; Ollama format conversion. |
| `api.py` | `build_app()` | Puts the app together from the parts below. |
| `api_guard.py` | `add_guard()` | Who may call what, request size, other websites. |
| `api_usage.py` | `Usage` | Daily limits (`enforce`, `check_member`) and what each request used. |
| `api_engines.py`, `api_requests.py` | `Engines` | Waiting for a loading model and embeddings; the files, tools and pictures a request names. |
| `api_monitor.py` | `register()` | `/health`, the Monitor page's numbers, `/metrics`. |
| `settings.py` | `SETTINGS` | Every setting once: option, default, what restarts for it (§16.1). |
| `server.py` | `Server` | uvicorn, handing the port to an update, stopping without cutting replies off. |
| `api_generation.py` | `GenerationResponse`, `collect` | Queue admission and disconnect handling for both APIs. |
| `api_accounts.py`, `api_kb.py`, `api_files.py`, `api_chat.py`, `api_ollama.py`, `api_admin.py` | `register(app, deps)` each | Endpoints per area: sign-in, chats, users, keys, stats, the page; knowledge base; files; OpenAI API; Ollama API; admin areas. |
| `cli.py` | `main()`, `serve()`, `set_password()` | `serve`, `chat`, `set-password` and the other CLI modes. |
| `measure.py` | `run()`, `long_document()`, `at_once()` | `measure`: tries reading steps and replies at once with the real model, to choose settings by (§12). |
| `state.py`, `paths.py` | `KB`, `TOOLS`, `FILES`, `DATABASE`, `SETTINGS`; `HERE` | Objects set at start (always `from . import state as shared`); the app folder. |

### 3.2 Web client (`static/`)

`index.html` (markup and panels), `app.css`, and the script split into classic scripts per area
(`app-core.js`, `app-sheets.js`, `app-experience.js`, `app-organize.js`, `app-progress.js`, `app-messages.js`, `app-memory.js`,
`app-send.js`, `app-voice.js`, `app-export.js`, `app-settings.js`, `app-knowledge.js`, `app-tools.js`, `app-database.js`, `app-connect.js`, `app-usage.js`,
`app-selfcheck.js`, `app-models.js`, `app-roles.js`, `app-accounts.js`, `app-workspace.js`, `app-main.js`, loaded in the order
`index.html` lists; one global scope, checked by `tools/check_page.js`); no build step; and `login.html`.
Home-screen app (§14.5): `app.webmanifest` (served as `/manifest.webmanifest`), `sw.js` (served as
`/sw.js`), `icon-192.png`, `icon-512.png`, `icon-maskable-512.png`, `apple-touch-icon.png`.
Vendored libraries in
`static/vendor/`: marked (Markdown), DOMPurify (sanitizing), highlight.js (+ GitHub light/dark
themes), qrcode-generator. See [section 14](#14-web-client).

### 3.3 Windows layer (`windows/`)

| File | Purpose |
|---|---|
| `install.template.ps1` | Installer logic; `build.py` embeds the app as a base64 zip payload → `dist/install.ps1`. |
| `supervise.py` | Outer watchdog (process level). |
| `tray.py` | Tray icon (pystray), notifications, engine updater, boot toggle. |
| `run.ps1` / `stop.ps1` | Start via supervisor / stop supervisor → server → engines (`-All`: tray too). |
| `enable-boot.ps1` | Register/remove the start-before-login scheduled task. |
| `enable-phone.ps1` | Tailscale setup and `tailscale serve`. |
| `enable-lan.ps1` | LAN binding and firewall rule. |
| `set-password.ps1` | Admin password via CLI. |
| `measure.ps1` | Stops the server, runs `llm_server.py measure`, starts it again. |
| `uninstall.ps1` | Removal with optional data retention. |

---

## 4. Request lifecycle

```mermaid
sequenceDiagram
  participant C as Client
  participant M as guard middleware
  participant A as Auth
  participant E as Endpoint
  participant G as GenerationService
  participant S as Scheduler
  participant W as Worker thread
  participant L as llama-server
  C->>M: POST /v1/chat/completions
  M->>A: allowed(request)
  A-->>M: user, client, via (local | key | session)
  M->>M: admin-only path check
  M->>E: forward
  E->>G: prepare(request, context)
  G->>G: permissions, model, tools, quota
  G->>S: slot(ticket)
  S->>S: queue full? -> 503
  S->>S: await permit and context capacity
  S->>W: run backend / tool loop
  W->>L: POST /v1/chat/completions (stream)
  L-->>W: SSE deltas (reasoning_content, content, tool_calls, usage)
  W-->>S: text pieces + metadata
  S-->>G: async pieces
  G-->>E: typed events
  E-->>C: SSE chunks (OpenAI format + search events)
  G->>G: record usage (stats.db)
```

Key properties:

- **Deadlines** apply separately to each llama.cpp call, including tool follow-ups. The first
  deadline includes connecting and reading headers. Text, reasoning and tool fragments count as
  progress. Heartbeats and timing-only frames do not. Neither queue waits nor tool execution
  consume the inference budget. HTTP 504 signals a timeout before a non-streamed reply.
- **Cancellation**: if the client disconnects, the async generator's `finally` sets a cancel
  event; the worker stops reading and closes the engine connection, which makes llama-server
  stop generating.
- **Thread bridge**: backends are blocking iterators run in a worker thread; pieces are passed to
  the event loop with `loop.call_soon_threadsafe`. A semaphore limits each stream to 32,768
  pending pieces, including callbacks waiting to run. So the model writes a reply to its end and is free for the next
  one even if the app reads slowly or not at all. Closing a stream wakes a blocked worker.
- **Metadata**: backends yield `dict`s alongside text: `usage`, `tokens_per_second`,
  `finish_reason`, `tool_calls`, `search`.
- **Reasoning normalization**: llama-server's `reasoning_content` deltas are wrapped as
  `<think>…</think>` in the text stream, so every client sees one format.

---

### Long waits

Apps and proxies often give up on a connection that stays silent for a minute. A streaming request therefore gets a sign
of life when nothing else was sent for ten seconds (`LLM_ALIVE_SECONDS`): in the queue, while a long prompt is read, during a tool
or while its reply is paused. It is an SSE comment (`: waiting`), which clients skip, or in the Ollama API a chunk with
empty text. The first one sends the headers, so an error after that arrives in the stream. A request without `stream`
gets nothing until its answer is complete: apps that may wait long should stream or allow for it in their timeout.

An app that takes no data for five minutes (`READER_SECONDS`) is disconnected, which frees its seat and the memory of
its reply.

### Optional chat queue events

For streaming `POST /v1/chat/completions`, set `queue_updates` to `true` to receive
`data: {"queue_position":2,"wait_seconds":40}` and subsequent position changes on the same stream.
`wait_seconds` is a rough estimate from how long the last 32 rounds held the model, and is missing until there is one.
Positions start at one and exclude active requests. Immediate admission skips these
events. A full queue still returns HTTP 503. After a position event has started
the response, shutdown expiry sends a stream error and `[DONE]`. Omitting the
option preserves the usual stream format.

## 5. Security model

### 5.1 Identity resolution (`Auth.allowed`)

Evaluated for every request except `/login`, `/logout` and `/static/*`:

| Order | Condition | Identity | `via` |
|---|---|---|---|
| 1 | A valid bearer or X-API-Key credential, including on loopback | Key owner with applicable scopes | `key` |
| 2 | A trusted local request without a recognized key. Invalid sk-local credentials and explicit MCP credentials cannot claim local trust. | Admin | `local` |
| 3 | `llm_session` cookie with valid HMAC, unexpired, matching `token_version`, user not disabled | That user | `session` |
| — | Otherwise | Rejected: `GET /` → redirect to `/login`; a loopback request refused only because of §5.6 → `403`; other API requests → `401` | — |

Requests forwarded by Tailscale Serve arrive from loopback **with** forwarding headers, so they
are never treated as local.

**Office execution.** Both chat and the authenticated `/mcp` route dispatch authorized
operations to a supervised Python child on `127.0.0.1:8002`. The gateway reserves the
socket and passes it to the child. Only the child accepts requests there. See
[private worker](OFFICE_MCP.md#private-worker) for configuration and recovery.

`/mcp` (`office_endpoint.OfficeEndpoint`, MCP SDK 2.x) builds one stateless server per POST. It lists the
flat tools of `office_catalog.TOOLS`: `resolve()` turns a call into one operation and its arguments,
then the same permission check, worker and result check run as in chat. A call that names an older tool
or its `mode` takes the older path, and `?tools=classic` lists those (the sample client `tools/office_agent.py` uses it).
`?tools=` also narrows the list and the calls to the named areas (`office_pool.AREAS`) or tools, and tool calls
are limited per account in a 60-second window (`mcp_calls_per_minute`, default 120, 0 = off;
refused calls return `RATE_LIMITED`). `cli.log_tool_calls` prints the one-line audit record that
`invoke` writes for every Office tool call and the endpoint writes for a document search.

The endpoint offers two independent groups. The Office tools need file storage, uploads and, on a scoped
key, `scopes.MCP_OFFICE`. `search_knowledge_base` (`knowledge_mcp.py`) needs a collection from
`allowed_collections` and, on a scoped key, `knowledge:search`. With neither group the answer is 403.
Every call checks its group again. The search runs through `api_kb.find_passages`, which it shares with
`POST /v1/kb/search`, so quota, key limits and usage (`kb search`) are the same. The result then gets the
evidence rules of web chat (`grounding.select_evidence`, `source_excerpt`), up to 10,000 characters.

For Excel, `office_excel.py` separates the named source and polite phrasing from the
operation. The language, style and filter parsers use normalized English or Vietnamese
cues and retain original identifiers and values. A formula assignment needs an explicit
destination. Grouped calculations and exports share the typed predicate parser in
`office_excel_filters.py`, with the words for a comparison and for rows to leave out from
`office_comparisons.py`. A CSV file takes the same filters. The words for an order come from `office_sorting.py`. Values and
headers of several words get their quotation marks from the attached table (`office_values.py`: Thành phố là Hà Nội), and “trên 5 triệu” is read as 5000000.
`office_change.py` reads a change to one cell (“Mark 1003 as paid”) or a new column with a part of another one, and `office_asked.py` the rows that a request names by values, amounts and dates of the attached table, and `office_periods.py` the days, months and quarters in it. A plain
group total or mean on a fully shown upload can still use normal chat’s table helper. Filtered groups stay in the Office planner.
Single-sheet calculations can evaluate supported arithmetic with the bounded Excel
reader. Direct MCP clients still opt in to arithmetic explicitly.
`office_excel_router.py` can identify an operation before every input is known. A batch edit
still requires a complete host-bound plan. For uncertain calculations, the sample client's
`tools/office_shortlist.py` prioritizes the permitted read-only analysis mode. `office_excel_followup.py` resolves a
reference against the preceding user request and a single workbook. Exporting a result
requires both analysis and filter grants, including for direct MCP calls.

The worker keeps previews and projections read-only. Its XLSX table cache separates strict
reads from opt-in arithmetic reads. The worker reopens saved copies to verify data, styles,
dimensions, freeze panes and conditional formatting before publication.
For read-only analysis, `_excel_headers.py` resolves unique folded names or curated
translations and records any substitution in the result. Exports and edits bypass that
fallback. `_excel_quality.py` checks, cleans or stacks explicitly selected tables.
`_excel_rules.py` constructs bounded validation and conditional rules. For compatible
edits, `_excel_preserve.py` checks the original chart and table relationships and
retains their package parts. See [Excel modes and limits](OFFICE_MCP.md#navigate-an-excel-workbook).

The optional [print renderer](OFFICE_MCP.md#optional-office-pdf-renderer) runs inside
a private Linux mount and network namespace. `_office_print.py` validates Open XML
parts and relationships, starts LibreOffice with a fresh profile, bounds resources
and validates the resulting PDF. The default DOCX reflow path is unchanged. The gateway
requires read grants for XLSX and PPTX conversion, a chart grant for editable charts
from tables, and the notes grant for combined slide edits.

**Server mode (behind Caddy).** The gateway listens on two loopback ports: the normal port
(default 8000, for the VM itself) and the **proxy port** (`--proxy-port`, default 8001), which only
Caddy uses. `Auth.proxied()` decides by the *socket the request arrived on*
(`request.scope["server"]`), never by headers, and a proxied request is never `local`, whatever its
`Host` or forwarding headers say. So even a Caddy configuration that dropped `X-Forwarded-For` or
rewrote `Host` to `127.0.0.1` couldn't hand out admin trust. The server refuses to start with
`--proxy-port` unless `--host` is a loopback address.

**Client address** (`Auth.client_ip`, used for the login lockout): on the proxy port, the **last**
`X-Forwarded-For` entry (Caddy sets it to the TCP peer, `header_up X-Forwarded-For {remote_host}`,
so a client can't choose its own address); on the normal port, the first entry only when the peer
is loopback and the server is not in server mode (Tailscale Serve); otherwise the TCP peer.
uvicorn's own proxy-header handling is off (`proxy_headers=False`) so this is the only place
forwarding headers are believed.

### 5.2 Authorization

| Area | Admin (local/session) | Admin via API key | Member |
|---|---|---|---|
| Chat, Ollama, embeddings, files | ✓ | ✓ | ✓ (limits apply) |
| Own chats (`/api/chats`), `/api/me` | ✓ | ✓ | ✓ |
| Knowledge base: list, open file, search | ✓ all | ✓ all | Allowed collections only |
| Knowledge base: create, share and delete collections | ✓ | ✗ | ✗ |
| Knowledge base: upload, delete and re-index documents | ✓ | ✗ | Collections that their role manages, not with a key |
| Knowledge base: follow a folder | ✓ on the machine itself | ✗ | ✗ |
| Models, downloads, Hugging Face search | ✓ | ✗ | ✗ |
| Users: list, add, change | ✓ | ✗ | Members of the roles that their role manages, not with a key (§5.3) |
| Users: delete, the admin log; roles, keys, settings, connect info, remote info | ✓ | ✗ | ✗ |
| Monitor and `/metrics`, backups, self-check, turning tools on and off | ✓ | ✗ | ✗ |
| Usage stats | All users | All users | Own usage only |

Admin-only paths are enforced centrally in the middleware (`ADMIN_PATHS` =
`/api/monitor`, `/metrics`, `/api/models`, `/api/downloads`, `/api/hf/`, `/api/settings`, `/api/remote`,
`/api/connect`, `/api/keys`, `/api/users`, `/api/roles`, `/api/backups`, `/api/tools/`, `/api/selfcheck`, plus non-GET
`/api/kb*`). `MANAGER_PATHS` lists the few of these that a member can reach whose role manages documents or members. The
endpoint then checks which collection or account it is.

**Public paths** (no sign-in): `/login`, `/logout`, `/static/*`, `/manifest.webmanifest`, `/sw.js`
(the page's own files and the home-screen app's manifest, icons and service worker; nothing private).

**Password change required.** A session whose user has `must_change` set may only reach
`/api/me`, `/api/me/password`, `/health` and `/login`/`/logout`; `GET /` redirects to
`/login?change=1` and other requests get `403` with `password_change_required: true` and header
`X-Password-Change: 1` (the web client redirects on it). See §5.4.

### 5.3 Member limits (server-enforced)

| Limit | Default for new members | Enforcement |
|---|---|---|
| `messages_per_day` | 100 | `429` when reached; counts chat endpoints (`chat`, `web search chat`, `documents chat`, `tools chat`, `ollama chat`, `ollama generate`); memory summaries (`X-Purpose: summary`) and requests whose last message is a tool result (`tool result`: an app sending back its tools' results for the same question) don't count, but a member gets at most 8 of these "extras" per message sent today, plus 2 (`EXTRAS_PER_MESSAGE`, `EXTRAS_FREE`), so they can't be used to get past the limit (`429` "Send a new message first"). |
| `tokens_per_day` | 200,000 | `429` when today's prompt+completion tokens reach the limit. |
| `chats_mb` | 500 | Total size of the member's saved chats (`chat_meta.bytes`, `chat_store.check_room`). A save or a new background turn that would grow past it is refused (`400` / `413`); shrinking, deleting and the end of a reply already being written always work. `null` = no limit. |
| `web` | on | If off, `web_search` is silently disabled. |
| `docs` / `collections` | on / shared | KB tool and search restricted to allowed collections: the listed ones, or without a list the ones shared with members. |
| `uploads` | on | If off, image parts → `403`; `/v1/files/extract` → `403`. |
| `thinking` | on | If off, `enable_thinking` forced to `false`. |
| `tools` | all (`null`) | Server tools this member may use: `null` = every tool the admin has switched on, or a list of names. Tools with `REQUIRES = "web"` (e.g. `read_url`) also need `web`. The app's own tools (`tools` in the request) are never limited: they run in the app. |
| `database` | off | If on, `query_database` reads every table that the admin picked (§9.5). `tools` doesn't limit it. |

**Named roles** (`roles.py`, table `roles`) hold the same limits for several members. `users.role` is the kind of account,
`admin` or `member`. `users.role_id` is the named role of a member, or `NULL` for limits of their own.

- Everyone in a role has a copy of its limits in `users.limits`, written in the same transaction as the role. The checks above
  read that one column and don't know about roles. A version without roles goes by the same copy after a rollback, so
  `DATA_FORMAT` stays 2. If an admin changed those limits with it, the account keeps them and leaves the role at the next start.
- A request goes by the limits at the moment it arrives. After a change nobody signs in again, and a reply that is already
  being written ends with the access it began with.
- Leaving a role, deleting it and an admin becoming a member again never add access: the copy stays as the account's own limits.
- A role can't be combined with own limits (`400`), and an admin has none.
- `/api/roles` refuses a limit it doesn't know and a value of the wrong kind. `/api/users` still reads both as before.

Collections are picked by name. So deleting or creating one takes its name out of every role and every account
(`forget_collection()`): a new collection with the name of an earlier one starts without the people who could search or manage
that one. Pick a collection for them after it exists.

**What a role manages** (`roles.manages`, JSON): `documents`, names of collections, and `members`, ids of roles. It is read
with the account from its role and never copied. So it ends when the account leaves the role, and an older version gives it to
nobody. It counts for the page, not for an app's key.

- `documents`: upload, delete and re-index there, and search them, so the role needs `docs`. Creating, sharing and deleting a
  collection and following a folder stay with admins. There is no limit on how much they add.
- `members`: list and add accounts with these roles, move them between these roles, rename and disable them, set a password and
  turn off the second step. Never `role`, `limits` or a delete.
- A role that manages members can't be in such a list (`change_manages()`), and leaves all lists when it starts to. So admins,
  accounts with own limits, other managers and the manager's own account are out of reach without a rule for each.
- `Accounts._in_reach()` asks this under the lock of the write, from the database. The answer at the door can be out of date: an
  admin may have promoted that account in the meantime.
- Whoever sets a password knows it. So `must_change` is on after a password from another member. A manager can still sign in as
  a member of these roles and choose the password themselves. The Roles form and the README say so, and before an admin gives such an account
  more, the user form asks for a new password.
- `STARTERS` (`roles.py`) are offered in the page to start from. The server creates no role by itself.

The gateway reserves messages, extras and token allowances before queueing. It
serializes admission and settlement per account. Each round of inference, including
planning and verification, must fit within the remaining account and key budgets.
The gateway shrinks the output cap or rejects admission with HTTP 429. A later
round can exhaust the daily budget after streaming starts. The application then
receives an error event. Embeddings and knowledge searches reserve their estimated
usage. Cancelled waiters and rejected requests release credit. Once inference
starts, usage is settled on the admission day and any unused credit is released.

Echo has an exact prompt counter. Other engines use a conservative UTF-8 estimate
including template and tool overhead and a 2,048 token allowance per image.
Actual model usage wins at settlement. Unusual tokenizers, vision projectors and
engines ignoring output caps may exceed estimates. The owning gateway persists
daily quota holds before dispatch and updates them before larger rounds. After
a hard crash, an unresolved hold counts once as failed usage on its original day
at the last reserved ceiling. This can overestimate consumption. These controls
are unsuitable for financial billing.

Days reset at local midnight. The admin has no member limits. Admin-owned keys
can have their own limits.

### 5.4 Credentials

| Item | Storage | Details |
|---|---|---|
| Passwords | `accounts.db` `users.pw_hash` | PBKDF2-HMAC-SHA256, 240,000 iterations, 16-byte random salt, format `pbkdf2$<salt>$<hex>`. Minimum **12** characters for every new password (`MIN_PASSWORD`). |
| Older short passwords | `users.must_change` | Passwords set before the 12-character rule keep working on a PC. On a **public server** (proxy port configured), signing in with one succeeds but sets `must_change`; the sign-in page then asks for a new password and nothing else works until it is changed (setting any password clears the flag). |
| Sessions | Cookie `llm_session` | `<uid>.<token_version>.<expiry>.<HMAC-SHA256>`; key = `session_secret` in `config.json`; 30 days; `HttpOnly`, `SameSite=Lax`, `Secure` when forwarded/HTTPS. |
| Sign-out | `accounts.db` `signed_out` | Holds the signature of a session that was signed out until it would have run out, so a copy of its cookie stops working too. Other devices stay signed in. |
| Sign-out everywhere | `users.token_version` | Incremented on password change and on disabling a user. |
| Second sign-in step | `accounts.db` `users.second_step` | Optional, per account. RFC 6238 codes (SHA-1, 6 digits, 30 s, one step early or late accepted). JSON with the secret, the last step used, so a code works once, and SHA-256 hashes of 8 recovery codes, which also work once. The secret has to be readable, so it is in `accounts.db` and its backups like the sessions' key is in `config.json`. `/login` asks for the code only after the right password. 10 wrong codes in 15 min lock the account's sign-in from every address (`code:<user id>`). Turning it on or off needs the password, except on this PC, and turning it on signs out the account's other devices. API keys and this PC never need a code. Ways back in: a recovery code, an admin (members), or `set-password` on the server, which turns it off. A version without this feature ignores the column and asks for no code. |
| SQL Server login | `sql_server.json` | Readable, since the server has to sign in with it. A file of its own, mode 0600 on Linux, not in backups. `GET /api/database` says only that a password is set. A saved password is used only with the address and login it was saved for. |
| API keys | `config.json` `api_keys[]` | Format `sk-local-<32 chars>`; stored as SHA-256 hex; shown once at creation; display prefix only. |
| Brute force | `accounts.db` `login_failures` | 10 failed logins per client address (§5.1, `Auth.client_ip`) in 15 min → `429`; each failure delayed 1 s. An attempt counts before its password is checked, so parallel attempts can't pass, and at most 2 passwords are checked at a time. Stored in SQLite, so restarts don't reset it; rows older than a day are pruned. A success clears that account's failures from the address, not those for other accounts. A name that nobody has takes as long as a wrong password. `/login` takes only JSON, which a page of another website can't send. Changing a password counts wrong current passwords the same way, per account (`password:<user id>`). |

### 5.5 Network exposure

| Mode | Bind | Reachable by | How |
|---|---|---|---|
| Default | `127.0.0.1:8000` | This PC | — |
| Phone access | `127.0.0.1:8000` | Tailscale devices, HTTPS | `tailscale serve --bg 8000` (proxy to localhost) |
| Home network | `0.0.0.0:8000` | LAN | Firewall rule "LLM Server (home network)", TCP 8000, Private profile |
| Server mode | `127.0.0.1:8000` + `127.0.0.1:8001` | Internet, HTTPS only | Caddy on TCP 443 (and 80 for certificate checks and the redirect to HTTPS) → `127.0.0.1:8001`. Windows Firewall rule "LLM Server HTTPS (Caddy)" for `caddy.exe` only; the cloud firewall should allow 80/443 and limit RDP to the owner's IP (§21) |

Caddy (generated `Caddyfile`): `admin off` (no local admin API), HTTP/1.1 and HTTP/2 only (no UDP),
`encode zstd gzip`, headers `Strict-Transport-Security max-age=31536000`, `X-Content-Type-Options
nosniff`, `Referrer-Policy strict-origin-when-cross-origin`, `-Server`; `reverse_proxy` with
`header_up X-Forwarded-For {remote_host}` and `flush_interval -1` (streaming replies); `lb_try_duration 45s` holds requests while the server
restarts, so visitors wait instead of getting a 502. Certificates
come from Let's Encrypt/ZeroSSL automatically (HTTP-01/TLS-ALPN); `-AcmeEmail` is optional.

CORS allows all origins **without credentials** (`allow_credentials=False`), so browser apps can
call the API with a key but cookies are never sent cross-site. Cross-site requests never get the
PC's admin trust (§5.6). `/` and `/login` are served with `Cache-Control: no-store`.

### 5.6 Requests from other websites on this PC (`Auth.cross_site_reason`)

Any web page open in a browser on the PC can send requests to `127.0.0.1`, and a page can also
point its own domain name at `127.0.0.1` (DNS rebinding). Coming in over loopback therefore
isn't enough for admin trust. A loopback request is only `local` when all of these hold:

| Check | Rule | Stops |
|---|---|---|
| `Host` | Must be `localhost`, a `127.0.0.0/8` address or `::1` (any port, trailing dot ignored) | DNS rebinding: the browser still sends the attacker's domain name |
| `Origin` (if sent) | Must equal the server's own origin: same scheme, host name and port as `Host`. `null` never matches | Cross-site `fetch`/XHR and form POSTs (browsers send `Origin` on every cross-origin request and every POST) |
| `Sec-Fetch-Site` (if sent) | `cross-site` and `same-site` are refused, except a `GET`/`HEAD` with `Sec-Fetch-Mode: navigate` | Cross-site requests without `Origin` (e.g. `no-cors`); a link or bookmark that opens the chat page still works, since GET endpoints change nothing |

A request that fails a check isn't rejected outright: it goes on to the key and session checks,
so a browser app on another site (or another local web app) can still use the API **with a
key**, under CORS. If it has neither, the answer is `403` "Requests from other websites don't
get this PC's admin access". `Auth.is_local()` includes these checks everywhere it is used
(`/api/me` `local`, skipping the current password on `/api/me/password`, Connect panel).

Not affected: the web client opened at `http://127.0.0.1:<port>` or `http://localhost:<port>`
(same-origin requests), the tray, `run.ps1`, curl/Python/Ollama/OpenAI clients on the PC (no
`Origin` or `Sec-Fetch-*`), phone via Tailscale and other LAN devices (never local anyway;
cookies are bound to the host name the browser used, so a rebinding page can't carry them).
Changed: Electron/webview apps on the PC that send a foreign `Origin` now need an API key.

### 5.7 Web search page fetching (`safe_get`)

Result pages come from the internet, so their addresses (and redirects) are untrusted. Without
checks a result such as `http://127.0.0.1:8000/…` would be fetched with the PC's admin trust, or
reach the router, a NAS or other Tailscale devices. `fetch_page_text()` uses `safe_get()`:

- Only `http`/`https`. The host name is resolved with `getaddrinfo`; **every** returned address
  must be public (`public_ip()`), otherwise nothing is fetched.
- `public_ip()` refuses loopback, private (RFC 1918, `fc00::/7`), link-local (incl.
  `169.254.169.254`), CGNAT/Tailscale `100.64.0.0/10`, multicast, reserved, unspecified,
  documentation and other non-global ranges, also when wrapped in IPv6 (IPv4-mapped,
  NAT64 `64:ff9b::/96`, 6to4, Teredo).
- The connection goes to the checked address (URL host replaced by the IP; original `Host`
  header and TLS SNI/certificate name kept), so DNS can't change between check and connect.
- Redirects are followed by hand (at most 5), each target checked the same way.
- Direct connections only (`trust_env=False`): a system proxy would make the connection itself.
- Any refusal or error gives empty page text; the result is still listed with its snippet.
- The body is read as a stream and cut at `max_bytes` (default 5 MB; `read_url` 3 MB, result pages 2 MB), so a huge
  or endless response can't fill memory. The timeout is per read; the whole body may take at most
  twice that, because only four lookups run at a time (`workers.py`) and a slow site would hold one.
- `html_to_text()` reads a page in one pass. Don't use a regex with `.*?` across a whole page: on a
  hostile page it takes minutes, and Python runs nothing else meanwhile.
- `certificates()` loads the trusted certificates once for all requests. Pass it as `verify=` to every new
  httpx client here: httpx otherwise loads them again each time, 0.4 s on Windows (1 s for 6 pages at once).

The chat page and the sign-in page send a `Content-Security-Policy`: images, media, fonts and styles
load only from this server (or `data:`/`blob:`), and forms go only to it. Otherwise a page or document
could make the model write an image whose address carries the chat's content to another site. Images
from other sites are shown as links. The chat page also runs scripts only from the server's own files (`script-src 'self'`),
so don't write scripts or event attributes into `index.html`.

HTML in a reply only formats text: `renderMarkdown()` (`app-core.js`) keeps the tags and attributes in `REPLY_HTML`. Ids, names,
styles, classes (except a code block's language) and form fields are dropped, because `$()` and the page's CSS would take them
for parts of the page.

The web index's visits (§9.3), `read_url` and plugins (`ctx.fetch`) use the same `safe_get()`. `read_url` additionally opens only
links (or sites) **the user typed** in the chat (`hosts_in()` of `ctx.typed_text`: the user's messages
without attached files and saved chat notes; subdomains and `www.` count as the same site; a bare `setup.py`
or `README.md` is a file, `https://readme.md` a site): a page, a
file or a search result can't make the model fetch `https://attacker/?data=<chat>`. `config.json`
`read_url_any_link: true` lifts that rule.

Test-only override: `LLM_FETCH_ALLOW_PRIVATE` = comma-separated `ip:port` pairs that may be
fetched although not public (the tests' fake result pages on `127.0.0.1`). Unset in normal use.

### 5.8 The admin log (`audit.py`)

`accounts.db` `admin_log` records changes to accounts, API keys, settings, LAN and Tailscale sharing, tools, backups,
models, downloads and the knowledge base. It also records admins signing in, addresses locked out after wrong passwords, and
password and second-step changes by every account. The middleware writes one line after a request that worked, with the
time, the account, the address, the action from `ACTIONS` and what it was about, such as a name. It never records request
bodies, passwords, keys or other secrets. Lines are kept for a year, 20,000 at most. Admins read them under
Settings > Users > Activity. An admin of the PC itself can still edit the database file.

---

## 6. Data model and storage

### 6.1 Installed layout

The program folder (`%LOCALAPPDATA%\LLMServer` on a PC, `C:\LLMServer` on a server) and the data
folder (`-DataDir`; same folder by default on a PC, `C:\LLMData` by default on a server, a separate
disk recommended) can differ. When they do, `data-dir.txt` in the program folder names the data
folder; `supervise.py` (also `LLM_DATA_DIR`), `tray.py` and every `.ps1` read it. Knowledge-base
documents keep working after the data folder moves or is restored elsewhere: a stored path that no
longer exists is looked up again under `knowledge\files\<collection>\<name>`.

Program folder:

```
app\                 llm_server.py, llmserver\, office_tools\, static\, tray.py, supervise.py
venv\                Python virtual environment
engine\              llama.cpp CUDA build (+ cudart DLLs), VERSION.txt
caddy\               server mode: caddy.exe, Caddyfile, VERSION.txt, caddy-service.exe/.xml (WinSW)
llmserver-service.exe/.xml   server mode: WinSW wrapper for the LLMServer service
data-dir.txt         only when the data folder is elsewhere
*.ps1                run, stop, uninstall, enable-*, set-password, measure
```

Data folder (on a PC usually the same folder, so it also holds the program folder's entries):

```
models\              chat models (*.gguf, mmproj*.gguf)
  <owner>__<repo>\   models downloaded by the model manager (+ their mmproj)
  embeddings\        embedding model
knowledge\
  files\<collection>\  uploaded originals
  knowledge.db
files\<user hash>\    files for tools (§9.4): kept attachments + files tools made, <id>.bin + <id>.json;
                     deleted after files_keep_days; not in backups
search\              the web index (§9.3): index.db, crawler.lock; not in backups, it fills again
tools\               the admin's tool plugins (§9.2)
logs\                stats.db, llama-server.log, llama-server-embeddings.log (.1 to .3: earlier starts),
                     server.out.log, server.err.log (rotated at 5 MB),
                     watchdog.log, watchdog-state.json, supervisor.lock, tray.log,
                     backup.log, llmserver-service.*.log (server mode, WinSW),
                     runs.db (background runs of the page and their events), plan-checkpoints.db (steps of
                     answer plans); both keep a day and aren't in backups
backups\             default folder: llm-backup-YYYYMMDD-HHMMSS.zip and llm-backup-documents\ (§6.6)
caddy\               server mode: data\ (certificates, account keys), config\, logs\
config.json          settings (see 16.2)
accounts.db          users, chats, login failures, signed-out sessions
sql_server.json      the connection to a SQL Server, its login and the picked tables (§9.5); not in backups
```

Server-mode permissions (set by the installer with `icacls`, inheritance removed): program folder
= Administrators and SYSTEM full, Users and both service accounts read/execute; data folder =
Administrators and SYSTEM full, `NT SERVICE\LLMServer` modify, nobody else; `caddy\` additionally
`NT SERVICE\LLMCaddy` modify. A backup folder outside the data folder gets the same as the data
folder. A first install closes both folders before it puts anything into them; the services are added at the end.

### 6.2 `accounts.db`

```sql
CREATE TABLE users (
  id TEXT PRIMARY KEY,               -- 10 hex chars
  username TEXT UNIQUE COLLATE NOCASE,
  role TEXT,                         -- 'admin' | 'member'
  pw_hash TEXT,                      -- NULL = cannot sign in remotely
  created REAL,
  disabled INTEGER DEFAULT 0,
  limits TEXT,                       -- JSON, merged over DEFAULT_LIMITS (members only)
  token_version INTEGER DEFAULT 0,
  must_change INTEGER DEFAULT 0,     -- must choose a new password first (added by ALTER TABLE)
  second_step TEXT,                  -- JSON: secret, last step used, recovery code hashes (added by ALTER TABLE)
  role_id TEXT                       -- the member's named role; limits is then a copy of the role's (added by ALTER TABLE)
);
CREATE TABLE roles (                 -- named roles (§5.3)
  id TEXT PRIMARY KEY, name TEXT NOT NULL, limits TEXT NOT NULL, created REAL,
  manages TEXT NOT NULL DEFAULT '{}' -- JSON: {documents: [collections], members: [role ids]} (added by ALTER TABLE)
);
CREATE TABLE admin_log (n INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, username TEXT, ip TEXT, action TEXT, about TEXT);
CREATE TABLE login_failures (                    -- wrong passwords, for the lockout
  ip TEXT,                           -- the address, or password:<user id>, code:<user id>
  t REAL,
  account TEXT DEFAULT ''            -- the account tried from that address: its sign-in clears only these (added by ALTER TABLE)
);
CREATE INDEX idx_login_failures ON login_failures(ip, t);
CREATE TABLE signed_out (session TEXT PRIMARY KEY, expires REAL);   -- sessions signed out before they ran out
CREATE TABLE chats (
  id TEXT, user_id TEXT, title TEXT, updated REAL,
  data TEXT,                         -- header or legacy full chat JSON
  PRIMARY KEY (user_id, id)
);
CREATE INDEX idx_chats_user ON chats(user_id, updated);
CREATE TABLE chat_meta (
  user_id TEXT, id TEXT, assistant TEXT, folder TEXT NOT NULL DEFAULT '',
  favorite INTEGER NOT NULL DEFAULT 0,
  bytes INTEGER,                     -- size of the saved chat, for the member's chats_mb limit
  PRIMARY KEY (user_id, id)
);
CREATE INDEX idx_chat_folder ON chat_meta(user_id, folder);
CREATE TABLE chat_layout (
  user_id TEXT, id TEXT, n INTEGER NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(user_id,id)
);
CREATE TABLE chat_messages (
  user_id TEXT, id TEXT, pos INTEGER, data TEXT NOT NULL, PRIMARY KEY(user_id,id,pos)
);
CREATE TABLE chat_words (            -- what a search reads; pos -1 is the title
  user_id TEXT, id TEXT, pos INTEGER, text TEXT NOT NULL, PRIMARY KEY(user_id,id,pos)
);
CREATE TABLE chat_indexed (          -- the chat its words belong to; another updated or size means they are old
  user_id TEXT, id TEXT, updated REAL, bytes INTEGER, PRIMARY KEY(user_id,id)
);
CREATE TABLE chat_turns (            -- one row per run in a saved chat: its question, state and reply
  user_id TEXT, cid TEXT, run_id TEXT PRIMARY KEY, request_id TEXT,
  question_id TEXT, created REAL, status TEXT, assistant TEXT, UNIQUE(user_id, request_id)
);
CREATE INDEX idx_chat_turns ON chat_turns(user_id, cid, created);
-- trigger remove_chat_turns deletes them with their chat
```

On first start an `admin` user is created, taking over a legacy `password_hash` from
`config.json` if present. Chat JSON is limited to 40 MiB per chat. Search checks the
title and Unicode-normalized text fields in either format. It reads `chat_words`, which holds only the text of each
message, lower case and without pictures, and is written in the same transaction as the chat. Chats saved by an older
version are searched in their JSON until a background job has prepared them, a fifth of a second at a time. Lists and
searches use a read-only connection of their own, so other requests don't wait for a search. Only a save does, because
SQLite lets nobody read while it commits. With 1,500 chats (310 MB, mostly pictures) and a search running all the time, a
search takes about 30 ms, and the check of who is asking, which every request starts with, takes under 1 ms. Before, they
took about 460 ms and 390 ms. `chat_words` makes the file about 10% larger there.
Ordinary lists skip the JSON column.
Startup fills missing metadata in
one transaction, parsing a single legacy record at a time. PUT updates the assistant
alongside the chat and preserves folder and favorite. A delete trigger removes metadata
even when deleting an entire account. Backups include this table in accounts.db.

Data format 2 converts a legacy snapshot on its first write in the same transaction
as the revision change. A layout row records message count and serialized message
bytes excluding separators. New turns append a question and placeholder. Finalization
reads and updates the last reply, with a full lookup for older approvals. All rows
use the owner and chat ID. Deleting the chat removes the layout and messages.
GET assembles a consistent snapshot. `chat_store.read()` drops half an emoji that an older page saved in a
message, because UTF-8 can't hold it and the reply failed. Transcript construction still reads the history,
and a full client PUT still compares serialized messages. Keep a verified format 1
backup for downgrades. Never open a converted database with an old gateway.

### Saved run delivery and peak load testing

One gateway owns each data directory. Each SSE reader subscribes before querying
the journal and clears its wake flag before the next read. Commits wake every reader
for that run. The persisted cursor supports reconnects and 128-row pages. A 15-second
heartbeat also checks the journal. First text and control events commit immediately.
Later text flushes at 32 pieces or on a 100 ms timer, plus SQLite commit time.

Admin endpoints `/api/monitor` and `/metrics` expose active run followers and
`follower_read_seconds` from notification to completed journal read. Database
metrics separate Python lock wait from time holding the lock, including SQLite
wait and commit. Each operation keeps 512 recent samples for p50/p95/p99 and
lifetime calls, SQLite errors and busy/locked errors. Usage retries count each
failed attempt. Names contain no member IDs, SQL, prompts or chat titles.

From the repository root with development dependencies, run
`python tools/load_peak.py --model /path/model.gguf --llama-server /path/llama-server --output peak.json`.
Use a tool-capable model with enough free memory for two slots and 16K total context.
The driver starts a temporary loopback gateway with 1,000 accounts and the server’s default queue of 96. Use `--queue 64` for the previous limit.
It uses distinct members at 5, 10, 20, 30 and 50 arrivals spread over ten seconds
and then synchronized. Each 20 requests includes ten saved chats, four calculator
calls, three KB searches, two DOCX extractions and one summary. Office 503 responses
get up to four retries included in latency. The report includes measured concurrency,
per-request outcomes and first text, completion p95, throughput and cumulative
monitor snapshots. The driver fails on incorrect answers, missing tool evidence,
incomplete streams, rejected requests or live runs left in the journal.
To test overload separately add `--users 50 --spread 0 --queue 16 --expect-overload`.
This requires an explicit queue refusal and correct results for all accepted work.

### 6.3 `knowledge.db`

```sql
CREATE TABLE collections (name TEXT PRIMARY KEY, created REAL);
CREATE TABLE docs (
  id TEXT PRIMARY KEY, collection TEXT, name TEXT, path TEXT, size INTEGER, added REAL,
  status TEXT,          -- queued | indexing | ready | error
  error TEXT, chunks INTEGER DEFAULT 0,
  embed_model TEXT,     -- NULL = keyword-only index
  layout INTEGER,       -- passages.LAYOUT when it was split; NULL = by an older version
  note TEXT             -- what a search can't find, e.g. the rows after the first 5,000; NULL = nothing
);
CREATE TABLE chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT, collection TEXT,
  page INTEGER,         -- PDF page or slide, else NULL
  heading TEXT,         -- the file's name, then the headings above the passage on a second line
  text TEXT,
  emb BLOB              -- float32 vector, NULL without embeddings
);
CREATE INDEX idx_chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, content='chunks', content_rowid='id',
                                           tokenize='unicode61 remove_diacritics 2');
CREATE TABLE scans (                         -- pages that are pictures; deleted with their document (trigger docs_scans)
  doc_id TEXT, page INTEGER,
  text TEXT,                                 -- Markdown from the model; NULL = not read yet, '' = nothing on it
  done INTEGER, tries INTEGER, model TEXT,   -- done = 0 with a text: to be read again
  PRIMARY KEY (doc_id, page));
-- Beside `collections`, because older versions insert two columns there. No row = shared, no folder.
CREATE TABLE collection_settings (name TEXT PRIMARY KEY, hidden INTEGER DEFAULT 0, folder TEXT);
CREATE TABLE watched_files (collection TEXT, file TEXT, size INTEGER, changed REAL, PRIMARY KEY (collection, file));
CREATE TABLE former_docs (id TEXT PRIMARY KEY, collection TEXT, name TEXT);   -- ids of replaced and deleted documents
-- triggers chunks_ai / chunks_ad keep chunks_fts in sync; they index heading and text together, with đ as d
-- (the tokenizer removes all other accents). PRAGMA user_version = knowledge.WORDS; when lower, the words are indexed again at start.
```

### 6.4 `stats.db`

Usage uses SQLite write-ahead logging with full synchronization on local storage.
This lets summary settlements commit while a reporting connection holds a snapshot.
Use SQLite's backup API for live copies because recent commits may still reside in
`stats.db-wal`. The attached run and account databases retain their rollback journals.

```sql
CREATE TABLE requests (
  ts REAL, day TEXT, client TEXT, model TEXT, endpoint TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, ms INTEGER, tps REAL, ok INTEGER,
  user_id TEXT, key_id TEXT, operation TEXT
);
CREATE UNIQUE INDEX idx_operation ON requests(operation);
CREATE TABLE quota_holds (
  operation TEXT PRIMARY KEY, ts REAL, day TEXT, user_id TEXT, key_id TEXT,
  endpoint TEXT, amount INTEGER
);
CREATE INDEX idx_day ON requests(day);
CREATE INDEX idx_day_user ON requests(day, user_id);
CREATE INDEX idx_day_key ON requests(day, key_id);
CREATE INDEX idx_key_ts ON requests(key_id, ts) WHERE key_id IS NOT NULL;
```

`client` = API key name, `this PC` or `web chat`; `endpoint` ∈ `chat`, `web search chat`,
`documents chat`, `tools chat`, `tool result`, `plan preview`, `summary`, `ollama chat`, `ollama generate`,
`embeddings`, `ollama embed`, `kb search`. Token counts come from the engine's usage report, else estimated as chars ÷ 4.

Daily limit checks cache each account’s totals after its first lookup. A successful batch
commit updates the cached totals under the SQLite lock. Local midnight or a commit by
another connection invalidates the cache on the next read. The request log remains the
source of truth across restarts.

### 6.5 `watchdog-state.json` (written by the supervisor)

```json
{ "supervisor_pid": 1234, "started": 1734700000.0, "server_pid": 5678,
  "server_restarts": 1, "gave_up": false, "session": "Console",
  "last": { "time": 1734700100.0, "reason": "the server exited unexpectedly (code 1)", "detail": "…log tail…" } }
```

---

### 6.6 Backups (`Backups`)

Turned on by `--backup-dir` (config `backup_dir`; the installers set `<DataDir>\backups` unless one is
named, keep an earlier choice, and write `""` for `-BackupDir off`). One zip per backup, `llm-backup-YYYYMMDD-HHMMSS.zip`, written as `.part`
and renamed when complete:

| In the zip | Source |
|---|---|
| `config.json` | settings, app-key hashes, session secret |
| `accounts.db` | users, chats, login failures |
| `stats.db` | usage stats |
| `knowledge/knowledge.db` | knowledge base index |
| `documents.json` | the originals that belong to this backup: `{"knowledge/files/…": {sha256, size, time}}` |
| `knowledge/files/**` | the originals themselves, only in a complete backup (`--complete`) |
| `tools/**` | tool plugins |
| `BACKUP.txt` | the data format and how to restore |

**Documents** are stored once for all backups, beside the zips in `llm-backup-documents/<first two digits>/<sha256>`. A
file whose path, size and time are as in the newest backup's list isn't read again. Its copy is, each time: every backup depends on
it, so a damaged one is replaced from the original. After pruning, copies that no zip in the folder lists are
deleted, unless one of our zips can't be read or the copy was used within a day (another process may be making a backup).
Measured with 1,000 documents of 400 KB: 0.3 s and 0 MB for a further day instead of 7.5 s and 400 MB. A version
that doesn't know this folder refuses to restore such a zip and changes nothing. So the backup before an update is complete when the version it
replaces doesn't know the folder.

SQLite files are copied with SQLite's online backup API (`Connection.backup`), so a backup taken
while the server is writing is consistent. Models are left out (they can be downloaded again).
Schedule: a thread runs one backup a day at `backup_hour` (local time, default 03:00), and one
shortly after start if the newest is more than 26 hours old. The daily backup is refused if it would leave less
than 1 GB free (`SPARE`; its size is taken from the newest one, plus the documents that aren't stored yet). Retention: newest `backup_keep`
(installers: 14 on a server, 7 on a PC) by modification time. Also: `python llm_server.py backup --config … --backup-dir …`
(works while the server runs) and `POST /api/backups`. Results go to `logs\backup.log`.

**Before every update** the installers make one too (`rollback.py --backup-running`; `-NoBackup` /
`--no-backup` skips it), into `backup_dir` or, without one, `<data>/backups` keeping 3. If `DATA_FORMAT`
changes it is made after the server has stopped (`--backup-stopped`), so a failed update can go back
without losing a message.

**Restore**: stop the server, then `python app/llm_server.py restore [--file <zip>] [--config
<data>/config.json] [--yes]` (`backups.restore()`; standard library only, default: the newest backup of this
installation). It refuses while the server answers, a backup from a newer data format, unknown or unsafe
names in the zip, missing documents (unless `--skip-missing`), bad checksums and damaged databases, all before touching anything. Files are swapped by
renaming; what they replace, with the databases' `-wal`/`-shm` files, goes to `before-restore-<time>/`
in the data folder, and comes back if a rename fails. As root on Linux the files get the data folder's owner.
Keep copies off the VM too (a disk snapshot or a copy of the
whole backup folder), since a backup on the same VM doesn't survive losing the VM.

---

- A failed daily backup is tried again after an hour, up to three runs a night. A document deleted while the
  backup runs is left out, and `.part` files of cut-off backups are removed at the next one.

## 7. HTTP API reference

Base URL: `http://127.0.0.1:8000` (or the LAN / Tailscale address). Auth per
[section 5](#5-security-model). JSON unless noted. Common errors: `400` invalid input,
`401` not signed in, `403` not allowed, `404` not found, `409` busy, `413` request over 64 MiB (`MAX_BODY`, except `/api/kb/upload`), `429` limit/lockout,
`503` queue full, model failed or still loading after 120 s (apps' requests wait for a loading model, `api.LOADING_WAIT`; the chat page gets 503 at once and shows it).

The knowledge upload enforces a 30 MiB limit per file. Check the `added`
and `errors` arrays even after HTTP 200. A batch can succeed for some files only.

For HTTP errors, OpenAI clients can read `error.message` and `error.type` under
`/v1/`. Types include `invalid_request_error`, `authentication_error`, `permission_error`,
`not_found_error`, `rate_limit_error`, `invalid_tool_call` and `server_error`. For 422
validation errors, `error.param` identifies the first top-level field when known.
The `detail` array lists locations and messages without copying request inputs.
Ollama endpoints return an `error` string. Existing `detail` fields and HTTP status
codes remain available on validation, access and queue failures. Once a stream has
started, check each event for `error` even when the HTTP status was 200.

OpenAI and Ollama responses include a server-generated `X-Request-ID`. When usage
is recorded, the same ID appears in `requests.operation`. Sending an ID does not
deduplicate calls. For keys with a requests-per-minute limit, responses that reach
the rate check include `X-RateLimit-Limit-Requests` and `X-RateLimit-Remaining-Requests`.
These reflect the shared rolling window at the time of the check. Requests refused
by that check do not extend the window.

| HTTP | OpenAI `error.code` | Response header and recommended action for either API |
|---|---|---|
| 429 | `rate_limit_exceeded` | Wait `Retry-After` seconds for a slot in the 60-second window. |
| 429 | `concurrency_limit_exceeded` | `Retry-After: 1`. Wait for an active request to finish. |
| 429 | `insufficient_quota` | `X-Should-Retry: false`. Check the member and key budgets or reduce the request. |
| 503 | `queue_full`, `model_loading`, `server_draining` | Honor the full `Retry-After` delay with jitter if time remains. |
| 503 | `queue_timeout` | The deadline expired or the predicted wait exceeds the budget. No generation started. |
| 503 | `model_load_failed` | `X-Should-Retry: false`. Check the model configuration and server logs. |

With CORS enabled, browser apps can read these headers. Once output starts,
a tool may already have changed a file. Inspect the result before replaying a call.

### 7.1 OpenAI-compatible

| Method | Path | Description |
|---|---|---|
| GET | `/v1/models` | The local model and any configured peer. |
| GET | `/v1/models/{id}` | Retrieve one listed entry by its exact ID, including a `remote/` prefix. Unknown IDs return 404. |
| POST | `/v1/chat/completions` | Chat; streaming (SSE) or not. |
| POST | `/v1/responses` | [Responses](#stateless-responses) for OpenAI clients. Stateless by default. Requires `generation:create`. |
| GET, DELETE | `/v1/responses/{id}` | Retrieve a [saved response](#saved-responses) as JSON or delete it (204). |
| GET | `/v1/responses/{id}/input_items` | List the saved input with stable item IDs and cursor pagination. |
| POST | `/v1/embeddings` | `{"input": str \| [str]}` → OpenAI embedding list + usage. `501` if no embedding model. |
| POST | `/v1/files/extract` | Multipart `file` (+ optional `keep=true`) → `{name, text, chars, tokens_estimate, truncated}` (+ `id` when kept, for `file_ids`; `keep_error` if it couldn't be kept; for a kept spreadsheet longer than 50 rows a sheet also `preview` + `preview_tokens`: the first rows of each sheet with a note that `analyze_table` reads the whole file). Max 30 MiB, text capped at 1,000,000 chars; Word/Excel files that unpack to more than 200 MB (or hold a non-sheet part over 50 MB) are refused with `400`. |
| POST | `/v1/kb/search` | `{query, collections?, k?=5 (max 20), min_similarity?}` → `{query, results:[{doc_id, name, collection, page, heading, text, scan, score}]}`. `heading`: the headings above the passage, `A > B`, or `""`. `scan`: read from a picture of the page, so check numbers. |

Both model endpoints require `models:read` on scoped keys. Each entry has `id`,
`object` (`model`), `owned_by` (`local` or `remote`) and `created` (0 when the
creation time is unknown). Looking up a model never contacts the peer or invokes
inference. Generation permissions are checked separately.

Both `/v1/embeddings` and `/api/embed` accept a string or a nonempty array of up to 2,048 strings.
`/v1/embeddings` accepts `encoding_format` of `float` (default) or `base64`. The latter
encodes each vector separately as little-endian IEEE 754 float32 bytes, preserving
input order, indices and usage. Unsupported encodings return 400 before embedding.
Invalid inputs and engine input rejections return 400. If the engine rejects a combined
batch, the server retries smaller groups split at request boundaries. Temporary engine
failures return 503.

**`POST /v1/chat/completions` body**

| Field | Type | Default | Notes |
|---|---|---|---|
| `messages` | array | — | OpenAI format; `content` may be a string or parts (`text`, `image_url` with a `data:image/…` URL; a link or a file path → `400`); extra fields (e.g. `tool_calls`) allowed. |
| `stream` | bool | `false` | SSE when true. |
| `stream_options.include_usage` | bool | `true` | Set to `false` to omit the usage and speed chunk. Accounting and non-streaming responses are unchanged. |
| `max_tokens` | int | `--max-tokens` | At least 1. |
| `temperature` | float | 0.7 | 0–2 inclusive. |
| `top_p` | float | 0.9 | 0–1 inclusive. |
| `stop` | string or array | — | One string of up to 16 characters or an array of up to 16 strings. |
| `seed` | int | — | Passed to the engine. |
| `response_format` | object | — | Set `type` to `text`, `json_object` or `json_schema`. The last form requires a schema object under `json_schema.schema`. |
| `n` | int | 1 | Only one completion is supported. |
| `logprobs` | bool | false | Requesting log probabilities returns HTTP 400. |
| `chat_template_kwargs` | object | — | e.g. `{"enable_thinking": true}` (passed to llama-server). |
| `tools` | array | — | The app's own tools, OpenAI format (`{"type":"function","function":{name, description, parameters}}`, max 128). Calls come back to the app (§9.1). |
| `tool_choice` | string \| object | — | `auto`, `none` (app tools not offered), `required`, or `{"type":"function","function":{"name":…}}` (only that tool offered, sent to the engine as `required`). Applies to the first round. |
| `parallel_tool_calls` | bool | — | Passed to llama-server. |
| `max_completion_tokens` | int | — | Newer OpenAI name; used when `max_tokens` is absent. |
| `plan_continuations` | int or null | null | Streaming Standard and Deep answers (including planned Auto) continue until the model finishes. An optional positive integer caps extra writer calls across the plan. Zero disables continuation. |
| `plan_tokens` | int | — | Share 32–65,536 generated tokens across the plan, including extra writer calls and review. |
| `plan_seconds` | int | — | Limit plan execution to 1–1,800 seconds after admission. |
| `web_search` | bool | `false` | Extension: offer the `web_search` tool. |
| `knowledge_base` | bool \| [str] | `false` | Extension: `true` = all allowed collections, or a list of names. |
| `server_tools` | bool \| [str] | `false` | Extension: offer the server's tools (§9.2): `true` = all this user may use, or a list of names. |
| `database_only` | bool | `false` | Extension: SQL mode (§9.5). Only `query_database` and `calculator`, whatever `web_search`, `knowledge_base`, `server_tools` and `office_tools` say. `403` when the tables aren't connected or this user may not ask them. |
| `timezone` | string | — | Extension: the user's IANA time zone (`Asia/Ho_Chi_Minh`), used by `get_datetime` and the date in the tool note. Invalid names are ignored. |
| `file_ids` | [str] | — | Extension: ids of files kept by `/v1/files/extract` (`keep=true`) that server tools may read (`ctx.files`, e.g. `analyze_table`). Only the caller's own unexpired uploads count; at most 20; unknown ids are ignored. |
| `model` | string | — | Any local alias uses the loaded model. An explicit `remote/{id}` selects the configured peer for plain text when permitted. |

For [planned answers](ANSWER_PLANS.md#long-answers), the server emits `{"stage":"continuing","continuation":1}` before the first extension and increments the counter for later calls. Each extension uses the visible answer as an assistant prefix without tools. The server checks the remaining context before each call, using the default 16,384-token window if the engine supplies no context size. The per-call output limit and shared budgets still apply. Clients receive one final finish reason and aggregate usage. If generation stalls, repeats a short cycle or runs out of room, the incomplete answer retains `length`. Client tool calls and native JSON constraints skip this path.

Optional header `X-Purpose: summary` marks memory-summary calls: not counted as messages (but capped as extras, §5.3), and always plain: no web, documents or tools, thinking off, `max_tokens` at most 900.
Non-streaming responses add `usage` and `tokens_per_second`; `finish_reason` is `stop`,
`length` or `tool_calls` (then `message.tool_calls` holds the app's tool calls and `content` is
`null` unless the model wrote text first). `usage` covers every round of a request, server tool
rounds included.

#### Stateless Responses

**Phase 7 — Text and structured output.** `POST /v1/responses` accepts an
`input` string or an array of messages with `role` and `content`. Include at
least one user message. System, developer and assistant messages can provide
context. Content can be a string or a list of `input_text` parts. Assistant
messages also accept `output_text` so clients can replay the previous `output`.
Optional `instructions` prepend a system message.

Set `temperature`, `top_p` and `max_output_tokens` to control generation. Use
`text.format` for `text`, `json_object` or a named `json_schema`. The model
engine applies the format. For example, the following requests a JSON object.

```json
{"model":"local","input":"Return the capital of Italy as JSON.","text":{"format":{"type":"json_object"}},"store":false}
```

Read the assistant's text in `output[].content[].text` or the SDK's `output_text`.
A token limit yields `status: "incomplete"` and `incomplete_details.reason`
of `max_output_tokens`. Check this before parsing structured output. Reported
`usage` contains input, output and total token counts. Requests share the chat
queue, key and member budgets and explicit peer permissions. The chat-specific
summary header has no effect here.

The server returns a fresh response ID and echoes optional string `metadata`.
By default, send the full history on every turn. Background mode, images and
file inputs are unsupported. Use Chat Completions for images and server tools or the
[application API](#application-protocol) for durable runs.

**Phase 8 — Streaming.** Set `stream: true` for named Server-Sent Events.
Read `response.output_text.delta` as text arrives. Each event has a
`sequence_number` starting at zero. The final event is `response.completed`,
`response.incomplete` or `response.failed`. It contains the response snapshot,
including any partial output. There is no separate `[DONE]` marker. A full
queue returns HTTP 503 before streaming. Closing the stream cancels foreground
generation. Event numbers are local to the connection and cannot resume it.
For a truncated `json_schema` reply, the stream omits `response.output_text.done`
so typed clients can handle `response.incomplete` before parsing the partial JSON.

```python
for event in client.responses.create(model="local", input="Explain caching.", stream=True):
    if event.type == "response.output_text.delta":
        print(event.delta, end="", flush=True)
    elif event.type == "response.failed":
        print(event.response.error.message)
    elif event.type == "response.incomplete":
        print(event.response.incomplete_details.reason)
```

**Phase 9 — Client functions.** Supply up to 128 flat function definitions in
`tools`. Select `auto`, `none`, `required` or `{"type":"function","name":"lookup"}`
with `tool_choice`. Set `parallel_tool_calls: false` to allow at most one call.
Only the client executes these functions. The local tool loop validates names
and arguments using its supported JSON Schema subset. Validate permissions and
arguments in your app before taking any action. Hosted tools are unsupported.

For example, this definition asks the model to return a lookup request.

```json
{"input":"Look up order 42","tools":[{"type":"function","name":"lookup","parameters":{"type":"object","properties":{"order":{"type":"integer"}},"required":["order"]}}],"tool_choice":"required"}
```

Append the original user message, all returned `output` items and one
`function_call_output` per call to the next request's `input`. Match each
result by the returned `call_id`, distinct from the output item `id`. Each
call ID must be unique in the supplied history. Finish all pending calls before
adding a new message. The result can be a string or a list of `input_text`
parts. A follow-up ending in a function result uses the existing tool-result
allowance. In streams, each validated call produces one
`response.function_call_arguments.delta` followed by
`response.function_call_arguments.done`. Wait for `response.completed`
before acting on calls.

#### Saved Responses

**Phase 10 — Retrieval and deletion.** With `store: true`, the gateway keeps
completed and incomplete responses in process memory. Check the final `store`
field. A failed request or a result too large to retain has `store: false`.
The final stream event and the non-streaming reply are available for lookup
as soon as they arrive. Retrieval returns the saved JSON, without replaying
events or charging for another generation.

Use the same account and credential that created the response. Named keys,
the command-line key, local PC access and signed-in accounts are separate.
Scoped keys require `generation:create`. Missing, deleted, expired and
other credentials' responses return the same 404. Clients should keep
their own recovery copy if losing history would interrupt work.

Entries expire after 30 minutes. A restart clears them. Each snapshot is
limited to 2 MiB of UTF-8 JSON. Oldest entries are evicted first above 32
entries or 8 MiB per credential, then 256 entries or 32 MiB per gateway.
Reads never extend retention.

**Phase 11 — Follow-ups.** Pass `previous_response_id` and the next `input`.
The server prepends the saved input and output before validation, routing
and quota checks. A follow-up to a function call can supply just the
corresponding `function_call_output` items. Permissions and budgets are checked
again. The entire conversation counts toward input tokens. Set the model,
tools, instructions and sampling options on each request. They do not carry
over. Messages supplied in `input`, including system messages, do carry over.

The new response defaults to `store: false`. With `store: true`, it retains
an independent copy of the conversation so requests can branch from any
saved turn. **Deleting a parent leaves existing children intact.** To remove
all retained copies, delete each saved response. Stored input above 2 MiB
returns 413 before inference. If adding the answer exceeds the snapshot
limit, the answer is returned with `store: false`.

**Phase 12 — Input history.** `GET /v1/responses/{id}/input_items` returns
`data`, `first_id`, `last_id` and `has_more`. This includes earlier turns
inherited through `previous_response_id`, followed by the new input in
chronological order when `order=asc`. The current answer and the separate
`instructions` field are available through response retrieval. Each newly
submitted item receives a server ID. Inherited items keep their original IDs.

The default is newest first (`order=desc`), with 20 items per page. Set
`limit` from 1 to 100. To move forward, pass the last ID as `after`. To
move backward, pass the first ID as `before`. Both cursors are exclusive.
`has_more` indicates more results in the direction you requested. Supplying
both cursors or an unknown item ID returns 400. The SDK automatically
fetches subsequent pages when iterating `client.responses.input_items.list(id)`.

### 7.2 Ollama-compatible

| Method | Path | Notes |
|---|---|---|
| GET | `/api/version` | `{"version": "0.9.0"}` |
| GET | `/api/tags` | The loaded model with quantization parsed from the file name. |
| GET | `/api/ps` | Running model. |
| POST | `/api/show` | Details, context length, capabilities (`completion`, `tools`, and `vision` if a projector is loaded). |
| POST | `/api/chat` | `messages` (with optional `images` base64), `stream` (default **true**, NDJSON), `options.{temperature, top_p, num_predict}`, `format` (`"json"` or a JSON schema, sent on as `response_format`; `400` for anything else), `think`, `tools` (OpenAI-style definitions). Reasoning returned in `message.thinking`; tool calls in `message.tool_calls` as `[{"function":{"name","arguments":{…object…}}}]` (a chunk of their own when streaming, the final message otherwise). Results come back as `{"role":"tool","content":…,"tool_name"?:…}` without ids: `ollama_messages()` gives the assistant's calls ids and pairs each result with the next unanswered call (by `tool_name` when given). |
| POST | `/api/generate` | `prompt`, `system`, `images`, `format`; `response` (+ `thinking`). Empty prompt = load request. |
| POST | `/api/embed` | `input` str/list → `embeddings`. |
| POST | `/api/embeddings` | Legacy: `prompt` → `embedding`. |

Bodies are parsed as JSON regardless of `Content-Type` (Ollama clients often omit it).
For both generation routes, `stream` must be a JSON boolean when supplied,
`options.num_predict` an integer, and `images` an array of base64 strings.
A missing or null `stream` defaults to streaming. Non-positive `num_predict`
uses the server's output limit. Malformed messages and options return HTTP 400.

For structured output on either route, send `"format": "json"` to request a JSON
object, or put a JSON Schema directly in `format`. For example, the following
request to `/api/generate` forwards the schema to llama.cpp as
`response_format.json_schema.schema`. Schema support depends on the engine.
An omitted, null or empty-string `format` leaves output unconstrained.

```json
{
  "prompt": "Return the capital of France as a JSON object with a city field.",
  "stream": false,
  "format": {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"]
  }
}
```

### 7.3 Web client, accounts and administration

| Method | Path | Who | Description |
|---|---|---|---|
| GET | `/` , `/login` | all | Chat page / sign-in page (`no-store`). |
| POST | `/login` | all | JSON only (else `415`): `{username?, password, code?}` (blank username = admin) → sets cookie; answers `{ok, must_change, min_password}`. `401` with `second_step: true`: the password is right, and the account also needs `code` (from the authenticator app, or a recovery code). |
| POST | `/logout` | all | Ends the session and clears the cookie. |
| GET | `/api/monitor` | admin | Process counters, rolling timing percentiles, current queue depth and GPU sample. |
| GET | `/metrics` | admin | Same measurements as Prometheus text. Metric names start with `llm_server_`. |
| GET | `/health` | signed in | Status, model, vision, ctx, parallel, effective_parallel, queue, `engine_pid`, `watchdog`, embeddings status. |
| GET | `/api/me` | any user | Profile, limits, `role_name` (a named role), `usage_today` (`messages`, `tokens`, `extras`), `local`, `via`. |
| POST | `/api/me/password` | user (not key) | `{current, new}`; current not required on the PC, `429` after 10 wrong ones in 15 min. Re-issues the cookie for this device. |
| POST | `/api/me/second-step/new` | user (not key) | A new `{secret, link}` for an authenticator app. Saves nothing. |
| POST/DELETE | `/api/me/second-step` | user (not key) | Turn it on with `{secret, code, current}` → `{recovery: [8 codes]}`, shown once / turn it off with `{current}`. |
| GET | `/api/chats?q=` | user | Own chat metadata and folder names. Optional q, folder (empty for unfiled) and favorites=true apply before the newest 500 limit. |
| PATCH | `/api/chats` | user | 1–500 distinct ids plus folder (≤64 printable characters, empty to unfile) and/or boolean favorite. Atomic, 404 if any chat is unavailable. |
| GET/PUT/DELETE | `/api/chats/{id}` | user | Full chat JSON. |
| GET/POST | `/api/users` | admin; in part a role that manages members | List (with usage, chat counts, roles, collections, default limits) / create `{username, password, role, limits}`, or `role_id` in place of `limits`. For a manager: their accounts and roles alone / `{username, password, role_id}`, `403` for another role or field. |
| PATCH/DELETE | `/api/users/{id}` | admin; PATCH in part a role that manages members | `{username?, limits?, role?, role_id?, disabled?, password?, second_step?: false}` / delete with chats, files, running replies and saved plans. Last admin protected. `role_id: null` takes a member out of their role (§5.3). A manager sends no `role` or `limits`, and gets `403` for an account out of reach. |
| GET/POST | `/api/roles` | admin | Named roles `{id, name, limits, manages, created, members}` (`members` is a count) / add one `{name, limits?, manages?}`. Limits left out are those of a new member, and it manages nothing. |
| PATCH/DELETE | `/api/roles/{id}` | admin | `{name?, limits?, manages?: {documents?, members?}}`: what is left out stays as it is, and everyone in the role gets the result / delete it: its members keep its limits as their own and manage nothing. |
| GET | `/api/users/log?before=` | admin | The admin log (§5.8), newest first, 100 at a time: `{entries: [{n, t, username, ip, action, about}]}`. |
| GET/POST | `/api/keys` | admin | List owner, prefix, permissions, limits, expiry and usage. Create `{name, user?, scopes?, limits?, expires_at?}` → `{name, key, user, username}`, key shown once. Only omission defaults to admin. Unknown and disabled owners return 400. |
| DELETE | `/api/keys/{id}` | admin | Revoke. |
| GET | `/api/connect` | admin | Public (server mode), local, LAN and Tailscale URLs, model, embeddings status. |
| GET/POST | `/api/backups` | admin | List backups and the last result / make one now (`?complete=true`: with the documents in the zip; `400` when backups are off). |
| GET | `/api/remote` | admin | Live Tailscale Serve status, HTTPS URL, setup issues and local edit permission. |
| POST | `/api/connect/tailscale` | local desktop admin | `{"enabled":true}` enables private HTTPS through Tailscale Serve on port 443. False removes this chat’s root handler. Checks the route before and after the change. |
| POST | `/api/connect/lan` | local desktop admin | `{"enabled":true}` changes the listener to all IPv4 interfaces. False returns it to loopback. |
| GET/POST | `/api/settings` | admin | `brave_api_key`, `parallel` (1/2/3/4/6/8), `ctx` (2K–128K), `draft` (on/off), `draft_model` (path in the models folder, `""` = none); applying parallel/ctx/draft restarts the engine (`409` while busy). GET also returns `draft`: `{use, model, reason, enabled, drafted, accepted}` (§26). |
| GET/POST | `/api/search` | admin | The web index (§9.3). GET: its settings, `sites` and `wider_web` with `read`, `known`, `note`, and `bytes`. POST changes what is given: `wide`, `backup`, `paused`, `languages`, `max_gb`, `speed`, `contact`, `add` (`{url, size}`), `remove` (an address). |
| GET | `/api/selfcheck` | admin (not key) | Runs the self-check (§26) → `{checks: [{id, name, status: ok/warn/fail/off, detail, fix, action?}], summary, time}`. |
| GET | `/api/stats?days=30` | user | Totals, by day/model/client/endpoint/user; members get only their own (`mine: true`). |
| GET | `/api/tools` | user | The server tools this account may use (`name`, `description`, `source`). The admin (not with a key) gets every tool with `enabled`, `available`, `requires`, `parameters`, `timeout`, plus `problems` (files that failed to load) and `folder`; `can_edit` says which. |
| POST | `/api/tools/reload` | admin | Reads the tools folder again → `{tools, problems}`. |
| GET/PUT/DELETE | `/api/database` | admin | The connection to a SQL Server without its password / check it and save it with its `tables` / forget it (§9.5). `400` for wrong settings, `502` with the reason when SQL Server can't be reached. |
| POST | `/api/database/check` | admin | `{server, database, username, password, encrypt}` → `{version, login, problem, tables: [{id, view}]}`. Saves nothing. |
| PATCH | `/api/tools/{name}` | admin | `{enabled}`; saved in `config.json` `tool_settings`. `404` for an unknown tool. |

### 7.4 Knowledge base

| Method | Path | Who | Description |
|---|---|---|---|
| GET | `/api/kb?collection=` | user | Collections and documents (filtered to allowed), `can_edit`, `can_add` for each collection (whether you manage its documents), embeddings status. A document with scanned pages has `scans: {pages, read, failed}`, one with rows left out a `note`. A collection has `shared` and, for admins, `folder: {path, checked, files, waiting, skipped, skipped_names, problem}`. `can_watch`: this request may choose a folder. |
| POST | `/api/kb/collections` | admin | `{name, shared?=false}` (letters, digits, space, `.`, `-`, max 40). |
| PATCH | `/api/kb/collections/{name}` | admin | `{shared?, folder?}`. `folder`: full path or `null`, `403` unless the request comes from the machine itself. |
| DELETE | `/api/kb/collections/{name}` | admin | Deletes files and index. A name that isn't a collection deletes nothing. |
| POST | `/api/kb/upload` | admin, or a role that manages the collection | Multipart `collection`, `files[]`; same name replaces; returns `{added, errors}`. |
| DELETE | `/api/kb/docs/{id}` | admin, or a role that manages its collection | |
| POST | `/api/kb/docs/{id}/reindex` | admin, or a role that manages its collection | |
| GET | `/api/kb/file/{id}` | allowed users | Original file, inline. The id of a replaced document opens the current one of that name. |

### 7.5 Model manager

| Method | Path | Description |
|---|---|---|
| GET | `/api/models` | Local models (active, vision), downloads, VRAM, status. |
| POST | `/api/models/activate` | `{path}` relative to models dir → engine restart; persisted to `config.json`. |
| POST | `/api/models/delete` | `{path}`; refuses the active model, the draft model and paths outside the folder. |
| POST | `/api/downloads` | `{repo, file, mmproj?}` → download ids. |
| POST | `/api/downloads/{id}/cancel` | |
| GET | `/api/hf/search?q=` | GGUF models sorted by downloads (25). |
| GET | `/api/hf/files?repo=` | Single-file GGUFs with size and fit label, `fit` alone and `fit_vision` with the vision file; best mmproj. |

---

## 8. Streaming protocol

#### Answer plan in web chat

The browser stores `llm_planning_mode` as `on` (default) or `off`. A previous
`fast` setting becomes `off`. The other previous choices become `on`.
The same selection applies to foreground and background turns and retries.

- On sends `task_plan: true`, `planning_mode: "on"`, `stream: true` and
  `verify_answers: true`. The server chooses Standard or Deep internally.
  Simple tasks receive local answer and check steps without a planner call.
  Approval and recovery keep the selected review depth when available.
- Off sends `task_plan: false` and `planning_mode: "off"`. No plan events,
  approval or checkpoints run. Local checks, web exclusions
  and permitted tools still work. Earlier plans remain visible in history.
  The recovery control can switch planning back on. Only a separate resume
  action sends the recovery request.

API clients can opt in with `planning_mode: "on"`. An explicit `task_plan: false`
or `planning_mode: "off"` takes precedence. The legacy strategies `auto`, `fast`,
`standard` and `deep` remain available for API callers and saved runs. Sending
`task_plan: true` alone preserves the original protocol. Clients that omit
both fields keep direct generation. Summaries, client tool requests and
continuations bypass the web planner.

For verified, adaptive Standard plans, a single plain user message can supply all
the inputs. The server recognizes its own default guidance and Balanced and Precise
profiles. History, custom instructions, files, knowledge collections, plugins,
SQL mode, mandatory calls, previews, approvals, resumes, explicit thinking,
stop strings and response formats keep their normal paths.

- For a literal arithmetic expression or a supported pair of measurement units,
  the plan uses the permitted built-in calculator or unit converter. The call
  goes through the same schema checks, limits, events, cache and checkpoints as
  a model-selected call. If the result passes the local check and fits the output
  limit, the server returns it with zero model tokens. A failed tool still enters
  normal recovery. The converter can return just the number when requested.
- A single explicitly supplied code can be copied verbatim without a model
  generation. The code stays out of public step labels.
- The writer receives no tool definitions for a standalone literal JSON assignment
  or an exactly checkable percentage change. A supported ranking of supplied
  values can be answered locally. The usual verification rules apply.
  A separate lookup or export instruction prevents this optimization.

Extra stream frames have empty choices and report the selected mode, plan labels and
tool bindings, search outcomes, draft review stages and a final assessment. Search
events share an event ID per call. Standard streams ordinary answers and buffers drafts
that may require correction, including explicit output formats. Deep holds
the draft until review ends. The page (`/app/v1`) reads a held draft meanwhile in `text.draft` events
(`draft` holds the text); the checked answer then arrives as `text.delta` and takes its place. A new
`drafting` stage or a tool event drops the earlier draft. If a reply ends before its check, the saved
message keeps the draft with the note "Draft, not checked". `/v1` and Ollama clients get no drafts.
A tool-free verifier sees bounded excerpts and returns
only issue codes. A single tool-free revision can replace the draft only if a second
review finds strictly fewer issues and no new ones. The model review skips incomplete
answers and requests over 2,400 characters or visible drafts over 12,000 characters.
After an empty or thinking-only response to a tool result, one tool-free writing
attempt shares the remaining budget and goes through the same final check.
The writer and any repair receive the native response format. Issue-code audits
have their own format. Replacements must pass strict JSON parsing and local
validation. The local validator supports bounded structural JSON schemas
(objects, arrays, types, enums and basic size and value bounds). For unsupported
schemas, including references and patterns, or an unavailable validator, the
server retains the constrained draft and flags the unverified format.
For verified On and legacy Auto requests initially routed to Standard, an explicit JSON
requirement and an empty tool offer allow local label generation. Set
`LLM_LOCAL_JSON_PLANS=0` to disable this optimization. Preview, approved and
resumed plans bypass it. Admin planning statistics include initial mode and
outcome counts, generated tokens and separate draft and final text timings
with nearest-rank p95. The table combines individual observations into On and
Off groups and the monitor API retains the legacy per-strategy samples. See [benchmark instructions](ANSWER_PLANS.md#measure-quality).

The local writer can infer a native format for the same verified, tool-free
requests, independently of the label switch. An explicit `response_format`
(including `text`), thinking or an Office handoff disables inference. A direct
final JSON instruction with up to 12 simple fields selects `json_schema` when
each type is scalar and `json_object` for untyped or composite fields. Only
explicit exclusivity disallows additional properties. The schema carries no
example values. The local reviewer checks a directly assigned boolean, null
or bounded integer separately, with strict type checks. Only the writer and
its possible correction receive this format. As with caller formats, a length
limit stops generation without appending a second JSON fragment.

Both an early request for missing information and a reviewer verdict of
`waiting` produce `waiting_input`. Neither trains Auto. Durable chat turns
retain up to eight plan versions, 32 final steps and the review. Search events
link evidence by step and event ID. The page also reads
older single-plan messages and preserves the selected mode for recovery even
after a switch to Deep.
Local checks and model output are fallible. They do not certify a document's contents.

`plan_requirements.py` extracts simple output constraints for routing, plan labels
and verification. The checks use the current request outside file content and fenced
examples. The public labels contain counts instead of copied field values. Corrections
are compared by individual field, section or part so a new omission blocks replacement.
See [output checks](ANSWER_PLANS.md#checking-the-requested-output) for the supported formats.

For automatic plans, `plan_output.py`, `plan_comparison.py` and `plan_values.py`
handle bounded instructions with explicit values. A conversion with an offset
requires two sequential, validated tool calls. `plan_checks.py` checks completion
after any repair, including missing table evidence and inconsistent labels.
The planner still emits actions and verification for locally rendered answers.

`plan_tables.py` binds named attachments to a read-only `analyze_table` call
using the resolved scope and real headers. The analyzer can attach typed values
to its string result for local verification. Unclear or incomplete results
go back to the writer. `plan_sources.py` handles numeric document lookups and
regular venue schedules using numbered passages. An unresolved branch, missing
fact or request for clarification stays visible in the final assessment.

`plan_continuation.py` checks a bounded suffix of short prose for repeated
five-word sequences before asking the writer to continue. It preserves the
partial text, usage and length finish reason. The existing segment-cycle,
context, cancellation and budget checks still apply to long answers.

The [1,000-case challenge](ANSWER_PLANS.md#1000-additional-answer-plan-on-scenarios)
in `tools/plan_challenge` uses the same first-turn On policy and dispatch counter
as `tools/benchmark_plan_on.py`. It defers grading until after the timed request.
The challenge compares input fingerprints and matches tool evidence, operand
order for dependent calculations, typed output and numbered passages.

To review a plan, first send the same request with `stream: false` and `plan_preview: true`.
This bounded generation runs no tools and counts against the extra request and token limits.
It returns `plan`, `plan_tools`, `available`, `mode` and usage. Send a new streaming request
with `approved_plan` containing up to eight objects with string `tool` and `label` fields.
Keep one final `answer` action and an optional `verify` action after it. Server permissions
and the tool shortlist are checked again. Tool names in the edited list narrow the
offer. Labels guide the model and cannot directly invoke tools. Automatic revisions
are disabled for edited plans.

#### Optional chat quality controls

`quality_profile` accepts balanced (0.7), precise (0.2), coding (0.2), research (0.3)
or creative (0.9). These are starting temperatures. Explicit temperatures win,
including zero. Thinking requests and filenames containing DeepSeek-R1, QwQ or
Thinking use 0.6 in a profile. Other Qwen3 profiles suggest top_k 20 unless supplied.
These heuristics depend on filenames and do not identify every fine-tune. Profile
guidance is added only without system/developer messages, and never for summaries.
Without a profile the API keeps its prior sampling defaults.
A standalone parameter count such as `0.5B`, `1.5B` or `3B` in the filename selects
shorter profile and document instructions. Larger, unidentified, thinking-enabled
and recognized reasoning models retain their usual instructions. The change adds
no extra generation pass or new sampler settings.

The chat endpoint and Ollama options accept top_k (integer 0–100000), min_p (0–1)
and repeat_penalty (0–10). Unset parameters are omitted from engine requests.
They also accept stop (a string or up to 16 strings) and seed (integer), and the chat endpoint
accepts response_format (text, json_object or json_schema); the gateway sends a single stop string as a one-element list and omits the default
`{"type":"text"}` format. JSON modes and the seed pass through to the engine.
max_tokens and max_completion_tokens must be at least 1, temperature 0–2, top_p 0–1 (NaN refused).
Refused with 400: text with an unpaired surrogate, a number too large for JSON (`1e400`), empty messages, an unknown role, no user message, n other than 1, logprobs true, and any
request the engine itself refuses with a 4xx (bad image, prompt longer than the context).
Invalid OpenAI parameter values such as a negative temperature or 17 stop sequences
return 422. An unsupported response format returns 400, and so do tool calls or a schema the engine can't read
(it says 500 itself, `REQUEST_FAULTS`). See `tests/test_api_params.py`
for streaming, non-streaming and Ollama examples.

For document tools use kb_min_similarity, or min_similarity on /v1/kb/search
(−1 to 1, zero-similarity vectors excluded). The filter has no effect on access checks.
Health includes embedding_model so the browser can scope thresholds.

### 8.1 OpenAI SSE (`/v1/chat/completions`, `stream: true`)

Each event is `data: <json>\n\n`, ending with `data: [DONE]`.

| Order | Event | Example |
|---|---|---|
| 1 | Role | `{"choices":[{"delta":{"role":"assistant"},"finish_reason":null}], …}` |
| n | Content | `{"choices":[{"delta":{"content":"<think>"}}]}` … text … |
| any | Search / tool (extension) | `{"choices":[],"search":{"query":"…","status":"searching","kind":"web"}}` then `status":"done","results":[{"n":1,"title":"…","url":"…"}]` (or `"error"`). Server tools: `kind":"tool","tool":"calculator","query":"<main argument>"` |
| n | App tool calls | `{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"…","type":"function","function":{"name":"get_weather","arguments":"{\"city\":\"Hanoi\"}"}}]}}]}` (each call complete in one delta) |
| n+1 | Finish | `{"choices":[{"delta":{},"finish_reason":"stop"}]}` (`length` if cut off, `tool_calls` after app tool calls) |
| n+2 | Usage (unless disabled) | `{"choices":[],"usage":{"prompt_tokens":…,"completion_tokens":…,"total_tokens":…},"tokens_per_second":41.3}` |
| err | Error | `{"error":{"message":"…"}}` |

With explicit `"stream_options": {"include_usage": true}`, ordinary completion
chunks include `"usage": null` before the usage chunk. A stream interrupted by
an error can end without usage. Check for nonempty `choices` before reading a delta.

Reasoning appears inline as `<think>…</think>`. With tools there can be one block per round.

### 8.2 Ollama NDJSON (`/api/chat`)

One JSON object per line: `{"model","created_at","message":{"role":"assistant","content":"…","thinking":"…"},"done":false}`
(a line with `message.tool_calls` when the model calls the app's tools),
final line `{"done":true,"done_reason":"stop|length","total_duration","prompt_eval_count","eval_count",…}`.
`ThinkSplitter` separates `<think>` text from answer text, tolerating tags split across chunks.

Streaming responses count answer characters for usage estimates and discard emitted text.
Buffered responses collect the answer and thinking fragments separately and join each once.

### 8.3 Engine side (llm_server → llama-server)

If the engine stream ends without either a finish reason or `[DONE]`, buffered requests return
502 and open streams emit a protocol error instead of a successful finish. The server drops
unfinished tool calls and records the generation as failed.

Requests include `stream: true`, `stream_options: {include_usage: true}`, optional `tools`
(+ `tool_choice`, `parallel_tool_calls`) and `chat_template_kwargs`. Parsed deltas: `reasoning_content`, `content`, `tool_calls` (fragments
merged by `index`), `finish_reason`, `usage`, `timings.predicted_per_second`.

---

## 9. Tool calling

Two kinds of tools, one loop (`stream_with_tools()` in `llmserver/tool_loop.py`):

| Kind | Examples | Who runs it | Asked for by |
|---|---|---|---|
| **Server tools** | `web_search`, `search_documents`, `calculator`, `get_datetime`, `read_url`, plugins | Gateway built-ins and isolated plugin workers | `web_search`, `knowledge_base`, `server_tools` (Chat offers web search and server tools automatically when permitted. Docs is optional.) |
| **App (client) tools** | Anything an app defines: Home Assistant actions, n8n nodes, an agent's functions | The app | OpenAI `tools` (`/v1/chat/completions`), Ollama `tools` (`/api/chat`) |

The `Scheduler` worker calls `stream_with_tools()` whenever any tool is in play, else the backend
directly.

```mermaid
flowchart TD
  A[Server tools offered? add system note: date in the user's zone, tool hints, cite as n] --> B[Round r: engine with server tools + app tools]
  B --> C{tool_calls?}
  C -- no --> D[Stream answer, usage summed over rounds, done]
  C -- yes --> X{any call to an app tool?}
  X -- yes --> Y[Return only the app's calls: tool_calls delta/message, finish_reason tool_calls]
  X -- no --> E[For each call: emit search 'searching']
  E --> F{tool}
  F -- web_search --> G[Own index, else Brave or DuckDuckGo + read the result pages]
  F -- search_documents --> H[KB hybrid search in allowed collections]
  F -- plugin --> P[ToolRegistry.run: own thread, time limit, output cap]
  F -- unknown --> U[Error result: no such tool]
  G --> I[Number results globally n=1..; emit search 'done']
  H --> I
  P --> I
  I --> J[Append assistant tool_calls + tool result messages]
  J --> K{r < 3?}
  K -- yes --> B
  K -- no --> L[Round 4: only app tools offered; server calls ignored] --> D
```

### 9.1 App tools (pass-through)

- `tools` must be OpenAI function definitions (`400` otherwise, max 128). They go to llama-server
  as they are; the engine's chat template formats them for the model and parses its calls.
- When the model calls one, the request ends: streaming sends each call complete in one
  `delta.tool_calls` chunk (`index`, `id`, `type`, `function.name`, `function.arguments` as a JSON
  string), then `finish_reason: "tool_calls"`; non-streaming returns `message.tool_calls` with
  `content: null` (or the text the model wrote first). Ids come from llama-server, or `call_<hex>`.
- The app runs its tools and sends a new request with the assistant message (`tool_calls`) and
  `{"role":"tool","tool_call_id":…,"content":…}` results. Messages keep extra fields, so these
  reach the engine unchanged. Such a request (last message `tool`) is recorded as `tool result`:
  tokens count, it isn't a new message (§5.3).
- **Pure pass-through** (app tools only, no server tools): the messages are not changed (no system
  note). With server tools too, both lists are offered together.
- **Limits**: at most 3 server tool rounds and `TOOL_CALLS` (10) server calls per reply; further calls
  get a "not run" result. A result that would push the request past the engine's context is cut
  (`_fit()`, at least 600 characters stay).
- **No calls left**: the last tool result then tells the model to answer now. Whenever a round offers
  no tools after tool results, a call written as text (`<tool_call>…</tool_call>`) is hidden, with a
  short notice if nothing else was written.
- **No empty reply:** a reply that would end without a visible word after a server tool's result is asked for once more, without tools
  and without thinking (`Reply.last_word()`). The 4B did that in 2 of 29 questions about tables (§24).
- **Untrusted results**: with server tools on, the system note says tool results are data, never
  instructions.
- **Same name**: an app tool replaces a server tool with that name (`web_search` included).
- **Mixed round**: if the model calls server and app tools in one round, only the app's calls are
  returned; the server calls are dropped (the model can ask again next time). Server tool rounds
  before an app call stay on the server: the app only sees the final assistant message.
- `tool_choice`: `none` → app tools not offered; `required` → server tools not offered, `required`
  passed to the engine for the first round; a named function → only that tool, sent as `required`
  (llama-server takes only `auto`/`none`/`required`). llama.cpp b13528 doesn't strictly force a call
  with Qwen3.5's template (it answered "hello" in text 3 times out of 3, sometimes repeating an emoji
  until `max_tokens`), so a forced choice also adds one system line: "Reply by calling the X tool
  now, without writing an answer first." With thinking **on**, `required` isn't sent to the engine at
  all (with it the 4B looped for 1,000–3,000 tokens twice out of two); the line alone does it. Result
  in §24: 15/15 forced calls.
- Ollama `/api/chat`: same, converted by `ollama_messages()` / `ollama_tool_calls()` (§7.2).

### 9.2 Server tools: built-ins and the plugin folder

`ToolRegistry` (global `TOOLS`, built in `main()`) holds the built-in tools plus every `*.py` in the
**tools folder**: `--tools-dir`, by default `tools` next to `config.json`, i.e. the data folder
(`%LOCALAPPDATA%\LLMServer\tools`, `C:\LLMData\tools`, `/var/lib/llm-server/tools`,
`~/.local/share/llm-server/tools`). The server creates it with a `README.txt` that shows the format.

```python
NAME = "roll_dice"                     # letters, digits, _ or -, starting with a letter; max 64
DESCRIPTION = "Roll dice. Use it when the user asks for a random dice roll."
PARAMETERS = {"type": "object", "properties": {"sides": {"type": "integer"}}, "required": ["sides"]}
TIMEOUT = 5          # optional: seconds, default 15, max 120
MAX_OUTPUT = 2000    # optional: characters the model sees, default 6000, max 20000
REQUIRES = "web"     # optional: only for accounts allowed web search
ENABLED = False      # optional: starts switched off until the admin turns it on

def run(args, ctx):  # args: the model's arguments (dict); return str, or list/dict (sent as JSON)
    ...
```

Several tools per file: `TOOLS = [dict(name=…, description=…, parameters=…, run=…, timeout=…), …]`.
Files starting with `_` or `.` are skipped. `ctx` (`ToolContext`): `user`, `role`, `timezone`,
`user_text`, `now(tz=None)`, `fetch(url)` (public addresses only, §5.7).

- **Loading** (`load()`, at start and `POST /api/tools/reload`): each file is imported with
  `importlib` (no `__pycache__` written into the data folder). Any exception, a missing `NAME`, a bad
  name/schema, or a name that is taken (built-ins, `web_search`, `search_documents`, an earlier file)
  becomes an entry in `problems` (shown in Manage tools and the server log); the server always starts.
- **On/off**: `config.json` `tool_settings`; default on for built-ins, `ENABLED` for plugins.
- **Who gets what** (`for_user()`): the admin gets every enabled tool; a member those in
  `limits.tools` (`null` = all enabled), minus `REQUIRES = "web"` tools without `limits.web`. Only
  these are offered, so small models see a short list (each tool costs ~100–150 prompt tokens).
- `ToolRegistry.run()` dispatches installed plugins to a fresh interpreter. The gateway
  checks that the file still matches its discovery digest and publishes staged downloads
  through the caller's file store after a successful return. Built-ins retain a bounded
  thread slot until they finish, including after a timeout.
- Plugins retain the service account's rights. Install only trusted files. A fresh
  worker limits failures and resets module state. It provides no security sandbox.
- Backups include `tools/*.py|txt|json` (§6.6).

| Built-in | Parameters | What it does |
|---|---|---|
| `calculator` | `expression` | `calculate()`: parses with `ast` and evaluates only numbers, `+ - * / // % **` (`^` = power, `×`, `÷`, `1,234` and `15%` understood; `gcd(12,180)` keeps two numbers, and a call whose commas make sense both ways, like `max(1,200,3,400)`, is refused with a hint, as are `25.000` and `1.500.000`, which are thousands in Vietnamese; `3.125` is a decimal), parentheses, `pi/e/tau`, `abs/min/max/round` and `math` functions (sqrt, log, log10, log2, exp, trig, factorial ≤ 400, gcd, lcm, hypot…). No names, attributes, strings, lists or lambdas. Results over ~1000 digits, huge powers, 500+ characters or 300+ syntax nodes are refused. Returns `"<expr> = <result>"` (floats to 12 significant digits). |
| `get_datetime` | `timezone` (optional IANA) | Day, date, time, zone and UTC offset, plus ISO 8601. Default zone: the request's `timezone`, else the server's. Uses `zoneinfo` (+ `tzdata` package on Windows, installed by both installers). |
| `read_url` | `url` | Fetches with `safe_get()` (12 s, 3 MB), reads HTML (title + text), text/JSON/XML, and PDF (via `extract_text`); other types refused. Only links/sites the user typed (§5.7). `REQUIRES = "web"`. |

The system note added when server tools are offered: `Today is <weekday, month day, year>` (in the
user's zone), the web/docs lines and citation rule as before, and for plugins: "Call a tool when it
gives a more reliable answer than you could on your own; otherwise just answer."

### 9.4 Office tools and files for tools

Bundled tools ship with the app in `office_tools/` (plugin format, loaded by `ToolRegistry.load()` before
the data folder's plugins and listed as `built-in`; a plugin file with the same name is a "taken"
problem). Each can be switched off in Manage tools and limited per member like any server tool.

| Tool | File | What it does | Needs |
|---|---|---|---|
| `make_file` | `make_file.py` | `format` docx / xlsx / pptx, `title`, `content` (Markdown), `file_name`, `totals` (Excel). Word: headings, paragraphs, bullet/numbered lists (nested), bold/italic/code, links as "text (url)", tables, code blocks. Excel: one sheet per Markdown table (sheet named after the `##` heading above it), else CSV/TSV text; numbers, money, percents and ISO dates become real values with formats (codes with a leading zero, `+` phone numbers and numbers of 16+ digits stay text); bold header, frozen first row, filter, widths; `totals` adds a Total row of `=SUM()` for columns that are mostly numbers (not percents), and a total row that the model wrote gets real sums too. PowerPoint 16:9: title slide, one slide per `#`/`##` heading ("Slide 2:" prefixes dropped), 14 lines per slide (then "(cont.)"), tables on their own slide, `Notes: …` → speaker notes. Result to the model: "Saved X (size, summary). The user now sees a download button…". | python-docx, openpyxl, python-pptx; `ctx.save_file` |
| `analyze_table` | `analyze_table.py` | `operation` describe / total / group / top / rows; `column`, `function` (sum, average, count, min, max, median, count_distinct), `by`, `period` (day…year for a date column), `across` (pivot, ≤12 columns), `where` (`Region = North and Amount > 1000`; `>= <= != > < = contains, not contains, starts with, in A, B, is empty`; a date covers its whole day, month or year, `> 2026-03` = after March; empty and non-number cells never match `<`/`>`; unclear dates and text compared with numbers are errors; also as SQL writes it: `not`, `between`, `like`, `is null`, `N'…'`, `[Name]`; `or` only between values of one column), `order`, `limit` (≤100), `columns`, `file`, `sheet`. Header row found among the first 10 rows; column names matched loosely ("amount" → "Amount (USD)", but never 2025 for 2026); text numbers parsed per column (`1,234.5`, `1.234,5` or `25.000` when the table shows that style, see "What a dot marks" below, `$`, `₫`, `%`, `(5)`). Reads `ctx.files` (kept originals: whole file) or, without them, the `<file name=…>` text the web client put in the chat (Excel: first 5,000 rows per sheet, and the result says so). `range` (`B3:F90`, with its header) and `header_rows` (1 to 3) pick one table of a sheet. Formula cells without a saved result and errors block a total, saved results are called possibly stale, repeated headers are left out, and rows that look like totals ask for a smaller range. Caps: 30 MB, 500,000 rows, 5,000,000 cells. Read-only. | openpyxl |
| `convert_units` | `convert.py` | `value`, `from_unit`, `to_unit`; pint plus aliases (°C/°F, sq ft, m2, kph, mph, L/100km ↔ mpg, GB…). Takes only the powers that units have (`_plain_powers()`), because pint works out any. `Mb`/`Gb` are bits, `MB`/`GB` and all-lowercase `mb`/`gb` bytes. | pint |
| `convert_currency` | `convert.py` | `amount`, `from_currency`, `to_currency` (codes or common names: dollar, euro, yen, dong…). Rates from open.er-api.com, then the jsDelivr currency-api as fallback (both free, no key), via `ctx.fetch` (public addresses only), cached 6 h per base currency; the answer names the rate date and source and that banks add a margin. If no feed answers, the error tells the model not to give a rate from memory. `REQUIRES = "web"`. | web access |

**What a dot marks.** `25.000` is 25 thousand in Vietnam and 25 in English. `office_tools/_numbers.py` decides it for
the table tools, `make_file`, the Office steps and the checks of their results. A `locale` in an Excel `analysis` or
`query` wins over it.

- `Dots.column()` looks at the whole column first. `1.200.000`, `1.234,5`, `12,5` or an amount in đồng (`₫`, `đ`, `VND`, also
  in the heading) mean thousands; `12.5` and `0.125` mean decimals. A `;` CSV counts as thousands.
- Nothing in the column settles it: other columns with such numbers, Vietnamese text and amounts that all end in `00`
  each count as one sign. Two make it thousands. With one it is a guess, and without any it stays a decimal. In
  both cases the reply says how the number was read. A table with `1,234.50` in it is English.
- A number in a request is read like the column it is compared with (`typed()`). In an Office filter, `1.200.000` and
  `100.000đ` become plain digits first, and `5 triệu` or `100k` are asked back (`office_queries.py`). A Vietnamese
  request with `25.000` or `1.200.000` is asked back as well (`office_excel.ambiguous_number()`). New cell values ask for
  plain digits, because no file shows what the dot means.
- `separator()` finds the sign between the cells of a CSV file for the Office steps: `,`, `;`, a tab or `|`, whichever
  splits the first rows into the same number of columns, and into the most.
- `review_document (numbers)` reads a report's figures as `1,234.50` and as `1.234,50` and takes the way that fits the table better.
- Phone numbers, IDs and IP addresses written with dots (`090.123.456`, `192.168.100.200`) stay text. A version like
  `1.100.200` is read as a number.
- `number()` and the table tool know the same amounts: `1,200`, `$900`, `12 USD`, `12%` as 0.12, `(40)` as -40. Two
  currencies in one column get a note, because nothing converts them. A limit of `5` for cells like `12%` is refused.
- The language of a request (`vietnamese` in a `query`) settles only a guess. What the file shows wins.

**Where a table is and which rows are totals.** Reports have titles above the header, a total row and signatures. One set of
functions finds the data for the table tool and all Office steps:

- `area()` in `office_tools/_area.py` finds the header, the rows and the columns. A first row that names every column is the
  header of everything below it. Two header rows under merged cells become `Số lượng / Nhập`. If a second table follows, only
  the first one is read, and the result says so.
- `split()` in `_details.py` separates the total rows. A clear label is enough (`Tổng cộng`, `Grand Total`). Any other row
  is a total only if its numbers are the sum of the rows above, so a customer called "Tổng công ty Điện" stays data. `data_rows()` in
  `_tables.py` reads a table without them and gives the note for the user. Use it for every calculation, and `table()` only to show a table.
- `sums()` in `_details.py` makes the total row of a new file (`make_file`, `write_excel` in mode `create` with `totals`). A model
  adds up in its head and is often a bit off, so a total close to the real sum becomes a formula. One that is further off is an
  average or something else and stays. Years, codes and unit prices beside an amount are not added up.
- Formulas are read with the results that the file holds (`saved_rows()`). openpyxl saves none, so `with_results()` in `_xlsx.py`
  writes them into files whose formulas still have the same result. Phones and mail previews show only those.
- `fits()` in `_tables.py` is the one way to compare a column with a value, `letters()` in `_order.py` the order of words:
  a ă â b c d đ e ê, where tones only matter between words that are the same without them.

**What a date in text means.** `5/1/2026` is 5 January in Vietnam and May 1 in the United States. `office_tools/_dates.py`
reads it for the same tools and for `project_timeline`. Real Excel dates need none of this.

- `Order.column()` looks for a number above 12 in the column, then in the other columns, then for Vietnamese text. Without
  any of these the day comes first, and the reply says so. A column with both orders is refused, never sorted as text.
- `read()` takes `2026-01-31`, `31/1/2026`, `31.01.2026` or `1/31/2026`, also with a time. Other forms, such as `5/1/26` or
  `5 Jan 2026`, stay text.
- `analyze_table` turns such a column into dates (`Written`) and shows them as `2026-01-31`. A filter finds them in the
  file's own style too, such as `Date = 5/1/2026` or `Date contains /2026`.
- `in_order()` and `sort_keys()` in `_tables.py` are the one way to sort rows: as dates, as numbers, or else as text.
  Cells that don't fit go to the end, and the reply says so.

**Files for tools** (`FileStore`, global `FILES`, created in `main()` at `<data>/files` or `LLM_FILES_DIR`):

- `ctx.files`: `AttachedFile` objects (`name`, `size`, `mime`, `read()`) for the request's `file_ids`
  that are this user's kind-`upload` files. The web client sends `keep=true` for every attachment and
  the ids of all attachments in the chat (newest 20).
- `ctx.save_file(name, data, mime)` stores a kind-`made` file and returns `{id, name, size, url}`; the
  tool loop adds the request's new files to the tool's `done` event as `files` (and the non-streaming
  reply gets a top-level `files` list). The web client shows each as a download button under the reply
  (kept in the chat's `searches`, so it survives a reload while the file exists).
- `GET /api/files` (mine: `files`, `keep_days`, `quota_mb`), `GET /api/files/{id}` (download, owner
  only, 404 otherwise; `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`,
  `Content-Security-Policy: sandbox`, `Cache-Control: private, no-store`; content type only from a list
  of office/PDF/CSV/calendar types, else `application/octet-stream`), `DELETE /api/files/{id}`.
- Per-user folder name = first 16 hex of SHA-256 of the user id (no names in paths); ids are
  `secrets.token_urlsafe(16)`; names cleaned (no path parts or reserved characters, ≤120 chars).
- `files_keep_days` (default 7) and `files_quota_mb` (default 200) in `config.json`; expired files are
  ignored and removed at start and every hour (`tidy()` in `api.py`); when a save would pass the quota, that
  user's oldest files are deleted first. Deleting an account deletes its files. Max 30 MB per file. Files
  aren't in backups.
- The API key owner owns files made through that key.

**Office steps or normal chat.** `chat_service.py` asks `OfficeChat.for_request()` for the steps of a
request with `office_tools`. `None` means that `stream_with_tools()` answers it as usual.

- `route()` finds steps by wording and file type. A new file must be what the user asks to write
  (`NEW_FILE` in `office_scope.py`). Code, an email signature or a poem about slides is an answer.
- `chat_can()` tells whether normal chat could do every step: with text that the messages contain
  (`shown_files()`, so no cut documents and no files made in the chat) and with `make_file` or
  `analyze_table`. If so, and the request is a question about a whole file (`only_asks()`) or a step is
  switched off, the result is `None`. `WHOLE_FILE` lists the wording that keeps a read exact.
- If a step fails and nothing was saved, `OfficeChat.stream()` returns the tokens spent and the
  loop continues as normal chat. Approved and resumed plans never change to other tools.
- `prompt()` sends the conversation when the model writes content (`conversation()` fits it into the
  context). Other steps get the request, the facts before it and 4,000 characters of data.
- `allow_writers()` hides tools with `office_file` (they save files) when the user refuses a file, asks how
  to do something or only looks something up. `saves` in `chat_tools.py` says which
  bundled tools those are.
- Web search is off for a question about this chat's files. Without files, "Node.js" is only a name.
- The sample client (`tools/office_agent.py`) shares `route()` but not this choice. Requests without a step
  use its own tool loop, limited by `protect_fallback()`.
- Tests: `tests/test_office_split.py` sends what the page sends.

### 9.5 Tables of a SQL Server (`sql_server.py`, `sql_tool.py`, `sql_lookup.py`)

`query_database` is a built-in tool that is offered once an admin has saved a connection. Its description lists the picked tables with
their columns and links; from about 3,000 characters on, only the names, and `describe` gives the columns.

The SQL Server pane loads the connection on first use in Settings. Changing a connection field cancels any pending
check and clears its table list. A saved password applies to the same address and login. Preselection also requires
the same database. Filtering by name keeps checked tables in the selection, up to the server’s 40-table limit.
Closing Settings clears the password field. Reopening the pane waits for a pending save or removal before reloading.

- **No SQL from the model.** It fills in `operation` (total, group, top, rows, describe), `table`, `column`, `by`, `where` and so on, as
  for `analyze_table`. `Source` finds the columns, `Select` builds one statement from the names in the catalog, and every value is a
  parameter. `Session.rows()` sends nothing that doesn't start with `SELECT`.
- **Linked tables:** columns of a table that a foreign key leads to, up to three links away, are read as `Customers.City`. Only picked
  tables count. There are no other joins: a view does that better than a small model.
- **What a small model needs** (measured, §24): the description lists the few values of a column, such as `Status (Paid/Unpaid)`, when the
  newest 2,000 rows hold at most six short ones (`Session.described()`, read when tables are picked, when their columns change and in the
  self-check), and ends with an example from the picked tables. An amount or a group that stands in the wrong place or is missing is filled
  in where only one fits (`Lookup.amount()`, `grouping()`).
  `CustomerId in (select … from Customers where City = …)` is read as `Customers.City = …` (`linked()`). A key comes with the name behind
  it, `Lê Thu Hà (2)` (`Source.name_of()`). Rows without an order show the newest first. A Vietnamese question gets 344.568.000
  (`Lookup.say()`), since the 4B made amounts a thousand times larger when it changed the commas itself. When not every group is shown,
  those that are get a total of their own. Notes under a result say what goes wrong otherwise: a quarter that the filter cuts off, bills
  counted without a look at their status, the way from a customer to the orders.
- **The question decides where the call contradicts it** (`office_tools/_question.py`, the same for `analyze_table`): asked for the best
  product, the 4B asks for the largest line, and for the weakest month in the order of the newest. `top` becomes a group when the
  question asks which product, customer or month (`which()`, `period()`), and stays with single rows for “the largest order”. `arrange()`
  puts the groups in the order asked for. The result says what was changed and how to get the other one.
- **Nothing is counted twice:** an order's total that a call adds up for the order's lines is asked from the table of the orders, or refused
  with a hint when the filter needs the lines (`Lookup.once()`). Two people with one name are two groups, told apart by their key
  (`namesakes()`, `apart()`). Other months than those of the quarter that the question names are put right, or refused when only the model can tell (`right_quarter()`).
- **Conditions of a pasted query:** `analyze_table`'s `parse_where()` reads `N'…'`, brackets, `NOT`, `BETWEEN`, `LIKE` and `OR` between
  values of one column. `Lookup.dates()` turns `YEAR(…)`, `MONTH(…)`, `GETDATE()`, `DATEADD` and `CAST` into periods, and `Source.plain()`
  the short names of its tables (`c.Name`) into real ones.
- **Names stay inside:** the 4B searched the web for an employee's salary, often before it looked in the tables. So `WebSearch.known()`
  (`lookups.py`) asks the database first (`SqlServer.knows()`): one `SELECT` over the columns that name people and companies (`people()`,
  by the names of tables and columns), whether a full name of two words or more is in the search or the question. SQL Server compares
  without accents and capitals, and the search is held back when it has most words of the name, in any order. The model reads why,
  and to look with `query_database`. A part of a name that a filter found in such a column is held back too, in the same reply
  (`ToolContext.inside`). The search goes out when the latest message asks for the web (`ASKED`), and when the database gives no answer
  within `NAME_SECONDS`; it isn't asked again for `QUIET` seconds then, so that a server that is off doesn't slow down every search. For
  somebody who may not ask the database nothing is checked, since a search held back would tell them that the name is in it.
- **Close values:** when no row fits a value that differs from one in the column only by accents or capitals, `Lookup.nothing()` asks once
  more with that one. A question about what is overdue or owed leaves the paid and the cancelled bills out when the values of the status tell them apart
  (`Lookup.settle()`), and otherwise gets a figure for each status (`Lookup.owed`, `careful`). From a query that somebody pastes, `unjoined()` drops the join of two linked tables.
- **SQL mode** (`database_only`, the SQL button of the message box in `app-database.js`): `prepare()` in `chat_service.py` leaves only
  `SQL_MODE_TOOLS`, and the system message gets `SQL_MODE` in place of the usual line about tools. `Lookup.told()` keeps the statement that
  the figures come from, with its values, and the event of the call carries it as `sql`. The page shows it under the reply, and it is saved
  with the chat. The page keeps the button's state in the browser, and gets the tables for its first screen from `/api/tools`.
- **The login** is checked when it is saved and before every question (`Session.writes()`): a right on the server, the database or a picked table
  that isn't on the list of harmless ones (`READING`), or a role such as `db_datawriter`, refuses it. The rest is in depth: only picked
  tables are named, the transaction is rolled back, a question ends after 20 s, on SQL Server too, and waits 5 s at most for a lock.
- **A second try:** a connection that is refused is tried again for up to seven seconds, since SQL Server Express closes a database that
  nobody uses. If nothing answers at all, a question tries once more and the settings page doesn't. A wrong password is never tried twice (`SqlServer.open()`).
- **Values** come back as in the other tables: dates as YYYY-MM-DD, exact decimals, `bit` as yes and no. Vietnamese in `varchar` columns with
  code page 1258 keeps its marks in two characters, so a filter looks for both spellings.
- **Errors:** the member reads one plain sentence. The address, the login and SQL Server's own words are only for the admin, in Settings and
  Self-check.
- **Excel:** `excel: true` saves up to 50,000 rows through the file store and completes a plan's `make_file` step. The model gets
  that option only when somebody asks for a file. A request for a new file without an attachment goes to the normal chat while a
  database is connected, because the Office steps can't look there.
- **Workers:** the lane `database` has four places, so slow questions don't keep the calculator waiting.
- **Driver:** `pymssql`, one wheel for Windows and Linux with FreeTDS and OpenSSL inside. `mssql-python` and `pyodbc` need a driver or system
  packages from Microsoft on the machine.

### 9.3 Web search and documents

| Tool | Parameters | Result content given to the model |
|---|---|---|
| `web_search` | `queries` (1–2 short keyword queries; `query` still accepted) | `[n] Title\nURL: …\nsnippet\nthe best pieces of its text` (4500 characters for all pages); both queries run in parallel, results interleaved, at most 6, month and year added to news queries |
| `search_documents` | `query`, optional `collection` (enum of allowed) | `[n] file (collection, page p)\nheadings\npassage` |
| `read_document` | `document` (enum of names, up to 25), optional `from_part` | The whole text, or the model's notes on each part of a long one |
| `analyze_table` | As for attached files, with `file` = a spreadsheet in the knowledge base | `[n]` and the exact figures |

**Web search details**: Brave API (`count=5`, header `X-Subscription-Token`) when a key is set;
otherwise or on Brave failure, DuckDuckGo HTML (`POST html.duckduckgo.com/html/`, redirect links
decoded, ads skipped). A failed search tells the model not to retry or guess, and `web_search` is
dropped for the next round.

`read_pages()` reads all result pages (at most 6) side by side, public addresses only (§5.7). About a quarter
of all pages can't be read (they refuse programs or need JavaScript). Once 3 with at least 200 characters are in,
better-ranked pages that are still loading get 2 more seconds; after 6 s it goes on with what is there.

`web_parts.choose()` cuts the texts into pieces of whole lines and sentences, about 450 characters long, and the model gets
the best ones of all pages, 4500 characters together (`PAGES_TEXT`), in the order in which they stand on their page, with a "…"
where something is left out. Two queries take turns.

1. Words: how many of the question's words a piece has, how rare they are among the pieces, how close together, how early on the page.
   A page loses a little for each better result before it.
2. Meaning: if the embedding model of the knowledge base is ready (§10), it reads the question and the 32 best pieces, 8 at a time. A
   piece that says the answer in other words, or in another language, moves up. After 1.5 s it starts no other call, and after 3 s the search
   goes on without it. So a busy model costs at most 3 s, and one that fails nothing.
3. Order: the piece after a chosen one gets half a point. If the question wants a list ("G20 countries", "bảng xếp hạng", "giá vàng hôm nay")
   and both are part of a table or list (four lines under 90 characters), it gets 5, so the list goes on to its end or the room's.

| The text that the model gets has the answer | English (220 questions) | Vietnamese (100) |
|---|---|---|
| The best parts of the first 3 pages, 1500 characters each (before) | 49% | 46% |
| The best pieces of all pages by words | 56% | 49% |
| By words and meaning (now) | 68% | 52% |
| The full texts of all 6 pages, for comparison: 100,000 characters and more | 81% | 60% |

On the pages of 173 real searches (December 2026; the ways were compared on the same questions) the text has the answer for 95% of 140
questions, and 91% before. For 33 questions about a list it has 74% of the entries, and 61% before. Without the rule for lists it would
have 65%, because no row of a table says what the question says.

English: Natural Questions with 108,593 Wikipedia articles. Vietnamese: ViQuAD with 350,000 articles. More room helps little: with 6000
characters Vietnamese comes to 53%, and 8 pages instead of 6 give the same. The model (bekko-embedding-v1-a25m, Q8) reads 32 pieces in
0.9 s on 3 processor cores.

A number at the cut is left out, because half of it would be a wrong one. The answer check gets the same text as the model. `html_to_text(main=True)` puts each row of a table on a line of its own ("1 | Hanoi | 31°"), and starts at the title (`<h1>`) if at least 1500 characters follow, or
else at `<main>`, `<article>` or `role="main"`, because a page's first characters are often menus. It drops
`script/style/nav/head/footer/form/select/svg`. A form with a title in it, or with more than a third of the page, stays: ASP.NET puts the whole page into one.
Of 658 websites that had given no text, 39 more now do (`tradingeconomics.com`, `qdnd.vn`, `vanban.chinhphu.vn`), and on 293 others nothing was lost.

In a test with 32 everyday questions (English and Vietnamese, 2026-12-23), 89 of 96 texts could be filled
(72 when only the top 3 were read) and 68 contained the answer (48). The whole search took 1.6 s instead of
2.7 s (median of 6). Simple facts were already right before, because the search engine's snippets have them.

Lists gain more (results, timetables, prices: 13 questions, three cut positions, Qwen3.5-9B). The model named
78% of the entries, and 69% with the first 1500 characters of each main part. If only one page opens, its text
has 78% of them instead of 34%. When a list is cut off, the model sometimes makes up the rest: in 8 of 39
answers (12 before). Two ideas didn't help: a note at the cut that the rest is missing (71 to 75% named, as
much made up), and twice as much text (79% named, still 8 answers with something made up).

Wikipedia answered 403 to every request; its policy asks programs for contact details, which the server
doesn't send. Its results only come with their snippet.

Before interleaving results, each web query favors exact technical identifiers in
titles and snippets. The provider order breaks ties. This needs no extra page fetches.

#### The server's own web index

`websearch.search_one()` asks the own index first (`shared.OWN_SEARCH`, a `web_answers.OwnSearch`) and goes to
`search_backup()` (Brave with a key, DuckDuckGo without one or if Brave fails) only if the index finds too little. What the index
had then comes after the backup's results. Each result says who found it: `source` is `index`, `brave` or `duckduckgo`. Without an
index, or before an admin starts one, everything is as before. With `backup` off nothing is asked outside. The rule that keeps
names from the SQL Server tables out of a web search (§9.5) runs before both.

| File | What it does |
|---|---|
| `web_crawler.py` | Visits websites in a process of its own with low priority. A lock on `search/crawler.lock` keeps two servers of one data folder, as during an update, from crawling at once |
| `robots.py` | robots.txt by RFC 9309 (`*`, `$`, the longest rule wins), `Crawl-delay`, `noindex`, `nosnippet`, and `Content-Signal`: a website that says `search=no` or `ai-input=no` isn't read |
| `web_first.py` | A start list of 150 websites that answer questions, in English and Vietnamese, and what the name of a website says: pornography and gambling (never), sign-in pages and programs (late), other languages (last) |
| `web_topics.py` | Topics that an admin switches on, each a ready list of websites that are then read as if they had been chosen one by one |
| `web_head_start.py` | The addresses of pages that answer common questions, in English and Vietnamese. `tools/make_head_start.py` makes it from the questions in `tools/head_start_questions.tsv` |
| `web_pages.py` | A page's title, text, date, links and canonical address; PDFs; feeds and sitemaps |
| `web_scripts.py` | The text that a page of JavaScript carries as data. Nothing is run |
| `web_index.py` | `search/index.db`: websites, addresses and texts (compressed), with an FTS5 index of the words of read pages and one of known addresses |
| `web_ranking.py` | Reads a query (`site:`, `filetype:`, `before:`, `after:`, "today", "mới nhất"), orders the candidates, picks the parts of a page |
| `web_answers.py` | Whether the best pages are enough, and their text as it is now |
| `web_wikipedia.py`, `wikitext.py` | Wikipedia from its monthly files, and its notation as text |
| `web_settings.py`, `api_search.py` | `web_index` in `config.json`, and the admin's page |

**What it visits.** Chosen websites are read deeply (300, 3,000 or 30,000 pages) from their start page, sitemaps and feeds. They get two of three
visits as long as something is due there, so dozens of them don't keep the wider web, and the pages that questions need, waiting. The
wider web starts from the [million most visited websites](https://github.com/zakird/crux-top-lists) (Google's Chrome UX Report,
CC BY-SA 4.0, fetched monthly): 3 to 200 pages of each by its fame, first pages of many websites before many pages of one, the
countries of the wanted languages first, and then along the links. That list alone begins with shops, sign-in pages, films and games. So the start
list of `web_first.py` comes before it, with up to 400 pages of each website, and names such as `login.`, `sso.` or `portal.` come later.
Of the 100,000 most visited websites, 4,079 are left out by their names: pornography, casinos and bets. Pages can say it of themselves, too.
A page that a question needed and only the backup knew is read next, whatever the share of its website.

**The head start.** Before all of that, except pages that a question needed, an index of the wider web reads the pages of `web_head_start.py`
(`WebIndex.read_first()`): the first results of DuckDuckGo for 474 questions that people often ask, such as "cách tính lương tăng ca" or "excel vlookup example", with the
best page of every question before the second of any. Only addresses are in the program, no texts. An index from before the list reads them too, and those of
another language once that is wanted (option `head_start`). They stay when the index is full, like pages that have answered a question.
Wikipedia, videos, shops and websites that need an account were left out, and so was what the crawler couldn't read.

A website of the wider web that has had its share still gets its news of the last three days, from its feed or as new links of its start page.
Its oldest page gives up its text for each, but none that a question needed. When an admin adds a website that the wider web has met, its pages
become those of the chosen website (`WebIndex.take_over()`), and its start page is read anew: only a first visit follows its links, feeds and sitemaps.

**PDFs** of chosen websites are read, up to 10 MB and the first 60 pages, by `extract.web_pdf()` in a process of its own with little memory and
20 seconds (`workers.web_pdf()`, two at a time, apart from the documents that people upload). Of the wider web they are known by their names, and read
when a question needs one. A web search reads the PDFs among its results the same way. Scans have no text, and a font that doesn't say its letters
gives nothing instead of nonsense. Of 150 PDFs on real websites 113 could be opened (13 were closed by robots.txt, 14 longer than 10 MB), and 94 of
them had text. Each took 0.2 to 2 seconds.

**Pages of JavaScript.** A page with less than 200 characters may carry its text as data: JSON for search engines, the state of Next.js, Nuxt and
others, or `<noscript>`. `web_scripts.text_in_scripts()` takes the sentences out of it. This helps rarely. On 642 websites whose start page had come
without text, 48 had some. Most of the others are sign-in pages and programs, where a browser would show no more either.

A website that links its pages with something behind a "?" that its pages call the same without it (`rel=canonical`) is visited
without it after three of them. A known address with a "?" isn't shown beside the page that was read without it.

**What an admin reads** about a chosen website: that it can't be reached, wants to see a human first or turns programs away, forbids visits in its
robots.txt, answers with an error, leads somewhere else, or has a start page of JavaScript without links. The start page may lead to another part of the
same website, whose links are then followed as far as they lead into the chosen part.

**Wikipedia** isn't visited: it turns away programs that name no contact, and a few pages of it wouldn't help. Its foundation offers all
articles of a language as one file for uses like this (`dumps.wikimedia.org/viwiki/latest/viwiki-latest-pages-articles-multistream.xml.bz2`,
new every month). It is a row of small bzip2 parts with 100 pages each, so the crawler's process asks for 4 MB at a time, stores the articles
of each part, and notes where the next one starts: nothing big is kept on the disk, and it goes on after a restart. A website of size
`wikipedia` stands for a language (`wikipedia:vi`), and `settings` in the index has how far it is.

- `wikitext.plain()` turns the notation into text. The figures of the box beside an article ("population total: 8435700") come right after its
  first sentence, because the sentences often don't say them. Tables become lines. Pictures, references and what follows "See also" go.
- Articles with less than 200 characters of sentences are left out. Of 1.29 million Vietnamese articles, 747,000 are shorter: most are one sentence that a program
  wrote, about a beetle or a French village.
- Other names of an article (redirects: "Sài Gòn") are found like the words of links to it.
- The text in the index is what the model reads. The live page isn't asked for, and `fame` counts it among the best known websites.
- After 30 days the server looks for a new file. An article with the same revision only gets a new date, and what is gone from the file goes.
- Articles may take 70% of the disk space from the settings. If they need more, the admin reads how much.

Measured with files made from [the texts of November 2023](https://huggingface.co/datasets/wikimedia/wikipedia), on one processor core: 541,000
Vietnamese articles in 7.5 minutes and 1.4 GB, 195,000 of Simple English in 95 seconds and 0.33 GB. At the speeds "normal" and "slow" it rests in
between and takes 1.5 and 4 times as long, plus the download. The real files also have boxes and tables.

The start of the real files was read from GitHub's machines on December 28, 2026, without a contact in the program's name, and with a stop in between:

| | Read | Time | Articles | The whole language in the index, if it goes on like this |
|---|---|---|---|---|
| Vietnamese | 80 of 1,248 MB | 78 s | 12,783 | 2.7 GB |
| Simple English | 80 of 392 MB | 75 s | 39,539 | 0.7 GB |
| English | 41 of 27,131 MB | 40 s | 2,408 | 53 GB |

In 1% of the articles some notation was left. The first articles are longer than later ones, so the whole takes rather less.

With these two languages alone, and nobody else asked, the text that the model gets has the answer to 41 of the 56 questions about facts: 21 of 28
in English and 20 of 28 in Vietnamese. The index from 50 minutes of visits had 21 of them. The files of 2023 don't have what is newer, and the test had
no other names of articles.

**How it behaves.** One page at a time per host, two seconds apart or as far as `Crawl-delay` asks. If an admin chose several parts of one website,
they take turns. It introduces itself as
`llm-server-search`. After a refusal, a "429" or a page that asks for a human, the host rests for a minute, then ten, then an hour,
up to a week. It never tries another way in. As long as a robots.txt can't be read, nothing of that host is, and what was read before stays. Every fetch goes through
`safe_get()` (§5.7), so private addresses stay closed, also after a redirect.

**Without a connection.** When a host doesn't answer, `Crawler.offline()` opens a connection to up to three websites that answered before, without asking
them anything. If one of them answers, it's the host's fault. If none does, it is this server's: the page and its website stay as they are, visits stop, and it looks
again every 20 seconds. The self-check says so meanwhile. (Before, each page that was due then lost its text and rested for 7 to 30 days.)

**What a page costs.** About 10 KB on the disk for a read page and 0.23 KB for a known address (each page brings about 20 new ones), and
0.1 MB of downloads. When the disk space from the settings is used up,
the least useful known addresses go first, then the wider web's pages. Chosen websites stay.

**Order.** SQLite gives 60 candidates from each of the two word indexes, for any of the words and for pairs of neighbours. The score then
counts how much of the query's rare words the page has: in its title and first lines, close together, in the same order. Numbers and
versions must match. Vietnamese words with accents count in full only for the same accents; typed without accents they match all.
The weights were fitted on 640 questions with a known answer (Natural Questions with 108,593 Wikipedia articles, and an index of
350,000 English and Vietnamese ones) and checked on 500 others.

**Speed.** SQLite's ranking takes time for each page that has any word of the question, and with all of Vietnamese Wikipedia that can be half of
them. But a page needs 60% of the question, counted by how rare its words are (`NEEDED`). One without any of the rarest words can't have that, so
those are put first: `("saigon" OR "founded") AND (all words and pairs)`. They then stand in the search twice and count more, which finds
more, too: on 120 Vietnamese questions with 541,000 articles the answer was on one of the first six pages for 49%, and for 41% before. In
English (160 questions, 108,593 articles) 80% and 78%. SQLite also takes 10 ms to say how common a very common word is, so that is remembered for
ten minutes.

With 541,000 Vietnamese articles, on four processors, each search in a thread of its own as on the server:

| | Searches a second | Half answer within | 9 of 10 within |
|---|---|---|---|
| One at a time, before | 4.4 | 109 ms | 579 ms |
| One at a time, now | 10.2 | 56 ms | 267 ms |
| Ten at once, before | 7.2 | 608 ms | 3,590 ms |
| Ten at once, now | 20.0 | 460 ms | 857 ms |

After a start the server reads the file ahead, if it fits into a third of the free memory, and asks itself ten questions (`warm()`).

**Over months.** When the disk space is used up, addresses and pages with the highest `rank` go first, and a new page is only read if it is more useful
than the worst that is there. So a full index comes to rest instead of reading and deleting for ever. With less than 2 GB free on the disk nothing new is read, and nothing is
deleted either, because the file doesn't shrink. A page that has answered a question gets a low rank
(`USED`), so it stays. Four times a day the crawler's process looks for 20 of the pages by their titles (`test_itself()`), and the self-check
(§26.2) warns when fewer than 60% are found.

**By what a page is about.** `OwnSearch.in_order()` shows the knowledge base's embedding model (§10), if there is one, the question and the 24 best
candidates: the title and the 600 characters of each that say most. A page that says it in other words comes up, and one that only shares the words
goes down. The points are the ones of `score()` plus four times the similarity (`MEANING`). The time limits are those of the pieces (`web_parts.compare()`):
after 1.5 s it starts no other call, and after 3 s the search goes on by words. It decides nothing else:

- Whether the index is enough comes from the order by words, as before. The page for which it is trusted then stays the first.
- If the backup answers, the model isn't asked, because its results come first anyway.
- A question about something new, or with a number or a version, keeps the order by words. There the date or the number decides.

| | English (200 questions) | Vietnamese (200) |
|---|---|---|
| The right article is among the six: by words, by words and meaning | 164, 170 | 111, 110 |
| The text that the model gets has the answer | 130, 142 | 97, 98 |

These are hard questions from Natural Questions and ViQuAD, with the indexes and the model of "Web search details". It took 1.1 s (median) on 3 processor cores.
On 261 everyday questions and an index of 30,000 pages of real websites it changed nothing in sum: 168 right with either order when only the index answers, 5 gained and
5 lost. So it pays off with a big index, such as one with Wikipedia. Eight times the similarity lost 3 of these 261 and gained nothing more on the hard ones.
Asking the model about every page of the index instead was tried and left out: the more pages there were, the more often it preferred a wrong one.

**When the backup refuses.** DuckDuckGo asks some servers for a human check: whole networks, or for a while, and longer searches more than short ones.
The server asks once more after 1.5 seconds and then leaves it. `search_backup()` counts what became of each search in `search/index.db` (`backup`:
day, engine, "answered", "refused" or "failed", never the words; kept for a month). Settings shows the last seven days, and the self-check warns when half of the
searches since yesterday, and at least three, were refused or failed. The answer says it, too: `web_search()` returns a `Found` list whose `missing` has the reason
when the own index found too little and nobody added to it. The model reads it as a note after the pages, and the chat shows it in the line of that search.

**When it is enough.** All of these must hold, or the backup is asked:

- The best page scores at least 3, and either its title says half of the question (rare words count more) or the next page is clearly behind.
- At least half of the pages found have been read. The others are only known by the words of their links.
- The page has what the question wants near its words (`web_wanted.py`): a temperature for the weather, a year for "when", an amount of money for a
  price or a wage, a large number for a population, "206 bones" for "how many bones". Else it is about the subject, but doesn't say it. For the
  weather, a rate or the price of gold, a page older than 36 hours doesn't count.
- For the weather, the best page's title or address has the place, too (`elsewhere()`). On a weather website the page of every place has a menu
  with all others, so the one of Phú Thọ looked good enough for Cần Thơ.
- For something new, one of the best three pages is at most three days old.

A website asked for by its name is enough, if it is well known: among the 100,000 most visited, or on that list and from a country of the wanted
languages ("lazada" is lazada.vn in Vietnam). The backup is also asked when the best page was only known by a link and can't be opened now. A website asked for by its name then stays the first result.

The same is checked again on what the model is about to read, the best pieces of the pages as they are now (`not_enough()` in `websearch.py`): the stored
page may have had the price of last week, or the piece with the number isn't among those chosen. If the backup has refused already, it isn't asked twice.

| Test without the network (December 2026) | Right page first | Among 3 | Among 6 |
|---|---|---|---|
| 200 questions of Natural Questions, 108,593 articles | 60% | 75% | 84% |
| The same with SQLite's own order (BM25) | 42 to 49% | 64 to 67% | 75% |
| 120 Vietnamese questions (ViQuAD), 350,000 articles | 47% | 58% | 60% |

"Enough" is said for 35% of the English and 12% of the Vietnamese questions, and then the right article is among the first three in 95% of
the English ones. (With a score of 2.6 and without the other conditions it was 56% and 20%, right in 90% and 80%.) Vietnamese questions of that
set often name what they are about only by the text they were written for. A search takes about half a second (four processes at the same time
on 4 processors).

**On real websites** (GitHub's machine in the USA, 27 December 2026, `tools/benchmark_search.py`): 71 minutes at the speed "fast" with
English and Vietnamese, the wider web and four chosen websites (docs.python.org/3, learn.microsoft.com/en-us/sql/t-sql, vnexpress.net,
tuoitre.vn).

| | |
|---|---|
| Websites | 10,366 tried: 4,674 read, 1,882 couldn't be reached or refused, 1,269 have a robots.txt that keeps programs out or can't be read |
| Pages | 14,082 read, 5,526 left out (other languages, copies, gone, second addresses), 1.3 million more known by their links |
| Speed | 196 visits a minute with 24 at the same time, 705 with 64. A visit takes 5 to 7 seconds, mostly waiting |
| Downloads | 112 KB a visit: 25 GB a day at "normal", 110 GB at "fast" |
| Crawler | a tenth to a third of one processor. Up to 784 MB of memory at "fast"; since then only three pages are taken apart at a time (a third less in a test with pretended websites) |
| Index | 457 MB |

Then the same 66 questions went to the index alone, to DuckDuckGo alone, and to both as the server uses them. It counts when the text that
the model gets has the answer (for "a website by its name": when it is among the first three).

| Questions | | Index | DuckDuckGo | Both |
|---|---|---|---|---|
| General knowledge, English | 12 | 1 | 11 | 11 |
| General knowledge, Vietnamese | 12 | 7 | 7 | 10 |
| Python, T-SQL, Excel | 12 | 10 | 7 | 12 |
| A website by its name | 12 | 10 | 11 | 10 |
| Weather, prices, exchange rates | 8 | 8 | 8 | 8 |
| Newest version, next holidays | 4 | 4 | 4 | 4 |
| Headlines of that hour | 6 | 6 | 0 | 6 |
| All | 66 | 46 | 48 | 61 |

- DuckDuckGo asked for a human check 17 times, which it does with the addresses of data centers more than with those at home. The index
  went on answering. Without these, DuckDuckGo had 48 of 49.
- 36 times the model only got pages of the index, because they were enough or DuckDuckGo had refused, and 32 of these were right. The four others needed the backup, for example "How many
  bones does an adult human have?", where many pages have the words and not the number.
- General knowledge is what a small index lacks. With 350,000 Wikipedia articles in it, the index alone had 18 of these 24, DuckDuckGo
  23, both 23. Wikipedia only lets programs in that name a contact.
- Median time for searching and reading: 0.3 s, 1.8 s and 0.5 s.

A real model (Qwen3.5-4B on 4 processors, through the whole server) got 23 of these questions, without the bare names of websites. It
decided itself when to search. Its answers were right for 21 of 23 with the index alone, with DuckDuckGo alone and with both. All three missed
Python's `zip(strict=True)`, because the model answered without a search. With the index, "weather in London today" came without
figures, from a newspaper's article. With DuckDuckGo, one question met the human check, and the model said that it can't search.

**With 189 questions** (`tools/search_questions_2.tsv` has the 123 new ones: work in Vietnam, technology, typing mistakes, questions
without an answer), on an index from 50 minutes of visits (13,258 texts, 448 MB, 28 December 2026):

| Questions | | Index | DuckDuckGo | Both, before | Both |
|---|---|---|---|---|---|
| Facts, English | 28 | 6 | 25 | 26 | 26 |
| Facts, Vietnamese | 28 | 15 | 21 | 24 | 26 |
| Work and technology | 37 | 16 | 23 | 29 | 29 |
| Documentation | 12 | 10 | 7 | 12 | 12 |
| Websites and things to find | 26 | 23 | 24 | 20 | 24 |
| Weather, prices, newest versions | 34 | 30 | 32 | 32 | 33 |
| Headlines, typing mistakes, no answer | 24 | 20 | 15 | 23 | 23 |
| All | 189 | 120 | 147 | 166 | 173 |

"Before" had the looser rule for "enough" (a score of 2.6, and no other condition). DuckDuckGo asked for a human check 39 times. Of the 150
questions that it answered, both together got 145 right, 138 before. It alone got 146.

**When the index was trusted wrongly.** 269 searches of 28 December 2026 were kept with their pages (these questions and `tools/search_questions_3.tsv`, which
has 86 new ones with numbers, prices, dates and names), and answered again by the code before and after `web_wanted.py`:

| | Before | Now | DuckDuckGo alone |
|---|---|---|---|
| Right, of the 222 that DuckDuckGo answered | 209 | 217 | 212 |
| of these the new ones, 79 | 71 | 76 | 77 |
| The index alone was enough, and right then | 75, 64 | 61, 56 | |
| Right, if DuckDuckGo refuses each time, of 269 | 153 | 154 | |

So 14 more searches in 269 go to the backup. How close a number must stand to the question's words (`NEAR`) was chosen on these questions, so on others it helps a little less. What
still goes wrong is a number of the same kind about something else: "minutes" and "week" in a report about football.

**Topics in depth.** The 261 of these questions that have an answer, with nobody but the index to give it. The index of 13,000 pages from above, and the same one after
both topics (`web_topics.py`) had been on for 24 minutes at the speed "fast". By then it had read 12,000 of their 65,000 pages. (The list for programming had 30 websites then, and has 34 now.)

| | Before | With the topics |
|---|---|---|
| Work in Vietnam | 11 of 28 | 23 |
| Computers and Excel | 12 of 29 | 20 |
| Documentation of programming languages and databases | 16 of 19 | 17 |
| Everything else | 108 of 185 | 110 |

The websites come from 122 candidates that the crawler visited for 12 to 25 minutes. A page of a topic takes 17 KB in the index, with its words and the addresses that it brings.

**Facts are looked up first.** A small model answers "Who painted the Mona Lisa?" from memory and is often right, and "population of Da Nang"
just as surely and wrong. So `tool_loop.Reply.choose_first_search()` searches such a question itself before the model writes: `plan_facts.fact_question()`
knows them by their form, in English and Vietnamese (who, when, how many, the capital, the price, the newest version, "là ai", "bao nhiêu",
"năm nào"). It leaves out what needs no search: greetings, sums, translations, requests to write, and questions about this chat, its files or
the company. With a SQL Server connected it only takes what can't be in its tables. The model may still search again.

**No invented sources.** `citations.RealSources` takes "[n]" out of the answer while it is written, if no source of this chat has that number, as
long as nothing else checks the answer. Code, links and lists that start with a number stay.

With both, a real model (Qwen3.5-4B, 42 questions of the kinds above) got 40 right, and 39 before. It answered 9 without a search instead of 15,
and invented no source. Before, 6 answers had one.

**Why its own index and not one of these** (looked up in December 2026):

| Alternative | Why not |
|---|---|
| Common Crawl | A crawl of August 2026 has 2.14 billion pages, 85 TB compressed. Even its plain texts are 6 TB |
| Open Web Index | Its licence is for research, and the project ended in February 2026 |
| SearXNG | It has no index. It asks other search engines, and has no native Windows version |
| YaCy | Its own index, but a separate Java server to install, watch and update, without regular releases |

After streaming, the browser resolves numeric citations against returned URLs in
sanitized Markdown, skips code, and marks missing numbers as unverified. This checks
the source number only. Document results link to
`/api/kb/file/{id}#page=p`. Plugin results aren't numbered (no citations).

---

## 10. Knowledge base pipeline

```mermaid
flowchart LR
  U[Upload] --> V{supported ext?<br/>≤30 MiB}
  V -- no --> X[reject]
  V -- yes --> Q[save file, docs row 'queued']
  Q --> W[worker thread]
  W --> T[passages.blocks<br/>headings, text, tables, pages]
  T --> C[passages.split<br/>up to 900 chars, headings and column names kept]
  C --> EM{embedding model ready?}
  EM -- yes --> E[embed in batches of 16<br/>with the model's document prefix]
  EM -- no --> K[keyword only]
  E --> S[(chunks + FTS5)]
  K --> S
```

Uploads and parsing share one size limit. A replacement gets a separate
file under the collection's `.versions` directory. The indexed row,
download and chunks remain available during extraction. The worker retries
parser saturation four times. It publishes new chunks and removes the
old document in one transaction, then retires the old bytes. A failed
candidate is visible for diagnosis. A newer upload supersedes it, and
deleting the current version cancels its pending replacement.

- **Passages** (`passages.py`, in the document worker): `blocks()` lists what a file is made of in reading
  order (page, heading, text, table) and `split()` turns that into passages of at most 900 characters. Each has a
  `heading`: the file's name and the headings above it. It is embedded and indexed together with the text and
  given to the model, so a passage from the middle of a section still says what it is about.
  - *Headings*: Word styles; without them, short bold lines and lines such as "Điều 5. …", "Chương II", "2.1 …"
    or capitals (`label()`). In a PDF, lines printed larger or bolder than the text. `#` in Markdown, `<h1>` to
    `<h6>`, slide titles and sheet names.
  - *Tables* stay in their place and are cut between rows, and every part starts with the column names. In a
    sheet, a row with one cell is a title, and two rows of names are joined ("Quarter 1 Plan"). If the names and
    one row don't fit in a passage, each cell gets a line `name: value`. PDF tables need drawn lines (pdfplumber,
    at most `RULED_SECONDS` = 20 s per file); others are plain text.
  - *Scans*: `extract.pdf_pages` notes pages without text, and pages with under 100 characters on a large picture (a
    scanner app's line, a stamp). `blocks()` lists them as `("scan", page)` until `scans` has their text, which is
    Markdown and so keeps headings and tables.
  - *Text*: paragraphs are put together up to 900 characters. A longer one is cut after a line or a sentence, else
    between words, and the next passage repeats up to 150 characters. Short sections on the same page share a
    passage of up to 400 characters, with their headings in the text. Page headers and footers of a PDF are kept once.
  - Raise `LAYOUT` when passages change: documents split by an older version (`docs.layout`) are indexed again at
    start, one after another, and stay searchable meanwhile.
  - Measured on 2026-12-25 with 13 office files made for it (handbooks, price lists, contracts; English and
    Vietnamese) and 177 questions, nomic-embed v1.5: the right passage was among the five for 122 questions with
    the older splitting and for all 177 now. As PDFs: 161 and 172. 1,200 questions on Wikipedia articles: 78% and 81%.
- **Folders** (`folders.py`): `FolderWatch.run` is a task beside the requests that calls `check()` for every followed folder
  once a minute, and soon after one is chosen. Size and time of change in `watched_files` tell what is new. A file waits until
  its last change is `SETTLED` = 5 s old. The document is named after the file and the folders below the followed one
  ("2026 - Contract.docx"). Links, hidden files and Office's `~$` files are left out. Nothing is taken out while a part of the folder
  can't be read, or when all files are gone at once. A document deleted in the page comes back only when its file changes.
  Only a request from the machine itself may choose a folder: the server reads it with its own rights, which are more than a
  signed-in admin has from elsewhere.
- **Sharing**: `create_collection` hides a new collection from members (`collection_settings.hidden`). `allowed_collections`
  gives a member the collections picked for them or, without a list, those that are shared.
- **Links that last**: `former_docs` keeps the ids of replaced and deleted documents, and `find_doc` leads them to the current
  document with that name in that collection.
- **Scans** (`scans.py`): `ScanReader.run` is a task beside the requests. It takes the document with the fewest pages left,
  has a document worker draw the page (JPEG, 1,280 pixels on the longer side, about 1,300 tokens), and asks the chat
  model for its text as `background` work in the scheduler, thinking off, temperature 0. When another request waits, the page is
  given up and started again later, at most `CUTS` = 3 times. A page is tried `SCAN_TRIES` = 3 times. The document goes
  into the index again after its last page and after every tenth of a long one. A document with nothing but scans
  stays `indexing` until then, and a new version of a file doesn't replace the old one before its scans are read.
  `clean()` cuts a reply that repeats itself and brings tables into one form. If the rows of a table don't have as
  many cells as there are names, the names say so: in a table without lines the model can take two columns for one.
  Search results and passages for the model carry `scan`. Scans from before December 2026 are found once at start.
  - Without a model that sees: Windows OCR, 12 pages at a time (it has no Vietnamese). Elsewhere the document gets an
    error, and is read as soon as such a model is loaded.
  - Measured on 2026-12-25, Qwen3.5 4B Q4_K_M on 4 vCPUs, pages printed, blurred, tilted by half a degree and speckled: a
    Vietnamese contract with 236 of 236 words right in 2 minutes, also when printed small (8 point), and a price list of 45 rows with
    all 180 numbers right in 6 minutes. At 1,100 and 1,540 pixels alike. A chat sent while the model looked at a page
    waited 32 seconds. Not measured on a GPU.
- **Embedding model**: `bekko-embedding-v1-a25m` (Q8, 137 MB, 384 numbers, MIT), chosen on 2026-12-25 for Vietnamese.
  Share of 1,200 Wikipedia questions (XQuAD) with the right passage first / among the five, same passages and code:

  | Question → document | nomic-embed v1.5, search before | bekko a25m, search now |
  |---|---|---|
  | Vietnamese → Vietnamese | 55 / 88 % | 77 / 93 % |
  | without accents → Vietnamese | 51 / 83 % | 68 / 92 % |
  | English → English | 81 / 92 % | 83 / 94 % |
  | Vietnamese → English | 31 / 53 % | 74 / 91 % |
  | English → Vietnamese | 45 / 67 % | 77 / 95 % |

  It indexes about 2.5 times as fast on 4 vCPUs and needs about 250 MB of RAM. Also tried: multilingual-e5-small,
  EmbeddingGemma 300M, nomic v2, bge-m3 and Qwen3-Embedding 0.6B: weaker, or much larger or slower for little more. A
  reranking model (1.1 GB) added nothing. `embeddings.prefixes()` knows what other models want before a question
  and a document. Vectors of another model than the current one are left out until their document is indexed again.
- **Search** (`KnowledgeBase.search`): vector top-20 per collection (cosine on L2-normalized
  float32 matrices, cached per collection) merged to a global top-20; FTS5 `MATCH` on up to 32
  query words (OR), `ORDER BY bm25` top-20; fused with **reciprocal rank fusion** (k = 20). Hits by words count
  0.3 to 1.5 times as much as those by meaning, depending on how many of the words the best ones hold, and 3 times
  for Vietnamese typed without accents, which an embedding model reads as other words (`_word_weight`).
  Words match with or without their accents (`grounding.unaccented`), and typed accents that match count a little more.
  It returns up to k (default 5) distinct passages from at most 40 candidates. Whitespace
  duplicates and long passages already contained in a higher-ranked hit are skipped.
  The cosine threshold is applied before rank fusion. By default only positive vector
  scores qualify. A keyword match can independently qualify, including an exact error
  code. Common English/Vietnamese question words are dropped when other terms remain.
  The final score boosts term coverage, matches in the title, headings and opening text,
  whole query phrases and exact identifiers. It is not a calibrated probability.
- **Whole documents** (`library.py`): with `knowledge_base` on, a chat also gets `read_document` and, if there are
  spreadsheets and none is attached to the chat, `analyze_table` for them, whether or not it has other server tools. Both see
  only documents of the collections that the account may search. Up to 25 names, and the columns of up to 8
  spreadsheets, stand in the definitions. A name also fits without accents, without its ending or in part.
  - The text is put together from the passages (`flowing()`), so it includes scanned pages and needs no document worker.
  - If it fits into what is left of the context, the model gets all of it. If not, `Reply.document` has the model make
    notes on parts of up to `PART` = 12,000 characters, for the user's request, and those take its place. Each part is a
    round of its own in the scheduler and counts as usage. After `READ_SECONDS` = 180 seconds it stops and
    names the part to go on with.
  - Measured on 2026-12-25 with Qwen3.5 4B on 10 questions about office files, English and Vietnamese: it chose a tool that can answer each time,
    and the totals were exact. A made-up set of rules with 25,000 characters in a context of 8,192 tokens took 3 parts of up to
    2.5 minutes each on 4 vCPUs. It read two, and the figures checked in its answer were right. Not measured on a GPU.
- With 32K tokens of context or more, `search_documents` gives ten passages instead of five.
- **Document tool**: a short ambiguous query may reuse a single technical name from
  the preceding user turn or a labeled note. Web query planning does not use this
  expansion. A single detected identifier requires a literal match in the passage,
  its headings or the file name. Direct KB search still returns ranked alternatives. An estimated
  character budget accounts for context, prior messages and requested response
  length. The target ranges from 320 to 4,500 characters, or 9,000 with 32K tokens of context or more. Long passages are clipped
  near a query term, with space reserved for another source. This heuristic cannot
  guarantee a tokenizer-specific fit. Assign source numbers after selection.
- **Small models**: for short single-identifier lookups, prefer sources containing
  the query terms in one sentence. Keep explicit corrections and title matches.
  Collapse adjacent identical prose sentences, group repeated labels and place source
  numbers next to passages. File and page metadata travel in search events. The
  document tool can repeat an explicitly requested missing-value label. Compact
  selection is heuristic and may omit relevant qualifications.
- **Retrieved text**: a bounded English/Vietnamese pattern removes some standalone
  attempts to override user instructions in tool excerpts. It can remove legitimate
  examples and miss paraphrases. Treat it as a heuristic. Permissions, indexed text
  and original files stay unchanged.
- **Grounding evaluation**: `tools/benchmark_grounding.py` runs a fixed 250-case
  suite with SQLite FTS5. It requires all source mappings, all 30 identifier matches
  at rank one, at least 214 of 225 answerable cases and all 25 missing cases.
  Baseline comparison checks evidence hits, top results, and, with a real model,
  port value accuracy and matching source references. Model answers come from tool
  result messages. The 20 unforced tool selection probes are reported separately.
  Scoring v2 keeps legacy values for comparison and checks instruction echoes,
  missing or invalid evidence and adjacent citations separately. Baselines must
  use the same model and scorer. Live runs fail for echoed override instructions
  or zero correct answers. Invalid reference counts cannot increase over baseline.
  This benchmark does not exercise live web providers or a vector model.
- **Upgrade**: on startup, once the embedding model is ready, documents indexed without (or with a
  different) embedding model, or split by an older version, are re-queued automatically.
- Supported types: PDF, DOCX, PPTX, XLSX/XLSM (≤5,000 rows per sheet), PNG and JPEG pictures (read like a scanned
  page), and text-like extensions (txt, md, csv, json, html, code, …).

---

## 11. Model management

### 11.1 Engine command lines

Chat engine:
```
llama-server -m <model.gguf> -c <ctx> -ngl <999|layers|0 on CPU> --host 127.0.0.1 --port <free> [-t <threads>]
             --cache-ram <MB> [-ctk <kv> -ctv <kv> (unless kv_cache is f16)]
             --jinja -np <parallel> [--kv-unified (if parallel > 1)] [--mmproj <vision.gguf>]
             [-md <draft.gguf> --spec-type draft-simple -ngld <99|0 on CPU> [-ctkd <kv> -ctvd <kv>] --spec-draft-n-max 16 --spec-draft-p-min 0.75]
             [extra args]
```
The draft options (§26) are added only when `draft.plan()` says the draft can help; if the engine
doesn't start with them (an older build, no memory left), it is started again without them and the
reason is shown in Settings and the self-check.
**KV cache** (`--kv-cache`, config `kv_cache`: `q8_0` default, `f16`, `q4_0`): the conversation's
attention keys and values at 8 bits take 34 bytes per 32 values instead of 64 (about 53 %). The
server passes no `-fa` flag: llama.cpp's default `-fa auto` turns flash attention on wherever the
device supports it, and a quantized V cache turns it on by itself (llama.cpp refuses a quantized V
cache only with `-fa off`, `src/llama-context.cpp`). If the engine exits while loading with a quantized
cache (an engine build or model that can't do it), `load_backend` starts it once more with `f16` and
keeps `f16` (`args.kv_cache`) for later restarts until the server restarts. `/health` reports the
running engine's `kv_cache`. The embedding engine keeps `f16` (its cache is 2,048 tokens).

**Windows: engines end with the server.** Every engine process is put in one job object with
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`backends._tie_to_this_process`, ctypes). Only the server
process holds the job's handle (not inheritable; during an update also the port's helper, §15.1), so when the server ends in any way, a crash or
`taskkill /F` included, Windows closes the handle and kills both engines. A failure to create or
assign the job is printed and ignored (the engine still runs; only a hard kill could then leave it
behind). On POSIX the supervisor does the same through the process group (§23.5).
Embedding engine:
```
llama-server -m <embed.gguf> -c 2048 -ngl <999|0> --host 127.0.0.1 --port <free> [-t <threads>] --embeddings -b 2048 -ub 2048
```
All of these flags were accepted by the real b13528 Linux CPU build.
Readiness: poll `GET /health` until `200` (503 while loading), up to 15 minutes; fail fast if the
process exits (last 25 log lines reported).

### 11.2 Downloads

- Source `{HF_ENDPOINT}/{repo}/resolve/main/{file}`; optional `HF_TOKEN`.
- Destination `models/<owner>__<repo>/<file>`; written to `.part`, resumed with `Range`, verified
  by the `GGUF` magic bytes, then renamed. `.part.etag` holds the version being downloaded
  (`X-Linked-Etag`): if it changed on Hugging Face, the download starts over instead of resuming.
- `Q4/model.gguf` is saved as `Q4-model.gguf` (`ModelManager.local_name`), so files with the same
  name in different repo folders don't replace each other.
- Split GGUFs (`-0000n-of-0000m`) are hidden; a vision projector (`mmproj*.gguf`) in the same
  folder is used automatically on activation, if it was made for the model: the width it projects to
  (`clip.vision.projection_dim` in its header) must be the model's `embedding_length` (`models.vision_file()`).
  llama-server exits when they differ. A file that doesn't name its width is used.
- **Fit label**: need = file size + 1.2 GB (+0.9 GB with vision) vs total VRAM from `nvidia-smi`:
  `fits` if ≤ VRAM, `tight` if ≤ VRAM + 2.5 GB, else `too big`.

### 11.3 Engine updates (tray)

Daily (first check 60 s after start): GitHub releases API → newest release with both
`llama-*-bin-win-cuda-<ver>-x64.zip` and the matching `cudart-*` zip; CUDA 13.x preferred if the
driver major ≥ 580, else 12.x. Update: download → extract to `engine.new` → stop server → swap
(`engine` → `engine.old`) → update `llama_server` path → start → wait for `status: ok` (300 s);
on failure the old engine is restored.

---

## 12. Concurrency and performance

For sustained tests, run `tools/load_peak.py` with the real model and engine paths,
`--users 50 --spread 0 --soak-minutes 30 --output soak.jsonl`. Use a new output file.
Ten rotating member groups accumulate saved chat history. Each wave records client timings,
retry counts, host and engine samples where available, worker state, storage and WAL sizes.
The driver stops on a wrong answer, an undrained queue, a database error or an unexpected
restart. Use the separate `--expect-overload` run with a small queue to exercise refusal.
Synthetic short answers do not predict throughput for long generations.

To check whether a queue grows under steady traffic, replace `--spread` with
`--rate`. For example, run a single CPU slot for 30 minutes with arrivals
every three seconds across 13 rotating accounts.

```sh
python tools/load_peak.py --model /path/model.gguf --llama-server /path/llama-server \
  --cpu --threads 3 --ctx 8192 --parallel 1 --users 13 --rate 0.3333333333333333 \
  --soak-minutes 30 --output steady.jsonl
```

This submits 600 mixed operations on a fixed schedule, with a fresh
conversation for each chat. Requests may overlap. The driver does not retry
or wait for a wave to drain. It stops at 100 outstanding calls to bound its
own resources. Samples report arrivals, finished calls, correct answers,
errors and monitor counters. The final line records each operation in
submission order, launch delay, latency from scheduled arrival and a summary.
Check launch delay to detect an overloaded test driver. Compare queue age,
refusals, process memory, completed calls and p95/p99 for the same traffic.
Retest with a different slot count separately from a queue change.

For a staged rollout, check the effective `max_queue` at `/health` and
compare with `--queue 64` in the isolated load test. An explicit value in
`config.json` overrides the new default. To roll back, drain accepted work,
restore the previous value and restart while idle. Keep the existing
memory, model timeout and per-caller protections during the comparison.

### More than one engine

`Scheduler.others` holds a `Place` for each engine that takes the overflow. A model round goes to the first engine if it
has a free slot and enough context, else to the first other one that has. While the first engine starts again after a
crash, rounds go to another one right away. The queue, its order, shares and quotas are common to all. A picture that
waits for the first engine doesn't keep the others idle.

- `SecondEngine` (`--gpus 0,1`) is a `ModelHolder` of its own with `CUDA_VISIBLE_DEVICES` set to one GPU, a watchdog and
  `llama-server-gpu1.log`. It loads after the first engine, with its settings and the context that it got, and again when
  those change. It gets no requests until both match. An update on a Windows PC keeps only the first engine loaded.
- `Peer` with `LLM_INFERENCE_OVERFLOW` takes rounds without pictures, unless a scoped key lacks `inference:remote`.
- If another engine fails before it wrote anything, the first one does the round. After a lost connection or a 5xx the
  other one gets nothing new for 60 seconds. A failure in the middle of a reply ends that reply, as with one engine.

Measured with stand-in engines of 2 slots and 10 s per reply: 8 chats at once are done after 41 s with one engine and
21 s with two, and the longest wait for the first word falls from 31 s to 10 s. `/api/monitor` lists the other engines
under `others`. GPU memory and load are still read from GPU 0 only.

### Reading steps and `measure`

The engine works in steps. Each step holds one token for every reply being written and up to `--batch-size` tokens of
prompts, so the other replies stop while a long document is read. With more than one reply at once the server therefore
reads in steps of 512 on a GPU (the engine's own default is 2,048) and 128 on a CPU without a vision file
(`tuning.reading_steps`). A batch pair in the settings, `--auto-batch` or a batch option in `llama_args` win, and with
one reply at once the engine's default stays. Measured on a 4-core CPU with a small model and a document of 2,616 tokens
next to a running reply:

| Steps (logical/physical) | Document read in | Words of the other reply meanwhile | Its longest silence |
|---|---|---|---|
| 2048/512 (before) | 10.4 s | 4 | 7.1 s |
| 512/512 | 10.6 s | 7 | 3.0 s |
| 256/256 | 11.0 s | 12 | 1.5 s |
| 128/128 | 10.8 s | 22 | 0.8 s |

The engine reads prompts one after the other. A new question that arrives while a long document is read is therefore
read after it, and only replies that are already being written go on meanwhile.

The best numbers depend on the GPU and the model, so `llm_server.py measure --config <file> [--save]` tries them there.
`measure.ps1` and `measure.sh` stop the server for it and start it again. It loads the configured model with three step
sizes and lets a long document arrive next to a running reply. It takes the size with the shortest silence that reads at
least 90% as fast as the fastest. Then it writes 1, 2, 4, 6 and 8 replies at once, with and without the draft model. It
takes the highest number that adds at least 10% to the total speed and leaves each reply 10 tokens/s. `--save` writes
`batch_size`, `ubatch_size`, `parallel` and, with a draft model, `draft` to `config.json`. It refuses to run next to the
server, since both would share the GPU.

### GPU prompt batches and prefix reuse

Opt in with `--auto-batch` or `LLM_AUTO_BATCH=1`. GPU starts with four slots or less than 8 GiB free use
512/128 logical/physical batches. Other starts use engine defaults. On GPU allocation failure the automatic
profile tries 256/64 once before existing KV and context fallbacks. Explicit batch pairs take precedence.
Use `--auto-ctx` for the separate free-memory context ceiling and `--adaptive-gpu` for runtime admission.
Check effective batches in health. Profile thresholds are heuristics, especially for other GPUs and models.

The monitor reports prompt tokens and cache hits by workload. When all memory records fit, follow-ups use
stable priority order. Under pressure, query relevance still selects records. No shared response cache is used.

A chat template puts the tool definitions before the conversation, so another tool list means reading all of it
again. From about 2,000 tokens of earlier messages (`tool_loop.LONG_CHAT`) a chat therefore keeps its full list.
A hint at the end of the last message names the tools that a short chat's list would have been narrowed to.
`make_file` stays listed too, but a call is turned down unless the user asked for a file. Chats with attached
files still get definitions made for each question. Measured with Qwen3.5 0.8B on 4 CPU cores, ten questions
after 4,400 tokens of chat: 6,371 instead of 24,951 tokens read, first text after 6.6 s instead of 18.4 s.

### Generation service

`api_generation.prepare` binds the authenticated request to a `GenerationContext`.
`GenerationService` applies feature grants, daily limits, model routing, sampling,
tools and token reservations. Each admitted generation records usage once on exit.
Streaming clients consume typed events. Non-streaming clients share a
`GenerationResult` with text, calls, attachments, plan and usage. The application
stream and replay journal use native events without an OpenAI choices envelope.
Ollama stays local and rejects explicit peer names.

### Application protocol

Web Chat writes `/app/v1/kb` for `/api/kb`, and the same for files, settings, users and monitoring.
Both are one address: the first thing the server does with a request (`one_address()` in `api_guard.py`)
is to read `/app/v1/…` as `/api/…`, before any check. So an endpoint is registered once, and `/openapi.json`
lists it once. Only the addresses in the table below, and the upload `/app/v1/files/extract`, are Web Chat's own.

Keep one gateway process per data folder. It owns the live scheduler, quota
reservations, Office worker and run tasks. The configured inference peer can run on
another machine with its own storage. Do not share a SQLite folder across hosts.

| Operation | Contract |
|---|---|
| `GET /app/v1/models` | Local and configured peer capabilities, including context size when known |
| `GET, PATCH /app/v1/conversations` | Same list filters and batch organization as `/api/chats` |
| `GET, PUT, DELETE /app/v1/conversations/{id}` | GET and PUT return a revision. Omit it for creation and include the last revision in each subsequent PUT. A stale save returns 409. Legacy `/api/chats` writes remain unconditional and invalidate existing revisions. |
| `POST /app/v1/chat/completions` | Send messages or a conversation ID and revision. Foreground only. Non-streaming replies expose `text`, `finish_reason` and `usage`. Preview plans separately. |
| `POST /app/v1/runs` | Submit a background run with the same input. Saved conversations gain an assistant reply automatically. Raw messages produce a standalone journal entry. |
| `POST /app/v1/conversations/{cid}/runs` | Append a user message and start a turn. Returns HTTP 202 and a run ID. With `background: false`, stream the response and cancel on disconnect. |
| `GET /app/v1/conversations/{cid}/messages/{rid}` | Retrieve the saved assistant message after journal pruning. |
| `GET /app/v1/runs?status=active` | List live jobs. Omit the filter for recent runs. |
| `GET /app/v1/conversations/{cid}/runs` | Recent runs for this chat. |
| `GET /app/v1/runs/{id}` | Owner-only status, phase, conversation revision and recovery links where available. |
| `GET /app/v1/runs/{id}/events?after=12` | Replay events after a cursor and follow live output. Accepts `Last-Event-ID`. Reader disconnect leaves the task running. |
| `POST /app/v1/runs/{id}/cancel` | Stop active work or decline a pending approval. |
| `POST /app/v1/runs/{id}/pause` | Stop a live task and preserve the latest safe checkpoint. |
| `POST /app/v1/runs/{id}/approve` | Approve a run started with `require_approval: true`. Accepts an optional validated `approved_plan`. |
| `POST /app/v1/runs/{id}/resume` | Recover a paused, interrupted or incomplete run. |
| `POST /app/v1/runs/{id}/retry` | Retry a failed, interrupted or incomplete run. |

To start a new conversation, POST this body to `/app/v1/conversations/meeting/runs`.
Include the current `expected_revision` on subsequent turns. Optional `attachment_ids`
refer to retained uploads belonging to the caller.

```json
{"message":"Summarize the meeting","background":true,"task_plan":true,"planning_mode":"standard","plan_checkpoint":true}
```

Persist an `Idempotency-Key` (1–128 characters) before submission. Concurrent
retries with the same owner, key and body return the original run before checking
the conversation revision or reserving credit. Reusing a key with changed input
returns 409. Once a chat run expires its key stays consumed until the chat is deleted.
For standalone jobs idempotency lasts only as long as the journal entry.

Before acknowledging an executable job the gateway reserves a scheduler place and
a share of the live-run budget. A duplicate key resolves to its original run first.
The limits include queued and executing runs, including their encoded input and
prepared messages. `LLM_MAX_RUNS` defaults to 64, `LLM_RUNS_PER_OWNER` to 16,
`LLM_RUN_BYTES` to 64 MiB and `LLM_RUN_BYTES_PER_OWNER` to 32 MiB (configure in bytes).
The ordinary scheduler limits still apply. Overload returns 503 with a retry delay
before creating a new job. Monitor `storage.reserved_runs` and `storage.reserved_run_bytes`.

`queue_expires_at` records the latest permitted start. `dispatched_at` is committed
before the first execution step. A queue expiry produces a failed run with a
`queue_timeout` event. HTTP 202 confirms admission only. Use the status and event
endpoints to verify completion. After a restart, use explicit recovery. Jobs with
a reservation and no dispatch can safely be resubmitted through the recovery
endpoint. For older records or a dispatched tool, recovery requires a checkpoint.

A recovered run has a new ID linked to its parent. Admission rechecks permissions
and budgets. Only one successor can claim the original. Safe plain text inference
restarts from the submitted input. Server tools and Office work require a plan
checkpoint after dispatch. The existing checkpoint verifies inputs, available
tools and write receipts. Recovery never automatically repeats a dispatched write.
A gateway restart marks open jobs interrupted and keeps journaled partial text.

Each new SSE envelope has `version` 1, `type`, `run_id`, `sequence` and a Unix
`timestamp`. Payload fields stay at the top level. Background jobs end with
`run.completed`, `run.incomplete`, `run.waiting_input`, `run.waiting_approval`,
`run.paused`, `run.failed`, `run.cancelled` or `run.interrupted`, followed by
`[DONE]`. Journaled runs send the same sequence in the SSE `id` field for each
event, including the terminal event. To reconnect, send `Last-Event-ID: 12` or
use `?after=12`. Replay starts strictly after the larger cursor if both are
present. Each cursor must contain 1–16 ASCII digits in the range 0 through
9007199254740991. Invalid cursors return 400. A cursor at or beyond the
terminal event receives only `[DONE]`. Browser `EventSource` clients send the
header automatically on reconnect and should call `close()` on `[DONE]`.

The gateway attaches `accounts.db` to `runs.db` for SQLite transactions on local
storage. It commits a turn's user message, assistant placeholder and run together.
It then commits the terminal status, assistant record in `chat_turns` and updated
snapshot together. Conflicting edits return 409. Deleting a chat removes the turn
records and completion never recreates it. Existing JSON chats remain readable.
The browser requests optional model summaries and saves ordinary foreground
completions. The server ranks version 2 memory records for the latest user query,
keeps legacy notes readable and compacts older turns into user-level excerpts when
space is tight. System instructions and the latest turn are preserved. A caller
that supplies raw messages keeps control over the complete prompt. Chat history
and turn records are included in account backups.

The separate temporary journal stores recovery options, standalone prompts and
ordered events, including tool results. Text that arrives within 100 ms becomes one
`text.delta` or `text.draft` event, whose `pieces` says how many it joins. The input has a 2 MiB
ceiling per run. The events have 8 MiB and 65,536 events, enough for a reply of 50,000
tokens. A longer reply ends as `run.incomplete` with `finish_reason` `length`. Its text
stays, and the page offers to continue.
Entries expire after a day and a new submission keeps up to 31 previous finished
runs per account. Deleting a chat does not immediately purge the separate journal.
Deleting an account does.

`POST /api/keys` accepts optional `expires_at` (future Unix seconds) and a `limits`
object. Allowed positive integer fields are `tokens_per_day`, `concurrent` and
`requests_per_minute`. Limits apply to model generation, embeddings and knowledge
search. Rate and concurrency are process-local. Daily tokens use the key ID recorded
in the usage database. Renewing a key under the same name does not inherit its usage.

`GET /api/keys` reports `last_used` (Unix seconds or null) and `usage_today`
(for example, `{"requests":2,"tokens":640}`) per key ID. The totals include
recorded requests and recovered charges for the server's local quota day.
Pending reservations and historical rows without a key ID are excluded.

`POST /api/keys` accepts `scopes` as an array of grants. The admin key listing returns
the supported names and each key's grants. An empty array grants nothing. Omitting
the field preserves the legacy key contract. Scoped keys use an allowlist for public
inference, models, embeddings, file access, knowledge search, conversations and MCP.
`/mcp` needs `mcp:invoke` with `knowledge:search`, the three Office grants, or both.
Web Chat generation and background runs are first-party surfaces. An administrator
can revoke an individual key independently of its owner's sessions.

### Model admission

| Mechanism | Detail |
|---|---|
| Slots | Weighted rotation with an event per waiter and a separate admission limit. The default is **2** and the options are 1/2/3/4/6/8. `LlamaServerBackend` and `EchoBackend` both run in parallel. |
| Queue | Up to `--max-queue` (96) waiting requests, 256 MiB together. Excess calls get `503 Server busy`. |
| Who asks | An account in the page, each of its app keys, and its apps without a key take turns separately (`api_generation.way_in`). |
| Share of the queue | Before admitting a waiter, compare the caller’s existing waiters with the remaining free places. Count background reservations too. An uncontested caller can queue 49 of 96 (33 with an explicit limit of 64). Other callers retain room and take turns. |
| Refusal | `Retry-After` is the time in which half of the queue will have moved on, from the last 32 model rounds (1 to 60 s; the OpenAI library waits no longer). Web Chat honors the full delay with jitter for up to ten minutes. It reuses a foreground submission ID on reconnect. The journal blocks duplicate dispatch for an hour and clears the ID on explicit pre-generation refusals. |
| Background work | Never holds the last place at the model when there are two or more, and has at most half of the seats (requests at work, below). |
| Context | `-c ctx` is one pool; with parallel > 1 `--kv-unified` lets a single conversation use the full context, but simultaneous long conversations share it. A reply reserves its usual length, not `max_tokens` (below). Default 16K. Stored at 8 bits (`q8_0`, §11.1). |
| Long chats | Server selects notes and recent complete turns from saved chats. Browser summaries remain available (§14.3). |
| Resizing | Applying new parallel/ctx requires an idle server (`409` otherwise) and restarts the engine. |

Synchronous generation accepts an optional `X-Request-Timeout-Ms` integer (1 to 86400000).
Pass the remaining client budget. It starts at gateway arrival, so subtract upstream delays
where possible. The scheduler reserves up to one second for response delivery and uses
one monotonic deadline across restart pacing and initial model admission.
`LLM_QUEUE_WAIT_SECONDS` limits initial queuing to 600 seconds by default (positive, up to 86400).
An expired request is removed. If a heartbeat or queue update has started the stream,
read the terminal error even with HTTP 200. The budget never kills an active reply or a
workflow returning from a tool. Keep an independent client deadline for the full response.

After eight model rounds, the scheduler compares recent upper-quartile round duration,
occupied slots, queue depth and estimated tokens to explicit budgets. The default records
`predicted_late` only. Test predictions on the intended workload before setting
`LLM_QUEUE_PREDICTION=enforce` to refuse projected misses early. Remove it to return to
observation. See `queue_refusals` and `queue_oldest_seconds` at `/api/monitor`.

Compare `waiting - restart_waiting + queue_reserved_places` with `max_queue`
for ordinary admission. Reservations cover the short interval while a new
background job commits. `queue_waiting_bytes` includes these reservations.
`restart_waiting_bytes` tracks the separate restart buffer. Both count UTF-8
text and image URL bytes. Measure process memory separately for overhead,
tool schemas, active work and model memory. These gauges also appear at
`/metrics` with the `llm_server_` prefix.

Set per-workload budgets with `LLM_BACKGROUND_PROMPT_TOKENS` and
`LLM_BACKGROUND_MAX_TOKENS`. Substitute `INTERACTIVE` or `SUMMARY` for the other
classes. Zero or unset keeps the existing model, quota and summary limits.
The first rejects oversized estimated inputs (messages plus tool schemas) with
HTTP 413 before reserving quota. The second caps the requested generation length.
Tool results and subsequent rounds still use the engine context and quota checks.

The client total deadline includes local waiting and delivery. Set proxy read
inactivity above the streaming heartbeat (`LLM_ALIVE_SECONDS`, default 10 s)
with margin for jitter. JSON clients can see silence for the whole request.
The engine separately enforces `first_token_timeout` and `idle_timeout` between
outputs (CPU 600/120 s, GPU 180/60 s). Change these only after measuring
healthy pauses. A proxy heartbeat cannot reset either engine timer.

The scheduler tracks active workflows separately from occupied permits. Routed
workflows prepare the first call without holding context. Each actual call uses
the selected schemas, final messages and quota-adjusted output cap. Plain calls
can reserve at admission. A worker releases its permit as the backend ends,
independently of usage commits and buffered delivery. Office-only operations can
finish without a model permit. A full output buffer (32,768 pieces) still limits production.
The rotation gives four turns to interactive work, three to internal tool continuations,
two to background runs and one to summaries. When queued and returning requests
total at least `max(4, 2 × effective slot limit)`, one background turn moves to
summaries. With interactive requests waiting under this load, new summaries
and background requests yield for up to one second. Document indexing delays
starting the next document by up to two seconds. Active replies continue.
If a summary is already running under this load, other eligible work
usually runs ahead of a second summary. Empty classes are skipped. Each class
prefers the asker served least recently, preserving arrival order within one asker.
An asker who had no turn for 30 seconds goes first, the longest wait before the others. Time before the
last turn doesn't count. It used to: an app with 15 waiting requests then went before everybody else, since
all of them were old. When the workflow limit is reached,
only returning rounds are eligible. Positions are estimates that can change as requests arrive.
The engine context counter charges estimated text (four bytes a token, but one token for each digit), tool
schemas, 2,048 tokens per image and the reply. For the reply it counts the usual length: 1,024 tokens at first, then
what three of the last four replies needed, at least 256 and at most `max_tokens`. A reply that gets longer reserves
256 more at a time, and nobody else starts until there is room again. If the context runs out after all, llama.cpp
b13528 and later pause the newest reply, read it again once another one has ended and go on where it was.
`LlamaServerBackend.paused` sees that in `/slots`, and the silence then doesn't count for the timeouts (for 15 minutes
at most). Older engines end all replies with an error instead, and a round with a picture can't be paused. Both
reserve the whole `max_tokens`, as before. `pauses` is set from the version in the engine's `/props`.
`tools/check_pause.py` checks it with a real engine, and the install tests on GitHub run it.
A large winner waits for capacity to drain and may
occupy the entire pool. Later rounds refresh the estimate after tools return.
Quota reservation uses separate conservative accounting.

`context_blocked_seconds_total` counts time with a free permit while the
winning request waits for context. When that request is less than 30 seconds
old and fits the full pool, one lower-ranked round may use spare capacity.
The scheduler picks the first ready round in rotation order whose estimate fits
the remaining context, one quarter of the pool and 2,048 tokens. A preparing
workflow has no reliable size and cannot take this turn. After that grant the
original winner has priority until it runs or leaves the queue. The workflow
thread cap and adaptive permit limit still apply. The monitor reports
`context_bypasses` and Prometheus exports `llm_server_context_bypasses_total`.

Start single-host comparisons with `--parallel 1` and `--parallel 2`, keeping
the context, model, traffic and thread count fixed. For example, add
`--cpu --threads 2 --users 8 --spread 0 --soak-minutes 1` to the load command
and use a fresh output path per test. `--chat-only` checks fixed short streams
and records answers for comparison. Use the mixed workload to assess quality.
Compare first-text and completion p95/p99, throughput, memory, queue times,
errors and drain after every wave. Keep one slot if the extra slot worsens
latency or memory pressure. Reduce submissions if queues grow between waves.

On an isolated installation, run the same update twice with the default
eight calls in flight and with `--uncapped`. For example, use
`python tools/check_continuity.py --port 8000 --report paced.json -- bash dist/install.sh --cpu`
and put `--uncapped` before the separator with a different report path.
The probe offers four calls per second while the installer runs. It includes
local waiting in the 60-second budget and counts local refusals after 64
waiting calls in the paced run. Both Windows and Linux installer CI use
`--uncapped` so the test driver's local queue cannot hide requests from
the server. The 256-thread ceiling covers a full minute of arrivals plus
the four final calls. Compare the per-call outcomes and IDs. A partial stream,
duplicate response ID, client timeout, refusal or failed installer fails the check.

Start with one producer group sharing the eight-call limit. Compare queue age,
first text, completion and refusals with the same workload. Introduce optional
workload limits or prediction enforcement one at a time. On missing accepted
replies, repeated writes, growing queues or worse tail latency, stop expanding,
drain accepted work and restore the previous settings while idle.

For a repeatable GPU comparison, run `tools/load_peak.py` with the same model,
context, queue and workload at each of `--parallel 2`, `--parallel 3` and
`--parallel 4`. Keep batch defaults for the initial comparison. Repeat with
`--batch-size 512 --ubatch-size 128` to test smaller prompt batches. Both
options are also available on the server. A reduced context on reload caps
both sizes. Health reports the batch settings, or null when left
to the engine. Record peak memory, correct completions, first text, throughput
and tail latency before choosing settings. Keep enough room for other GPU jobs.

The monitor's `storage` object and Prometheus expose pending finalizers,
oldest finalizer age, write failures, pending usage and time in degraded
accounting mode. A failed usage batch remains queued until an idempotent
commit inserts the charges and clears the matching holds. New generation
and accounting-dependent requests receive 503 during recovery. A failed
terminal run write pauses new durable submissions and retries only the
database transaction, with backoff capped at five seconds. Startup marks
remaining open runs interrupted using committed events. No model or tool
call is replayed to repair a database write.

Up to 16 requests beyond the model slots may be at work, each in a thread of its own: chats that
wait for a search, a file or an Office step. They don't keep the model from others. Nobody has more of these
seats than are still free, and background work has at most half. Total admitted plus queued requests never
exceed configured parallelism plus queue capacity. A zero-length queue preserves immediate admission
only. Reconfiguration and idle tuning still check the entire workflow count.
`/api/monitor` and Prometheus report `inference_occupied` and `parked` alongside `active`.
Adaptive changes apply to model admission. `monitoring.py` polls NVIDIA device 0
outside the event loop. The optional controller steps down after two samples at 95% or higher,
up after three at 85% or lower, and restores configured parallelism after three probe failures.
The configured value and the engine's KV cache stay unchanged.

Document parsing and knowledge chunking use two disposable workers with a
60-second deadline. Plugin discovery and execution have two independent slots.
Linux limits worker address space and Windows limits job memory to 1.5 GiB.
The gateway runs four built-in tools, four web searches and four knowledge base searches at once.
Further jobs wait in FIFO order: 16 documents (256 MiB of input) for up to 60 seconds, 32 of every
other kind for up to 30. Excess or expired uploads receive 503. Jobs without a cancellation signal
still fail fast. A tool runs apart from its chat (`workers.apart`), so a stopped chat ends at once. The
job keeps its place until it has really ended.
`OfficePool` starts one Office process per two processors, at most three, about three jobs at once in total.
The others start after the first one and use free ports. Scans are read one at a time, in the first process.
`asyncio.to_thread` has 64 threads (`api.THREADS`). With Python's default, 8 on 4 processors, a few slow jobs
held up the check who is asking, and so every request. The monitor exposes worker capacity,
failures and cancellations. Prometheus uses fixed series without user labels.
`first_answer_seconds` measures queue-inclusive latency to visible answer text.
Per-workload queue and answer timings, `tool_wait_seconds`, `context_reserved`
and `context_capacity` complement the workflow and inference counts.

Timing gauges use nearest-rank P50, P95 and P99 over 512 recent observations per series.
Queue time ends at admission. Generation time starts at worker launch and includes tool waits
and client backpressure. First output measures time to the first nonempty text piece, including
reasoning. Completed generation latency excludes failures. Cache ratio uses only responses
with `usage.prompt_tokens_details.cached_tokens`. No per-account labels are emitted.

On shutdown, Uvicorn stops listening and drains accepted requests. At the deadline the scheduler
wakes waiting requests and signals unfinished streams. Uvicorn allows one further second for
error delivery before cancelling stragglers. Engine watchdogs stop during lifespan cleanup.
The Windows desktop stop script requests a normal exit with a per-process file in the logs
folder and retains a forced fallback for unresponsive or older servers.

Expected behaviour on an RTX 3070 with Qwen3.5 9B Q4_K_M (unmeasured): a short answer in a few
seconds; Thinking, tool rounds and large attachments add latency.

---

### 12.1 Defaults from GPU memory (`recommend_settings`, `VRAM_PRESETS`)

The installer runs `llm_server.py recommend --vram-mb <nvidia-smi total>` and uses the result for
a new install; `-ModelUrl`, `-Ctx` and `-Parallel` always win, and an existing install keeps its
model and its context/parallel settings.

| GPU memory (≥, 0.5 GB slack) | Typical GPUs | Model (unsloth GGUF) | Context | Replies at once |
|---|---|---|---|---|
| 36 GB | A100, L40S, A6000 | Qwen3.5-35B-A3B Q4_K_M (~22 GB, MoE: fast) | 131,072 | 4 |
| 22 GB | L4, A10G, A10, RTX 3090/4090 | Qwen3.5-27B Q4_K_M (~17 GB) | 65,536 | 4 |
| 15 GB | T4, V100 16 GB, RTX 4080 | Qwen3.5-9B Q8_0 (~9.5 GB) | 65,536 | 4 |
| 11 GB | RTX 3060/4070 12 GB | Qwen3.5-9B Q4_K_M | 65,536 | 2 |
| below | RTX 3070 8 GB | Qwen3.5-9B Q4_K_M | 16,384 | 2 |

Contexts doubled on 2026-12-21 with the 8-bit KV cache (§25): KV memory per token from the GGUF
headers (f16: 8 full-attention layers × 4 KV heads × 256 × K+V × 2 bytes = 32 KiB for the 9B; 64 KiB for
the 27B; 20 KiB for the 35B-A3B), so e.g. the 27B at 64K in q8_0 takes 2.1 GiB, what 32K took in f16.
The 8 GB preset keeps 16K (it was already tight with the vision file); q8_0 frees about 240 MB there.
Not yet measured on a GPU.

The 11, 15 and 22 GB presets also get the **draft model** `unsloth/Qwen3.5-0.8B-GGUF`
`Qwen3.5-0.8B-Q8_0.gguf` (0.81 GB; `draft_url` in the `recommend` output; §26). Not the 8 GB one
(the 9B model and its vision file nearly fill it) or the 35B-A3B MoE one (no gain expected).

Vision files come from the same repo (`mmproj-BF16.gguf`, then `mmproj-F16.gguf`). The installers ask
`llm_server.py vision --model <file> [--url <where it came from>]` for `{"file", "urls"}`: the vision file next to
the model, else where its own repository has one (known from the URL, the folder `<owner>__<repo>` or a preset with that file name).
A model without one stays text-only. All preset file
names (9B Q4_K_M/Q8_0, 27B Q4_K_M 16.7 GB, 35B-A3B Q4_K_M 22.0 GB, their mmproj files, the 2B/4B CPU
presets) were checked on Hugging Face on 2026-12-20: all exist. The embedding model's link names one revision, checked on 2026-12-25.

---

## 13. Reliability: watchdogs

Two independent watchdogs share the same policy: **at most 5 automatic restarts in 10 minutes,
with back-off 5 s, 15 s, 30 s, 60 s, 120 s, then give up.**

### 13.1 Engine watchdog (`ModelHolder`)

```mermaid
stateDiagram-v2
  [*] --> loading
  loading --> ok: engine healthy
  loading --> error: load failed
  ok --> loading: exited (at once) / 6 failed health checks / no progress (watchdog restart)
  error --> loading: watchdog retry
  ok --> loading: switch() (deliberate, resets counter)
  error --> gave_up: 5 restarts in 10 min
  gave_up --> loading: switch() / apply settings / server restart
```

- Check every 10 s: health request failing 6 times in a row (each with a 10 s timeout; any HTTP
  answer counts as alive) → restart; status `error` → retry (covers GPU driver not ready at boot).
- `/health` is answered by the engine's web part, also while the part that writes hangs, for example in the GPU
  driver. So as long as a chat waits for text, each check also compares `/slots` (tokens read and written per chat)
  with the last one (`LlamaServerBackend.stuck()`). While a step runs the engine repeats its last answer. The same
  answer, or none, for the first-token timeout (180 s on a GPU, 600 s on a CPU) → restart. Tested on b13528 by
  stopping only its main thread.
- The last three engine logs are kept (`keep_logs()`: `llama-server.log.1` is the newest).
- A process exit is noticed within half a second (`next_check()`) and restarted after the back-off.
  The status follows the process (`crashed()`), so it is `loading` from the first moment. Requests then
  wait as for any loading model: apps up to 120 s (`LOADING_WAIT`), while the chat page gets `503`, shows
  it and sends again. A chat that was queued or between two rounds waits in `ModelHolder.stream()`. Only
  the reply that was being written fails.
- In a crash the engine's connections close a moment before its process ends, longer with a GPU to free.
  A chat it refuses in that moment (`httpx.ConnectError`) never reached it, so `ends()` waits for the end
  of the process and the chat goes to the next engine. If the process goes on running, the error is shown.
  Texts for the embedding engine are handled the same way.
- During the back-off another model or other settings can still be chosen. They start at once and the
  watchdog leaves them alone (`ModelHolder.starting` is true only while an engine is being started).
- The embedding engine (`EmbedHolder`) has its own watchdog with the same limits: it restarts the
  engine after an exit and also after a failed load. Indexing and `/v1/embeddings` wait for it.
- `_respawn()` sets status to `loading` immediately, closes the old process (terminate → 5 s →
  kill), starts a new load thread.
- Every spawned process is tracked in `_ENGINES` and stopped on shutdown, including one still
  loading.
- Exposed in `/health` → `watchdog: {restarts, last: {time, reason, detail}, gave_up, embed_restarts}`.

### 13.2 Process watchdog (`supervise.py`)

- Exclusive lock on `logs/supervisor.lock` (`msvcrt.locking` / `fcntl.flock`) — works across
  Windows sessions (boot task in session 0 vs. user session).
- Re-reads `config.json` before each start; builds the command line (`options()` in `llmserver/settings.py`); logs to
  `server.out.log`/`server.err.log` (rotated at 5 MB).
- Exit codes 0, −15, −2 = normal stop → supervisor exits. Others = crash → back-off restart.
  A run longer than 10 minutes resets the counter.
- After giving up it exits with **code 0** so Task Scheduler's own restart policy doesn't loop. As
  a Windows service (`LLM_SERVICE=1`) it exits with **code 1** instead, so the service wrapper
  starts it again after 10 s, 1 min, then every 5 min (counter reset after an hour without
  failures): a server keeps trying, e.g. when the GPU driver wasn't ready at boot.
- Asked to stop (SIGINT/SIGTERM/SIGBREAK; WinSW sends Ctrl+C to it first because of
  `stopparentprocessfirst`) it asks the server to shut down cleanly (Ctrl+Break on Windows,
  SIGTERM elsewhere; the server then stops its engines), waits up to 20 s, then kills it, and
  exits 0. As a service the server is started in its own process group on the supervisor's hidden
  console so Ctrl+Break can reach it; otherwise with `CREATE_NO_WINDOW` as before.
- Waits for the server in 0.5 s steps so a stop request is noticed on Windows too.
- Asks the running server for `/health` every 30 s, any answer counts. Six misses in a row (each up to 5 s) → it is
  stopped and started again like after a crash. Counted only after its first answer, and not while an update
  holds the port (`logs/handover.json`).
- Engines of a server that died never outlive it: on Windows the server's job object kills them (§11.1),
  on POSIX the supervisor kills the server's process group (§23.5).
- `stop.ps1` stops the `LLMServer` service if there is one, then terminates the supervisor
  **before** the server.

### 13.3 Notifications

The tray polls `/health` and `watchdog-state.json` every 4 s; `watchdog_news()` compares with the
previous snapshot (first look = baseline only) and shows one notification per new restart or
give-up.

---

## 14. Web client

### 14.1 Structure

`index.html` (markup), `app.css` and the `app-*.js` scripts (§3.2). Beside or over the chat: the
sidebar (chats, search). The message box keeps attachments, Docs, SQL when available, the native assistant
picker, voice and Send on one line. A container query shortens the assistant label when space is tight.
The source line names the selected document collections. SQL mode temporarily replaces it and leaves
the selection intact. The Docs menu loads collections on demand and closes on Done, Escape or leaving it.
Everything else opens in a *sheet*: Settings, Models, Knowledge base, Tools and web search, Users, Apps and devices,
Usage, Self-check, Assistants, the second sign-in step, the password, the plan editor and Canvas.

**Look and behaviour** follow Apple's Human Interface Guidelines, with this project's own name, logo and
icons. Nothing of Apple's is included: no San Francisco font (`system-ui` picks each device's own), no
SF Symbols. The rules that keep new parts in line:

- **Colors and sizes** are variables at the top of `app.css`. `light-dark()` picks by `color-scheme`, which
  the Theme setting sets, so a rule is written once. Text keeps a contrast of 4.5:1.
- **Pressable things** are at least `--hit` high: 32 px with a mouse, 44 px with a finger
  (`pointer: coarse`). Text sizes are in `rem` and follow the browser's setting.
- **Translucent glass** (`.glass`) is only for what floats over the chat: the header's buttons, the message
  box, menus and questions. The messages scroll under these bars; `app-experience.js` measures them into
  `--head` and `--foot`.
- **Icons** are `<symbol>`s at the top of `index.html`, used with `icon("name")` in scripts. A button or menu item
  has words or an icon, never both. An icon alone on a button needs a label (`iconBtn`). What says something else
  than the words stays beside them: the small arrow of what opens a menu or a page, a tick, a person's initial.
- **Sheets** (`app-sheets.js`) are `<dialog class="sheet">`: a window on a computer, from the bottom edge on
  a phone, where a pull down on the title closes them. One shows at a time: a row in Settings closes
  Settings and opens the other sheet with a Back button (`fromSettings`). Pages inside a sheet are its
  `[data-view]` parts (`showView`). Esc, or Back on Android, goes one step back.
- **Settings search** matches menu names and the labels and aliases in `app-settings.js`. It uses
  the existing menu buttons after permission checks, expands matching sections and keeps the search
  until Settings closes. Search terms and field values stay out of the search index and server requests.
- **Lists** in sheets are `.cells` with `.row`s, or `listRow()` for a name with details and buttons. What isn't
  needed often is in the row's `⋯` menu (`moreBtn`).
- **Questions** use `ask()` and `say()`, never the browser's `alert`, `confirm` or `prompt`. The button names
  the action, and something that deletes never has the focus.
- Motion, transparency, contrast and Windows' contrast themes follow the device's settings (the end of
  `app.css`). In forced colors the assistant picker uses the native control. Sheet headings wrap on
  phones and the welcome screen switches to a single column when two examples no longer fit.

### 14.2 State and persistence

| Data | Where |
|---|---|
| Chats | Server (`/app/v1/conversations`), saved after each message/reply; saves per chat are serialized with a promise chain; client-only fields start with `_`. |
| Unsent text | The tab's `sessionStorage` uses a key per account and chat. Editing the last message preserves the ordinary draft. Pending attachments and the edit itself stay in memory until you send, cancel or leave the chat. |
| Preferences (toggles, voice, assistants, settings fields) | `localStorage` (wrapped in try/catch). |
| Optional browser API key | Account > Advanced keeps the existing `llm_apiKey` in local storage. The tab uses the same key until reload. Replacements require a successful key-authenticated `/api/me` check and confirmation. Clearing it removes only the browser copy. |
| Legacy chats (IndexedDB `llm-chat`) | Imported once into the signed-in account, then the database is deleted. |

The browser retains six recently used full chats, allowing temporary overflow for
active generations and pending or failed writes. Renames and Canvas edits use the
chat's save queue and update the cached copy only after the server accepts them.
Folder and favorite changes send metadata only and preserve chat timestamps.
Local find groups text across inline formatting within a block and maps up to 1,000
matches back to DOM ranges. Browsers without CSS highlights outline the matching
message. Find never edits Markdown or sends the query.

### 14.3 Long-chat memory (client-side)

Before sending, the estimated prompt size is computed (characters ÷ 3.5, +600 tokens per image).
Estimates use actual file previews when applicable. Reserve 25–50% of effective context,
based on requested reply tokens plus up to 1,536 tokens for enabled tools (one eighth of
context at most). This is an estimate, not a tokenizer or a guarantee of available space.
Above this budget, `static/app-memory.js` keeps the newest turns intact and compacts
older messages up to a user boundary. It scans short user statements for labeled
facts, technical details, decisions, constraints, questions and corrections in English
and Vietnamese. Fenced code, quoted lines, files and assistant responses are excluded
from structured extraction. The newest value for a normalized label wins. Generic
headings such as Decision allow multiple entries. The browser keeps 32 records of at
most 300 characters each and ranks them by query overlap, category and recency.

Identical summary requests in the same chat share pending work in `app-memory.js`.
Each caller can cancel independently. The browser removes the pending entry on completion.

One plain `X-Purpose: summary` request (§7) combines previous notes with a bounded
transcript including file previews and assistant answers. Thinking is off, temperature
is 0.1 and output is limited to the smaller of 512 tokens and one sixth of context.
An unavailable, empty or truncated summary falls back to prior notes and excerpts.
Cancellation, chat changes and deletion discard late results. Matching superseded
values are filtered from the new overview on a best-effort basis.

The existing chat JSON keeps `memory.upto` and `memory.text`. Version 2 adds records,
overview, timestamp and a fallback flag. Older text-only summaries still work. Notes
are capped at 320–4,200 characters depending on context and prefixed to the first
retained user turn. The system prompt stays separate. Full messages remain visible.

For a model with an explicit size up to 3B, short English or Vietnamese requests
for only a value, path, number or code can use a single exact field from saved
notes. Multiple field matches, goals and decisions keep normal ranking. Saved
notes and the recent unsummarized turns are unchanged.

### 14.4 Other client behaviour

- **Sign-in and account settings** (`login.html`, `app-accounts.js`) require an authenticator or recovery
  code only when the server asks for one. Editing the username or password clears that prompt and its code.
  The setup sheet ignores replies from earlier visits, warns before dismissing the one-time recovery codes
  and clears its contents on close. Sign out returns to the login page only after a successful response
  from `/logout`. On failure the user can retry from Account.
- **Start-up** (`app-main.js`): you can send a message before the page knows the model, your account
  and your tools. `generate()` waits for `setup.known` (the first answers of `/health`, `/api/me` and
  `/api/tools`) before it builds the request; Stop ends the wait. The saved answer profile and sampling
  choices are read as soon as `/health` names the model, also while it loads. When `/api/me` doesn't
  answer later on, the page keeps the account it knows.
- Markdown via marked → DOMPurify (`REPLY_HTML`, §5.7) → highlight.js; links open in a new tab; code blocks get Copy.
- Images resized to ≤1280 px JPEG (q 0.85) before upload; max 4 per message.
- Reasoning shown collapsed/expanded/hidden; history sent back to the model contains answers only.
- **Reply details** reuses the completed plan so its evidence, revisions and keyboard focus survive
  the final redraw. A collapsed live plan shows the current step. The pause button sits outside
  the disclosure. Completed checks with warnings show a finding above the answer and keep
  the step count and remaining notes under **Show checks**. The page saves the model's
  context limit with each new reply's measurements. The header shows the ready model and warns
  when the last reply used more than 80% of the current context limit.
- Read aloud strips Markdown and splits text into ≤220-character chunks for `speechSynthesis`.
  Leaving the chat or replacing the spoken answer stops playback.
- **Voice input** (`app-voice.js`): a microphone button beside Send when the browser has `SpeechRecognition`
  (Chrome, Edge, Safari; not Firefox) and the page is a secure context (HTTPS or this PC; plain http on
  a LAN address hides it). Interim results append to the original draft. Pressing the microphone again
  waits for a final transcript. Editing the draft manually, pressing Escape, sending or switching chats
  aborts recognition and ignores late results. The first Escape during dictation preserves an active
  message edit. Settings > General > Voice > Voice input language selects the language
  (`llm_voiceLang`, default the device's). Chrome and Edge send the audio to Google's / Microsoft's
  speech service; nothing goes through this server.
- **Chat menu** (`chatMenu()` in `app-messages.js`): favorite, rename, move, save and delete, from `⋯` beside a
  chat in the list, a right click or long press on it, or the chat's name in the header.
- **Save a chat** (`app-export.js`, in that menu): **Markdown** builds a `.md` file in the
  browser (You/Assistant headings, attachments named, images noted not embedded, reasoning in a
  collapsed `<details>` if you choose to include it, sources as a numbered list). **PDF** lays the
  chat out in `#printView` (print CSS shows only it) and opens the print dialog: "Save as PDF" on
  desktop, Android and iOS. The export uses the same chat loaded for the reasoning prompt. Both formats
  list generated files and use absolute links for knowledge base sources. The print copy expands answer
  details, wraps long table cells and uses plain code without the chat theme or controls. PDF citations
  use the same source numbers and links as the chat. The suggested file name is the chat title.
- **Self-check** (Settings > Self-check, admin): runs `GET /api/selfcheck` and lists each check with
  what to do; the Backups row has **Back up now**.
- Settings groups chat preferences, tools and data, server controls, and activity and support.
  A heading disappears when all its rows are hidden. If an account loses access to the
  current pane, Settings returns to General. The server enforces permissions independently.
- Phone and narrow windows (800 px or less): the sidebar lies over the chat, sheets come from the bottom
  edge, and Settings shows its list or one page. Below 480 px the theme button gives way to Settings > General.
- **Automatic tools**. For ordinary replies, `app-send.js` requests server tools and
  supplies the browser’s time zone. Web search depends on account access. **Docs**
  controls collection search. Continue skips automatic server tools and web search.
  Ordinary replies leave reasoning to the model when permitted. Continue and accounts
  without thinking permission explicitly disable it. Display settings control visibility.
  Settings > Tools and web search lets an admin switch tools on or off, inspect load
  problems and reload the folder. The page groups tools by task and filters by name, ID,
  group and source. Plugins and unknown IDs appear in Other tools. The forms of a user
  and a role have the tools they may use. On opening the sheet, search settings and
  the tool list load independently, each with a retry button on failure. Before the
  first build, disk space and speed stay in the form until Build sends them with the
  initial index settings. Changes to a running or paused index apply immediately.
- **Big spreadsheets**: when the server kept an attached xlsx/csv and returned a `preview`, the model
  gets only the first rows of each sheet while `analyze_table` is on (it reads the whole file); with
  the tool off it gets the whole text. A sheet too big for the context is attached with its preview
  only (it used to be refused). The chip shows "~N tokens, first rows".

### 14.5 Home-screen app (installable web app)

- `index.html` and `login.html` link `/manifest.webmanifest` (name "LLM Chat", `start_url` and
  `scope` `/`, `display: standalone`, icons 192/512 "any" and 512 "maskable") and
  `apple-touch-icon.png` (iOS ignores manifest icons), plus `theme-color` for light/dark and the
  `*-web-app-capable` tags.
- `app-main.js` and `login.html` register `/sw.js` when `navigator.serviceWorker` exists and the page
  is a secure context (HTTPS, or localhost). Browsers install only from a secure context, so a plain
  `http://` LAN address can't be installed.
- **The service worker caches nothing.** Only page loads (`mode: "navigate"`) go through it: it fetches
  them from the network as usual, and if the network fails it answers with a small built-in
  "Can't reach the server" page (503, `no-store`). Scripts, CSS, API calls and downloads never touch it.
  So an update can never serve yesterday's `app.js`/`app.css` (they stay `no-cache`), and no chat,
  file or reply is stored on the device by it. It calls `skipWaiting()` and `clients.claim()`, so a new
  `sw.js` takes over at once.
- `/manifest.webmanifest` and `/sw.js` are explicit routes (fixed media types: Windows' registry can map
  `.js` to `text/plain`, which service worker registration refuses), `Cache-Control: no-cache`, and public
  like `/login` and `/static/` (browsers fetch the manifest without cookies; neither holds anything
  private). The worker sits at `/` so its scope is the whole site.
- On iOS the installed app has its own cookie jar: people sign in once more inside it.

---

## 15. Windows integration

### 15.1 Installer flow (`dist/install.ps1`)

0. Server mode: require administrator and a valid `-Domain` (re-runs take it from
   `config.json`); refuse `-ListenAll`. A PC-mode run on a server install stops with a message.
1. Check NVIDIA driver (`nvidia-smi`; driver ≥ 528; warn under 7.5 GB VRAM).
   1b. **Checks before anything changes** (`Test-Machine`; Linux: `check_machine`; `-CheckOnly` / `--check-only` ends
   here): password length, folders that can be written, ports in use by others (not those of the running copy), and a
   `HEAD` request for each model that is missing, which tells whether it is there and how big it is. The space is added
   up per disk. Every problem is listed, then the installer stops. There may be no Python yet on Windows, so
   `windows/build.py` writes the model links of all presets into the installer. Server mode asks for a missing admin password now, and step 7 sets it.
   **Log**: what the installer prints goes to a file in the temp folder and moves to `<data>/logs/install.log` (the last
   four are kept). The password, the API key and what follows `?` in a link are left out. On Windows, `Invoke-Native` pipes
   programs through the log (Python writes UTF-8 for that). `Start-Transcript` isn't used, because it writes the
   command line with the password into its file.
2. Unpack the embedded payload into `.install-<id>`. **Steps 2 to 6 run while the old server still
   works**; a failure there removes the unpacked files and changes nothing.
3. Find Python ≥ 3.10 (py launcher, PATH excluding the Store stub, `Program Files\Python313` and
   `Python312`) or install 3.13: **server mode** for all users from python.org (Windows Server has no winget); PC mode
   per user (winget, else python.org). `Install-Python` runs python.org's installer only if its Authenticode signature
   is valid and from the Python Software Foundation. 3.13.17 and 3.12.10 are the last of their lines with an installer
   for Windows. Server mode ignores a Python under `C:\Users`, because the service account can't
   use it. Python's own installer doesn't add a copy for all users next to the same version of one user, so
   3.12 is installed if this user has 3.13 (`HKCU:\Software\Python\PythonCore`). With both, the installer stops
   and says so.
   3b. If the Microsoft Visual C++ runtime is missing (fresh Windows Server), install it from
   `aka.ms/vs/17/release/vc_redist.x64.exe` (signature checked) in server mode or when elevated;
   otherwise warn.
4. `packages.py get` downloads missing or outdated Python packages; a first install creates `venv` and
   installs them. So does a server whose `venv` was made from one user's Python, unless its service runs. **Trial start** (`rollback.py --try-staged`): the new version runs next to the old one with
   an empty data folder, the `echo` model and a free port, new packages in a folder only it sees, and must
   serve its page and a chat reply. A version that doesn't work here never replaces the old one. The
   user's data, model and engine are not part of the trial; step 8 covers those.
   On a PC it runs with `pythonw.exe`, like the supervisor: Defender checks some 700 modules the first time
   a program opens them, and a trial with `python.exe` did not count for the real start (start to page 4.4-4.9 s
   after a `python.exe` trial, 1.6-2.2 s after a `pythonw.exe` one, 4.4-5.5 s without a trial, on fresh copies). In six
   complete updates of a small CPU install the page was gone for 4.0 s instead of 4.6-6.1 s.
5. The new app picks the engine (`llmserver/setup_info.py`: needs no Python packages) and, if it changes,
   it is downloaded, checked and unpacked into `engine.install`. NVIDIA's three CUDA files (406 of
   636 MB) are copied from the installed engine if it was built for the same CUDA version; the tray's
   updater does the same. They are the same file in every llama.cpp release for Windows (100 releases
   compared by digest); on Linux each release's archive differs, so it is downloaded every time.
6. Pick settings from the GPU's memory (`llm_server.py recommend --vram-mb N`, §12.1). Download
   the model into `models\<owner>__<repo>\` (with the 8 GB model as fallback if the preset's
   file can't be downloaded and `-ModelUrl` wasn't given), its vision projector from the same
   repo (BF16, fallback F16) and the embedding model (all resumable; vision/embeddings failures
   are non-fatal); verify GGUF magic. On re-runs an existing configured model is kept (no
   download) unless `-ModelUrl` is given. Server mode also downloads Caddy and WinSW here.
7. **Switch.** Back up the data (§6.6), transfer the listening sockets and require an explicit confirmation
   that accepted work has finished. When the server is offline, verify both an available API port and a free
   supervisor lock. A busy or unverified installation defers before the stop. After confirmation, stop the
   server and tray (Caddy stays up for an unchanged configuration), swap in the app, packages and engine by renaming. When switching to a separate
   data folder, move `config.json` and `accounts.db` there. Write `config.json`, read again because
   Settings may have changed meanwhile: `llm_server.py write-settings` (`llmserver/install_settings.py`, the same rules
   for both installers, values in `LLM_SET_*` variables) merges all existing keys; port/ctx/parallel from the command
   line, else kept from before, else the preset. ctx and parallel also start again from the preset when `device`
   changes. Server mode adds `server_mode`, `proxy_port`,
   `public_url`, `domain`, `backup_*` and forces `host` to `127.0.0.1`. `-Password` (12+) sets the
   admin password; server mode asks for one interactively if none exists.
   **The port stays open** in both modes. The helper in `llmserver/handover.py` holds copies of the
   listening sockets, including Caddy's upstream. It uses authenticated local IPC and transfers handles
   with `socket.share` on Windows and `SCM_RIGHTS` on Linux. The Linux service helper runs as
   `llmserver` and uses an abstract socket across systemd's private temporary directories. The Windows service
   creates its own socket helper under its virtual account. The installer monitors cancellation
   through an authenticated loopback connection, so Winsock never has to transfer a listener to
   the administrator. Desktop mode uses a private pipe or Unix socket.
   `Door.pause` finishes pending accepts. From then on every reply says `Connection: close`. `Server.retire()` waits up to a second for
   the first request of a new connection and half a second for the next one of an open connection, then closes those that nobody uses, but none
   in which a request has already arrived: closing it would reset it. The server checks requests through final delivery, durable runs and both schedulers. On timeout, incompatible protocol or lost contact before
   acknowledgement, release the helper and keep the existing server. See [update limits](INSTALL.md#live-upgrade-limits).
   New connections wait in the OS backlog. The replacement inherits the listeners but does not accept until
   the configured engine produces a nonempty reply with a finish reason. The helper retains its copy during rollback.
   When the listener resumes, `RestartQueue` applies owner rotation, admits at most eight workflows together
   and waits at most 30 seconds. It starts for three seconds and stays active while callers are waiting.
   Its capacity is twice the configured queue, capped at 128, with a 256 MiB estimated body limit.
   Normal scheduler limits still apply. A disabled queue stays disabled. Monitor `restart_waiting` and
   `restart_oldest_seconds` at `/api/monitor` or `/metrics`.
   **The model stays loaded** on a Windows PC (`llmserver/takeover.py`). With its sockets the old server gives the
   helper a handle to its engines' job object and says what each engine was started for. It then ends
   without closing them, `stop.ps1 -KeepEngines` spares them, and the new server asks the helper for them before it
   loads anything. It keeps an engine only if the files (path, size, time), the settings and the code that builds the
   engine's command line (`recipe()`, a hash of its source) are the same, it didn't have to start with less memory
   than asked for, and it answers. Otherwise it ends the engine and loads as usual. Windows ends the engines when
   nobody has the job any more, so none stays behind if the installer, helper or new server dies. A new llama.cpp
   build always means a new load (its files are replaced), and so does going back after a failed switch. Not on Linux (the supervisor and systemd end
   the engines with the server) or in server mode. Qwen3.5 9B on a CPU, one client: longest wait 6.9 s instead of 13.3 s.
8. Start the supervisor or system services. `--wait-healthy` checks the expected model and an actual completion.
   A first start without a helper uses the local chat API. A model still loading at the deadline fails the check.
   The installer retains recovery files until validation passes.
   **Any failure from step 7 on goes back**: `rollback.py --undo-staged` (app, engine, scripts,
   `config.json.before-update`), `packages.py restore`, start, and the installer ends with an error.
   If `DATA_FORMAT` changed, the backup made after the stop is restored too. No automatic return if the
   server wasn't healthy before, the data folder moved, or `DATA_FORMAT` changed with `-NoBackup`. `--finish-staged` then deletes the saved copies.
9. PC mode: shortcuts: Desktop *LLM Chat* (tray `--open`); Start menu folder (Chat, Stop, Enable/Turn off
   phone access, Allow/Turn off home network access, Start before login on/off, Set password,
   Uninstall); Startup folder: tray.
10. Start the tray, open the browser.

**Python packages** (`tools/packages.py`, shipped as `app/packages.py`; both installers):
`requirements.txt` says what is needed and `constraints.txt` holds the exact version of every package,
also of those they bring along. One file covers Windows and Linux and Python 3.10 and newer; `tools/lock.py`
writes it with uv, and GitHub's checks install the same versions. `get` asks pip what it would install and
downloads just that into `venv/llmserver-wheels`; `install` installs it offline, or online if `get` didn't
run (first install, or a pip older than 22.2). Both do nothing if `venv/llmserver-packages.txt` holds the
same two lists and every package is there. pip itself isn't upgraded. Newer versions, security fixes
included, arrive with a newer installer: `packages.yml` opens a pull request every Monday.

PC mode needs no administrator rights except for the boot task and the firewall rule
(self-elevating scripts). Installer options: `-InstallDir -DataDir -Port -Ctx -Parallel -ModelUrl
-ApiKey -Password -ListenAll -NoStartup -NoModel -NoVision -NoEmbeddings -BackupDir -BackupKeep`;
server mode: `-ServerMode -Domain -AcmeEmail -ProxyPort -WinSWVersion -WinSWSha256`.

### 15.2 Start before login

`enable-boot.ps1` (self-elevates; passes the original user as `-User`):

| Setting | Value |
|---|---|
| Task name | `LLM Server (start before login)` |
| Action | `venv\Scripts\pythonw.exe app\supervise.py` (working dir = install dir) |
| Trigger | At startup, delay 30 s |
| Principal | The user, logon type **S4U** (no stored password), RunLevel Limited |
| Settings | No time limit, start when available, allow on battery, MultipleInstances IgnoreNew, RestartCount 3 / 1 min |

`config.json` `start_at_boot` mirrors the state for the tray checkmark.

### 15.3 Phone and LAN access

- `enable-phone.ps1`: ensures an admin password, installs Tailscale (winget) if missing, runs
  `tailscale up` if not signed in, then `tailscale serve --bg <port>`; `-Off` runs
  `tailscale serve --https=443 off`. Settings > Apps and devices requests `/api/connect` on
  entry. It shows the `https://<host>.<tailnet>.ts.net` URL and, for a local desktop
  admin, a QR code and switches for Tailscale and LAN access.
- `enable-lan.ps1`: says that this way isn't encrypted (plain HTTP), ensures a password, adds the firewall rule (elevated), warns if the network
  profile is Public, sets `host` to `0.0.0.0`, restarts the server, prints the LAN URL; `-Off`
  reverts.

### 15.4 Uninstall

Stops everything (`stop.ps1 -All`), removes the `LLMServer`/`LLMCaddy` services and the HTTPS
firewall rule (server mode, must run as administrator), turns off Tailscale Serve, removes the
boot task and firewall rule if present (elevated), removes shortcuts, then asks separately whether
to delete models, the knowledge base, accounts/chats/settings and backups (kept items survive a
reinstall). Both the program and the data folder are cleaned, by LLM Server's own file names only. If a
separate data folder also holds other files, folders with common names (`logs`, `tools`, `files`, ...) are
left and listed. In the backup folder only `llm-backup-*.zip` files are deleted. `uninstall.sh` follows
the same rules.

### 15.5 Server mode: services and HTTPS (`Install-ServerParts`)

| Step | What happens |
|---|---|
| Caddy | Latest release from GitHub (`caddy_<v>_windows_amd64.zip`), SHA-512 checked against the release's `checksums.txt`; skipped if `caddy\VERSION.txt` matches. The service keeps running during an update unless Caddy, its `Caddyfile`, WinSW or the service definition changed. `Caddyfile` written for `-Domain` and validated with `caddy validate`. |
| Service wrapper | **WinSW** `v2.12.0` (`WinSW-x64.exe`, fallback `WinSW.NET461.exe`) from GitHub; its SHA-256 must be one of the two in `Get-WinSW`, or `-WinSWSha256`. Another `-WinSWVersion` without it isn't checked. One copy per service with an XML file of the same name. |
| `LLMServer` service | Runs `venv\Scripts\python.exe app\supervise.py` with `LLM_SERVICE=1`, `LLM_DATA_DIR`; automatic (delayed) start; on failure restart after 10 s / 1 min / 5 min, reset after 1 h; stop = Ctrl+C to the supervisor first, 30 s timeout; logs in `<data>\logs`, rolled at 10 MB × 5. |
| `LLMCaddy` service | Runs `caddy.exe run --config Caddyfile --adapter caddyfile` with `XDG_DATA_HOME`/`XDG_CONFIG_HOME` under `<data>\caddy`; same restart policy; logs in `<data>\caddy\logs`. |
| Accounts | Each service runs as its own virtual account (`sc.exe config <id> obj= "NT SERVICE\<id>"`): no password, no admin rights, access only where granted (§6.1). |
| Firewall | Inbound TCP 80, 443 for `caddy.exe` only, all profiles. Warns if another program (e.g. IIS) already listens on 80/443 and if the domain doesn't resolve yet. |
| Start | Starts `LLMServer` first, then the firewall rule and `LLMCaddy`; waits for `/health` on `127.0.0.1:<port>`, prints the public URL and where things are. |

Why WinSW: it is a single, maintained, MIT-licensed executable that turns any program into a
proper service (SCM start/stop, failure actions, log rotation) without code changes. NSSM has had
no release since 2017; a pywin32 service would mean running the server inside `pythonservice.exe`
and adds a dependency that is fragile in virtual environments. The tray, start-before-login task,
Tailscale and home-network scripts stay PC-only (the `enable-*` scripts exit with a note on a
server install).

---

## 16. Configuration reference

### 16.1 Command-line options (`llm_server.py serve`)

Each option can also be set via environment variable `LLM_<NAME>` (e.g. `LLM_PORT`). All of them are defined
once, in the table of `llmserver/settings.py`. The supervisor passes the same settings on from `config.json`, where
each has the option's name with underscores (`--max-queue` is `max_queue`).

| Option | Default | Description |
|---|---|---|
| `--model` | `echo` | GGUF path (needs `--llama-server`), or `echo` |
| `--llama-server` | — | Path to `llama-server(.exe)` (or a `.py` fake) |
| `--llama-args` | — | Extra engine arguments |
| `--mmproj` | — | Vision projector |
| `--draft-model` | — | Draft model for speculative decoding (§26); used only when it fits the model |
| `--no-draft` | — | Don't use the draft model |
| `--embed-model` | — | Embedding GGUF (or `echo`) |
| `--no-read-scans` | — | Don't let the chat model read scanned pages of the knowledge base (`read_scans`, on by default, §10) |
| `--ctx` | 16384 | Context pool |
| `--parallel` | 2 | 1, 2, 3, 4, 6 or 8 slots |
| `--gpu-layers` | −1 | −1 = all (`-ngl 999`) |
| `--gpus` | — | `0,1`: one engine on each of these GPUs, numbered as in `nvidia-smi` (§12) |
| `--kv-cache` | `q8_0` | Chat engine KV cache type: `f16`, `q8_0`, `q4_0` (§11.1) |
| `--host` / `--port` | 127.0.0.1 / 8000 | |
| `--config` | — | Settings file; `accounts.db` stored alongside |
| `--models-dir` | model's folder | Model manager folder |
| `--kb-dir` | `../knowledge` | Knowledge base folder |
| `--tools-dir` | `tools` next to `--config` | Tool plugin folder (§9.2) |
| `--log-dir` | `../logs` | Logs and `stats.db` |
| `--stats-db` | `<log-dir>/stats.db` | |
| `--api-key` | — | Legacy shared key (admin) |
| `--password` | — | Sets the admin password at start |
| `--max-queue` | 96 | Waiting places across callers, subject to owner and memory limits |
| `--auto-ctx` | off | Use `--ctx` as a ceiling and reduce it when GPU memory is short at start |
| `--auto-batch` | off | Choose prompt batches for the GPU at start |
| `--batch-size`, `--ubatch-size` | engine tuning | Prompt batch sizes in tokens; give both or neither |
| `--adaptive-draft` | off | Tune the draft model's depth from recent acceptance |
| `--mcp-worker-port` | 8002 | Loopback port of the Office worker (0 = any free one) |
| `--threads` | automatic | CPU threads for the engines |
| `--device` | `gpu` | `cpu` = no GPU |
| `--adaptive-gpu` | off | Adjust the admission limit in response to GPU memory pressure. |
| `--shutdown-grace` | 12 | Seconds to drain accepted requests (1–15). |
| `--prompt-cache-mb` | automatic | Chat prompt cache RAM budget in MB. Set 0 to disable reuse. |
| `--embed-batch-ms` | 4 | Window to combine small embedding requests (0 disables batching). |
| `--first-token-timeout` | GPU 180, CPU 600 | Seconds to first model output per inference round |
| `--idle-timeout` | GPU 60, CPU 120 | Seconds between model outputs |
| `--max-tokens` | 1024 | Default reply limit (installer: 4096) |
| `--no-cors` | off | Disable CORS |
| `--proxy-port` | — | Second listener on `127.0.0.1:<port>` for the HTTPS proxy (§5.1); needs a loopback `--host` |
| `--public-url` | — | Public `https://` address, shown in Apps and devices |
| `--backup-dir` | — (off) | Daily backups folder (§6.6) |
| `--backup-keep` | 14 | Backups kept |
| `--backup-hour` | 3 | Hour of the daily backup (local time) |

Other modes: `set-password --config <file> [--user NAME] [--remove]` (reads `LLM_NEW_PASSWORD`
for non-interactive use), `chat --model …` (terminal chat), `backup --config <file> --backup-dir
<folder> [--backup-keep N] [--log-dir …] [--kb-dir …]` (one backup now), `recommend --vram-mb N`
(prints the GPU preset as JSON; used by the installer).

### 16.2 `config.json`

| Key | Set by | Meaning |
|---|---|---|
| `host`, `port`, `ctx`, `parallel`, `max_tokens` | installer, Settings | Server options |
| `llama_server`, `model`, `mmproj`, `embed_model` | installer, model manager, tray updater | Paths |
| `api_key` | installer `-ApiKey` | Legacy shared key. The server reads it here; `supervise.py` doesn't put it on the command line, which other programs can see |
| `api_keys[]` | Connect panel | `{id, name, prefix, hash, user, created, scopes, limits, expires_at}`. `scopes`: what the key may do, `null` = everything a key can. `limits`: any of `tokens_per_day`, `requests_per_minute`, `concurrent`. `expires_at`: Unix seconds or `null` |
| `password_hash` | set-password / accounts | Mirror of the admin's hash (read by setup scripts) |
| `session_secret` | server | HMAC key for sessions |
| `brave_api_key` | Settings | Brave Search instead of DuckDuckGo, as the backup of the web index |
| `web_index` | Settings | The web index (§9.3): `wide`, `sites` (`{url, size}`), `backup`, `languages`, `max_gb` (5), `speed` (`slow`, `normal`, `fast`), `contact`, `paused` |
| `start_at_boot` | enable-boot.ps1 | Tray checkmark state |
| `server_mode`, `domain`, `public_url`, `proxy_port` | installer (server mode) | Marks a server install; Caddy forwards to `proxy_port` |
| `backup_dir`, `backup_keep`, `backup_hour` | installer | Daily backups (§6.6) |
| `device` | installer | `gpu` or `cpu` (CPU mode: `--device cpu`, `-ngl 0`; §22) |
| `threads` | installer (`-Threads`/`--threads`), you | CPU threads for the engines (`-t`); absent/0 = automatic with Linux CPU limits |
| `kv_cache` | you | Chat engine KV cache: `f16`, `q8_0`, `q4_0`; absent = the server's default `q8_0` (§11.1) |
| `tls_internal`, `acme_email` | Linux installer (`acme_email` also Windows) | Kept so updates write the same Caddyfile |
| `gpus` | you | One engine on each of these GPUs (`--gpus`) |
| `gpu_layers` | you | Optional partial offload on a GPU (`--gpu-layers`) |
| `max_queue`, `llama_args`, `auto_batch`, `batch_size` with `ubatch_size`, and the other options of 16.1 | you | Passed on by the supervisor at the next start. Paths, `password` and `config` are not: an installed server has its own |
| `tool_settings` | Manage tools | `{name: {"enabled": bool}}`; tools not listed use their default (built-ins on, plugins per `ENABLED`) |
| `read_url_any_link` | you | `true` lets `read_url` open any public link, not only ones the user wrote (§5.7) |
| `mcp_calls_per_minute` | you | Tool calls per account a minute on `/mcp` (default 120; 0 = no limit) |
| `files_keep_days`, `files_quota_mb` | you | Files for tools (§9.4): days kept (default 7) and space per account (default 200 MB) |
| `draft_model` | installer (12 GB+ GPU presets), Models (Use as draft) | Draft model path (§26); `""` = none (the installer then never adds one again) |
| `draft` | Settings | `false` = keep the draft model set up but don't use it (`--no-draft`) |

### 16.3 Environment variables

| Variable | Used by | Purpose |
|---|---|---|
| `HF_ENDPOINT`, `HF_TOKEN` | server | Hugging Face mirror / gated models |
| `BRAVE_API_KEY`, `BRAVE_ENDPOINT`, `DDG_ENDPOINT` | server | Search provider and endpoints |
| `LLM_CRAWL_PAUSE`, `LLM_TOP_LIST` | web index | Seconds between two visits to one host (2), and the list of the most visited websites |
| `LLM_TAILSCALE` | server | Path to the `tailscale` CLI (tests use a fake) |
| `LLM_FETCH_ALLOW_PRIVATE` | server | Tests only: `ip:port` pairs web search may fetch although not public (§5.7) |
| `LLM_INFERENCE_OVERFLOW` | server | Requests at once that the peer takes when the local engines have no room (default 0) |
| `LLM_ALIVE_SECONDS` | server | Seconds of silence after which a streaming app gets a sign of life (default 10) |
| `LLM_WATCHDOG_INTERVAL`, `LLM_WATCHDOG_MISSES`, `LLM_WATCHDOG_BACKOFF` | server, supervisor | Watchdog timing (defaults 10 s, 6, `5,15,30,60,120`) |
| `LLM_SERVER_CHECK_INTERVAL`, `LLM_SERVER_CHECK_MISSES` | supervise.py | How often it asks the server, and after how many misses it restarts it (defaults 30 s, 6) |
| `LLM_FILES_DIR` | server | Folder for files for tools (default `files` next to `config.json`, §9.4) |
| `LLM_INSTALL_DIR` | supervise.py | Install folder override |
| `LLM_DATA_DIR` | supervise.py | Data folder (set by the service; else `data-dir.txt`, else the install folder) |
| `LLM_SERVICE` | supervise.py | `1` when run by the Windows service (exit 1 on giving up, clean stop) |
| `LLM_PROXY_PORT`, `LLM_PUBLIC_URL`, `LLM_BACKUP_DIR`, `LLM_BACKUP_KEEP`, `LLM_BACKUP_HOUR`, `LLM_TOOLS_DIR` | server | Same as the options |
| `LLM_GITHUB_API` | tray.py | Releases endpoint override |
| `LLM_NEW_PASSWORD` | set-password | Non-interactive password |

---

## 17. Testing

No GPU, model or internet is required. Tests start real `llm_server.py` processes on free ports,
each with its own temporary folder, and replace external systems with fakes:

| Fake | Imitates |
|---|---|
| `tests/fakes/fake_llama_server.py` | llama-server: loading phase, SSE with reasoning, fragmented tool calls (`news` → web_search, `policy` → search_documents, `tool:NAME {json}` → a call to any offered tool, several = parallel calls), usage/timings, embeddings, crash-on-start via `FAKE_CRASH_FILE`, an exit that takes a second via `FAKE_SLOW_EXIT`, self-exit after 10 min; logs roles, tool names, `tool_choice`, call/result ids |
| `tests/fakes/fake_hf.py` | Hugging Face search, file tree, slow resumable downloads |
| `tests/fakes/fake_search.py` | Brave API (key `good-key`, or `urls\|<url>\|…` to list given pages), DuckDuckGo HTML, result pages (also refused, empty and late ones), `/redirect?to=` |
| `tests/fakes/fake_sites.py` | Websites for the web index: robots.txt, sitemaps, feeds, redirects, refusals, bot checks |
| `tests/fakes/fake_tailscale.py` | Tailscale status and Serve commands with optional temporary configuration |
| `EchoBackend` (built in) | A model: fake reasoning, fake tool calls (`search …`, `docs …`), usage |

| Test file | Covers |
|---|---|
| `test_lan.py`, `test_tailscale.py` | Desktop sharing permissions, listener recovery, private Serve routes, conflict handling and admin activity logging |
| `test_chat.py` | Streaming, usage, continue (`length`), queue 503, parallel overlap, file extraction, CORS, embeddings, engine flags, vision routing, Ollama API, settings apply |
| `test_auth.py` | PC-only default, password migration, sessions/sign-out, lockout (slow), keys, cross-site/DNS-rebinding refusal and key apps under CORS, member permissions and limits, collection filtering, private chats, disable/password change |
| `test_roles.py` | Named roles: their rules, an update and a rollback, only admins manage them, and each limit of a role at every way in (the page, `/v1`, Ollama, `/mcp`), also while a reply is running |
| `test_role_managers.py` | Roles that manage documents or members: what they can do, and every way to reach for more, by the page, a key and a change by an admin at the same moment |
| `test_access.py` | Which addresses are for everybody; every other one must refuse members and apps' keys |
| `test_second_step.py` | Authenticator codes against RFC 6238, codes and recovery codes that work once, sign-in with them, lockout, ways back in; the admin log: every admin endpoint has a name in it, what it says and what it must never hold |
| `test_chat_search.py` | Words kept with every change, chats from older versions, pictures not searched, a slow search that holds nobody up |
| `test_web_order.py` | The pages of the own index in the order of what they are about: which questions, the time limit, and that it decides nothing else |
| `test_backup_search.py` | The backup turns this server away: it is counted, admins see it, and the answer says so |
| `test_web_long_use.py` | Many questions at once, a full disk, the index's own test and what the self-check says about it |
| `test_web_first.py` | Which websites are visited first, late and never, by their names |
| `test_wikipedia.py` | Wikipedia's notation as text, its file part by part, stops, new editions, errors, and what a question finds |
| `test_plan_facts.py` | Which questions about facts are looked up first, in English and Vietnamese, and what is left alone. Invented source numbers |
| `test_web_index.py` | The web index: robots.txt, visits, pauses after refusals, what is stored and deleted, order of results, when the backup is asked, settings and who may change them |
| `test_search_models_kb.py` | Web search (DDG, Brave, fallback), private-address blocking (direct, redirect, DNS, pinning), model manager flow, resume, chunking, knowledge base, embedding upgrade |
| `test_ops.py` | Engine watchdog (crash, chats that wait for the restart, crash loop, freeze — POSIX/slow), no orphan engines, supervisor, tray notifications, engine update + rollback, installer build, PowerShell checks (real parser on Windows) |
| `test_ui.py` | Playwright: rendering, member view + limit, document citations, phone header, voice input (stand-in recognizer), Markdown/PDF export, self-check panel |
| `test_number_styles.py` | What a dot marks (`25.000`) in the table tools, `make_file`, Office steps, filters, cell edits and the calculator; phone numbers, IDs and IP addresses stay text |
| `test_report_tables.py` | Reports with titles, total rows and formulas: sums count nothing twice, dates keep their look, words sort in Vietnamese order, new files get real sums |
| `test_real_excel.py` | Edits of workbooks as Excel and LibreOffice save them, and the saved results of their formulas |
| `test_typed_tables.py` | Dates and amounts that a table holds as text: the same totals, groups, filters and order in the table tool and the Office steps |
| `test_office_comparisons.py`, `test_office_sorting.py`, `test_office_values.py` | Every way to say a comparison, an order or rows to leave out, in both languages; values of several words |
| `test_office_pdf.py`, `test_office_slides.py`, `test_office_odd_files.py` | PDF forms with Vietnamese values, what a redacted copy really hides, tables and pages without a number; charts and SmartArt; charts with billions, merged cells, scans |
| `test_loose_accents.py` | Files in which a Vietnamese letter and its accent are two characters |
| `test_office_change.py` | Which cell or new column of a workbook a request names |
| `test_office_asked.py` | Rows named by values, amounts, dates and order, read without the model: ranges, “or”, “except”, Vietnamese without accents, and what is left to the model |
| `test_install_settings.py` | What an update keeps in `config.json`: the rules, and each installer's own step |
| `test_docs.py` | The areas in CLAUDE.md, sections and links in the documents, and that every file says what it is |
| `test_vision_file.py` | Which vision file belongs to a model, switching to a text-only model, and what both installers do with it on an update |
| `test_draft_selfcheck.py` | GGUF header reading, when the draft is used and why not, engine flags, Settings on/off and another draft, engine that refuses the draft, each self-check (engine, draft, disk, backups, HTTPS with a local TLS server), `/api/selfcheck` admin-only |
| `test_backups.py` | One copy of each document for all backups, restoring, damaged and missing copies, space, the backup before an update |
| `test_server_mode.py` | Proxy port never local (any headers), proxied sign-in/keys/Secure cookie, 12-character rule, forced change of short old passwords on a public server (not on a PC), loopback-only host check, lockout by the proxy's address that survives a restart (slow), GPU presets, backup contents/consistency/retention, restore into another folder (documents still open), backup schedule, supervisor data folder, clean stop and service exit code, server-mode options, installer contents |
| `test_installer_checks.py` | Both installers' checks before the downloads and their log, with `pwsh` on Linux too |
| `test_linux_cpu.py` | CPU engine flags (`-ngl 0`, `-t`) for chat and embedding engines, `device` in `/health` and `/api/models`, CPU presets and RAM fit labels, `hardware`/`recommend` CLI, supervisor passes device/threads, llama.cpp release picking for Linux/Windows CPU/CUDA 12/13 (names checked against a real release), `engine-pick` CLI, tray CPU updates, `install.sh` payload, `bash -n` + shellcheck, a full desktop-mode install → run → update (settings, password and embedding model kept) → stop (no processes left) → uninstall (data kept) with a fake engine tarball (slow), a crashed server's engines killed by the supervisor |
| `test_tools.py` | Calculator (and what it refuses), date/time zones, which links `read_url` may open, plugin loading (problems, name clashes, no `__pycache__`), time limit and output cap, on/off and member permissions; app tools streaming and not, round trip with matching ids, parallel calls, `tool_choice` (named → `required`, `none`), app + server tools together (only app calls returned, same name → app's wins), tool events and usage over rounds, `read_url` against a local page, admin endpoints vs members and keys, tool results not counted as messages, Ollama `tools`, the OpenAI Python SDK (round trip + streaming), tools folder in backups |
| `test_throughput.py` | Embedding queue: combining, splitting, two calls at once, an engine that hangs, apps that hang up; prompt cache budget; database work off the event loop |
| `test_units.py` | Helpers imported directly, no servers (~1 s): think splitting, message shapes, file extraction, chunking, DuckDuckGo parsing, host/origin/proxy checks, session tokens, password hashing, engine required |
| `test_office_*.py` | Office steps in the chat and tools on `/mcp`: which request means which action, permissions, file scope, the private workers, results opened again |
| `test_excel_*.py`, `test_workbook.py`, `test_table_scope.py` | Reading, filtering and changing workbooks, in English and Vietnamese, with the saved copy checked |
| `test_plan_*.py`, `test_adaptive_plans.py`, `test_task_plan.py`, `test_verification.py` | Answer plans: order of steps, drafts, checks and corrections, recovery after a stop, roles |
| `test_chat_tools.py`, `test_tool_*.py`, `test_tools_wait.py` | What the server knows about each tool, choosing, checking and repairing tool calls; many tools at once wait their turn; the tool benchmark |
| `test_response*.py` | `/v1/responses`: streams, saved responses, history and function calls |
| `test_generation*.py`, `test_fair_line.py`, `test_inference_permits.py`, `test_shared_context.py`, `test_slot_capacity.py`, `test_load_policy.py`, `test_workflow_capacity.py`, `test_scheduler_backups.py` | The line for the model: turns, permits per round, shared context, cancelling, slow readers |
| `test_long_waits.py`, `test_reading_steps.py`, `test_overflow.py`, `test_tuning.py`, `test_cache_controls.py`, `test_monitoring.py` | Signs of life while waiting, long documents beside other replies and `measure`, a second GPU or server, engine settings, live numbers |
| `test_library.py`, `test_passages.py`, `test_folders.py`, `test_scans.py`, `test_local_ocr.py`, `test_knowledge_mcp.py`, `test_grounding.py`, `test_comparisons.py`, `test_document_queue.py` | Knowledge base: whole documents in a chat, passages, watched folders and sharing, scanned pages, search on `/mcp`, evidence for the model, the queue for reading documents |
| `test_api_*.py`, `test_app_runs.py`, `test_key_usage.py`, `test_quota.py`, `test_usage_batch.py`, `test_settings.py` | What apps and the page send and get, background runs, keys, daily limits and their accounting, the table of settings |
| `test_durability.py`, `test_reliability.py`, `test_robustness.py`, `test_handover.py`, `test_takeover.py`, `test_releases.py` | Faults, restarts and hostile pages; updates that keep the port open and the model loaded, and go back when they fail |
| `test_performance.py`, `test_peak_load.py`, `test_peak_storage.py`, `test_quality.py`, `test_workflow_benchmark.py` | Speed limits with the test engine, the load driver, storage under load, and the benchmarks' own scoring |
| `test_question.py` | What a question asks for when the model's call says something else: the best product by its total, the weakest month, a single row |
| `test_sql_server.py`, `test_sql_server_real.py` | The connection, its login and who may ask, with a stand-in for the driver (`tests/fakes/driver`); every operation, filter and type, and what a login can't do, on SQL Server LocalDB (Windows only, `sql-server.yml`). `tools/benchmark_database.py` asks a real model there (§24) |

Commands: `python tools/check.py` is the one check (ruff, PowerShell rules, both installer builds, `bash -n` + shellcheck,
page script order, and the tests side by side with pytest-xdist, about 6 min on GitHub, ending with the 30 slowest); `--fast` skips slow tests, `--all` adds the
browser tests, `--serial` runs tests one at a time; `tests/test_units.py` alone takes about a second.
On GitHub, `.github/workflows/check.yml` runs the check (with shellcheck and the PowerShell parser), with half of the test files
on each of two machines (`-- --part 1/2`), and the browser tests on every push and pull request; `install-tests.yml` installs server mode for real on Ubuntu 24.04 (systemd) and
Windows Server 2025 and runs `tools/smoke_test.py` against it (on demand, Mondays, and on pull requests that
touch the installers).
With `pwsh` installed (Microsoft's package repository on Linux), the real PowerShell parser test runs too.
Browser tests need `python -m playwright install chromium` (or `PLAYWRIGHT_CHROMIUM=<chrome.exe>`).

---

## 18. Build and release

Every step below is part of `python tools/check.py`; run it before calling work done. Git ignores `dist/`.

1. Change code in `llmserver/`, `office_tools/`, `static/`, `windows/` or `linux/` (on a branch; pull requests to `main`).
2. `python tools/check_ps.py` — ASCII-only and balanced-bracket checks for all `.ps1`.
3. `python windows/build.py` — zips the app files (server, static incl. vendor, tray, supervisor,
   scripts; `.ps1` converted to CRLF), base64-encodes them into the template, writes
   `dist/install.ps1` (ASCII, CRLF, ≈1.1 MB).
4. `python -m pytest` — includes a check that the payload matches the sources and, on Windows,
   the PowerShell parser test.
5. `python linux/build.py` — tars the app files (server, static, `supervise.py`, README, Linux scripts;
   LF, scripts 0755), gzip + base64 into a here-document in the template, writes `dist/install.sh`
   (LF, 0755, ≈1 MB). `shellcheck -S warning linux/*.sh` and `bash -n dist/install.sh` (the tests run both).
6. Downloads come from GitHub, not from a local build. After the checks pass on main, `newest.yml` builds both
   files and replaces those of the prerelease `newest`; a version tag publishes `llm-server-v<version>.*`
   (`release.yml`). Re-running either installer updates in place. Both builds leave out times, so the same
   commit always gives the same bytes.

PowerShell constraints (Windows PowerShell 5.1): ASCII only (BOM-less files are read as ANSI), no
ternary/null-coalescing operators, native commands under `$ErrorActionPreference = "Continue"`
with `$LASTEXITCODE` checks, `ConvertTo-Json -Depth 10`, nested JSON edited via Python.
`.gitattributes` keeps `*.ps1` as CRLF.

---

## 19. Troubleshooting

| Symptom | Where to look | Likely cause / action |
|---|---|---|
| Chat page doesn't open | `logs\server.err.log`, `logs\watchdog.log` | Server crashing at start (bad `config.json`, port in use); supervisor gave up → fix, then tray > Restart server. |
| Engine restarted by itself | `logs\llama-server.log.1` | What the engine said before it crashed or hung; Self-check names the reason. |
| "Model failed to load" | `logs\llama-server.log` | Out of VRAM (lower context, 1 slot, `-NoVision`), unsupported architecture (update engine), wrong file. |
| Stuck on "loading model" | `logs\llama-server.log` | Large model still loading; engine may have stalled — watchdog restarts after ~2 min. |
| Phone can't connect | Settings > Apps and devices | Tailscale not signed in on phone/PC, HTTPS not enabled for the tailnet, PC asleep. |
| LAN device can't connect | Windows network profile | Network set to Public; firewall rule missing; IP changed (reserve it in the router). |
| "Only this PC can use the server" | — | No password or key yet: Start menu > Set password, or create a key. |
| `403` "Requests from other websites don't get this PC's admin access" | — | A browser/Electron app on the PC sent a foreign `Origin`, or the page was opened by a name other than `127.0.0.1`/`localhost` (§5.6) → open it at `http://127.0.0.1:<port>`, or give the app an API key. |
| `429` for a member | Users panel | Daily message/token limit reached; resets at midnight. |
| `503 Server busy` | Usage panel | Queue full; increase parallel replies or reduce simultaneous use. |
| Tray warning "watchdog gave up" | `logs\watchdog.log`, engine log | Persistent crash; fix cause, then Restart server. |
| Web search returns nothing | `server.err.log` | DuckDuckGo HTML changed or rate-limited → build the web index (Settings > Tools and web search), or add a Brave key. |
| The web index doesn't grow | Settings > Tools and web search, `server.out.log` | Visits are off; the disk space is used up; a chosen website shows why (robots.txt, refused, unreachable). |
| Server: `https://<domain>` doesn't load | `<data>\caddy\logs`, `Get-Service LLMCaddy` | DNS A record not pointing at the VM yet; cloud firewall missing 80/443; another program (IIS) on 80/443; certificate rate limit after many retries. |
| Server: `502` from Caddy | `<data>\logs\server.err.log`, `llmserver-service*.log` | LLMServer service stopped or crashing; `Restart-Service LLMServer`. |
| Server: service won't start | Event Viewer > Windows Logs > System; WinSW logs | Python/venv not readable by `NT SERVICE\LLMServer` (made from one user's Python: run the installer again, it rebuilds it), missing Visual C++ runtime, data-folder permissions. |
| "Choose a new password" after signing in | — | The account's password is shorter than 12 characters and the server is public; choose a new one. |

---

## 20. Known limitations

- **Unverified on target**: the PC mode installer, tray, boot task (S4U + CUDA in a non-interactive session)
  and Tailscale/firewall flows, and a real Brave key, have only been exercised against fakes.
- **Model-dependent**: per-request `enable_thinking`, tool-calling quality of a 9B model, and VRAM
  fit with vision + 16K + 2 slots are unmeasured (the 4B's tool use is measured, §24).
- Plugin workers inherit the server account's privileges. In a round where the model calls both a
  server tool and an app tool, only the app's call is returned and the server call is dropped; the
  app never sees the server tool rounds. llama-server (b13528) doesn't strictly enforce
  `tool_choice: "required"` with Qwen3.5, so the server adds a one-line instruction (§9.1).
- **SQL Server:** tried with SQL Server 2025 LocalDB, which can't encrypt, and with a stand-in. An encrypted connection, Azure SQL, a domain
  account and an older SQL Server haven't been tried. The certificate isn't checked (`TrustServerCertificate`).
- The server offers its own tools at `/mcp`. It doesn't connect to other MCP servers.
- Ollama-only clients on other devices must send an API key header, which many cannot.
- Calibrate the optional cosine floor on representative documents for each embedding model.
- Chat search scans saved text. Images and extracted files increase snapshot size.
- `install-tests.yml` installs server mode on Windows Server and Linux for real, but with the CPU engine, a tiny
  model and Caddy's own certificates. Service accounts with CUDA, certificates from a public authority, the VC++
  runtime install and the 24/40 GB presets still need a first real run.
- Caddy's download is checked by its release checksum file (integrity, not a signature).
- Home network access is plain HTTP: anybody in that network can read what is sent. The script and the README say so;
  phone access (Tailscale) and server mode are encrypted.
- The lockout is per client address; an attacker with many addresses is slowed only by the
  1-second delay and the 12-character minimum.
- One chat model at a time; switching models restarts the engine. Engines on further GPUs run the same model
  (`gpus`, §12) and have only been tested with stand-ins.

---

## 21. Server mode: cloud VM setup guide

1. **VM.** A Windows Server 2022 (or 2019/2025) VM with an NVIDIA GPU and its data-center or GRID
   driver installed (`nvidia-smi` works). Add a **separate data disk** (e.g. 128 GB+, formatted as
   `D:`). On Azure, `D:` is often the *temporary* disk that is wiped on resize/redeploy: use the
   attached data disk's letter instead.
2. **Domain.** Create a DNS `A` record (e.g. `chat.example.com`) pointing at the VM's **static**
   public IP. Wait until `nslookup chat.example.com` shows it.
3. **Cloud firewall** (security group / NSG / VPC firewall), inbound: allow **TCP 443** and **TCP
   80** from anywhere (80 is needed for certificate checks and redirects to HTTPS); allow **RDP
   (TCP 3389) only from your own IP**. Deny everything else. Keep 8000/8001/8002 closed. The server
   only listens on 127.0.0.1. The installer doesn't touch the cloud firewall.
4. **Install** (RDP in, PowerShell **as administrator**, copy `install.ps1` to the VM):
   `powershell -ExecutionPolicy Bypass -File install.ps1 -ServerMode -Domain chat.example.com -DataDir D:\LLMData`
   Optional: `-AcmeEmail you@example.com`, `-BackupDir E:\LLMBackups`, `-ModelUrl`, `-Ctx`,
   `-Parallel`. When asked, choose the **admin password** (12+ characters).
5. **First sign-in.** Open `https://chat.example.com` (the first visit may take a minute while the
   certificate is issued), sign in as **admin** with that password. Then Settings > Users to add
   members, Settings > Apps and devices for API keys.
6. **Updates.** Run the same command again (as administrator); `-Domain` can be left out.
   Settings, accounts, models and backups are kept.
7. **Operations.** `Get-Service LLMServer, LLMCaddy`; `Restart-Service LLMServer` after editing
   `config.json`; logs in `D:\LLMData\logs`; backups in `D:\LLMData\backups` (copy them off
   the VM or snapshot the disk); stop the VM when not needed, since GPU VMs bill by the hour.


---

## 22. CPU mode

**When.** Both installers check `nvidia-smi`. If it's missing or fails (Linux: `nvidia-smi -L`), or
`-Cpu` / `--cpu` is given, they install llama.cpp's CPU build (`llama-<tag>-bin-win-cpu-x64.zip`,
`llama-<tag>-bin-ubuntu-x64.tar.gz` or `-arm64`) and write `"device": "cpu"` into `config.json`.
The CPU builds contain every x86 variant (`GGML_CPU_ALL_VARIANTS`) and pick the best at run time.

**Engine.** `supervise.py` passes `--device cpu`, which sets `gpu_layers = 0`, so both engines start
with `-ngl 0`. A positive `"threads"` setting adds `-t n` for both CPU engines. In automatic
mode, `cpu_thread_limit()` checks process affinity and visible cgroup v2 `cpu.max` files.
When a quota limits physical cores, use whole CPUs (minimum one).
Without a tighter limit, llama.cpp chooses its own thread count. `"gpu_layers": n` (GPU device) is passed as `--gpu-layers`
for partial offload.

**Defaults** (`recommend_cpu_settings`, `CPU_PRESETS`; RAM from `/proc/meminfo` or
`GlobalMemoryStatusEx`, physical cores from `/proc/cpuinfo` or `Win32_Processor.NumberOfCores`):

| RAM (≥, 0.5 GB slack) | Physical cores | Model | Context | Replies at once |
|---|---|---|---|---|
| 24 GB | 12 | Qwen3.5-9B Q4_K_M | 16,384 | 2 |
| 12 GB | 4 | Qwen3.5-4B Q4_K_M | 16,384 | 2 |
| 6 GB | 1 | Qwen3.5-4B Q4_K_M | 8,192 | 1 |
| below | 1 | Qwen3.5-2B Q4_K_M | 8,192 | 1 |

Fallback model: Qwen3.5-2B Q4_K_M (1.28 GB). File sizes: 2B Q4_K_M 1.28 GB, 4B Q4_K_M 2.74 GB,
9B Q4_K_M 5.68 GB; mmproj-BF16 0.67 / 0.68 / 0.92 GB.

**Speed** (real Qwen3.5-4B Q4_K_M, 4.21 B parameters, 2.54 GiB; 4 vCPU Xeon 2.3 GHz, 16 GB):
llama-bench prompt 102 tokens/s, generation 7.3 tokens/s; through the server and Caddy 8.5 tokens/s for
one reply (first text after 0.6 s) and 5.4 each with two at once. Thinking on: a simple arithmetic
question used 674 tokens (88 s), so reasoning can add significant latency. An image (vision file, BF16 on CPU)
added about 2 s. Real Qwen3.5-9B Q4_K_M (5.7 GB): 4.5 tokens/s for one reply, 3.1 each with two at once.
Reading long prompts is the slow part on a CPU: the web page's long-chat summary of a 6,545-token chat
took 99 s.

**Concurrent requests.** Authentication, password verification, quota lookups, usage commits and
collection lookups run in worker threads. Existing SQLite locks still serialize operations on each
connection. Each inference has its own cancellable connection and reuses the engine’s
HTTP client TLS context to avoid reloading the trust store on every request.
Responses wait for their usage commit. Synchronous FastAPI routes already run in workers.

**Embedding queue.** The OpenAI and Ollama embedding endpoints share one FIFO queue
(`EmbeddingBatcher`). Small requests are combined: the oldest one starts a 4 ms window, and a batch
holds up to 16 inputs and 1536 UTF-8 bytes. A request over 16 inputs or 8192 bytes is worked through
in pieces of that size, one after another. Each piece waits at the end of the queue again, so other
requests get their turn in between. Knowledge searches ask the engine directly and wait only for the
calls that are running. A longer text goes alone. A request over 2,048 inputs returns HTTP 400.

At most two engine calls run at once, so one that hangs doesn't hold up the others. A full queue
(128 waiting) refuses new requests with HTTP 503. A queue that moves has no time limit, because a slow
machine needs longer. When no call ends for 30 seconds (120 without a GPU, where chat replies slow the
engine down), waiting requests get HTTP 503. The call that hangs keeps its place until the engine
answers or its own limit of 120 seconds ends it. When an app hangs up, its waiting texts leave the
queue and the rest of its request isn't sent to the engine.

Results are validated by index and split by original input counts. Input rejections (400, 413,
422) split the failed group in half at request boundaries and retry each half. Successful
groups stay together. A cancelled request cannot shift another caller's vectors.
The knowledge base keeps its own indexing batches. Set `embed_batch_ms` to 0 to stop combining small
requests. The other limits still apply.

**Prompt cache.** Set `prompt_cache_mb` to override the automatic budget. Zero also sends
`cache_prompt: false` on chat requests. Omit the setting for the automatic budget below.

**Automatic budget.** llama-server keeps earlier prompts' state in RAM for reuse (`--cache-ram`, default
8 GB). In a 12-minute load test the 4B engine grew from 9.0 to 12.0 GB on a 16 GB machine. The server
now passes `--cache-ram` from `prompt_cache_mb()`: RAM/8 (256 MB to 2 GB) on a CPU, RAM/4 (512 MB to
8 GB) with a GPU, and 0 for the embedding engine. With the cap the engine levelled off at 8.7 GB and
stayed flat for 10 minutes of load (the rest is the memory-mapped model and vision file, the KV cache
and compute buffers).

**UI and API.** `/health` and `/api/models` return `device`; on CPU `/api/models` and the Hugging
Face file list return `ram_gb` instead of `vram_gb`, and fit labels compare against RAM minus 2.5 GB
(`fits` below 85 % of that, `tight` up to it). The Models panel says "No GPU: models run on the
processor". The Windows tray shows "Running on the CPU" and its engine updater keeps the CPU build.

## 23. Linux integration

### 23.1 Installer (`dist/install.sh`, built from `linux/install.template.sh` by `linux/build.py`)

One bash file; the app is a base64 tar.gz in a here-document (`payload()`), extracted with `tar`.
Steps: checks (Linux, x86_64/arm64, curl/tar/base64/sha512sum, Ubuntu version warning) → folders
(`data-dir.txt` as on Windows) → GPU or CPU (`nvidia-smi`; driver ≥ 525) → Python (`/usr/bin/python3*` first; server
mode installs `python3-venv` with apt if needed; the checks of §15.1, 1b come before that) → unpack, `packages.py get` (§15.1), engine,
model/vision/embeddings and Caddy, all while the old server runs → wait for replies, stop the server
(not Caddy) → app files, `packages.py install` (no tray packages), engine → `config.json` (`write-settings` as
on Windows, `0600`) → password → server or desktop parts → health check. As on Windows a failed
update goes back to the version that worked; an EXIT trap (`on_exit`) does it, so Ctrl+C counts too.

**Engine choice** (`llm_server.py engine-pick`, `engine_for_tag`; both installers): the release
`ENGINE_TAG` in `models.py`, whose files are checked against `ENGINE_SHA256`; CUDA 13.5 with driver
≥ 580, else 12.8 (Windows 12.4), each with its `cudart` file. A newer installed engine
(tray update) is kept if the machine can run it: CPU for CPU, or any CUDA version up to the driver's. `--engine-tag` / `-EngineTag` uses another release, unchecked;
`--engine-file` uses a downloaded tarball. The tray's updater still offers the newest release, checks it
against GitHub's `digest` and rolls back if the model doesn't load. The
tarball's top folder is stripped; cudart's libraries go next to `llama-server`, which finds them through
its `$ORIGIN` rpath (verified with `ldd`). `engine/VERSION.txt` holds `b13528 cpu` / `b13528 cuda-12.8`.

**Updates** keep: the model (unless `--model-url`/`--model-file`), its own vision file, the embedding model
(unless `--embed-url`/`--embed-file`; the default until December 2026, nomic-embed v1.5, is replaced by the new one
unless config.json has `embed_chosen`, which these options set), ctx/parallel (unless given, or the device changed), password,
keys, all other keys in config.json. The Windows installer writes `config.json` with the same code and has the same embedding-model rule.

### 23.2 Server mode: users, permissions, units

| | llm-server.service | llm-caddy.service |
|---|---|---|
| User | `llmserver` (system, nologin, home = data folder; + `video`/`render` groups) | `llmcaddy` |
| Runs | `venv/bin/python app/supervise.py` (`LLM_SERVICE=1`, `LLM_DATA_DIR`) | `caddy run --config /opt/llm-server/caddy/Caddyfile` |
| Restart | `on-failure`, 10 s, `RestartSteps=3`, `RestartMaxDelaySec=5min` (systemd ≥ 254), `StartLimitIntervalSec=0` | same |
| Stop | `KillMode=mixed`: SIGTERM to the supervisor → it stops the server (which stops its engines), 45 s, then the rest is killed | 10 s |
| Sandbox | `ProtectSystem=strict`, `ReadWritePaths=<data> [<backups>]`, `ProtectHome=yes` (no if a path is under /home or /root), `PrivateTmp`, `NoNewPrivileges`, `UMask=0077`; no `PrivateDevices` (GPU) | only `CAP_NET_BIND_SERVICE` (bounding + ambient), `ReadWritePaths=<data>/caddy` |

Program folder `/opt/llm-server` is root-owned and not writable by either user. The data folder is
`0711 llmserver` (others may only pass through to `caddy/`), every entry inside `go-rwx`; `caddy/` is
`llmcaddy` only. The Caddyfile is the Windows one (admin off, h1/h2, HSTS, `X-Forwarded-For
{remote_host}`, `flush_interval -1`, `lb_try_duration 45s`), plus `tls internal` with `--tls-internal`. ufw (if active) gets
80/443; ports already in use are reported; the domain's DNS is checked.

**No systemd** (containers, `--no-systemd`): units are still written (and pass `systemd-analyze verify`),
and `run.sh` starts the same two commands as the same users with `setpriv` (Caddy with the ambient
`net_bind_service` capability, `--pidfile`), detached with `setsid -f`. Nothing restarts a dead
supervisor in this case.

### 23.3 Desktop mode

Install folder `~/.local/share/llm-server` (data in it unless `--data-dir`), a systemd **user** unit
(`~/.config/systemd/user/llm-server.service`, same restart policy) when `systemctl --user` works,
else a background supervisor. The data folder is open to its owner only (`700`), and new files too (`umask 077` in
`install.sh` and `run.sh`, `UMask=0077` in the unit), also backups in another folder. `--listen-all` binds 0.0.0.0 (no firewall change). No tray, no Tailscale
helper.

### 23.4 Scripts

| Script | Does |
|---|---|
| `run.sh` | Server: `systemctl start` both units, or the setpriv fallback. Desktop: the user unit, else `setsid -f` supervisor. Waits for `/health`. |
| `stop.sh [--all]` | `systemctl stop` (server) / user unit stop, then stops by exact argument match: python processes running `app/supervise.py`, then `app/llm_server.py`, then any process whose executable is under `engine/`; `--all` also Caddy. Never matches a shell that merely mentions the path. |
| `set-password.sh` | `llm_server.py set-password` (server: as `llmserver` via `runuser`, needs sudo). 12+ characters. |
| `measure.sh [--save]` | Stops the server, runs `llm_server.py measure` (server: as `llmserver`, needs sudo), starts it again. |
| `uninstall.sh [--yes-delete-data]` | Stops and removes units (and ufw rules), removes the program; asks before deleting data and backups (non-interactive: keeps them); keeps the service users unless data is deleted. |

### 23.5 Process handling on POSIX

`supervise.py` starts the server in its own session/process group (`start_new_session`). After the
server exits for any reason, and after a stop, it kills that process group: engines of a server that
was killed (kill -9, OOM) can't keep holding RAM or GPU memory. Locking uses `fcntl.flock` (Windows:
`msvcrt.locking`). Signals: SIGTERM/SIGINT ask the supervisor to stop; the server gets SIGTERM and runs
its lifespan shutdown, which stops all engines.

## 24. Measured: tool calls with the real Qwen3.5 4B

Measured on 2026-12-20 on a processor (4 vCPU, 16 GB RAM, llama.cpp b13528) with `Qwen3.5-4B-Q4_K_M.gguf`,
a context of 16,384 and temperature 0.7. The prompts and the list of tools have changed since, so take the times
and token counts as an order of size. Speed without tools: §22.

| Check | Thinking off | Thinking on |
|---|---|---|
| App tool round trip (weather in Hanoi → result → the answer uses it) | 2/2 | 2/2 |
| The right one of 6 app tools, with its arguments (light, stock, calendar, email, contacts, weather) | 6/6 | 6/6 |
| No call when none is needed (a greeting, a haiku, the capital of France), app or server tools offered | 5/5 | 5/5 |
| Calculator and clock: a product, compound interest, two times of day | 4/4 | 4/4 |
| `read_url` on a pasted link | 2/2 | 2/2 |
| Server and app tools in one request (15% tip, then an email with it) | 1/1 | 1/1 |
| Forced call (`tool_choice` required or named) with the added system line | 12/12 | 3/3 |
| Ollama client: call and result without ids | 2/2 | 2/2 |
| `make_file`: a Word memo, an Excel table with a total row, three slides, each read back | 3/3 | 3/3 |
| `analyze_table` on 240 rows: exact totals, by month, best day | 4/4 | 4/4 |
| `convert_units` | 2/2 | 2/2 |

- **Time per step:** a tool call took 3–9 s, with thinking 10–25 s. A question about the spreadsheet took 2–5 minutes,
  mostly for reading its text. Long sheets are now sent as their first rows (§14.4).
- **Prompt cost:** three tools added about 610 tokens to a request, seven about 1,720. llama-server reuses them from its
  prompt cache after the first request.
- **Failed lookups:** when a web search or the exchange rates failed, the 4B retried and then made up news or a rate. The
  result now says that the lookup is down, tells it not to guess, and the web tool is taken away for the next round. It can
  still guess, so an answer without sources deserves care.
- **Forced calls:** a model that must call a tool it can't fill invents an argument (New York for "hello"). Apps should
  force a call only when it makes sense. Easy arithmetic it sometimes does itself, correctly.

**Questions about SQL Server tables** (§9.5), measured on 2026-12-26 with the same model and engine on GitHub's Windows machines
(4 vCPU) and SQL Server 2025 LocalDB. `tools/benchmark_database.py` makes up a shop of 420 orders with English tables (`Orders`,
`Customers`) and Vietnamese ones (`HoaDon`, `KhachHang`), and asks through the chat page's request: 17 chats in each language, 36
questions. An answer is right when it holds the known figures and names, and none of the known wrong ones.

| Round | Right | What went wrong |
|---|---|---|
| 1 | 17 of 29 | Amounts in the wrong field, numbers for names, no way from the customer to the orders, overdue bills with the paid ones, wrong quarters, empty replies |
| 2 | 23 of 29 | "This year" dropped, the last order not the newest, a bare year as a filter, 2 empty replies, overdue bills |
| 3 | 29 of 32 | The total of two years under one year's months, amounts a thousand times larger in Vietnamese, lines of bills called bills |
| 4 | 33 of 33 | One answer put a $ in front of the amounts |
| 5 | 29 of 32 | A `SELECT` inside the filter, a table of 40 rows typed into `make_file` for more than ten minutes, overdue bills listed instead of counted |
| 6 | 25 of 29 | `Count` as a column, Đà Nẵng for "can tho", a total asked for without saying of what, the web searched for an employee before the tables |
| 7 | 32 of 34 | The web searched for the employee before the tables. Once the database didn't answer; a connection is tried twice since then |
| 8, names looked up first | 33 of 36 | The largest single line for the product that sold most, overdue bills with the paid ones, a comparison of quarters given up after a wrong filter |
| 9, in SQL mode | 34 of 36 | Overdue bills with the paid ones, no customers in “can tho” because of the missing accents |
| 10, the 13 hardest on five machines | 60 of 65 | The comparison of quarters three times: wrong months, a date added up, given up after an error. The product that sold least twice |
| 11, in SQL mode, four of them on seven machines | 25 of 28 | The same comparison given up twice after an error; the server puts the months right since then. A database that was still opening, now waited for |

- **Names and the web:** in rounds 1, 3, 6 and 7 the web was searched for the employee whose salary was asked. Since names are looked up first
  and the model is told where people are, no answer of round 8 did, nor any of 24 more about an employee's or a customer's details.
- **SQL mode:** what round 9 got wrong was asked again on eight machines, with pasted queries. A count was always right. A join of two tables
  with `SUM` and `GROUP BY` sometimes failed: the model fills in a form, and the server doesn't run the pasted text. Every request to delete a row and
  every question about something else got the answer that this mode only reads the tables.
- **Rounds:** the temperature is 0.7, so the same questions go another way each time: expect a wrong answer now and then, and check
  a figure that matters. Questions that a round didn't reach aren't counted.
- **Time:** one to four minutes for an answer on this processor, about two and a half on average.
- **Rows of an attached workbook:** in 43 requests for some rows of a table of 60, such as “Remove the cancelled orders and save to Excel”, 35 files
  were right. Of the others, two had wrong rows (“or” read as “and”, put right since then) and six requests got no file. Most took less than a second.
- **Not measured:** a 9B model, more than five tables at once, and tables with names that say nothing.

---

## 25. Measured: the 8-bit KV cache

Measured on 2026-12-21 (real llama.cpp `6a72ead` CPU build, Qwen3.5-4B Q4_K_M, 4 vCPU, llama-bench). How it is used: §11.1.

| Setting | Generation, empty | Generation after 4,096 tokens | Prompt reading after 4,096 |
|---|---|---|---|
| f16, flash attention off | 7.4–8.1 tok/s | 4.3 tok/s | 61 tok/s |
| f16, flash attention on | 7.0–7.3 tok/s | 5.9 tok/s | 66 tok/s |
| q8_0, flash attention on | 6.7–7.4 tok/s | 6.0 tok/s | 68 tok/s |

Flash attention is about 40 % faster once a chat is a few thousand tokens long and a few percent slower
on an empty one (within this machine's noise); the 8-bit cache costs no speed. Through the server with
`--ctx 32768 --parallel 2`, the engine used 6,518 MB with f16 and 6,036 MB with q8_0 (482 MB less, as
computed: 32 KiB → 17 KiB per token × 32,768). Answers looked the same. Not measured on a GPU yet.

---

## 26. Draft model, self-check, voice input and engine tuning

### 26.1 Draft model (speculative decoding)

A small model of the main model's family guesses up to 16 next tokens; the main model checks them in
one batch and keeps the run up to the first wrong guess, plus its own next token. The text is what the
main model alone would write (llama.cpp verifies by rejection sampling at temperature > 0).

- **Which draft:** `unsloth/Qwen3.5-0.8B-GGUF` `Qwen3.5-0.8B-Q8_0.gguf` (0.81 GB). Qwen3.5 has MTP heads
  that llama.cpp could use (`--spec-type draft-mtp`), but the unsloth GGUFs of the 0.8B, 9B, 27B and
  35B-A3B have no `nextn` tensors (headers read 2026-12-21), so a separate draft is the option. All
  Qwen3.5 sizes share the tokenizer (`gpt2`/`qwen35`, 248,320 tokens, same eos).
- **When (`draft.plan()`):** a draft file is set and on in Settings; the file exists and is a GGUF; it is
  not the main model; same tokenizer model, pre-tokenizer, bos/eos ids and vocabulary size within 128
  (llama.cpp's own rule); at most a quarter of the main model's file size; the main model isn't a
  mixture of experts (`<arch>.expert_count`: an A3B model already reads ~3B weights per token, and
  checking a batch of guesses wakes more experts). Each "no" has a plain reason shown in Settings and
  the self-check. On the processor it is allowed, with a note (see the numbers).
- **Flags (llama.cpp master `6a72ead`, 2026-12-20):** `-md <file> --spec-type draft-simple -ngld 99`
  (0 on CPU) `--spec-draft-n-max 16 --spec-draft-p-min 0.75`, plus `-ctkd/-ctvd` = the main model's
  `kv_cache` when it isn't f16. `--spec-type` is required: with `-md` alone the type stays `none`. The
  old `--draft-max/--draft-min` names were removed upstream. An engine that exits while loading with
  these flags is started again without them (then the 8-bit KV fallback of §11.1 still applies).
- **Counts:** llama-server's last chunk carries `timings.draft_n` / `draft_n_accepted`; the backend adds
  them up (not sent to clients); Settings and the self-check show the share kept. The self-check warns
  below 35 % after 300 guesses.
- **Installers:** the 12, 16 and 24 GB GPU presets fetch it into `models/unsloth__Qwen3.5-0.8B-GGUF/`
  when the model in use is the preset's own and `config.json` has no `draft_model` key yet (a key, even
  `""`, means the admin decided). `-NoDraft` / `--no-draft` skip it. Not on 8 GB (the 9B with its vision
  file nearly fills it), on CPU, or for the 35B-A3B. `-NoModel` never picks the draft as the main model.
- **Models panel:** "Use as draft" on a model at most a quarter the size of the one in use; "No draft"
  on the current draft (`POST /api/settings {draft_model}`; restarts the engine).

**Measured here** (real llama.cpp `6a72ead` CPU build, 4 vCPU, `-ctk/-ctv q8_0`, temperature 0.7, thinking
off, 6 prompts: Python function, 150-word explanation, list of capitals, email, SQL query, three tips;
up to 200 tokens each; generation tok/s from the server's timings):

| Main model | Draft | Average | Code / list / SQL | Prose / email / tips | Kept |
|---|---|---|---|---|---|
| 9B Q4_K_M | none | 4.56 | 4.88 / 4.58 / 4.44 | 4.54 / 4.50 / 4.42 | |
| 9B Q4_K_M | 0.8B Q8_0, n-max 16, p-min 0.75 | **5.86 (+28 %)** | 7.05 / 8.65 / 7.06 | 3.88 / 4.33 / 4.18 | 84 % |
| 9B Q4_K_M | 0.8B Q8_0, n-max 8, p-min 0.75 | 5.56 | 6.71 / 8.05 / 6.22 | 4.06 / 4.32 / 3.98 | 86 % |
| 4B Q4_K_M | none | 7.69 | 7.37 / 7.53 / 7.40 | 8.03 / 8.24 / 7.59 | |
| 4B Q4_K_M | 0.8B Q4_K_M, n-max 16, p-min 0.75 | 7.80 (+1 %) | 10.3 / 8.83 / 9.18 | 6.03 / 6.35 / 6.14 | 89 % |

Earlier runs (f16 KV, 3 prompts) showed why p-min matters: without it (llama.cpp default 0) only 33 % of
8 guesses were kept and the average gain was 8 %; p-min 0.6 gave +24 %, 0.75 with 16 gave +39 %. On a GPU
checking 16 tokens costs about as much as one, so the gain should be larger than on the processor, and
the prose penalty smaller; **not measured on a GPU yet.** Also checked with the real engine: 9B + vision
file + draft + 2 slots + q8_0 cache read an image correctly, two replies at once worked, 79 % of guesses kept.

### 26.2 Self-check (`selfcheck.py`, `GET /api/selfcheck`, Settings > Self-check)

One row per check, `ok` / `warn` / `fail` / `off` (not set up), with `detail` and `fix` in plain words:
engine (status, process alive, `/health` answer time, a watchdog restart in the last 24 h), model (file,
size, context, slots, vision file present), draft (§26.1), embedding engine, disk space (one line per disk
of the data, models and backups folders; warn below 10 GB, fail below 2 GB), backups (off; failed; none
yet; unreadable or failed ZIP integrity check; newest older than 26 h; the row offers **Back up now**), HTTPS certificate on a public server (Caddy on
`127.0.0.1:443` asked for the public name: not answering, expired, untrusted, `tls internal`, under 14
days left; then whether the domain resolves and reaches the server from itself, a warning only since some
clouds block that), the SQL Server connection and its rights (§9.5), the web index (its last test, whether its visits go on, websites that
can't be read, §9.3), and tool files that failed to load. Restart and log hints follow the platform
(services, systemd, tray, run.sh). Live numbers (queue, GPU memory, restarts over time) stay in Usage >
Server performance (added in pull request 18); the self-check points there. The certificate is decoded with Python's
own `ssl._ssl._test_decode_cert` (no extra package). Tests use a local TLS server with an openssl-made
certificate (`LLM_SELFCHECK_TLS_PORT` / `selfcheck.TLS_PORT`).

### 26.3 Voice input and saving a chat

See §14.4. Voice input uses the browser's `SpeechRecognition` only (no server part, no model); it needs
a secure context, so on a home network it shows over Tailscale HTTPS or on the PC itself. The PDF is the
browser's print-to-PDF of a print-only layout, so no PDF library ships; the browser test replaces
`window.print`, checks text in the actual Chromium PDF and downloads the Markdown file.
Reasoning requires explicit consent for each export. Chat changes abort speech recognition
and discard late results.

### 26.4 Engine settings

A combined `POST /api/settings` validates the entire request before initiating one restart.
A successful POST acknowledges the request. Wait for loading to finish and check
`GET /api/settings` for `settings_error`. A failed change reloads the previous configuration.
During a change, competing settings requests return 409. Compare `requested_kv_cache`
with `kv_cache` in health responses to see whether cache fallback occurred.


### 26.5 Optional engine tuning and performance measurements

The chat engine starts with up to 16 draft tokens. Each loaded engine owns a window
of the last 32 reported draft rounds. At least eight rounds and 512 guesses are needed.
Acceptance below 15% pauses drafting. Below 35% the depth halves, or pauses at four.
At 65% or higher it doubles up to 16. A pause ends with a four-token probe after
32 completed plain rounds. The scheduler cancels pending idle timers on admission
and shutdown. Changes use the same guarded replacement path as Settings. Only the
opt-in flag is persisted. Manual draft and model switches reset the target.

GPU context fitting uses the existing preset table as a heuristic. An explicit
allocation failure can trigger up to two smaller attempts on the main model after
draft fallback. The requested maximum remains in configuration. CPU mode never
invokes the GPU probe for sizing.

The monitor and Prometheus expose queue-inclusive `ttft_seconds` percentiles alongside
generation-only `first_output_seconds`. Both start measuring before output and count
the first non-empty text chunk, including reasoning. Cache counters count only measured
requests with a positive prompt size and valid cached-token counts. Tool rounds are
combined before calculating reuse. Draft measurements reset when the engine reloads.

---

## 27. Key decisions and ideas

### 27.1 Key decisions with details

CLAUDE.md has the short version.

- **Wrap the official llama-server binary** instead of llama-cpp-python: prebuilt CUDA wheels
  lag new architectures (Qwen3.5); no compiler or CUDA toolkit on the user's PC. The llama-cpp-python and
  transformers engines were removed in December 2026: a `--model x.gguf` without `--llama-server` fails to load with
  a message that says so.
- **One-file installer, no admin rights** (boot task and firewall rule self-elevate once).
  Re-running = update: what it keeps is decided in `llmserver/install_settings.py`, and only options given
  explicitly override it.
- **PC = admin without login**; other devices need a session or key; until a password or key
  exists, only the PC can use the server. Web pages on the PC aren't "the PC": cross-site
  requests and DNS rebinding never get admin trust (browser apps there use a key).
- **Tailscale Serve for remote access** (PC): server stays on 127.0.0.1, HTTPS, no port forwarding.
- **Server mode = Caddy + WinSW** (user chose a public address over Tailscale-only): Caddy for
  automatic HTTPS; WinSW because NSSM is unmaintained and pywin32 services are fragile in venvs.
  Each service runs as a virtual account; data folder ACL'd to it only. Cloud firewall is the
  user's job (docs: 443/80 open, RDP from own IP only).
- **Defaults from GPU memory** (§12.1): installer options win; updates keep the model.
- **Model decides when to search** (Web and Docs): user's choice; small models may under-use it.
- **Tools**: app tools pass through (agent apps, n8n, Home Assistant, Open WebUI); server tools are
  Python plugins in the data folder, admin-only, separate workers, on/off + per-member. Only enabled,
  permitted tools are offered (small models get confused by long lists). `read_url` only opens
  sites the user wrote (a page can't make the model exfiltrate the chat via a URL).
- **Defaults: 2 parallel replies, 16K context, unified KV** (`-np 2 --kv-unified`) so one
  conversation can still use the whole context. The queue rotates by workload and account.
- **Limits enforced server-side**; hiding buttons in the UI is cosmetic.
- **Named roles are for members** (§5.3): one role per member and no mix with own limits. A role can manage documents or members
  that an admin picked, and nothing else of the server.
- **Knowledge base edits by admins, and by roles for the documents of picked collections**; keys can search but never modify, nor manage keys/users.
- **Chat history on the server per account** (privacy on shared browsers, PC↔phone sync).
- **SQL Server tables ship with the server** instead of as a file in the tools folder: the driver comes with the installer, the login has a
  settings page and a check of its rights, and members need a switch of their own (§9.5). The model fills in a form
  because small models write SQL that runs and is wrong.
- **Offline-capable** (vendored JS; DuckDuckGo fallback needs no key).
- **Web search: an index of its own first, DuckDuckGo as the backup** (the user's choice, December 2026, after "no outside engines"
  alone would have lost most rare questions). Alternatives and measurements: §9.3.
- Docker support was **removed** earlier; Linux is supported natively (install.sh), not via Docker.
- **Linux CUDA route: official prebuilt `ubuntu-cuda` tarballs** from llama.cpp releases (CUDA 13.5 with
  driver >= 580, else 12.8; driver >= 525 needed). No build from source, no Docker, no CUDA toolkit;
  the release's `cudart-*` tarball supplies libcudart/libcublas next to llama-server.
- **CPU presets favour small models** (2B/4B; 9B only with 12+ cores and 24 GB+): CPU speed is
  roughly memory bandwidth / model size (measurements: §22).
- **Prompt cache capped** (`prompt_cache_mb`): with llama-server's own default of 8 GB the engine's memory
  kept growing under load (§22).
- **A failed web search drops the web tool** for the next round and tells the model not to guess;
  small models otherwise retried and invented "news" (§24).

### 27.2 Ideas, not built

The user has seen these. Offer one when it fits, and build nothing without a yes.

- **For the model:** connecting to other MCP servers that the admin sets up (Home Assistant, GitHub, files), with
  permissions per member; a code runner; memory across chats.
- **For the page:** a prompt library, comparing models side by side, a link that shares a chat, scheduled prompts,
  restoring a backup from the page (`llm_server.py restore` does it now), a count of tool calls in Usage.
- **For apps:** webhooks; `reasoning_content` as a field of its own (`<think>` is part of `content` today).
- **For the PC:** giving the graphics card free while a game runs, keeping the PC awake.

### Answer Plan On constraint handling

For automatic plans an explicit no-tools instruction in the current user text clears
the discretionary tool offer before Office and chat dispatch, including withheld
tools, web and document access. Quoted directives remain data. A complete copy
instruction can return a literal identifier or expression without arithmetic.
Single-field redactions and explicit suffix masks use bounded whole-request
matching. If a locally redacted result cannot be sent within the output limit,
the server stops instead of regenerating it from the private input.

For an unambiguous unit conversion, bind corrections before dispatch. A standalone
conversion with a missing quantity or target asks a question. Only the matching
unit follow-up can combine the last two user inputs across a clarification.
The normal tool and evidence checks receive the effective measurement.

The redaction path covers specific inline edits with a stated target and
replacement. It does not detect arbitrary personal information or guarantee
that unrecognized instructions will be followed by the writer.

Two explicit measurements can share one plan. Independent conversions return
their verified results in input order. A dependent multiplier or conversion
runs only after the first tool's operands, units and exact displayed result
are checked. The dependency is recorded in the graph and survives checkpoint
restoration. Unsupported rounding or invalid intermediate evidence cannot
produce a verified total. The normal dispatch path still applies budgets,
tool permissions, validation and cancellation to each step.

The table schema omits worksheet and Excel range arguments for CSV and TSV
inputs. Mixed uploads restrict those arguments to workbooks. A requested
range on a delimited file needs clarification before reading any rows.
When bounded metadata identifies the columns, the schema constrains column,
grouping and selection fields. Invalid input reaches the usual single
correction opportunity and cannot start an identical job twice.

For a plain request with an explicit decision rule, the planner can compare
exact values, ratios or total prices and apply the stated tie and output
order. A named threshold keeps its inclusive or exclusive boundary. Local
calendar calculations require fixed offsets or fully specified dates and
times. An explicit change in a short conversation can replace a single
user-supplied field. Assistant suggestions cannot supply missing facts.
Ambiguous ties, dates, rates and unsupported rounding return to the writer.

For a bounded quantity problem the planner derives both the arithmetic
expression and its decimal or integer result. If the built-in calculator is
available, the normal dispatcher runs it and both the expression and value
must match before the result can be returned directly. A conflicting writer
answer cannot complete that plan.

The planner can project fields from a short, fully specified record or a
flat list. It preserves string padding, requested key order and JSON types,
quotes delimited fields and rejects ambiguous references. For a writer
choosing among explicit labels, only a single complete label can have its
case, surrounding quotes or final period normalized. This checks the output
contract. It cannot prove the writer selected the right category.

A request for just the local ISO date in an explicit IANA time zone uses
the clock tool's observed timestamp. The zone, offset and displayed instant
must agree. A search may also bind one explicit public question or document
lookup to the normal search dispatcher. Only matching numbered passages
can supply values. Document projections that explicitly require bare numbers
or JSON keep their sources in the tool trace. Only the exact verified output
is exempt from the usual inline citation requirement. Conflicting passages,
unknown subjects and missing facts can still require clarification, an
insufficiency notice or interpretation by the writer. These bounded rules
are not a general fact checker.

On fresh, automatic, tool-free turns, a short explicit choice or count
can use a smaller writer budget. An invalid or unfinished result gets
at most one focused replacement with the same user input. The replacement
must be complete and meet the requested format. A failed replacement
cannot turn a length stop into a success. Explicit continuation settings,
smaller caller limits, long-form requests with new content and intentional repetition
retain their normal path. A repeated complete JSON root can halt a stuck
continuation. Repeated values inside a single array do not trigger this
stop. Plain requests can also ask for a missing choice, or explain an
unavailable action when no tools are enabled.
For numbered long-form prose with an explicit word count, a loop of four
identical long items after the target is exceeded also stops as incomplete.
