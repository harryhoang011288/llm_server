# Sets (or with -Remove, removes) the admin account's password, used to sign in from
# other devices. Members' passwords are managed in the chat page: Settings > Users.
# Takes effect right away; devices signed in as admin must sign in again.
param([switch]$Remove)
$Dir = $PSScriptRoot
# Settings and data may live in another folder (installer -DataDir), named in data-dir.txt.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
$py = Join-Path $Dir "venv\Scripts\python.exe"
$a = @((Join-Path $Dir "app\llm_server.py"), "set-password", "--config", (Join-Path $Data "config.json"))
if ($Remove) { $a += "--remove" }
& $py @a
Write-Host ""
Read-Host "Press Enter to close"
