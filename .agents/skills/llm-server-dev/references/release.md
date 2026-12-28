# Installer and release verification

Identify the target commit, Windows or Linux, desktop or server, CPU or GPU, and fresh install
or update. Keep local builds separate from deployment. Publishing requires explicit authorization.

## Build from source

- Check `VERSION`, `DATA_FORMAT`, [CHANGELOG.md](../../../../CHANGELOG.md) and the storage
  code. A version bump alone does not justify changing the data format. Verify the app version
  with `python llm_server.py --version` or the local `/health` field `app_version`.
  `/api/version` reports Ollama compatibility.
- Edit the templates and build scripts in `windows/` and `linux/`. Compare their `FILES`
  maps when adding runtime assets. Both include top-level Python files in `llmserver/` and
  `office_tools/`, `windows/supervise.py`, dependency constraints and `tools/rollback.py`.
- Target Windows PowerShell 5.1 with ASCII, CRLF in the built scripts and explicit
  `$LASTEXITCODE` checks. Use LF and quote paths in Bash. Keep nested configuration edits
  in Python. Preserve existing settings and model choices unless an option overrides them.

Run the relevant checks from the repository root. The first command builds both installers
and checks scripts and style. Finish with the regular [project checks](testing.md).

```bash
python tools/check.py --no-tests
python -m pytest -q tests/test_ops.py tests/test_linux_cpu.py -k "build or powershell or payload or parse"
python -m pytest -q tests/test_installer_checks.py tests/test_install_settings.py tests/test_server_mode.py
python -m pytest -q tests/test_releases.py tests/test_backups.py tests/test_handover.py
```

Inspect sizes of `dist/install.ps1` and `dist/install.sh`. Keep generated artifacts out of Git.
Record skipped parser, shell and platform checks. Building an installer does not verify an install.

## Protect data during an update

1. Follow [Updates and recovery](../../../../INSTALL.md#updates-and-recovery). Compare the
   installed `app/DATA_FORMAT` with the incoming file. Verify a pre-upgrade backup by restoring
   into a separate test installation. Keep the whole backup directory including
   `llm-backup-documents/` beside the ZIPs, or make a complete backup. Plan separately for
   model files, temporary tool files and SQL credentials.
2. Preserve installation mode, paths, listeners and Caddy settings for a live update. Confirm
   the old gateway supports drain acknowledgement. If deferred, wait for active replies and
   tools to finish. Use a maintenance window for incompatible changes.
3. Test with a copy. Verify settings, accounts, chat history, knowledge retrieval and a streamed
   reply after updating. The first edit of a legacy chat converts it to format 2. Application
   rollback cannot undo that migration. To return to format 1, restore the verified pre-upgrade
   snapshot into a separate compatible installation and preserve newer data independently.

## Check the target and publication path

Use the appropriate checklist on an authorized test host. The user handles the installer and
elevation prompts. Start with `-CheckOnly` on Windows or `--check-only` on Linux. These checks
can contact download services. Keep disruptive restart and uninstall tests on disposable hosts.

| Target | Checklist and evidence |
|---|---|
| Windows desktop | [Windows](../../../../.claude/commands/verify-windows.md) covers VRAM, streaming, tray and startup |
| Windows Server | [Server](../../../../.claude/commands/verify-server.md) covers WinSW service identities, Caddy and remote sign-in |
| Ubuntu | [Linux](../../../../.claude/commands/verify-linux.md) covers systemd, service permissions, Caddy and logs |

[Install CI](../../../../.github/workflows/install-tests.yml) uses CPU models and a local CA.
Report GPU, public TLS and Windows tray results separately, with build ID, hardware and skips.

- A successful push check on current `main` can replace the [newest prerelease](../../../../.github/workflows/newest.yml).
- Pushing a `v*` tag triggers [release.yml](../../../../.github/workflows/release.yml). Check that
  the tag equals `v` plus the stable three-part `VERSION` and the commit is on `main`'s history.
  After an approved release, verify CI passed and both versioned installers match `SHA256SUMS`.
