# LLM Server installation guide

Install **v1.1.0** from the [GitHub release](https://github.com/harryhoang011288/llm_server/releases/tag/v1.1.0). Choose desktop mode for your own account or server mode for a shared HTTPS site. Both support CPU-only and NVIDIA systems.

| Target | Run as | First visit |
| --- | --- | --- |
| [Windows 10 or 11](#windows-desktop) | Regular user | http://127.0.0.1:8000 |
| [Ubuntu 22.04 or 24.04](#ubuntu-desktop) | Regular user | http://127.0.0.1:8000 |
| [Windows Server 2019, 2022 or 2025](#windows-server) | Administrator | Your HTTPS domain |
| [Ubuntu server](#ubuntu-server) | Root via sudo | Your HTTPS domain |

For everything merged since, download [install.ps1](https://github.com/harryhoang011288/llm_server/releases/download/newest/install.ps1) (Windows) or [install.sh](https://github.com/harryhoang011288/llm_server/releases/download/newest/install.sh) (Linux) from the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest), and use that name in place of the release filename below. GitHub replaces it after each merge whose checks pass, with its own [SHA256SUMS](https://github.com/harryhoang011288/llm_server/releases/download/newest/SHA256SUMS). See [changes since v1.1.0](CHANGELOG.md#unreleased).

Already installed? Read [Updates and recovery](#updates-and-recovery) before running an installer.

## Download and verify

Download **one** installer and open a terminal in the folder where you saved it. No GitHub account or repository checkout is needed.

- [Windows x64 installer](https://github.com/harryhoang011288/llm_server/releases/download/v1.1.0/llm-server-v1.1.0.ps1)
- [Linux installer](https://github.com/harryhoang011288/llm_server/releases/download/v1.1.0/llm-server-v1.1.0.sh)
- [SHA256SUMS for both files](https://github.com/harryhoang011288/llm_server/releases/download/v1.1.0/SHA256SUMS)

Verify the downloaded file on the machine where you will run it. **Stop if verification fails.** These hashes apply only to the published v1.1.0 assets.

**Windows PowerShell 5.1**

```powershell
$expected = 'c20ee77c71775d10cd2acc0d68fad71e429f0c90422e7042c3ed1ae83c4abbab'
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath .\llm-server-v1.1.0.ps1).Hash
if ($actual -ne $expected) { throw 'Installer checksum mismatch. Stop and download again.' }
```

**Ubuntu**

```bash
echo 'a0d6bd6ec1d073b78bd890edda60412477755072b007d4b1bd25fdfd5ae7aec7  llm-server-v1.1.0.sh' | sha256sum -c -
```

## Before you run the script

- Allow internet access for the engine, Python packages and model downloads. Reserve space for several gigabytes of model files plus logs and backups. Larger presets need more space. The installer checks the disk space, ports, folders and downloads first and changes nothing if something is wrong. Add `-CheckOnly` (Windows) or `--check-only` (Linux) to run only these checks.
- For NVIDIA acceleration, run `nvidia-smi` first. The v1.1.0 installers check for driver major version 528 or newer on Windows and 525 or newer on Linux. With no NVIDIA tools, the installers select CPU mode. To force CPU mode, append `-Cpu` on Windows or `--cpu` on Linux.
- On Ubuntu, use Python 3.10+ with virtual environment support. If prerequisites are missing, run the following once. Server mode can install Python and venv through apt.

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv curl tar coreutils
```

## Windows desktop

Run in a regular PowerShell window. The installer sets up Python if needed, the engine, a model, the tray app and shortcuts.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.1.0.ps1
```

Open [local chat](http://127.0.0.1:8000) or use **LLM Chat** in the Start menu. The default installation and data folder is `%LOCALAPPDATA%\LLMServer`. Continue to [Verify the installation](#verify-the-installation).

To share a desktop installation, set an admin password first. Open **Settings → Apps and devices** on the server PC. Use **Allow home network access** for HTTP on a trusted LAN, or **Allow Tailscale access** for private HTTPS. [Tailscale setup](README.md#phone-access-tailscale--password) includes a QR code for your phone. You can keep LAN access off while using Tailscale.

## Ubuntu desktop

Run as your own user, without sudo.

```bash
bash ./llm-server-v1.1.0.sh
```

Open [local chat](http://127.0.0.1:8000). The default folder is `~/.local/share/llm-server` or `$XDG_DATA_HOME/llm-server` when set. Check the user service with `systemctl --user status llm-server`. Without systemd, use `run.sh` and `stop.sh` in the installation folder. Continue to [Verify the installation](#verify-the-installation).

## Shared HTTPS server

For either server platform, replace `chat.example.com` with your DNS hostname, without a scheme, path or port. Point its DNS A record to the server's public IP. Allow inbound TCP 80 and 443 to Caddy in the cloud firewall. Restrict SSH or RDP to trusted administrators. Keep the gateway (8000), proxy listener (8001) and current source’s Office worker (8002) private. Local access on 127.0.0.1 can grant admin privileges without a password.

Use a persistent data directory outside the program folder. Replace the example path if necessary. On first install, choose an admin password of at least 12 characters when prompted.

### Windows Server

Open PowerShell **as Administrator** in the download folder. Confirm that the example drive is persistent. Some VMs use D: for temporary storage.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.1.0.ps1 -ServerMode -Domain chat.example.com -DataDir 'D:\LLMData'
Get-Service LLMServer, LLMCaddy
```

The default program folder is `%SystemDrive%\LLMServer`. Omitting `-DataDir` on a new server uses `%SystemDrive%\LLMData`.

### Ubuntu server

Use Ubuntu 22.04 or 24.04 with systemd for automatic startup and service recovery.

```bash
sudo bash ./llm-server-v1.1.0.sh --server-mode --domain chat.example.com --data-dir /srv/llm-data
systemctl status llm-server llm-caddy
```

The default program folder is `/opt/llm-server`. Omitting `--data-dir` on a new server uses `/var/lib/llm-server`.

## Verify the installation

1. Wait for the model to load. On the host, run `Invoke-RestMethod http://127.0.0.1:8000/health` in PowerShell or `curl -fsS http://127.0.0.1:8000/health` on Ubuntu. Expect `status` to be `ok` and `app_version` to be `1.1.0`. Substitute your configured port if different.
2. Open local chat on a desktop. For server mode, open your HTTPS address from another device, check that the certificate is valid and sign in as **admin**.
3. Send a short message and confirm that a reply streams. Run **Settings → Self-check** to inspect the model, engine, storage and backups.
4. For a shared installation, add members under **Settings → Users**, with a [role](README.md#users-and-limits) if several need the same access. For Excel workflows, enable the desired [office tools](README.md#tools), grant member access and attach a sample workbook. Web chat offers permitted tools automatically.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The installer stops with an error | Read `logs/install.log` in the data folder. If it stopped at the first checks, its last line names the log. |
| Ubuntu reports missing venv or ensurepip | Install the prerequisites above. If using a different Python version, install its matching venv package. |
| Model fails to load or memory runs low | Check **Self-check** and the data folder's `logs`. Choose a smaller model or reduce context and parallelism. On first install, `-NoVision -NoDraft` or `--no-vision --no-draft` skips optional downloads. |
| Local chat fails | Check the service or tray, configured port and logs. On Ubuntu server use `sudo journalctl -u llm-server -u llm-caddy -n 100`. |
| Local chat works but HTTPS fails | Check DNS, both Caddy ports, the Caddy service and whether another web server already occupies those ports. |

See the [Windows options](README.md#windows-one-file-installer-nvidia-gpu), [Linux options](README.md#linux-ubuntu-2204--2404) and [CPU presets](README.md#cpu-mode-no-nvidia-gpu).

## Updates and recovery

**Before upgrading from the v1.0.0 release, back up your data and configuration.** Version 1.1.0 uses format 2. Some development builds already use format 2 and report version 1.0.0. Check `app/DATA_FORMAT` in the installation folder. The first write converts each legacy chat. To go back, restore the verified pre-upgrade backup into a separate format 1 installation. Application rollback cannot reverse this conversion. Keep the format 2 data separately to preserve later changes.

For a busy installation, pause new submissions upstream before upgrading. Wait for `/health` to
show `status=ok`, `active=0` and `waiting=0`, including any running tools and background work.
Keep new submissions paused until a short completion with the configured model succeeds.
Resume gradually within your measured capacity. If the running version cannot confirm that work
has finished, schedule a maintenance window and stop it manually after checking the queue.
Do not automatically resubmit an interrupted stream or a tool call with an unknown result.

1. The installer makes a [backup](README.md#backups) before updating; keep a copy of the whole backup folder off the machine. The server also backs up every day at 03:00 and keeps 14 (7 on a PC) by default. Model files are excluded.
2. Download the desired release and verify it against that release's checksums. Rerun the installer in the original mode with the same program and data paths. Preserve explicit options such as forced CPU mode. The installer can update the engine as well as the app.
3. Repeat the health and chat checks. If necessary, follow [application rollback](README.md#restoring-the-previous-application). Rollback needs a compatible previous version and does not restore data; `llm_server.py restore` does ([Backups](README.md#backups)). A first installation has no previous version to restore.

**Settings → Check for updates** only compares numbered releases, not the newest build. You can also visit [Releases](https://github.com/harryhoang011288/llm_server/releases).

### Live upgrade limits

For a supported live upgrade, keep the installation mode, directories, host, ports and Caddy settings unchanged. The previous server must support an explicit drain acknowledgement. An **Update deferred** message means the installer stopped before replacing the running app. Check for active replies and tools. Retry when quiet. For an older server or a change of listeners, pause submissions, finish outstanding work and stop the old service in a maintenance window first.

The installer keeps the listening sockets open through model startup and compatible rollback. A busy drain normally defers after 12 seconds. Set these environment variables on the installer process to reflect measured capacity on your machine.

| Variable | Default in seconds | How to choose it |
|---|---:|---|
| `LLM_UPDATE_CLIENT_TIMEOUT` | 60 | Shortest client or upstream wait you support, up to 600 |
| `LLM_UPDATE_START_SECONDS` | 20 | Conservative time for one stop, swap, startup and test completion, including backups |
| `LLM_UPDATE_DRAIN_SECONDS` | 12 | How long to wait for accepted work before deferring |

The installer reserves two startup intervals and two seconds of margin before allocating a drain interval. It defers if that leaves no time. During a switch it starts recovery early if the new model consumes the time reserved for rollback. Cold starts and rollbacks can still exceed estimates. Use a maintenance window when these times are unknown or a GPU cannot reload in time.

Keep client concurrency bounded. The listener backlog is finite. The scheduler releases up to eight generation requests together immediately after a switch. Watch `restart_waiting`, `restart_oldest_seconds`, rejection counts and token latency at `/api/monitor`. Honor `Retry-After` on clear pre-generation rejections. A stream with an error or no finish reason is incomplete even if it includes `[DONE]`. For durable app runs, retain `Idempotency-Key` and reconnect with `Last-Event-ID`. Check run status before repeating any write.

### Optional two-instance deployment

Use this only for stateless chat inference with capacity for two models. Keep the regular installer for single-instance chat, documents and account history. The switch does not replicate state, quotas or tool effects. Never share writable databases, data folders or Office worker ports. Use two separately supervised replicas with distinct installation directories, API and proxy ports, loopback hosts, the same dedicated app key and matching access policy. Keep both warm while switching. Use a separate Caddy site managed by the operator.

From the source checkout, run the following with paths to the two data directories and a separate routing directory. Keep the routing directory writable only by the operator and readable by Caddy. The generated snippet contains no credentials.

```bash
python tools/blue_green.py init --blue /srv/blue/data --green /srv/green/data --routes /srv/routes
```

Import `/srv/routes/inference.caddy` inside the dedicated Caddy site, validate the configuration and start that site. Only `/v1/models` and `/v1/chat/completions` are routed. The switch checks model identity, a completion and proxy authentication before changing a marker that Caddy reads per request. Existing connections stay with their previous upstream. To switch back, substitute `blue` for `green` as the first argument.

```bash
python tools/blue_green.py green --blue /srv/blue/data --green /srv/green/data --routes /srv/routes
```

Verify a completion through the public site. Leave the previous process available until its streams finish and the monitoring window passes. A switch never stops either process.

### Release checks

Exercise the generated installer on an isolated instance first. The following runs mixed streaming and JSON requests without retries during the specified update. Use a test installation with a real model, since this creates inference traffic and usage records.

```bash
python tools/check_continuity.py --port 8000 -- bash dist/install.sh --cpu --no-service
```

Before widening deployment, test the actual hardware and mode, including a failed model load, a busy server and recovery from a backup. Compare latency against the same traffic without an update. Stop rollout on interrupted accepted work, duplicate tool actions, failed recovery or missing data.
