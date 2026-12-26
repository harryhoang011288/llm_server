---
description: Walk through verifying server mode on a real Windows Server GPU VM (services, Caddy HTTPS, backups)
---
Use this checklist on a Windows Server
VM with an NVIDIA GPU, a domain pointed at it and the cloud firewall set (README, "Cloud server").
Work through this with the user one step at a time. They run the installer and anything that needs
administrator rights themselves. Read logs after each step: `<data>\logs` (server.err.log,
llama-server.log, watchdog.log, backup.log, llmserver-service*.log) and `<data>\caddy\logs`.
Fix problems in the repo, then /build-installer and have the user re-run the installer.

1. **Preflight**: `nvidia-smi` (driver, VRAM), `nslookup <domain>` shows the VM's public IP, the
   cloud firewall allows 80/443 and RDP only from the user's IP, the data disk is not a temporary disk.
2. **Install**: `install.ps1 -ServerMode -Domain <domain> -DataDir D:\LLMData` as administrator.
   Watch: all-users Python (signature check), VC++ runtime, engine, the VRAM preset and its model
   file names (27B / 35B-A3B: the names exist on Hugging Face, the models haven't run here yet), Caddy checksum + `caddy validate`, WinSW
   download (note its SHA-256 to pin with -WinSWSha256), `sc.exe config obj=`, icacls, firewall.
3. **Services**: `Get-Service LLMServer, LLMCaddy` running as `NT SERVICE\...`
   (`Get-CimInstance Win32_Service -Filter "Name='LLMServer'" | Select StartName`); CUDA works under
   the virtual account (model loads, check nvidia-smi).
4. **HTTPS**: `https://<domain>` has a valid certificate, `http://` redirects, streaming replies
   arrive word by word through Caddy, a knowledge upload under 30 MiB succeeds.
   Check that a file over 30 MiB appears in the upload response’s `errors` list.
   Keep ports 8000, 8001 and 8002 private. Verify `mcp_worker.status` in local `/health`.
5. **Trust boundary**: from outside, `/v1/models` without a key is 401; `/api/me` after signing in
   says `local: false`. On the VM, `http://127.0.0.1:8000` is admin without a password.
6. **Passwords**: admin password from the installer works; a member created with 12+ chars works;
   10 wrong passwords lock that address; `Restart-Service LLMServer`; still locked.
7. **Restart behaviour**: kill `python.exe` (supervisor) in Task Manager -> service restarts it;
   kill `llama-server.exe` -> engine watchdog restarts it; `Stop-Service LLMServer` leaves no
   `llama-server.exe` behind; reboot the VM -> both services come back without anyone signing in.
8. **Backups**: `Invoke-RestMethod -Method Post` on `/api/backups` from the VM (or wait for 03:00),
   open the zip, restore it into a scratch folder as README describes.
9. **Update**: back up first and re-run with `-ServerMode` and the original paths; settings, accounts, model kept.
10. **Uninstall** (as administrator): services and firewall rule removed, data kept when asked.

Report the build ID from Self-check, hardware, checks passed, failures, fixes and skipped steps.
