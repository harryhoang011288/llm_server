# Measures how many replies at once this computer can write well, and how a long document holds up the others.
# Takes a few minutes. The server is stopped meanwhile and started again afterwards.
# -Save uses the settings it finds, without it they are only shown. Server install: run it as administrator.
param([switch]$Save)
$Dir = $PSScriptRoot
# Settings and data may live in another folder (installer -DataDir), named in data-dir.txt.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
$py = Join-Path $Dir "venv\Scripts\python.exe"
$a = @((Join-Path $Dir "app\llm_server.py"), "measure", "--config", (Join-Path $Data "config.json"))
if ($Save) { $a += "--save" }
& (Join-Path $Dir "stop.ps1")
try { & $py @a }
finally { & (Join-Path $Dir "run.ps1") }
Write-Host ""
Read-Host "The server is starting again. Press Enter to close"
