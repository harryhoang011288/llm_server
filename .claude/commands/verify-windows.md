---
description: Walk through verifying the installer and every feature on this real Windows PC + GPU
---
This project has only ever been tested against fakes on Linux. We're now on the real target
(Windows 10/11, NVIDIA RTX 3070). Work through this checklist with the user, one step at a time.
Ask before anything that installs, changes system settings or needs admin approval; the user
runs the installer and clicks UAC prompts themselves. After each step, read the relevant logs in
`%LOCALAPPDATA%\LLMServer\logs` (server.err.log, llama-server.log, watchdog.log, tray.log) and
fix problems in the repo (then /build-installer and have the user re-run the installer).

1. **Preflight**: `nvidia-smi` (driver version, 8 GB VRAM), `python --version`,
   `python -m pytest -m "not browser"` passes here (includes the real PowerShell parser test).
2. **Install**: user runs `dist\install.ps1` (right-click > Run with PowerShell). Watch for:
   Python install, llama.cpp asset selection (CUDA 13 if driver >= 580, else 12.4), model +
   `mmproj-BF16.gguf` (fallback F16) + `nomic-embed-text-v1.5.Q8_0.gguf` downloads, shortcuts.
   If a download URL 404s, find the right file name on Hugging Face and fix the installer.
3. **First chat**: page opens, model loads (check VRAM with nvidia-smi: model + vision + 16K ctx
   + 2 slots must fit in 8 GB; if not, try 1 slot or -NoVision), streaming works, tokens/s shown.
4. **Qwen3.5 specifics**: Thinking on/off is honoured (`chat_template_kwargs.enable_thinking`),
   reasoning arrives as `reasoning_content`, `--kv-unified` accepted, image input works.
5. **Tools**: Web on (DuckDuckGo live HTML parsing; Brave if the user has a key) and Docs on
   with an uploaded PDF — does the model actually call the tools? Citations correct?
6. **Tray**: icon colours, tooltip GPU memory, menu items, notifications, engine update check.
7. **Watchdog**: kill `llama-server.exe` in Task Manager → restarted + tray notification.
8. **Start before login**: tray checkmark (UAC once), reboot without logging in, open the chat
   from a phone (needs step 9 or 10), then log in → tray connects; Stop/Restart work.
9. **Phone access**: Start menu > Enable phone access (Tailscale install/sign-in, HTTPS enable
   link, `tailscale serve`), QR code in Settings, sign in on the phone.
10. **Home network**: Allow home network access (firewall UAC, Private network), LAN URL.
11. **Accounts**: create a member with limits, sign in on another device, check limits.
12. **Uninstall/reinstall**: keeps models, knowledge base and accounts when asked to.

Keep a short log of what passed and what was fixed in CLAUDE.md under "What's left to do".
