---
description: Walk through verifying the Linux install on a real Ubuntu VM (systemd, GPU/CUDA, Caddy, backups)
---
Use a real Ubuntu 22.04/24.04 VM with a domain pointed at it and the cloud firewall set (README,
"Linux"). Work through this with the user one step at a time; they run anything with sudo.
Read logs after each step: `journalctl -u llm-server -u llm-caddy`, `<data>/logs` (server.err.log,
llama-server.log, watchdog.log, backup.log). Fix problems in the repo, then `python linux/build.py`
and have the user re-run the installer.

1. **Preflight**: `nvidia-smi` (driver >= 525; >= 580 gets the CUDA 13 build), `getent hosts <domain>`
   shows the VM's IP, ports 80/443 open, the data disk mounted.
2. **Install**: `sudo bash install.sh --server-mode --domain <domain> --data-dir /srv/llm-data`.
   Watch: the CUDA build + cudart, the preset model file names (they exist on Hugging Face; 27B and 35B-A3B haven't run here yet),
   Caddy checksum, `systemd-analyze verify`, ufw.
3. **Services**: `systemctl status llm-server llm-caddy`; `ps -o user,cmd -C llama-server` shows llmserver;
   the model loads on the GPU (`nvidia-smi` shows llama-server) despite ProtectSystem/ProtectHome.
4. **HTTPS**: a valid Let's Encrypt certificate, http -> https, streaming word by word, a knowledge upload under 30 MiB succeeds.
   Check that a file over 30 MiB appears in the upload response’s `errors` list.
   Keep ports 8000, 8001 and 8002 private. Verify `mcp_worker.status` in local `/health`.
5. **Restart behaviour**: `sudo kill -9 <supervisor pid>` -> systemd restarts it after 10 s;
   `kill -9 <llama-server>` -> engine watchdog; `systemctl stop llm-server` leaves no llama-server;
   reboot -> both services come back.
6. **Backups/restore, update (preserve --server-mode and the original paths), uninstall (data kept)**, as on Windows.

Report the build ID from Self-check, hardware, checks passed, failures, fixes and skipped steps.
