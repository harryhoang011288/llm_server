---
description: Rebuild dist/install.ps1 and dist/install.sh and check the scripts
---
Run from the repository root. Both installers include `VERSION`, `DATA_FORMAT`,
the bundled `office_tools/` modules and `tools/rollback.py`. Check that the format
matches the storage code before packaging.

1. `python tools/check_ps.py` — must report ok for every script (ASCII only, balanced brackets).
2. `python windows/build.py` — regenerates dist/install.ps1 with the current app files embedded.
3. `python linux/build.py` — regenerates dist/install.sh (Linux) the same way.
4. `shellcheck -S warning linux/*.sh` (if installed) and `bash -n dist/install.sh`.
5. `python -m pytest tests/test_ops.py tests/test_linux_cpu.py -k "build or powershell or payload or parse"` —
   with PowerShell installed (Windows, or pwsh on Linux) this also runs the real PowerShell parser.
6. Report the installer sizes and any problems. Never edit dist/install.ps1 or dist/install.sh by hand.

PowerShell rules (scripts must run on Windows PowerShell 5.1): ASCII only, no `?:`/`??`,
run native programs with `$ErrorActionPreference = "Continue"` and check `$LASTEXITCODE`,
`ConvertTo-Json -Depth 10`, and edit nested config.json with Python rather than PowerShell.
Bash rules (install.sh runs on Ubuntu 22.04's bash 5.1): `set -euo pipefail`, LF only, quote paths,
edit config.json with Python, never match processes by a substring of their command line.
