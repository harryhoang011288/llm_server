# llm_server

**[Installation guide](INSTALL.md)** · [Changes](CHANGELOG.md) · [Technical reference](TECHNICAL.md) · [Download v1.1.0](https://github.com/harryhoang011288/llm_server/releases/tag/v1.1.0)

> **Upgrading from [v1.0.0](https://github.com/harryhoang011288/llm_server/blob/v1.0.0/README.md)?** [Back up first](INSTALL.md#updates-and-recovery). Version 1.1.0 uses **data format 2**. The first write converts each legacy chat. Returning to format 1 requires a pre-upgrade backup.

A self-hosted LLM server for a machine with an NVIDIA GPU, or just a CPU. The main target is a
**cloud GPU VM running Windows Server**, reached by everyone at a public HTTPS address; it also
installs on a **Windows 10/11 PC** (built and tuned for an 8 GB RTX 3070) and on **Linux**
(Ubuntu 22.04/24.04, as a server with systemd services or for one user). Without an NVIDIA GPU it
runs on the processor (**CPU mode**, slower). It runs the official llama.cpp server as its engine
and installs from a single script. The examples below use the v1.1.0 release filenames.
[Verify the download](INSTALL.md#download-and-verify) before running it.

- **OpenAI- and Ollama-compatible API** with streaming, images, embeddings, per-app keys
- **Web chat page** at `/`, with:
  - Markdown and code highlighting (works offline)
  - saved chats per account, with search
  - image input
  - adaptive answer plans, optional approval and expandable step results
  - model-managed reasoning for permitted accounts, with controls for displaying reasoning
  - edit, retry, copy and **Continue** buttons
  - a speed and context meter
  - **file attachments**: PDF, Word (.docx), Excel (.xlsx), text and code; the text goes into the chat
  - **Automatic web search** lets the model decide when to search the web for accounts with permission (your own web index if you start one, then the Brave Search API if a key is set in Settings, otherwise DuckDuckGo), writes one or two short queries (the server adds the month and year for news), reads the top pages, and cites them as [1], [2] with a source list
  - **Docs** toggle and **Knowledge base** panel: upload documents into collections; the model searches them when needed and cites file and page
  - **Assistants**: saved presets (Coder, Translator, Researcher, or your own) with their own instructions, temperature settings
  - **Long-chat memory**: when the prompt exceeds its budget, the browser keeps notes for the model while you can still read the full chat
  - **Read aloud**: a Read button on answers (device voices, choosable voice and speed, optional auto-read)
  - **Models**, **Users**, **Apps and devices** and **Usage** panels for the admin
- **Accounts**: an admin plus members with their own logins, private history and daily limits, set for each member or by role
- **Parallel replies** (default 2 at once, 16K shared context) with a request queue
- **Watchdog**, optional **start before login**, a **tray icon**, and engine updates (PC)
- **Server mode**: Windows services or Linux systemd services, HTTPS through Caddy with automatic
  certificates, a separate data disk, daily backups, and model settings picked from the GPU's memory
  (or, in CPU mode, from RAM and cores)

> **Test coverage** — On Linux, the installer, the real llama.cpp CPU engine, Caddy HTTPS,
> the real Qwen3.5 4B with its vision file and the real embedding model, accounts, knowledge base,
> tool calls, backups and restore have been run end to end (in a container without systemd or a GPU). GitHub Actions also tested CPU installations and upgrades on Windows Server and Ubuntu with systemd. Windows desktop, NVIDIA hardware and production certificates still need field validation.
> Report problems with the files in the `logs` folder (`%LOCALAPPDATA%\LLMServer\logs` on a PC,
> `<data folder>\logs` on a server).

## Windows performance and diagnostics

In a build from this branch, open **Settings → Self-check** to see the application build ID and settings read retries.
Compare the ID with the output of `python -c "from llmserver.releases import build_id; print(build_id())"`
from your checkout. The ID covers the Python app, office tools and chat assets. It excludes user data, model weights
and the native engine. An installer upgrade restores the displaced app directory if the new payload fails its
Python compilation or chat entry page checks. Keep a full backup for failures later in setup or at runtime.

The performance panel offers four starting points. The context is shared between active replies.

| Preset | Context | Parallel replies | KV cache |
| --- | ---: | ---: | --- |
| Balanced | 16K | 2 | Q8 |
| Personal | 16K | 1 | Q8 |
| Long documents | 32K | 1 | Q4 |
| Shared | 16K | 4 | Q4 |

Presets only fill the controls. Apply when idle to reload the engine. A blank prompt cache uses automatic sizing.
Zero disables prompt reuse. Q4 reduces memory requirements but can affect accuracy. Check actual memory, cache
reuse, queue delays and speed under **Usage**. Windows CPU load appears after a second sample.
Before committing changed engine settings, the app saves the previous explicitly configured engine fields
in `config.json.engine-previous` beside your configuration. This partial snapshot excludes credentials.
Use its values to reapply earlier settings. Do not replace the whole configuration with this file.

Web chat lets the model manage reasoning for ordinary replies, subject to member permissions.
Some models always reason or never reason, depending on their template. Reply footers show timing and warn about interrupted streams and repeated
endings. **Compare with an earlier answer** in the latest answer's **⋯** menu shows its text alongside an earlier answer in the same chat without
generating another reply. Use the filter in Models to find installed files by name.

## Chat controls

While waiting, you can see your queue position. Scroll up during a reply to pause
automatic scrolling. Press the arrow above the message box to follow the reply again. **Stop** or
**Esc** cancels a waiting request or stops a reply. Use **Continue** to resume
from a partial answer.

- **Edit** on your last message keeps the original exchange in the chat until you send
  the revision. **Cancel** or **Esc** leaves the conversation unchanged. After you send
  or cancel, the message box restores any draft and attachments you had set aside.
- **Retry** replaces the last answer. If you stop before the new reply starts,
  the previous answer returns.
- Choose **⋯ → Open in Canvas** on an answer to edit a copy and see a live preview.
  **Save** keeps that version with the chat. You can continue typing while it saves.
  If a save fails, you can try again or discard your changes to return to the last saved copy.
- The page works in browsers from mid-2024 on: Chrome and Edge 123, Firefox 125 and Safari 17.5 (iOS 17.5), or newer.
- Press **/** outside a text field to focus the composer, **Ctrl+K** to search
  chats, **Ctrl+Shift+O** to start a chat or **Ctrl+,** for Settings. On Mac, use **Cmd** for
  **Ctrl**. **Settings → General** lists them all, and you can change some.
- Use the paperclip to attach files to one message. **Docs** searches saved collections across chats.
  The message box shows the selected collections or **SQL Server tables only** when SQL mode is on.
  Choose an assistant next to **Docs**. On small screens the person icon opens the same picker.
- In **Settings**, choose your name for account security. **Chat** groups your preferences,
  **Tools and data** covers connected sources, and **Server** groups models, performance,
  users and connections. Find usage, diagnostics and version information under **Activity and support**.
  Each account sees only the groups and controls available to it. **Search settings** finds pages
  and individual controls such as Voice, OCR, Max tokens and Brave. Enter opens the first match.
  Back returns to the results. Press Escape in the search field to clear it.
- **Settings → General** includes automatic, light and dark themes and reasoning visibility.
  Under **Attachments**, turn on local OCR to read text in PNG and JPEG files.
  Expand **Voice** for dictation and read-aloud preferences available in this browser.
  Expand or collapse reasoning on individual messages. New messages show local times.
- After a reply finishes, copy a code block, download it as plain text or expand
  long blocks. Highlighting waits until the reply finishes.
- Unsent text survives a reload in the same tab when session storage is available.
  Drafts are separate by account and chat, with one shared new-chat draft per
  account in the tab. Sending clears the draft. Attachments are excluded.

### Keeping details in a long chat

Use a consistent label for important settings. For example, write `Port: 7310`
and later `Correction: Port = 8422`. Vietnamese labels also work, such as
`Cổng: 7310` and `Đính chính: Cổng = 8422`. When older messages are summarized,
the latest value for that label replaces the earlier one. The browser keeps up to
32 short statements and gives relevant ones priority when space is tight.

Expand the summary in the chat to review the saved notes. If the model cannot
finish the summary, the browser marks the notes as excerpts. Check critical values
against the original messages, especially if you rephrased a correction. Notes
belong to one chat and are saved and backed up with it.

### Answer planning

Choose **Settings → Answers → Answer plan**. The browser remembers the choice on this device.

| Setting | What happens |
| --- | --- |
| **On** (default) | Plan every new answer, including short replies. The server chooses how much review the task needs. |
| **Off** | Answer directly without creating or resuming a plan. Permitted tools and local checks remain available. |

With **On**, select **Edit and approve before running** to change labels or add and remove tools.
Press **Enter** in a step label to move to the next label or the approval button.
Choose **Approve and run** to start.
Only the listed tools can run after approval. A listed tool can run more than once.
If you close a changed plan, choose **Keep editing** or **Discard edits**. Cancelling leaves
the request unanswered. Switching **Off** keeps earlier plans in chat history. On a paused
reply, choose **Turn on Answer plan**, then **Resume plan** or **Resume run** to continue.
Turning planning on by itself leaves the work paused.

Open **Reply details** below a successful answer for its completed plan, token counts
and timing. Active steps and plans needing attention stay above the answer.
Collapse a running plan to keep the current step and **Pause plan** in view.
If a check flags a problem, choose **Show checks** for the step count and review notes.
Expand a finished step to inspect its result, sources, files or warnings. An empty
search shows **Insufficient evidence**. If the assistant needs clarification, reply in
the chat. Unapproved automatic plans can update once after a problem. Approved plans
keep their scope. Checks can miss errors and source passages may be incomplete.

### Answer quality

In **Settings → Instructions and style → Answer profile**, choose **Balanced** for general use, **Precise** for
short factual answers, **Coding**, **Research** or **Creative**. **Manual** keeps the
previous behavior and is the default. Profiles add no verification pass. The model may
still make mistakes. Check important claims against the cited passages.

- The Default assistant remembers the profile and sampling overrides on this device for
  each model filename. A custom system prompt takes precedence over profile guidance.
  Saved assistants retain their own prompt and temperature.
- When the model filename identifies a model of 3B parameters or less, non-thinking
  profiles use shorter instructions. Document searches also use a shorter layout for
  these models. Short requests for just one named value can focus on the matching
  chat note, keeping the original transcript and saved notes intact. The source links still open the original documents. Check the full
  source if you need exceptions or surrounding text. The server filters some commands
  embedded in retrieved text, but untrusted documents can still mislead a model.
- **Sampling and document relevance** offers Top K, Min P and repeat penalty.
  Clear a field to restore its default. Increase the document cosine floor only after
  testing known matches and misses with your embedding model. The floor is stored for
  the chat and embedding model pair. Exact keyword hits remain eligible.
- In OpenAI chat requests, set `"quality_profile": "research"` to opt in. The optional
  `top_k`, `min_p`, `repeat_penalty`, `stop` and `seed` fields also work inside Ollama `options`.
  `response_format` (`json_object` or `json_schema`) asks the engine for JSON.

### Organize and find chats

- Saved chats are listed by date, newest first. The **⋯** button beside a chat has everything you can do
  with it: favorite, rename, move to a folder, save as a file and delete. A right click on the chat, a long
  press on a phone, or the chat's name at the top of the page opens the same menu.
- Choose **All chats → Favorites** above the list to see only your favorites.
- Choose **Select**, check one or more chats, then **Move to… → New folder** or choose an
  existing folder. **No folder** removes the folder assignment. Empty folders disappear.
  You can also favorite or unstar the selection. These changes follow your account across devices.
- **Search chats** works within the selected filter. Results show the newest 500 matches.
- **Find in this chat** searches questions and answers locally, including phrases that span
  bold text, links or highlighted code. A match in a collapsed section opens that section.
  Use Enter or Shift+Enter for the next or previous match and Escape to close. Find skips
  reasoning and attachment contents. On a phone, the button at the top left opens the list of chats.

## Cloud server (Windows Server VM)

Server mode installs the server as a Windows service behind **Caddy**, which serves it at
`https://your-domain` and gets and renews the certificate by itself. The server itself only
listens on the VM (127.0.0.1), and requests that come through Caddy never get the machine's
no-login admin access.

1. **The VM.** Windows Server 2019/2022/2025 with an NVIDIA driver (`nvidia-smi` works) or in [CPU mode](#cpu-mode-no-nvidia-gpu). Attach a separate **data disk** (for example `D:`). On Azure, `D:` is
   often the temporary disk that's wiped on resize, so use the attached data disk instead.
2. **The domain.** Point a DNS `A` record such as `chat.example.com` at the VM's static public IP.
3. **The cloud firewall** (security group / NSG): allow inbound **TCP 443** and **TCP 80** (80 is
   for certificate checks and the redirect to HTTPS), and **Remote Desktop (3389) only from your
   own IP**. Keep ports 8000, 8001 and 8002 closed to external traffic. The installer doesn't change the
   cloud firewall.
4. **Install.** Copy `llm-server-v1.1.0.ps1` to the VM, open PowerShell **as administrator**, and run:
   `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.1.0.ps1 -ServerMode -Domain chat.example.com -DataDir D:\LLMData`
   It asks you to choose the **admin password** (at least 12 characters).
5. **First sign-in.** Open `https://chat.example.com` and sign in as **admin**. The first visit
   can take a minute while the certificate is issued. Add people under **Settings > Users** and
   app keys under **Settings > Apps and devices**.

What the installer sets up on the VM:

- Python 3.13 for all users (3.12 if 3.13 is already installed for one user, which a service can't use)
  and the Microsoft C++ runtime from their official installers (Windows Server has no winget),
  the llama.cpp engine, Caddy and the WinSW service wrapper.
- Two services that start at boot and restart after a crash: **LLMServer** (the server and its
  watchdog) and **LLMCaddy** (HTTPS). Each runs under its own limited account.
- A Windows Firewall rule for ports 80 and 443 (Caddy only).
- A model, context size and replies at once picked from the GPU's memory (see below).
- Daily backups at 03:00 into `<data folder>\backups`, keeping 14. Copy them off the VM too, or
  snapshot the data disk.

The data folder can only be opened by the service and by administrators (an elevated
PowerShell or Explorer window). Running the same command again updates everything and keeps
your data (`-Domain` can be left out). Day to day: `Get-Service LLMServer, LLMCaddy`, and `Restart-Service LLMServer` after
editing `config.json` in the data folder. GPU VMs are billed while they run, so stop the VM when
nobody needs it; the services start again with it.

### Settings picked from GPU memory

| GPU memory | Example GPUs | Model | Context | Replies at once |
|---|---|---|---|---|
| 8 GB | RTX 3070 | Qwen3.5 9B (Q4_K_M) | 16K | 2 |
| 12 GB | RTX 3060 12 GB | Qwen3.5 9B (Q4_K_M) | 64K | 2 |
| 16 GB | T4, V100 | Qwen3.5 9B (Q8_0) | 64K | 4 |
| 24 GB | L4, A10G, A10 | Qwen3.5 27B (Q4_K_M) | 64K | 4 |
| 40 GB or more | A100, L40S | Qwen3.5 35B-A3B (Q4_K_M) | 128K | 4 |

The context is stored at 8 bits, so these hold twice the context the same memory held before. An
existing install keeps the context it has and simply uses less memory for it; raise it in **Settings >
Performance > Context size** if you like.

`-ModelUrl`, `-Ctx` and `-Parallel` always win, and an update keeps the model and settings you
already have. If the preset's model can't be downloaded, the installer falls back to the 8 GB
model. With 12, 16 and 24 GB the installer also downloads a small **draft model** (Qwen3.5 0.8B,
0.8 GB) that makes replies faster; see [Faster replies with a draft model](#faster-replies-with-a-draft-model).
`-NoDraft` / `--no-draft` skips it.

## CPU mode (no NVIDIA GPU)

When `nvidia-smi` isn't found (or with `-Cpu` / `--cpu`), both installers install llama.cpp's CPU
build instead of the CUDA build, and the engine runs with no GPU layers (`-ngl 0`). Everything
works the same, just slower: a reply comes at roughly the speed you read, not faster. The model,
context and replies at once are picked from RAM and CPU cores:

| Machine | Model | Context | Replies at once |
|---|---|---|---|
| Less than 6 GB RAM | Qwen3.5 2B (Q4_K_M) | 8K | 1 |
| 6 GB+ RAM | Qwen3.5 4B (Q4_K_M) | 8K | 1 |
| 12 GB+ RAM | Qwen3.5 4B (Q4_K_M) | 16K | 2 |
| 24 GB+ RAM and 12+ cores | Qwen3.5 9B (Q4_K_M) | 16K | 2 |

Measured with the real Qwen3.5 4B (Q4_K_M, 2.7 GB) on a 4-core 2.3 GHz Xeon cloud VM, through the
server and Caddy: about **8 tokens (word pieces) per second** for one reply, about 5.4 each with two
at once, and about 100 tokens per second reading the prompt. With Thinking on, a simple question can
take a minute or more of thinking at this speed. The 9B model gives
about 4.5 tokens per second (3.1 each with two at once). Reading a long chat is slow on a CPU: the
long-chat summary of a ~6,500-token chat took about 100 seconds. llama-server's memory for reusing
earlier prompts is capped at an eighth of RAM on a CPU (at most 2 GB) and a quarter with a GPU. Speed grows with memory bandwidth and cores; a
9B model is roughly half as fast. Threads default to llama.cpp’s choice on unrestricted hosts.
On Linux, CPU mode caps automatic threads to the process affinity and visible cgroup v2
quota. Set `-Threads n` / `--threads n`
or `"threads"` in `config.json` to override this choice. On a CPU-only machine the
Models panel shows RAM instead of GPU memory, and "fits" means "fits in RAM".

## Linux (Ubuntu 22.04 / 24.04)

The release file is `llm-server-v1.1.0.sh`; the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest) of main is `install.sh`. It uses the system's
Python (3.10+; it installs `python3-venv` itself in server mode), the official llama.cpp build
for Linux (the CUDA 12 or 13 build with an NVIDIA driver, chosen by the driver version, else the
CPU build), and the same model presets. There's no tray icon on Linux.

**For your own account** (no root needed):

```bash
bash ./llm-server-v1.1.0.sh                       # installs to ~/.local/share/llm-server, chat at http://127.0.0.1:8000
```

It creates a systemd **user** service `llm-server` that starts when you log in (to keep it running
without a login: `sudo loginctl enable-linger $USER`). Without systemd it starts the server in the
background; `run.sh`, `stop.sh`, `set-password.sh`, `measure.sh` and `uninstall.sh` are in the install folder.

**Cloud server** (public HTTPS, like the Windows server mode):

1. A VM with Ubuntu 22.04 or 24.04. For a GPU: install the NVIDIA driver first
   (`sudo ubuntu-drivers install`, reboot, check `nvidia-smi`). Attach a data disk if you can.
2. Point a DNS `A` record such as `chat.example.com` at the VM's public IP.
3. Cloud firewall: allow inbound **TCP 80 and 443**, and **SSH (22) only from your own IP**.
   The installer opens 80/443 in `ufw` if ufw is on.
4. Install:
   `sudo bash ./llm-server-v1.1.0.sh --server-mode --domain chat.example.com --data-dir /srv/llm-data`
   It asks for the **admin password** (12+ characters; or pass `--password`, or set `LLM_PASSWORD`).
5. Open `https://chat.example.com` and sign in as **admin**.

What it sets up: program in `/opt/llm-server` (owned by root, read-only to the services), data in
`--data-dir` (default `/var/lib/llm-server`), two system users and two systemd services:
**llm-server** (user `llmserver`: the server and its watchdog) and **llm-caddy** (user `llmcaddy`,
allowed to use ports 80/443 and nothing else: HTTPS with automatic certificates). Both start at
boot and restart after a crash (10 s, then up to 5 min apart, never giving up). The data folder can
only be read by `llmserver` (and root); Caddy's certificates live in `<data>/caddy`, readable only by
`llmcaddy`. Daily backups go to `<data>/backups` at 03:00, keeping 14.

Day to day: `systemctl status llm-server llm-caddy`, `sudo systemctl restart llm-server` after
editing `config.json`, logs in `journalctl -u llm-server -u llm-caddy` and `<data>/logs`. Running the
same command again updates everything and keeps your data (`--domain` can be left out). The server
on the VM itself is `http://127.0.0.1:8000` (admin without a password; from your PC:
`ssh -L 8000:127.0.0.1:8000 you@vm`).

Linux installer options: `--install-dir`, `--data-dir`, `--port`, `--ctx`, `--parallel`, `--cpu`,
`--threads`, `--model-url`, `--model-file <your.gguf>`, `--vision-url`, `--embed-url`,
`--embed-file`, `--no-model`, `--no-vision`, `--no-draft`, `--no-embeddings`, `--api-key`, `--password`,
`--listen-all` (desktop), `--no-service` (desktop), `--backup-dir`, `--backup-keep`,
`--engine-tag bNNNN`, `--engine-file <llama.cpp .tar.gz>`; server mode: `--server-mode`, `--domain`,
`--acme-email`, `--tls-internal` (Caddy's own certificate authority, for testing or a private network),
`--proxy-port`, `--caddy-version`, `--caddy-file`, `--no-systemd`. `--check-only` only checks the machine (disk space,
ports, downloads, folders) and changes nothing; every other run keeps a log in `<data>/logs/install.log`. `bash ./llm-server-v1.1.0.sh --help` lists them.
The installers use a tested llama.cpp release and check its download. `--engine-tag` (Windows:
`-EngineTag`) chooses another release, which is not checked; an engine that is already newer is kept.
Caddy's latest release comes from GitHub's API or, if that is rate limited, the "latest release"
redirect; `--caddy-version` pins a version.

In a container without systemd, server mode writes the units but starts the same commands with
`run.sh` (as the same users), without restart after a crash of the supervisor or a reboot.

## Windows one-file installer (NVIDIA GPU)

This is PC mode. The release file is `llm-server-v1.1.0.ps1`; the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest) of main is `install.ps1`. It installs Python if needed, the server, the llama.cpp CUDA or CPU engine and a model picked for your hardware. It also adds shortcuts, starts the server at login, and includes an uninstaller. It doesn't need admin rights.

1. Right-click `llm-server-v1.1.0.ps1` and choose **Run with PowerShell**. From a terminal, you can instead run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.1.0.ps1`.
2. Wait for the downloads: about 0.4 GB for the engine and 5–6 GB for the model.
3. The chat page opens at http://127.0.0.1:8000. Later, open it with the **LLM Chat** desktop shortcut.

Installer options:

- `-Port 8000`
- `-Ctx 16384` (default from GPU memory; kept from an earlier install unless given)
- `-Parallel 2` (replies at once: 1, 2, 3, 4, 6 or 8; default from GPU memory; kept unless given)
- `-ApiKey <key>`
- `-ListenAll`: makes the server reachable from other devices on your network. They still need a password (sign-in) or an API key; only this PC gets in without one.
- `-Cpu` forces CPU mode. `-Threads <n>` sets the CPU thread count.
- `-NoDraft` skips the draft model download.
- `-NoStartup`
- `-NoModel`
- `-Password <pw>`: sign-in password for other devices (at least 12 characters)
- `-NoEmbeddings`: skips the embedding model
- `-NoVision`: skips the ~0.9 GB vision file, which turns off image input and saves VRAM
- `-ModelUrl <url-to-.gguf>` (default: picked from GPU memory)
- `-InstallDir <path>`
- `-DataDir <path>`: keep settings, accounts, models, the knowledge base and logs in another folder or disk
- `-BackupDir <path>`, `-BackupKeep 7`: the folder for daily backups and how many are kept. `-BackupDir off` turns them off
- `-CheckOnly`: only checks the machine (disk space, ports, downloads, folders) and changes nothing. Every other run keeps a log in `logs\install.log` in the data folder
- Server mode: `-ServerMode`, `-Domain <name>`, `-AcmeEmail <email>`, `-ProxyPort 8001`

Running the installer again updates the server and the engine and keeps your model and settings. Only the context and the number of replies at once start again from the recommended values if the engine moves from the graphics card to the processor or back. Downloads happen first, so the server is only away while files are swapped and the model loads. On a Windows PC the model even stays loaded, unless the update changes the model, the engine or their settings. A live upgrade waits for accepted requests to finish. If the server stays busy, the installer defers and leaves it running. New calls wait for a tested replacement while the port is held. A failed replacement triggers rollback when compatible. See [live upgrade limits](INSTALL.md#live-upgrade-limits) for older installations, capacity and timeout settings. Settings are stored in `%LOCALAPPDATA%\LLMServer\config.json`, and logs in the `logs` folder next to it. The Start menu has **LLM Chat**, **Stop LLM Server** and **Uninstall LLM Server**.

To build the installer from changed code, run `python windows/build.py`. It writes `dist/install.ps1`.

## Versions and updates

See **Settings > About**, run `python llm_server.py --version`, or read `app_version` from
`/health`. Ollama's `/api/version` continues to report its compatibility version.

**Check for updates** makes one server-side GitHub request when an administrator clicks
it. It compares numbered releases and never downloads or installs software. A copy of this
repository that you keep private needs `LLM_RELEASE_TOKEN` with read-only repository contents
access. Keep it out of chat, source control and browser settings.
The server does no background polling.

### Restoring the previous application

Before upgrading, back up the data directory and configuration. Run the new installer
with the same installation options. A version change saves one prior versioned app
as `app.previous`. A same-version repair keeps that snapshot. The first install
over an unversioned build has no compatible snapshot.

1. Stop the server and supervisor (including the tray or service) and back up current data.
2. In the installation directory, run `venv/bin/python -I rollback.py --restore`
   on Linux or `.\venv\Scripts\python.exe -I .\rollback.py --restore` on Windows.
   Use the installation owner's permissions.
3. Start the service or desktop app again and verify `/health`.

This is for going back later: an update that fails goes back by itself.

Rollback swaps application directories only. It requires an older version with
the same declared `DATA_FORMAT`. It leaves the database, configuration, models,
engine, Python environment and launcher scripts as they are. If formats differ
or dependencies are incompatible, use a separate install with a matching backup.

### Publishing a release

Use stable `major.minor.patch` numbers in `VERSION`. Increment `DATA_FORMAT` whenever
a storage change would prevent older versions reading the data safely. Update
[the changelog](CHANGELOG.md) and run `python tools/check.py --all`. Once merged, tag the tested commit on main and push the tag.

```bash
tag="v$(cat VERSION)"
git tag -a "$tag" -m "LLM Server $tag"
git push origin "$tag"
```

The release workflow verifies the tag and main history, runs both test jobs and
publishes versioned installers, SHA256SUMS and generated release notes. Verify
downloads with `sha256sum -c SHA256SUMS` in the folder containing both installers.

Between releases, each merge to main whose checks pass replaces the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest).
Building the same commit yourself gives the same files.

### Python package versions

`requirements.txt` says which packages the server needs, and `constraints.txt` holds the exact
version of each one. GitHub tests those versions, and both installers install them. After a change to
`requirements.txt` or `requirements-dev.txt`, run `python tools/lock.py` (it needs `pip install uv`).
Every Monday a workflow raises the versions and opens a pull request with its tests started.

A repository administrator can run `bash tools/protect-main.sh` once with the
GitHub CLI signed in and ruleset support enabled. It adds a main ruleset requiring
a pull request, an up-to-date branch and both check jobs, and blocks force pushes
and deletion. It leaves other rulesets alone.

## Developing

No GPU or model is needed for development or tests: the `echo` model fakes answers, and
`tests/fakes/` stands in for the llama.cpp engine, Hugging Face, Brave and DuckDuckGo, and Tailscale.

```bash
pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
python -m playwright install chromium        # once, for the browser tests
python llm_server.py serve --model echo --config ./dev/config.json    # open http://127.0.0.1:8000
python -m pytest                              # all tests (~2.5 min)
python -m pytest -m "not browser and not slow"   # quicker
python windows/build.py                       # build dist/install.ps1 (not in Git)
python linux/build.py                         # build dist/install.sh (not in Git)
python tools/check_ps.py                      # PowerShell 5.1 checks (ASCII, brackets)
shellcheck linux/*.sh                         # Linux script checks (if installed)
```

To run against a real llama.cpp build:
`python llm_server.py serve --llama-server path/to/llama-server.exe --model path/to/model.gguf [--mmproj vision.gguf] [--embed-model embed.gguf] --config ./dev/config.json`
(add `--device cpu` for a CPU-only build or machine).

Models always run on the llama.cpp engine: `--model x.gguf` needs `--llama-server` (only `--model echo` works without it).

### Check tool calling

See [the bilingual benchmark](tools/TOOL_BENCHMARK.md) for scripted replay and live model scoring.

### Compare answer quality

On an isolated local server with a real instruction model loaded, run
`python tools/quality.py --port 8000 --output quality.json`. The tool sends 160 short
English and Vietnamese tasks twice, once without a profile and once with Balanced.
It fixes temperature at zero for both passes to isolate prompt changes. Use
`--profile precise` to compare another profile. The requests count toward usage.
The JSON file includes missed answers. The benchmark never uploads documents or
searches your own knowledge base.

The command fails on request errors, missing expected retrieval hits or a lower total
exact-match score than the unprofiled run. Examine each category as well. A correct
answer with extra explanation can miss an exact match. The benchmark does not certify
open-ended quality or measure the profile's usual sampling temperature.

### Check answers against documents

Run the same benchmark script with each build. The default uses a disposable
keyword index and replays 250 searches through the document tool. Supply
`--port 8000` on both runs to also test a local instruction model. Use an
isolated instance without sign-in. The 270 requests count toward usage.

```sh
python tools/benchmark_grounding.py --reference --output before.json
python tools/benchmark_grounding.py --baseline before.json --output after.json
```

Use the current script on both checkouts for comparable scores. Version 2
reports the original value score in `legacy` and a stricter score in `correct`.
It rejects copied override instructions, unsupported citation numbers and values
that appear only in brackets. The separate `supported` count requires a matching
citation next to each expected value. These are narrow automated checks.

The replay checks competing sources, missing answers, conflicting values,
identifiers, follow-ups, source numbers, long passages, Vietnamese queries and
untrusted content. Model scoring uses fixed tool calls so even a model that skips
a search can be evaluated on the same evidence. Twenty separate prompts test
whether the model itself requests a search. Check the JSON for wrong answers,
unknown source numbers and missed calls. The synthetic ports and document names
exercise specific failure modes. Test representative files before relying on a model.

### Check long-chat recall

Use an isolated local server without sign-in, a real instruction model with 4,096
context tokens and Playwright Chromium. Run the same script against each build,
keeping the model and settings fixed.

```sh
python tools/benchmark_memory.py --port 8000 --reference --output before.json
python tools/benchmark_memory.py --port 8000 --baseline before.json --output after.json
```

The script intercepts chat saves. Four summaries and 24 answers count toward usage.
English and Vietnamese chats put labeled facts before long logs, then correct two
values per chat. The check requires four successful summary responses, all expected
values in memory and prompts, no superseded values in the corresponding prompts,
and at least one correct answer with no decline from baseline. Inspect the JSON for
individual answers. This measures early fact recall under pressure. It does not
score unrestricted conversation or the accuracy of every statement in a summary.

## Options

Each flag can also be set with an environment variable (`LLM_` plus the name in capitals). The installer passes them from `config.json` through `app/supervise.py`.

| Flag | Default | Meaning |
|---|---|---|
| `--model` | `echo` | .gguf path (or `echo` for testing) |
| `--llama-server` | | Path to `llama-server(.exe)`; this is the engine the installer uses |
| `--mmproj` | | Vision file for image input |
| `--draft-model` | | Small .gguf of the same family that guesses ahead (faster replies); `--no-draft` keeps it set up but unused |
| `--embed-model` | | Embedding .gguf for `/v1/embeddings` and the knowledge base |
| `--no-read-scans` | on | Turns off reading scanned pages of the knowledge base with the chat model; config.json `"read_scans"` |
| `--ctx` | 16384 | Context size, shared by all parallel replies |
| `--parallel` | 2 | Replies generated at once (1, 2, 3, 4, 6 or 8) |
| `--batch-size`, `--ubatch-size` | Engine defaults | Optional llama.cpp prompt batch and physical microbatch sizes in tokens. Set both together, with 1 ≤ microbatch ≤ batch ≤ context. For example, try 512 and 128 on a memory-constrained GPU. |
| `--gpu-layers` | -1 | Layers on the GPU (-1 = all) |
| `--gpus` | all together | One engine on each of these GPUs, such as `0,1` ([a second GPU](#a-second-gpu-or-a-second-server)) |
| `--device` | gpu | `cpu`: no GPU, the engine runs on the processor (`-ngl 0`); config.json `"device"` |
| `--threads` | 0 | CPU threads for the engine (0 = automatic, respects Linux CPU limits), config.json `"threads"` |
| `--kv-cache` | q8_0 | How the chat engine stores the conversation's memory (KV cache): `q8_0` takes about half the memory of `f16` for practically the same answers, `q4_0` less still; config.json `"kv_cache"` |
| `--host` / `--port` | 127.0.0.1 / 8000 | Where to listen |
| `--mcp-worker-port` | 8002 | Private Office worker on 127.0.0.1. Use 0 for an available port. |
| `--config` | | Settings file. `accounts.db` is stored next to it |
| `--kb-dir`, `--models-dir`, `--log-dir`, `--stats-db` | | Data folders |
| `--api-key` | none | Legacy shared key (prefer per-app keys) |
| `--max-queue` | 96 | Waiting places shared across callers (0 allows only immediate starts) |
| `--auto-ctx` | off | Cap context at startup using free GPU memory and retry smaller sizes on allocation failures. |
| `--adaptive-draft` | off | Tune the draft token count through idle engine reloads. |
| `--adaptive-gpu` | off | Adjust the admission limit in response to GPU memory pressure. |
| `--shutdown-grace` | 12 | Seconds to drain accepted requests (1–15). |
| `--prompt-cache-mb` | automatic | Chat prompt cache RAM budget in MB. Set 0 to disable reuse. |
| `--embed-batch-ms` | 4 | Window to combine small embedding requests (0 disables batching). |
| `--first-token-timeout` | GPU 180, CPU 600 | Seconds to first model output per inference round |
| `--idle-timeout` | GPU 60, CPU 120 | Seconds between model outputs |
| `--max-tokens` | 1024 | Default reply length limit (the installer sets 4096) |
| `--no-cors` | | Don't allow browser apps on other sites |

The CLI has other modes: `set-password --config config.json [--user NAME] [--remove]`, `chat --model ...`
(chats in the terminal), `measure --config config.json [--save]` ([several people](#replies-at-once)), `backup --config ... --backup-dir ...`, `restore` ([Backups](#backups)), and three the installers use:
`hardware` (GPU or CPU, memory, cores as JSON), `recommend --vram-mb N` / `recommend --device cpu
[--ram-mb N --cores N]` (model, context and replies at once) and `engine-pick` (which llama.cpp
files to download for `--os linux|windows`, `--device`, `--driver-major`, from `--releases <json>`
or `--tag bNNNN`).

## Use from code

Use the OpenAI Python SDK for streaming chat. The final usage chunk has an empty
`choices` list, so check it before reading a text delta.

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="your-key-or-anything")
for chunk in client.chat.completions.create(
        model="local", stream=True,
        messages=[{"role": "user", "content": "Hello!"}]):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="")
```

To skip the final usage chunk, pass `stream_options={"include_usage": False}`.
The server still counts tokens toward usage and limits.

## Security

- The server listens only on the PC by default, and requests from the PC itself are the admin.
- Other devices need a password session or an API key. Until one exists, only the PC can use the server.
- For access away from home, use **Enable phone access**, which goes through Tailscale with HTTPS. Never forward a router port to the server.
- **Allow home network access** isn't encrypted. In a network that others use too, take **Enable phone access** instead.
- Passwords need at least 12 characters and are stored as PBKDF2 hashes; API keys are stored as SHA-256 hashes.
- To add a code from an authenticator app after your password, open **Settings**, select your name and choose **Second sign-in step**. Save all eight recovery codes somewhere safe away from your phone before closing setup. They appear only once.
- Lost your phone? Enter a recovery code in place of the app code. Each works once. You can also ask an admin to turn off the second step in **Users** or set the password again on the PC.
- **Settings > Users > Activity** lists what admins changed, when and from which address, for a year. It holds no passwords or keys.
- After 10 wrong passwords, sign-in from that address is locked for 15 minutes. The count is kept in `accounts.db`, so restarting doesn't reset it.
- On a public server, an account whose older password is shorter than 12 characters can still sign in, but has to choose a new password before anything else. On a PC those passwords keep working.
- On a server, the server listens only on 127.0.0.1 and Caddy is the only way in. Requests through Caddy arrive on their own port and never get the machine's no-login admin access, whatever headers they carry.

## How it works

See `CLAUDE.md` for the architecture: the request path, the engine lifecycle, the watchdogs, and the main design decisions.

## API for other apps

| Kind | Address | Notes |
|---|---|---|
| OpenAI-compatible | `http://<pc>:8000/v1` | `/chat/completions` (streaming, images, `tools`, `web_search`, `server_tools`), [`/responses`](#openai-responses), `/models`, `/models/{id}`, `/embeddings` |
| Ollama-compatible | `http://<pc>:8000` | `/api/chat` (with `tools`), `/api/generate` (both with `format` for JSON), `/api/tags`, `/api/show`, `/api/ps`, `/api/embed`, `/api/embeddings`, `/api/version` |

- For structured output on Ollama `/api/chat` and `/api/generate`, set `"format": "json"` or pass a JSON Schema object as `format`. The engine applies the constraint to the answer.
- With the OpenAI SDK, use `client.models.list()` to find a model ID and `client.models.retrieve(id)` to look it up. Scoped keys need `models:read` for both calls.
- OpenAI embeddings default to float arrays over HTTP. Set `"encoding_format": "base64"` for compact float32 vectors. The OpenAI Python SDK handles decoding automatically when you leave the format unset.
- On HTTP errors, read `error.message` for OpenAI or the `error` string for Ollama. The [API reference](TECHNICAL.md#7-http-api-reference) covers status codes and streaming errors.
- Save the response's `X-Request-ID` for troubleshooting. If a 429 or 503 response includes `Retry-After`, wait that many seconds before trying again. Stop automatic retries on `X-Should-Retry: false`. After partial output or a lost connection, check whether tools already ran before resubmitting.
- Apps on the PC itself need no key (browser apps from other websites do, see below).
- Apps on other devices need a key, sent as `Authorization: Bearer <key>` or `X-API-Key`. Create a key for each app in the chat page under **Settings > Apps and devices**, which also shows ready-to-copy settings and examples. Keys are stored only as hashes and can be revoked. A key can't be used to create other keys.
- The chat page normally uses your sign-in or local access. If you previously set a key for the page,
  choose your name in **Settings → Account → Advanced** to replace or clear it. This key is stored
  in the browser, so avoid using it on shared devices. Scoped app keys cannot sign in to web chat.
  Clearing the browser key reloads the page and leaves the original app key valid.
- Until a password or key exists, only the PC itself can use the server.
- Browser apps on other sites can call the API with a key (CORS is on and cookies are never sent). Turn this off with `--no-cors`. This holds on the PC too: a web page or app from another site never gets the PC's no-login admin access, so it needs a key.
- **Embeddings** are served by a second, small llama-server running `bekko-embedding-v1-a25m` (Q8, about 140 MB, 384 numbers per text) from `models/embeddings/`. It knows Vietnamese, English and other languages and needs no prefixes. Vectors from two different models can't be compared: after a change of model, an app must make its stored ones again. `--embed-url` (Windows: `-EmbedUrl`) picks another model, and updates keep it.
- **Home network.** On the server PC, open the local chat as admin and choose **Settings → Apps and devices → Addresses → Allow home network access**. Set an admin password under **Settings → Account → Change password** first. The switch changes the chat and API listener immediately and saves the setting for installed servers. Open the displayed Home network address on another device. Switching off disconnects LAN clients. Only enable this on trusted networks because all IPv4 interfaces listen and HTTP sends passwords and chats unencrypted.
  The switch leaves firewall rules alone. On Windows, **Start menu → LLM Server → Allow home network access** also adds a private-network firewall rule. **Turn off home network access** removes that rule. The web switch is unavailable on HTTPS server installs and custom listening addresses.

### OpenAI Responses

Use a key with `generation:create` and an OpenAI SDK that supports Responses.
The server keeps no response history by default. To retrieve a reply later,
set `store=True` and use `client.responses.retrieve(result.id)` with the same
credential. Remove it with `client.responses.delete(result.id)`. Saved replies
expire from memory within 30 minutes and can disappear sooner under load or
on restart.

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="local")
result = client.responses.create(
    model="local", instructions="Answer in one sentence.",
    input="What is a context window?", max_output_tokens=128, store=False,
)
print(result.output_text)
if result.status == "incomplete":
    print(result.incomplete_details.reason)
```

To send only the new message on a follow-up, save the first turn explicitly.
Each turn has its own storage setting. Reused history counts toward token usage.

```python
first = client.responses.create(model="local", input="Explain caching.", store=True)
if first.store:
    follow_up = client.responses.create(
        model="local", previous_response_id=first.id, input="Give me an example."
    )
    print(follow_up.output_text)
    for item in client.responses.input_items.list(first.id, order="asc"):
        print(item.id, item.type)
    client.responses.delete(first.id)
```

The [saved Responses guide](TECHNICAL.md#saved-responses) covers retention
and pagination. A saved follow-up contains its own copy of the history.
Delete each saved turn to remove all copies.

Pass `stream=True` to read `response.output_text.delta` events. For client
functions, validate and execute each requested call in your app, then send the
original messages, returned output and matching function results in `input`.
The [Responses API guide](TECHNICAL.md#stateless-responses) covers structured
output, streaming, function calls and limitations.

## Sending bursts from one application

The server queues bursts automatically. No client changes are needed for a
burst that fits the available waiting places, memory and request deadlines.
By default, one caller can queue 49 requests when no one else is waiting.
An explicit `max_queue` in an installed server's `config.json` stays in effect
after an update. Check `max_queue` at `/health` to see the effective limit.
Longer queues do not increase model throughput.

### Optional client limit for larger bursts

Share a single `PacedClient` from the source checkout across the asyncio workers
that send to one server. It keeps at most eight HTTP calls in flight, including
open streams. Up to 64 more calls can wait locally within 64 MiB of encoded
request bodies. Tune these limits for the workload. For multiple processes,
divide the concurrency budget between them or send through a single producer.

```python
import asyncio
import httpx
from tools.paced_client import PacedClient

async def main():
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000") as http:
        sender = PacedClient(http, limit=8)
        async def ask(prompt):
            body = {"messages": [{"role": "user", "content": prompt}]}
            async with sender.stream(body, timeout=60) as response:
                await response.aread()
                return response.raise_for_status().json()
        return await asyncio.gather(*(ask(f"Explain {n} squared") for n in range(12)))

asyncio.run(main())
```

The timeout includes local waiting and reading the response. For streaming
set `stream` in the JSON and consume the events inside the block. Cancel the
task to release its place. `LocalQueueFull` means nothing was sent. A timeout
after dispatch may leave the result unknown. Check before repeating a write.

The sender passes the remaining budget in `X-Request-Timeout-Ms`. A synchronous
request that runs out of queue time gets `queue_timeout`. If a stream has
already started, check for an error event even when the HTTP status is 200.
For work that can finish later, submit to `POST /app/v1/runs` with a persistent
`Idempotency-Key`. Save the returned `run_id` and reconnect to
`GET /app/v1/runs/{run_id}/events` with the last received `Last-Event-ID`.
Check for `run.completed` before counting an answer. HTTP 202 confirms admission.

## Web Chat and background work

Web Chat uses the application API under `/app/v1`. Existing OpenAI, Ollama and MCP
clients keep their current URLs. Ordinary replies stop when the client disconnects.
Ollama continues to accept local model aliases. A name beginning with `remote/`
returns 404 on the Ollama generation routes. Use the OpenAI endpoint to request a
configured peer explicitly.

For saved chats, the server selects relevant notes from the committed revision,
reserves space for the reply and keeps recent turns together. If history grows
too large, it includes short excerpts from earlier messages. This step leaves
the saved conversation unchanged. The browser can still request and save a
model-written summary. An oversized latest turn returns HTTP 413 so you can
shorten the message or remove attachments.

For a long report, enable **Keep working when I leave this chat** in **Settings > Answers**.
Once the server accepts the run, you can close the tab. The server saves the
reply directly into the chat, even if no browser reconnects. Reopen it on any
signed-in device to see progress or the saved answer. Stop cancels the run.
A tool that already saved a file
may have finished, so check your files before starting over. Use plan approval and
pause as usual. Continue uses a foreground connection.

The server keeps temporary recovery inputs, generated text and tool results in
`runs.db` alongside the usage database. Completed runs can be replayed for up to
24 hours and older runs can expire sooner as more work starts. A gateway restart
interrupts active runs. Reopen the chat to inspect the last recorded progress and
use an available plan checkpoint to recover. The server never automatically retries
an interrupted write.

Apps following a background run can reconnect to `GET /app/v1/runs/{id}/events`
with the last received event ID. Browsers using `EventSource` send it automatically.
Close the connection on `[DONE]`. [Replay details](TECHNICAL.md#application-protocol)
cover manual clients and the `after` query parameter.

Each tab saves against the conversation revision it opened. If another tab has
updated the chat, copy any unsaved text before reloading to pick up the latest version.

## Choosing app permissions

Under **Settings → Apps and devices → App permissions**, select only the features the
app needs. New keys created on the page start with model listing, chat generation and
embeddings. Enable Web search for research. For Office MCP, select `mcp:invoke`,
`tools:office`, `files:read` and `files:write`. Enable `tools:web` for its web operations.
For [document search over MCP](OFFICE_MCP.md#search-the-knowledge-base), select `mcp:invoke` and
`knowledge:search`.
For server tools in a chat completion, grant `tools:server` and both file scopes.
Account permissions and limits still apply. Existing keys retain legacy access.

Open **Key limits and expiration** before creating a key to set daily tokens,
requests per minute, simultaneous requests or an expiration in your local time.
Leave any field blank to skip that restriction. The key list shows the limits,
last recorded use and today's requests and tokens. A replacement key starts
with its own counts, even if it has the same name. A member and their keys
still share the member's daily allowance.
Requests reserve prompt and output credit before entering the queue. Near the
daily limit, the server can shorten a reply or refuse a request with HTTP 429.
To narrow an existing key, create a scoped replacement, switch the client and revoke
the old key. See [API and execution details](TECHNICAL.md#application-protocol).

## A second GPU or a second server

**Two GPUs in one computer.** By default llama.cpp spreads one model over all GPUs, which fits a bigger model but doesn't
answer more people at once. If the model fits on each GPU by itself, let each have an engine of its own: add
`"gpus": "0,1"` to `config.json` (the numbers that `nvidia-smi` shows) and restart the server. The first GPU gets the
requests, and the second one takes those that would have to wait. **Replies at once** counts for each GPU, and the second
engine follows the model and the settings of the first. If one of them stops, the other goes on.

**A second server.** A single gateway can also send text to one additional OpenAI-compatible streaming
server. Leave these environment variables unset for local-only operation. Configure
them on the gateway before startup if you trust the peer with the submitted text.

| Environment variable | Value |
|---|---|
| `LLM_INFERENCE_URL` | HTTPS origin such as `https://gpu.example.org` without `/v1`. Plain HTTP is accepted only on 127.0.0.1 or ::1. |
| `LLM_INFERENCE_MODEL` | Model identifier expected by that server |
| `LLM_INFERENCE_KEY` | Bearer token for that server. Use a dedicated generation key. |
| `LLM_INFERENCE_OVERFLOW` | How many requests at once that server takes when there is no room here, such as `2`. Off by default. |

With `LLM_INFERENCE_OVERFLOW` the second server should run the same model. It then gets whole chats, including text
from attached files, the knowledge base and tools, but no pictures, and nothing from a scoped app key without
`inference:remote`. If it can't be reached or refuses, the request is answered here. Without the setting nothing goes
there by itself:

Request `remote/<identifier>` explicitly on `/v1/chat/completions`. A scoped client key
also needs `inference:remote`. The complete submitted text, including system instructions,
goes to the peer. The peer has its own one-slot queue. Images, tool workflows and
planning are unavailable on that route. Web Chat and Ollama continue using the local
engine.

## Watchdog and start before login

- **Watchdog, inside the server:** the server notices at once when the llama.cpp engine exits and restarts it. Chats sent meanwhile wait for it. Every 10 seconds it also checks whether the engine still answers, and restarts one that hasn't for about a minute or whose model failed to load (for example because the GPU driver wasn't ready yet just after boot). If the model hangs, so that no chat gets any text, it is restarted after 3 minutes (10 on a CPU, where a long prompt can take that long). The embedding engine is restarted if it exits.
- **Watchdog, around the server:** `app/supervise.py` starts `llm_server.py` with the settings in `config.json` and restarts it if the process crashes or answers nothing for about three minutes. `run.ps1`, the tray and the boot task all start the server through it, and a lock file allows only one copy.
- **Limits:** both watchdogs restart at most 5 times in 10 minutes, waiting 5 s, 15 s, 30 s, 1 min, then 2 min. After that they give up and the tray shows a warning, so a broken setup doesn't restart forever. A deliberate change, like switching model or applying settings, starts the count fresh.
- **Logs and notifications:** restarts are logged in `logs/watchdog.log`, and the outer watchdog keeps its current state in `logs/watchdog-state.json`. `/health` reports engine restarts under `watchdog`, and the tray shows a notification for each restart. What the engine said before a restart is in `logs/llama-server.log.1` (`.2` and `.3` are older).
- **Start before login:** use the tray menu checkmark, or Start menu > LLM Server > *Start before login - on/off*. This registers a scheduled task, "LLM Server (start before login)", that runs the watchdog at boot, 30 seconds after Windows starts. It runs as your Windows account without storing your password (S4U), and Windows asks for admin approval once. When you log in later, the tray icon connects to the server that's already running and can stop and restart it as usual.

## Replies at once

A web search or Office operation can run while another chat uses the model.
The Usage API exposes active workflows, occupied inference slots and workflows
waiting between rounds. Engine changes still require all workflows to finish.

When requests compete, the scheduler rotates among users and gives interactive
replies the largest share. Tool continuations, background runs and summaries
each get turns. Requests waiting at least 30 seconds move ahead in arrival order.
Long prompts can wait even with a free slot when their estimated prompt, images
and a reply of the usual length would exceed the shared context. If replies then get longer and the context runs out,
the newest one pauses until another has ended, and goes on by itself. The scheduler may let one small request use spare
context while a larger one waits. The larger request then keeps priority. Estimates
can differ from the engine’s actual token count.

By default, **2 replies are generated at once** with a **16K** shared context. That's the recommended setting for an 8 GB GPU like the RTX 3070. Up to 96 requests can wait across callers. One caller can occupy up to 49 waiting places when the queue starts empty. Other callers and the memory limit can reduce that number. In the chat page, the admin can set **Settings > Performance > Replies at once** to 1, 2, 3, 4, 6 or 8, and change the **Context size**. The command-line equivalents are `--parallel` and `--ctx`, stored in `config.json` as `parallel` and `ctx`.

- With more than one, llama-server runs that many slots with a **unified KV cache** (`-np N --kv-unified`). The context becomes one shared pool: a single conversation can still use all of it, but several long conversations at the same time can run out.
- Everybody gets a turn: each account in the page and each app key counts on its own. An app that sends many
  requests takes turns with everybody else, and can't fill the queue. A refused app is told in `Retry-After` when to come back, and the chat page tries again by itself.
- An app that streams hears from the server every ten seconds while it waits, so it doesn't give up on a long queue. An
  app that doesn't stream hears nothing until its answer is complete, so allow for the wait in its timeout.
- With two or more replies at once, background work leaves one of them free for chats.
- Concurrent replies can stream more slowly. A free slot still needs enough context for the next request.
- Raising the context uses more GPU memory. If the model fails to load afterwards, pick a lower value.
- The context is kept at 8 bits (`--kv-cache q8_0`, the default), which takes about half the memory of
  the older 16-bit setting, so the same GPU holds about twice the context. With an engine that can't do
  this, the server starts it with 16 bits instead. To go back to 16 bits, set `"kv_cache": "f16"` in
  `config.json` and restart the server.
- Applying the change restarts the engine, which takes about 30 seconds.
- A long document no longer stops the other replies for seconds: with two or more replies at once the engine reads it in
  small steps and writes the others in between.

How many replies at once are best depends on the GPU and the model. To find out, run `measure.ps1` in the install folder
(Linux: `measure.sh`). It tries 1 to 8 replies at once and several reading steps with your model and shows the best
settings. The server stops for a few minutes meanwhile. With `-Save` (Linux: `--save`) it also uses them:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\LLMServer\measure.ps1" -Save
```

## Tuning throughput

Set `prompt_cache_mb` and `embed_batch_ms` in the installed server's `config.json` and restart.
For direct launches, use the flags above or `LLM_PROMPT_CACHE_MB` and `LLM_EMBED_BATCH_MS`.

- Chat requests ask llama.cpp to reuse matching prompt prefixes. Keep common instructions at the
  beginning. The default cache budget uses one eighth of system RAM on CPU (256–2048 MB) or
  one quarter on GPU (512–8192 MB). Reduce it if memory is tight. This controls system RAM,
  separate from the GPU context size. The embedding engine has its own cache budget of zero.
- Concurrent OpenAI and Ollama embedding requests share a short batching window. Set it to 0
  for latency-sensitive single requests. The window accepts 0–1000 ms. Waiting behind other
  work can add time beyond this window.
- An app can send up to 2,048 texts in one embedding request. The server works through a big
  request in pieces of up to 16 texts or 8 KB, so other apps and knowledge searches get their
  turn in between.

To compare settings, use a **local test instance** with the same model and input sizes for each
run. These calls count toward usage. Repeat the runs after the model has warmed up.

```sh
python tools/benchmark.py embeddings --clients 8 --requests 80
python tools/benchmark.py chat --clients 4 --requests 20
python tools/benchmark.py chat --workload count --clients 4 --requests 16 --warmup 4
```

Use `--port` for a server on a port other than 8000. The tool reports successful requests per
second, errors, median and 95th percentile latency, and time to first chat content.
For chat it also reports aggregate completion tokens per second when every successful
request returns usage. The default summary workload uses a long shared prefix. The
count workload uses short numbered prompts, temperature zero and a 24-token maximum.
Keep the workload and prompt cache state consistent when comparing runs.

## Server performance and shutdown

Open **Settings → Usage** as the admin to see live queue depth, response timings, speed, engine
restarts, failures, timeouts and cancellations. The panel refreshes every five seconds while open.
Counters reset on restart. Percentiles use the latest 512 samples for each measurement.

If a run cannot finish saving, the gateway retries the database write without
running tools again. Check `storage` in `/api/monitor` for pending writes.
New requests can temporarily return 503 while storage recovers. Daily quotas
survive a hard stop. A request whose final usage was lost counts at its last
reserved limit for that day, which can be higher than actual usage.

Knowledge uploads accept up to 30 MiB per file. When replacing a document,
the original remains searchable until indexing succeeds. If the new copy
fails, check the error and upload a corrected file with the same name.
Time to first token measures from admission through the queue to first text, including
reasoning. First output excludes queue time. First visible answer includes the queue
and excludes reasoning inside `<think>` blocks. Tool wait covers the time between
releasing a slot and asking for another round. Prefix cache shows both the number of measured
prompts with reuse and the proportion of tokens reused. Requests without cache measurements
are excluded from both figures. GPU readings appear when the driver reports them.

A local Prometheus scraper can read `http://127.0.0.1:8000/metrics`. The JSON equivalent is
`/app/v1/monitor` (also available at `/api/monitor`). Both require the server's local admin access or an admin session. Member accounts
and app keys cannot read them. Neither endpoint includes prompts, user names or chat text.

For a single NVIDIA GPU, you can set `"adaptive_gpu": true` in `config.json` and restart.
The server samples GPU 0 every five seconds. Two readings at or above 95% VRAM use reduce the
limit by one. Three at or below 85% raise it by one. The limit stays between one and the configured
parallelism. Three missing readings restore the configured limit. Active replies keep running.
This limits new work but does not shrink the engine's allocated memory. On multi-GPU systems
leave this off if GPU 0 does not represent the workload.

Two optional controls in **Settings > Performance** apply to the llama.cpp chat engine. Both default to off.
The installed server also reads `auto_ctx` and `adaptive_draft` as booleans from `config.json`.
Direct launches can use `LLM_AUTO_CTX` and `LLM_ADAPTIVE_DRAFT`.

- **Fit context to GPU memory** treats the chosen context as a maximum. At startup
  the server applies its single-GPU presets to free memory on GPU 0. Without a reading,
  it tries the requested context. If allocation fails it can halve the context twice,
  down to 4096 tokens. It never increases the requested size or resizes a live engine.
  Check `ctx` and `requested_ctx` in `/health`. Leave this off for fixed context requirements
  and multi-GPU deployments.
- **Tune draft after idle periods** adjusts an already configured draft model using
  recent acceptance. The server can reduce the number of guesses, pause drafting or
  probe again. Changes require a reload after at least one idle minute and are spaced
  at least 15 minutes apart. New requests can receive HTTP 503 during a reload.
  The current depth and recent acceptance are visible under **Usage**. Compare actual speed
  on your workload before leaving this on.

Normal shutdown allows active and queued requests to finish for up to 12 seconds. Set
`shutdown_grace` in the installed configuration to change the window. Direct launches can set
`LLM_SHUTDOWN_GRACE` and `LLM_ADAPTIVE_GPU`. At the deadline, queued chats get HTTP 503 and
active streams get a shutdown error when the connection is writable. Forced termination can still
interrupt work.

### Performance regression checks

The regular pytest run compares concurrent chat throughput to a serial run on the same machine,
checks tail latency and counts embedding engine calls. These tests use a fake engine. For your own
hardware, measure a baseline with the same model and workload, then supply thresholds to the benchmark.
For example, `python tools/benchmark.py embeddings --clients 8 --requests 80 --min-rps 10 --max-p95-ms 1500`
exits with a nonzero status on failed requests or a missed target. Adjust both targets to your baseline.

For a repeatable comparison, run both commands on the same hardware and model, with the same
configuration and no other traffic. Change only the setting you want to evaluate between runs.

```bash
python tools/benchmark.py chat --workload summary-greedy --clients 2 --requests 30 --warmup 4 > baseline.json
python tools/benchmark.py chat --workload summary-greedy --clients 2 --requests 30 --warmup 4 --baseline baseline.json --max-regression-pct 15
```

The second command fails if throughput falls or P95 latency or time to first content rises
beyond the tolerance. Use `--max-ttft-ms` for an absolute chat limit. Client times include
transport and API processing. Keep the mode, clients, requests and warmup count identical.

The default `summary` uses normal chat sampling. Use `summary-greedy` to set temperature
to zero or `memory` to send the same prompt with the app's `X-Purpose: summary` header.
Both use separate warm-up prompts. Compare completion token totals, alternate which build
runs first and repeat in pairs to reduce bias from cached prompts and variable reply lengths.

## Users and limits

- **Admin:** the PC itself is always the admin, with no sign-in. Elsewhere, sign in as `admin`. An existing password becomes the admin's password. **Set password** in the Start menu changes it.
- **Members:** the admin adds them in the chat page under **Settings > Users**. Each member gets a username and password, and can change their password under Settings, at their name. Deleting a member also deletes their chats and files.
- **Limits** are set per member: messages per day, tokens per day, space for saved chats (500 MB unless you change it), and which features they can use (Web search, Docs and which collections, Tools and which ones, uploading files and images, Thinking). Daily message and token allowances reset at midnight. Saved chats continue to count toward storage until deleted. Memory summaries don't count as messages, and neither does an app sending back its tools' results (the tokens still count); a member gets at most 8 of these per message sent that day, so they can't be used to get past the message limit. The admin has no limits.
- **Roles** set these limits once for several members. Under **Settings > Users > Roles**, make a role such as "Sales", choose what it allows, then pick it for people in **Users**.
  - A change to a role counts for everyone who has it, from their next message. They don't sign in again. A reply that is being written ends as it began.
  - A member has one role, or limits of their own. App keys of a member follow the role too.
  - Nobody gains access when they leave a role or when you delete it: they can still do the same, with limits of their own that you can then change.
  - **Start from** offers two ready-made roles. **Staff** has everything a new member has, with 300 messages and 1,000,000 tokens a day. **Guest** can only chat, with 20 messages and 50,000 tokens a day. Change them as you like before you save.
  - **Collections this role manages:** people in the role can add, delete and re-index documents in the collections you pick. They find them under **Settings > Knowledge base**. New collections, and who may search them, stay with admins.
  - **Members this role manages:** people in the role can look after the members of the roles you pick, under **Settings > Users**. They add people to these roles, move them between them, give them new passwords, turn off a lost second sign-in step, and disable or enable them, also after you disabled someone. They can't delete accounts, change a role, or reach admins, other managers and anyone outside those roles. Someone who gets a password this way chooses a new one when they sign in. Until then the manager could sign in as them, so give this role only to people you trust with those accounts.
  - What a role manages ends as soon as someone leaves it. **Activity** shows what they changed. Everything else on the server is for admins, and an admin has no role.
- **Private chats:** each person's chats are stored on the server under their account (`accounts.db` next to `config.json`). They follow that person to every device and nobody else can see them. Chats that were saved in a browser before accounts existed move into the first account that signs in there.
- **Admin only:** models, downloads, the knowledge base (members can search the collections that are shared, or the ones you pick for them or their role), app keys, users, roles (apart from what a role manages, above), search settings, and phone and home-network setup. Disabling a member, or changing their password, signs them out everywhere.
- **App keys** belong to a user. When an app uses a key, it gets that user's limits and is counted in their usage stats. The Usage panel shows a **By user** table to the admin. Members see only their own usage.
- A workflow releases its model slot during a tool call and competes for another turn when the result is ready. See [Replies at once](#replies-at-once) for scheduling and queue limits.
- If long prompts need more time, set `first_token_timeout` in `config.json` and restart the server.
  Set `idle_timeout` for long pauses between tokens. Both accept positive seconds, including fractions.
  Direct launches can use `LLM_FIRST_TOKEN_TIMEOUT` and `LLM_IDLE_TIMEOUT`. Queue time is excluded.
  A stalled request returns HTTP 504 or an error event if the reply is already streaming.
- **API:**
  - `GET /api/me`, `POST /api/me/password`
  - `GET/PUT/DELETE /api/chats/{id}`, `GET /api/chats?q=`
  - `POST /api/me/second-step/new`, `POST/DELETE /api/me/second-step`
  - admin only, and in part for members whose role manages others: `GET/POST /api/users`, `PATCH /api/users/{id}`
  - admin only: `DELETE /api/users/{id}`, `GET /api/users/log`, `GET/POST /api/roles`, `PATCH/DELETE /api/roles/{id}`

## Knowledge base

The server owner keeps a knowledge base in the chat page under **Settings > Knowledge base**. The owner is anyone on the PC itself, or signed in with the password. A role can let members look after the documents of a collection too (see [Users and limits](#users-and-limits)).

- Create **collections** (for example "Work" or "Manuals") and drop files into them: PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), text, Markdown, CSV or code, up to 30 MiB each. Files and their index are stored on the server in `knowledge/`.
- **Who can search it:** only admins at first. Turn on **Members may search it** to share a collection with all members who may use documents, or pick it for one member or a role under **Settings > Users**. If you delete a collection and make a new one with the same name, pick it for them again. Collections from before this setting stay as they were.
- **Follow a folder:** a collection can keep itself in step with a folder on the server's machine, with the folders below it. The server looks once a minute, adds new and changed files and takes out documents whose file is gone. It only reads the folder. If the folder can't be reached or is suddenly empty, such as a drive that is off, all documents stay. Choose the folder in the page on the machine itself, at `http://127.0.0.1:8000`. From elsewhere, use an SSH tunnel: `ssh -L 8000:127.0.0.1:8000 <server>`. The server needs the right to read the folder. As a Linux service it can't see `/home`, so use a place like `/srv`.
- **Try a search** in the box above the files. It shows the passages the model would get, without asking the model.
- The list starts with files that need a look: ones that failed, pages that could not be read, and sheets with more than 5,000 rows. Only the first 5,000 rows can be found by a search, but totals use all of them.
- Each file is split into passages of up to 900 characters. A passage keeps its page, the headings above it and, in a table, the column names. Headings are recognized by Word's heading styles, or by how they look and begin ("Điều 5. …", "2.1 …"). Tables in a PDF need drawn lines. Passages are indexed by meaning, using the embedding model, and by keywords, using SQLite's full-text search. Search combines both. Without an embedding model it uses keywords only, and documents are upgraded automatically once one is available.
- **Scans:** a page that is only a picture (a scanned PDF page, a PNG or JPEG) is read by the chat model, if it has a vision file, and then indexed like any other. This happens in the background: a chat goes first, but with one reply at a time it can wait a moment, up to half a minute without a GPU. A page takes from some seconds on a GPU to a few minutes without one. The list shows how many pages are read. A model can misread a character, so passages from scans are marked: check numbers in the original. Without a model that can read pictures, Windows uses its own OCR, and on Linux the pages wait until such a model is loaded. After changing to a better model, **Re-index** reads the scans again. `"read_scans": false` in `config.json` turns this off.
- In a chat, turn on **Docs** and pick the collections to use. The model calls `search_documents` when a question needs your files, and its answer cites them as [1], [2]. The citation links open the file at the right page. After you replace a file, links in older chats open the new version. Docs works alongside automatic web search.
- **Whole documents and totals:** with Docs on, the model can also read one document from start to end ("Summarize contract 128"), and get exact totals, averages, counts and filtered rows from an Excel or CSV file in the knowledge base ("What is the total stock in the price list?"). The server does the arithmetic. A document that is longer than the model's context is read in parts: the model makes notes on each part and answers from them. This takes a while, so after three minutes the answer says how far it came, and you can ask it to go on.
- Include exact identifiers such as `E731` or `v3.1.4` in the question. The server favors literal matches. If the document tool cannot find the requested identifier, try a broader description. Short follow-ups can reuse a single technical subject from the previous user turn or a labeled chat note. This automatic expansion only applies to document searches.
- A long passage may appear as an excerpt. After streaming, the chat marks unknown source numbers as **unverified**. A valid number opens the returned source. Check that the passage supports the claim, especially when two sources disagree.
- **API:** add `"knowledge_base": true` (all collections) or `"knowledge_base": ["Work"]` to a chat request, or call `POST /v1/kb/search {"query", "collections"?, "k"?}` to get matching passages with their file, page, headings and collection. App keys can search but can't upload or delete.
- **MCP apps:** connect to `/mcp` and use [`search_knowledge_base`](OFFICE_MCP.md#search-the-knowledge-base). Each account finds only the collections it may use.
- Management endpoints, for the owner only:
  - `GET /api/kb`
  - `POST /api/kb/collections` (`{"name", "shared"?}`)
  - `PATCH /api/kb/collections/{name}` (`{"shared"?, "folder"?}`; a folder only from the machine itself)
  - `DELETE /api/kb/collections/{name}`
  - `POST /api/kb/upload` (multipart: `collection`, `files`)
  - `DELETE /api/kb/docs/{id}`
  - `POST /api/kb/docs/{id}/reindex`
  - `GET /api/kb/file/{id}`

## Tools

**[Office MCP](OFFICE_MCP.md)** brings tools for files, spreadsheets, charts, documents, web research and professional workflows to
web chat. Attach a workbook with Department and Revenue columns and ask “Rank the top five
departments by total revenue. Create a bar chart, a Word report and a PDF copy.” A tool-capable
model can work through the steps and return downloads in the chat. Ask “How many pages are
in the latest PDF?” to use the result. Admins can manage the tools in Settings → Tools and web search.
Web chat runs 62 operations, grouped under 35 names in Settings, and gives the model only the
fields that a step needs. Try “Filter Sales.xlsx to Revenue over 1000 and rank departments by total Revenue.”

Native MCP clients use `/mcp`, which lists 22 simple tools for the same operations. Each tool does one job
with a few plain fields, such as `where="Units > 20 and City = Hue"`, so that a small model can fill them in.
The older names still work. See [the tools](OFFICE_MCP.md#the-tools) and
[how to list fewer or the older ones](OFFICE_MCP.md#fewer-tools-for-a-small-model).

With one XLSX attached, ask “If B2:B20 increased by 10%, what would the total be?”
or “Nếu B2:B20 tăng 10% thì tổng sẽ là bao nhiêu?” to see a projection in chat.
Follow with “Now export that result as XLSX” or “Giờ xuất kết quả đó ra file Excel”
to save the summary. See [Excel examples and limits](OFFICE_MCP.md#navigate-an-excel-workbook)
for formula checks, formatting several ranges and exporting matching rows.

Keep using `/mcp` on port 8000. Chat and MCP share a supervised [private worker](OFFICE_MCP.md#private-worker)
on loopback port 8002. The local `/health` response includes its status and PID.

For sourced reports, try “Research "solar manufacturing" on the web, save the sources,
create an executive report, export to PDF and zip the results.” Web research uses the
existing web permission and search provider. For local work, attach meeting notes and
ask “Create meeting minutes, extract action items, export to PDF and zip the results.”
See [workflow formats and limitations](OFFICE_MCP.md#research-and-professional-workflows).

The model can call tools: the server's own (they run on the server), and an app's own (the call goes back to the app).

**Web chat** automatically makes all enabled tools available to the model within each user’s permissions. When the model uses one, the reply shows it, for example "🛠 Used calculator: 48213 * 3917". Questions about an attached file are answered from its text. To get a file, ask for one, for example “as a Word document”. These tools come with the server:

- **calculator**: exact arithmetic, percentages, powers, square roots, logarithms and trigonometry. It never runs code: anything that isn't plain math is refused.
- **get_datetime**: the date and time in your time zone (your browser sends it), or in a city's zone ("what time is it in Tokyo?").
- **read_url**: reads a web page or online PDF **at a link you paste** and gives the model its text. It only opens links and sites that someone typed in the chat (a name like `setup.py` counts as a file unless it is written as a link), never a link found only inside a page or an attached file, and never addresses on this PC or the home network. Only for people allowed to use Web search.

**Office tools** also come with the server:

- **make_file**: makes a **Word, Excel or PowerPoint** file from what the model wrote, with a download button under the reply. Ask for "a Word memo", "this table as an Excel file with a total row" or "5 slides on…". Excel cells hold values, never formulas copied from text; the only formulas are the Total row's sums.
- **analyze_table**: totals, averages, counts, group-by (also by month or year), pivots, top N and filtered rows from an **Excel or CSV file you attach**. The server calculates from the selected records. Titles above the table and its total rows are recognized, so nothing is counted twice. Saved formula values may be stale. Recalculate in Excel before analysis. Vietnamese amounts such as `25.000 ₫` count as 25 thousand. If the table doesn't show what a dot means, the reply says how it was read. It never changes the file. While this tool is on, the model sees only the first 50 rows of each sheet you attach (so it answers sooner), and the tool reads the whole file; sheets too big for the model's context can then be attached too.
- **query_database**: totals, groups, top N and rows from the live tables of a [SQL Server](#questions-about-sql-server-tables), once you connect one.
- **convert_units**: length, weight, area, volume, temperature, speed, fuel use, data size and more.
- **convert_currency**: today's exchange rate from a free rates feed (only for people allowed to use Web search). If the feed can't be reached, the model says so instead of guessing a rate.

**To change a workbook or save a new one from your tables**, attach the files and ask. The [Office MCP](OFFICE_MCP.md) tools above filter, group, stack, join and compare tables, check and clean them, edit cells and formulas, and add charts and dashboards. They always save a copy. See [Navigate an Excel workbook](OFFICE_MCP.md#navigate-an-excel-workbook), [Export a query or combine workbooks](OFFICE_MCP.md#export-a-query-or-combine-workbooks) and [Preview and save a batch of Excel changes](OFFICE_MCP.md#preview-and-save-a-batch-of-excel-changes) for examples and limits.

Attachments and made files are kept on the server for 7 days, then deleted (`files_keep_days`), at most 200 MB per person (`files_quota_mb`; the oldest go first). Each person can download only their own files. In the API, send `"keep": "true"` with `/v1/files/extract` to get an `id`, put it in `"file_ids"` in the chat request, and read made files from the `files` list (`GET /api/files/{id}`).

In **Settings → Tools and web search**, admins can browse tools by task or search by name, ID, group or source file.
Tap a tool's name to read its description. Its switch turns it on or off for everyone. Each group shows how many tools are on.
This page also shows tools that failed to load and lets you reload the tools folder.
In **Users**, choose which tools a member or a role may use. Only switched-on tools that someone may use are offered to the model.
Small models (4B, 9B) choose better from a short list.

**Your own tools**: put a Python file in the `tools` folder in the data folder (next to `config.json`: `%LOCALAPPDATA%\LLMServer\tools`, `C:\LLMData\tools` on a server, `/var/lib/llm-server/tools` or `~/.local/share/llm-server/tools` on Linux), then press **Reload** in Manage tools. `README.txt` in that folder shows the format:

```python
NAME = "roll_dice"
DESCRIPTION = "Roll dice. Use it when the user asks for a random dice roll."
PARAMETERS = {"type": "object", "properties": {"sides": {"type": "integer"}}, "required": ["sides"]}

def run(args, ctx):          # ctx.user, ctx.timezone, ctx.now(), ctx.fetch(url)
    import random
    return random.randint(1, int(args["sides"]))
```

Install only trusted plugins. Each file loads and runs in fresh worker processes
with the server account's privileges. Module globals reset between calls. Reload
after editing the file. The server stops a worker on timeout (15 seconds by default,
`TIMEOUT`) and limits the model's result to 6,000 characters by default (`MAX_OUTPUT`).
Stopping a worker cannot undo external changes it already made.

**Apps with their own tools** (agents, n8n, Home Assistant, Open WebUI, the OpenAI SDK): send `tools` the usual OpenAI way. When the model calls one, the answer has `finish_reason: "tool_calls"` and the calls, and the app sends the results back in its next request. Ollama apps can send `tools` to `/api/chat`. Apps can also ask for the server's tools with `"server_tools": true` (or a list of names), and send `"timezone": "Asia/Ho_Chi_Minh"`. Example with the OpenAI Python SDK:

```python
from openai import OpenAI
client = OpenAI(base_url="https://your-server/v1", api_key="<key>")
weather = {"type": "function", "function": {"name": "get_weather", "description": "Weather for a city",
           "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
msgs = [{"role": "user", "content": "Is it raining in Hanoi?"}]
r = client.chat.completions.create(model="local", messages=msgs, tools=[weather])
call = r.choices[0].message.tool_calls[0]           # get_weather {"city": "Hanoi"}
msgs += [r.choices[0].message, {"role": "tool", "tool_call_id": call.id, "content": "31 C, sunny"}]
print(client.chat.completions.create(model="local", messages=msgs, tools=[weather]).choices[0].message.content)
```

With automatic server tools, clear English and Vietnamese requests can narrow the list of built-in functions sent to the model. Routing uses the latest user question and attachment types. It keeps custom plugins, skips mixed client-tool requests, and falls back to the permitted list for unclear intent. It never enables a disabled tool. A long chat keeps the full list and gets a hint instead, so the model doesn't reread the chat. In web chat, search is automatic for accounts with web access. Enable **Docs** to search selected collections.

For read-only spreadsheet analysis, specify the filename, worksheet and measure when there are several choices. The server can ask for one missing choice at a time before calling a tool. Reply with the exact name and keep the originals attached. For example, after selecting a file and sheet, ask “Use the same file and sheet. Sum Gross instead of Net.” A new request that omits a file or sheet without referring back can trigger a new question.

For recognized analysis requests, the server restricts the analyzer to identified names and rejects invented cell ranges. Specify an A1 rectangle including headers when only part of a sheet should be used. Sheet and column detection samples up to 11 rows from at most four selected files of up to 512,000 bytes each (4 MB expanded per workbook). Larger, unreadable or complex tables may lack hints. This is a heuristic, so check the reported scope. Exports, client functions and custom tools retain their own validation rules.

The server checks tool names and arguments before running a tool or returning it to an app. The validator covers JSON objects, required fields, types, enumerations, nested properties, arrays, length and numeric bounds, and additional properties. Plugins and clients must check other constraints themselves. A supplied document collection must match an allowed name exactly. Omitting it searches all allowed collections.

When a built-in calculator, time, unit conversion or read-only spreadsheet tool reports an input error, the model can correct the arguments once within the same three-round budget. The server blocks identical repeated calls. Ambiguous columns require clarification. Timeouts, downloads, edits, web requests and custom plugin failures do not trigger automatic retries.

A named choice must identify a client function in the request. Invalid choices return HTTP 400. With `required`, a plain response or invalid client call produces HTTP 502 (an error event when streaming). With `none`, all tools are disabled for that request.

If an app defines a tool with the same name as a server tool, the app's tool is used. If the model calls a server tool and an app tool in the same step, only the app's call is returned. `tool_choice` works: `"none"`, `"required"` or one named tool (the server then offers only the app's tools).

- **API:** `GET /api/tools` (the tools you may use; the admin sees all of them with their state), admin only: `POST /api/tools/reload`, `PATCH /api/tools/{name}` `{"enabled": false}`.
- `config.json` `"read_url_any_link": true` lets read_url open any public link, not only pasted ones.

## Questions about SQL Server tables

Ask “Total sales by month this year”, “So sánh doanh thu quý 2 và quý 3” or “10 khách hàng có doanh thu cao nhất”, and the answer comes from the live tables of a
Microsoft SQL Server (2012 or newer). “Export the unpaid orders to Excel” makes a file of up to 50,000 rows. It only reads, and only the tables you pick.

1. **Make a login that may only read.** In SQL Server Management Studio, with your own password, database and tables:

   ```sql
   CREATE LOGIN llm_reader WITH PASSWORD = 'a long password';
   GO
   USE [YourDatabase];
   CREATE USER llm_reader FOR LOGIN llm_reader;
   GRANT SELECT ON dbo.Orders TO llm_reader;
   GRANT SELECT ON dbo.Customers TO llm_reader;
   ```

2. **Let the login in.** SQL Server has to allow SQL logins (server properties > Security > *SQL Server and Windows Authentication
   mode*, then restart it) and TCP/IP (SQL Server Configuration Manager), and its firewall the LLM server on port 1433.
3. **Connect.** In **Settings > SQL Server**, enter the address, database, login and password. Press **Connect**,
   select 1 to 40 tables or views and press **Save**. For long lists, filter by name. Checked tables stay selected
   when you filter. If you edit the connection details, press **Connect** again to refresh the list.
4. **Choose who may ask.** The admin can right away. For a member, switch on **SQL Server tables** in **Settings > Users**, or in
   the member's role. A member who has the switch can ask about every table you picked.

**SQL mode:** press **SQL** in the message box, and the chat answers only from these tables: no web search, documents or files, and no answer
from what the model knows. Each reply can then show the SQL query that ran. The button is there for everybody who may ask the tables, and
stays on until you press it again. It doesn't run SQL that you write yourself.

- **Which tables:** up to 40 tables and views, and fewer give better answers from a small model. Pick tables that are linked by a
  foreign key together, and a question can use both, such as orders by the customer's city. For tables without such a link, make a
  view in SQL Server and pick the view.
- **Names help:** a small model finds its way by the names of tables and columns, such as `Customers.Name` or `HoaDon.NgayLap`. For names
  like `T01.C07`, make a view with clear ones. When the values of a status change, open **Self-check** once, and the model knows the new ones.
- **Names stay out of web searches:** a small model may search the web for a customer or an employee before it looks in the tables. So the
  server looks first, and doesn't send a search that names a person or a company from the picked tables. Ask for the web in your message,
  such as "search the web for …", to send it all the same. The server knows such columns by their names, like `Customers.Name`,
  `NhanVien.HoTen` or `FirstName` with `LastName`. It holds back full names of two words or more, but not a first name alone, products or
  cities, and nothing while the database takes longer than 6 seconds to answer. When no name may ever leave, switch web search off in the chat.
- **What keeps it reading:** the model can't write SQL. It fills in a form (table, column, filter), and the server builds one `SELECT`
  from it. A login that may change one of those tables, or do more than read in the database or on the server, is refused, also
  later when somebody gives it more rights. So text inside a table can't make it do more. A question ends after 20 seconds and waits at most 5 for a locked table.
- **The login** is in `sql_server.json` in the data folder, which only the server's account and administrators can read on a server. It
  isn't in backups, logs or the page, so enter it again after you restore a backup on another machine.
- **Without a login**, the server signs in to SQL Server with the Windows account it runs under.
- **Encrypted connection** is on. The server doesn't check SQL Server's certificate, so use this inside your own network or a VPN.

## Faster replies with a draft model

A small model of the same family (Qwen3.5 0.8B for the Qwen3.5 models) guesses the next few words,
and the main model checks all of them in one step. The words it accepts come out together, so
replies stream faster; the text is the same as without a draft. The installer sets one up on GPUs
with 12 GB or more. Elsewhere: in **Models**, download `unsloth/Qwen3.5-0.8B-GGUF` →
`Qwen3.5-0.8B-Q8_0.gguf` and choose **Use as draft** in its **⋯** menu.

**Settings > Performance > Draft model** turns it on or off and says whether it's in use and how many of its
guesses the model kept. It is not used (and Settings says why) when the draft isn't from the main
model's family, when it's more than a quarter of the main model's size, or with a mixture-of-experts
model like Qwen3.5 35B-A3B. If the engine can't start with it, the server starts it without the draft.

Without a GPU it works too, but the installer doesn't add it there: on a 4-core processor it made the
9B model 28% faster on average (code and lists up to twice as fast, plain prose about 5-15% slower) and
the 4B model about as fast as without. Measurements: TECHNICAL.md §26.

## Self-check

**Settings > Self-check** (admin) checks the engine, the model, the draft model, the embedding
engine, free disk space, backups and, on a public server, the HTTPS certificate, and says what to do
about anything that needs a look (for example "The newest backup is 3 days old: press Back up now").
Self-check reads the newest backup and verifies ZIP integrity. It reuses a successful check
while the archive stays unchanged. Keep testing restores separately.
Admins can also call `GET /api/selfcheck`.

Applying engine settings validates context, parallelism and the selected draft together.
The server saves the changes once the replacement engine loads. If loading fails, it
tries the previous settings and shows a warning in Settings and Self-check.

## Voice input and saving a chat

- Press the **microphone** next to Send to dictate. Press it again to finish, then review the text and press Send.
  Typing a correction or pressing Escape stops dictation and keeps the text in the box. Switching chats
  cancels dictation and keeps each chat’s draft separate.
- Voice input needs HTTPS or a connection on this PC and a browser with speech recognition, such as Chrome,
  Edge or Safari. Chrome and Edge use Google’s and Microsoft’s online speech services. Choose your language
  in **Settings → General → Voice**.
- Open a chat’s **⋯** menu to save it as **Markdown** (a .md file) or **PDF** (choose “Save as PDF” in the
  print dialog). Both formats list generated file names and link to cited documents on your server.
  The PDF expands collapsed sections of answers. Reasoning is included only if you choose it for that export.
  With reasoning hidden in Settings, the page leaves it out without asking.

## Backups

**Before upgrading to data format 2**, keep a verified backup of the format 1 data directory.
The first edit converts each saved chat to ordered message rows. Older versions cannot
read those messages. To downgrade, stop the gateway and restore the pre-upgrade backup
in a separate directory. Changes since that backup stay in the format 2 database.

The server makes one backup a day at 03:00, or soon after it starts if it was off then. They go to
`<data folder>\backups`, or to a folder you name with `-BackupDir` (`--backup-dir` on Linux), best on
another drive: a broken disk takes the backups on it along. A PC keeps the newest 7 and a server 14.
`-BackupDir off` turns daily backups off. A daily backup that would leave less than 1 GB free on its drive is
skipped, and Self-check says so. Each backup is one zip file
with `config.json`, `accounts.db` (users and chats), `stats.db`, the index of the knowledge base and your
tools folder (`tools/*.py`). The login for a SQL Server (`sql_server.json`) isn't in it. The documents themselves lie beside the zips in the folder `llm-backup-documents`,
one copy of each for all backups, so copy the whole backup folder when you take backups off the machine. A
document goes when no backup needs it any more. Databases
are copied with SQLite's backup function, so backups taken while people are chatting are
consistent. Models aren't included, since they can be downloaded again.

- Back up now: `POST /api/backups` (admin), or
  `python llm_server.py backup --config <data>\config.json --backup-dir <folder>`. With `--complete`
  (`POST /api/backups?complete=true`) the zip also holds the documents. Use that for a backup you want to move alone.
- List: `GET /api/backups`. Results are logged in `logs\backup.log`.
- Before every update the installer makes one too, also without a backup folder set (then in
  `<data folder>\backups`, keeping 3). `-NoBackup` / `--no-backup` skips it.
- To restore, stop the server and run this in the installation folder. It takes the newest backup, or
  the one named with `--file <zip>`, asks first, and keeps the replaced data in a `before-restore-…` folder. If documents
  are missing beside the zip it stops, unless you add `--skip-missing`:
  - Windows PC: `.\stop.ps1`, then `.\venv\Scripts\python.exe app\llm_server.py restore`, then `.\run.ps1`
  - Windows server (as administrator): `Stop-Service LLMServer`, the same command, `Start-Service LLMServer`
  - Linux: `sudo ./stop.sh`, `sudo venv/bin/python app/llm_server.py restore`, `sudo ./run.sh`
    (without `sudo` for a desktop install)
- The command-line backup finds `logs` and `knowledge` next to `config.json` (the data folder);
  on a Linux server run it as the service user:
  `sudo -u llmserver /opt/llm-server/venv/bin/python /opt/llm-server/app/llm_server.py backup --config <data>/config.json --backup-dir <data>/backups`.

## Usage stats

Every request is logged in `logs/stats.db` (SQLite) with its time, app (key name, web chat or this PC), model, type, tokens, duration and speed. The **Usage** panel shows the last 7, 30 or 90 days. The raw data is available from `GET /api/stats?days=30`.

## Web search API

Send `"web_search": true` with a chat request. The model gets a `web_search` tool and may call it up to 3 times. While streaming, the server sends extra events, `{"choices": [], "search": {"query", "status", "results": [{"n","title","url","source"}]}}`, so clients can show what was searched. `source` says who found a result: `index` (your own web index), `brave` or `duckduckgo`.

Each call can carry one or two short queries (`{"queries": [...]}`; the older `{"query": "..."}` also works). The server tidies them (drops request words such as "search the web for", outer quotes and a trailing question mark), adds the month and year to a query that asks for something recent (news, latest, today, current, tin tức, mới nhất, ...) but names no year, runs both queries side by side and merges the results (at most 6, no address twice). If a dated query finds nothing, it is tried once without the date. The event's `query` shows the queries as searched, joined by ` · `.

Open **Settings → Tools and web search** to see who answers searches. Without an index of your own, that is DuckDuckGo, or
Brave with a key. Expand **Web search** to save, replace or remove the Brave Search key.
Admins can also use `POST /api/settings {"brave_api_key": "..."}` or the `BRAVE_API_KEY` environment variable.

### Your own web search

The server can visit websites itself and search what it read there. A question goes to that index first. If it finds too little,
the search goes on to Brave (with a key) or DuckDuckGo, and what the index had comes after their results.

1. Open **Settings → Tools and web search → Web search**. Choose **Disk space** and **Speed**, check the estimated daily downloads,
   then press **Build your own web index**. The server starts with a public
   list of the million most visited websites and reads a few pages of each, those in your browser's languages first. It
   begins with about 2,250 pages that answer common questions, in English and Vietnamese.
2. Under **Topics to read in depth**, switch on **Work in Vietnam** or **Programming** if people ask about that. Each is a ready list of
   websites, with up to 2,000 pages of each. The few pages that an index of the wider web has of a website often don't answer such questions.
3. Under **Websites to read in depth**, add the ones that you often need answers from, such as a newspaper, the documentation of
   your tools or your supplier. Their news is in the index within half an hour if they have a feed. An address with a path, such as
   `docs.python.org/3/`, takes only what is below it.
4. You can adjust disk space and speed any time. 5 GB hold about 300,000 pages. At the normal speed that is full after about three days,
   with roughly 25 GB of downloads a day. It answers from the first minutes. When it is full, better pages take the place of others.

What to expect:

- It is good at the websites that you add, at finding a website by its name, and at questions that are close to what a page says.
  Anything rare still needs the backup, because DuckDuckGo knows billions of pages and yours a few million at most.
- With an embedding model in the knowledge base, it also finds pages that say something in other words. Such a search takes about a second longer on a processor.
- A page that the backup had to find is read by your index next, so the same question stays at home the next time.
- DuckDuckGo turns some servers away because it takes them for a program. Settings shows how often that happened in the last seven days, the
  self-check warns when it is half of the searches, and an answer that only had your own index to go by says so. Wikipedia in the index helps most then.
- With **Ask DuckDuckGo** switched off, no search leaves the server. The server still opens the pages that it found, and says so when it finds nothing.
- The visits follow each website's robots.txt, wait two seconds or more between two pages of a website, and stop where a website
  asks for a human or refuses programs. Wikipedia and some others only let programs in that name a contact. If you enter one, every visited website can read it.
- Backups leave the index out. The list of websites is in them.

Admins can use `GET /api/search` and `POST /api/search` as well, for example `{"wide": true, "languages": ["vi", "en"]}`,
`{"topics": ["programming"]}`, `{"add": {"url": "docs.python.org/3/", "size": "large"}}` or `{"backup": false}`.

## Phone access (Tailscale + password)

1. On the server PC, set an admin password under **Settings → Account → Change password**. Install Tailscale and sign in. On Windows, **Start → LLM Server → Enable phone access** can handle first-time setup, including approval for HTTPS if Tailscale asks.
2. In the local web chat, turn on **Allow Tailscale access** under **Settings → Apps and devices → Addresses**. If you installed or signed in while the panel was open, choose **Refresh Tailscale status**.
3. On the phone, connect to the same Tailscale network. Open the private HTTPS link or scan the QR code below the addresses. Sign in with your chat account.

The switch uses Tailscale Serve on HTTPS port 443 and survives restarts. It leaves the home network switch, Windows Firewall and router settings alone. You can leave home network access off. Only a local desktop administrator can change sharing. A conflicting service, custom route or public Funnel on the same address must be managed in Tailscale.

- Requests from the PC itself never need a password.
- Requests forwarded from other devices need the password session or the API key (`Authorization: Bearer <key>`).
- After 10 wrong passwords from one address, sign-in from that address is locked for 15 minutes.
- **Set password** changes the password right away and signs every device out.
- Switch off **Allow Tailscale access** to remove the chat’s HTTPS route. Tailscale stays connected. If home network access is on, its separate HTTP address is still available.

### Add the chat to your phone's home screen

The chat page can be installed like an app, with its own icon and without the browser's address bar.
Open it over HTTPS (phone access through Tailscale, or a server's public address), sign in, then:

- **Android (Chrome):** menu (three dots) > **Add to home screen** > **Install**.
- **iPhone/iPad (Safari):** Share button > **Add to Home Screen**. The app keeps its own sign-in, so sign in once more inside it.

The app always loads the page from your server and keeps nothing on the phone (no chats, no files), so it
shows "Can't reach the server" when the phone is offline, and it's always up to date after a server update.
A plain `http://` address on your home network can't be installed (browsers require HTTPS); bookmark it instead.

## Tray icon (Windows)

The tray icon starts at login and starts the server. Left-click it to open the chat. Hovering shows the server status and GPU memory.
The icon is green when ready, amber while loading, red on error and grey when stopped. Its right-click menu has Start, Stop, Restart, Open logs, and two exit options: one that also stops the server and one that leaves it running.

Once a day, the tray checks GitHub for a newer llama.cpp CUDA build and shows a notification. **Update engine** in the menu installs it and restarts the server. If the new engine can't load your model, the previous one is restored automatically.

## Model manager API

- `GET /api/models`: your models and downloads
- `POST /api/models/activate {"path"}`
- `POST /api/models/delete {"path"}`
- `POST /api/downloads {"repo","file","mmproj"?}`
- `POST /api/downloads/{id}/cancel`
- `GET /api/hf/search?q=`
- `GET /api/hf/files?repo=`

Downloads go into `models/<owner>__<repo>/`. A vision file (`mmproj*.gguf`) in the same folder is used automatically if it was made for that model. Set `HF_TOKEN` for gated models, and `HF_ENDPOINT` to use a mirror.

## Image input

When llama-server is started with `--mmproj <vision file>`, the API accepts OpenAI-style image messages:
`{"role":"user","content":[{"type":"text","text":"What is this?"},{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,..."}}]}`.
In the web page, use the **+ Image** button, or paste or drop images. Pictures are shrunk to at most 1280 px before sending.

Chats are saved on the server, each account's own, so you find them on every device where you sign in.

## What's next

[Known limitations](TECHNICAL.md#20-known-limitations) says what hasn't been tried on real hardware yet, and [ideas](TECHNICAL.md#272-ideas-not-built) what could come next. The first priority is verifying everything on a real Windows PC with the GPU. The `/verify-windows` command in Claude Code walks through it.
