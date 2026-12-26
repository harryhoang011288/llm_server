# LLM Server installation guide

Install **v1.0.0** from the [GitHub release](https://github.com/harryhoang011288/llm_server/releases/tag/v1.0.0). Choose desktop mode for your own account or server mode for a shared HTTPS site. Both support CPU-only and NVIDIA systems.

| Target | Run as | First visit |
| --- | --- | --- |
| [Windows 10 or 11](#windows-desktop) | Regular user | http://127.0.0.1:8000 |
| [Ubuntu 22.04 or 24.04](#ubuntu-desktop) | Regular user | http://127.0.0.1:8000 |
| [Windows Server 2019, 2022 or 2025](#windows-server) | Administrator | Your HTTPS domain |
| [Ubuntu server](#ubuntu-server) | Root via sudo | Your HTTPS domain |

For everything merged since, download [install.ps1](https://github.com/harryhoang011288/llm_server/releases/download/newest/install.ps1) (Windows) or [install.sh](https://github.com/harryhoang011288/llm_server/releases/download/newest/install.sh) (Linux) from the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest), and use that name in place of the release filename below. GitHub replaces it after each merge whose checks pass, with its own [SHA256SUMS](https://github.com/harryhoang011288/llm_server/releases/download/newest/SHA256SUMS). See [changes since v1.0.0](CHANGELOG.md#unreleased).

Already installed? Read [Updates and recovery](#updates-and-recovery) before running an installer.

## Download and verify

Download **one** installer and open a terminal in the folder where you saved it. No GitHub account or repository checkout is needed.

- [Windows x64 installer](https://github.com/harryhoang011288/llm_server/releases/download/v1.0.0/llm-server-v1.0.0.ps1)
- [Linux installer](https://github.com/harryhoang011288/llm_server/releases/download/v1.0.0/llm-server-v1.0.0.sh)
- [SHA256SUMS for both files](https://github.com/harryhoang011288/llm_server/releases/download/v1.0.0/SHA256SUMS)

Verify the downloaded file on the machine where you will run it. **Stop if verification fails.** These hashes apply only to the published v1.0.0 assets.

**Windows PowerShell 5.1**

```powershell
$expected = '71442c9067a381249b1d5c49edd7cf6fb74003bcfddb936f7f7dc2d3f76ccfd2'
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath .\llm-server-v1.0.0.ps1).Hash
if ($actual -ne $expected) { throw 'Installer checksum mismatch. Stop and download again.' }
```

**Ubuntu**

```bash
echo 'e8191452fa67f07c5cc0cefe00e8a16a9f803ee8a4dc12fe265ff35afd529911  llm-server-v1.0.0.sh' | sha256sum -c -
```

## Before you run the script

- Allow internet access for the engine, Python packages and model downloads. Reserve space for several gigabytes of model files plus logs and backups. Larger presets need more space. The newest build checks the disk space, ports, folders and downloads first and changes nothing if something is wrong. Add `-CheckOnly` (Windows) or `--check-only` (Linux) to run only these checks.
- For NVIDIA acceleration, run `nvidia-smi` first. The v1.0.0 installers check for driver major version 528 or newer on Windows and 525 or newer on Linux. With no NVIDIA tools, the installers select CPU mode. To force CPU mode, append `-Cpu` on Windows or `--cpu` on Linux.
- On Ubuntu, use Python 3.10+ with virtual environment support. If prerequisites are missing, run the following once. Server mode can install Python and venv through apt.

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv curl tar coreutils
```

## Windows desktop

Run in a regular PowerShell window. The installer sets up Python if needed, the engine, a model, the tray app and shortcuts.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.0.0.ps1
```

Open [local chat](http://127.0.0.1:8000) or use **LLM Chat** in the Start menu. The default installation and data folder is `%LOCALAPPDATA%\LLMServer`. Continue to [Verify the installation](#verify-the-installation).

## Ubuntu desktop

Run as your own user, without sudo.

```bash
bash ./llm-server-v1.0.0.sh
```

Open [local chat](http://127.0.0.1:8000). The default folder is `~/.local/share/llm-server` or `$XDG_DATA_HOME/llm-server` when set. Check the user service with `systemctl --user status llm-server`. Without systemd, use `run.sh` and `stop.sh` in the installation folder. Continue to [Verify the installation](#verify-the-installation).

## Shared HTTPS server

For either server platform, replace `chat.example.com` with your DNS hostname, without a scheme, path or port. Point its DNS A record to the server's public IP. Allow inbound TCP 80 and 443 to Caddy in the cloud firewall. Restrict SSH or RDP to trusted administrators. Keep the gateway (8000), proxy listener (8001) and current source’s Office worker (8002) private. Local access on 127.0.0.1 can grant admin privileges without a password.

Use a persistent data directory outside the program folder. Replace the example path if necessary. On first install, choose an admin password of at least 12 characters when prompted.

### Windows Server

Open PowerShell **as Administrator** in the download folder. Confirm that the example drive is persistent. Some VMs use D: for temporary storage.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-server-v1.0.0.ps1 -ServerMode -Domain chat.example.com -DataDir 'D:\LLMData'
Get-Service LLMServer, LLMCaddy
```

The default program folder is `%SystemDrive%\LLMServer`. Omitting `-DataDir` on a new server uses `%SystemDrive%\LLMData`.

### Ubuntu server

Use Ubuntu 22.04 or 24.04 with systemd for automatic startup and service recovery.

```bash
sudo bash ./llm-server-v1.0.0.sh --server-mode --domain chat.example.com --data-dir /srv/llm-data
systemctl status llm-server llm-caddy
```

The default program folder is `/opt/llm-server`. Omitting `--data-dir` on a new server uses `/var/lib/llm-server`.

## Verify the installation

1. Wait for the model to load. On the host, run `Invoke-RestMethod http://127.0.0.1:8000/health` in PowerShell or `curl -fsS http://127.0.0.1:8000/health` on Ubuntu. Expect `status` to be `ok` and `app_version` to be `1.0.0`. Substitute your configured port if different.
2. Open local chat on a desktop. For server mode, open your HTTPS address from another device, check that the certificate is valid and sign in as **admin**.
3. Send a short message and confirm that a reply streams. Run **Settings → Self-check** to inspect the model, engine, storage and backups.
4. For a shared installation, add members under **Settings → Users**, with a [role](README.md#users-and-limits) if several need the same access. For Excel workflows, enable the desired [office tools](README.md#tools), grant member access and attach a sample workbook. Current web chat offers permitted tools automatically. On v1.0.0, turn on **Tools** in chat.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The installer stops with an error | Read `logs/install.log` in the data folder. If it stopped at the first checks, its last line names the log. (Newest build, not v1.0.0.) |
| Ubuntu reports missing venv or ensurepip | Install the prerequisites above. If using a different Python version, install its matching venv package. |
| Model fails to load or memory runs low | Check **Self-check** and the data folder's `logs`. Choose a smaller model or reduce context and parallelism. On first install, `-NoVision -NoDraft` or `--no-vision --no-draft` skips optional downloads. |
| Local chat fails | Check the service or tray, configured port and logs. On Ubuntu server use `sudo journalctl -u llm-server -u llm-caddy -n 100`. |
| Local chat works but HTTPS fails | Check DNS, both Caddy ports, the Caddy service and whether another web server already occupies those ports. |

See the [Windows options](README.md#windows-one-file-installer-nvidia-gpu), [Linux options](README.md#linux-ubuntu-2204--2404) and [CPU presets](README.md#cpu-mode-no-nvidia-gpu).

## Updates and recovery

**Moving from v1.0.0 to current source** changes the data format from 1 to 2 even though both report `app_version` 1.0.0. Check `app/DATA_FORMAT` in the installation folder. The first write converts each legacy chat. To go back, restore the verified pre-upgrade backup into a separate format 1 installation. Application rollback cannot reverse this conversion. Keep the format 2 data separately to preserve later changes.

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
