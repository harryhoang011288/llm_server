# Stops the watchdog, the LLM server and its llama.cpp engines. -All also closes the tray icon.
# On a server install it stops the LLMServer service (not Caddy).
# -KeepEngines is for the installer: engines that the new version may take over go on (llmserver\takeover.py).
param([switch]$All, [switch]$KeepEngines)
$Dir = $PSScriptRoot
$app = Join-Path $Dir "app\llm_server.py"
$supervisor = Join-Path $Dir "app\supervise.py"
$engine = Join-Path $Dir "engine"

# A process can exit by itself between being listed and being ended. Windows then reports "Not found",
# which would stop the installer (its errors are fatal). Only a process that is still there is a problem.
function Stop-Found($proc) {
    try { Invoke-CimMethod -InputObject $proc -MethodName Terminate -ErrorAction Stop | Out-Null }
    catch { if (Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue) { throw } }
}

# Server install: stop the Windows service first, or its wrapper starts the server again.
# (Needs an administrator; the installer and uninstaller run elevated.)
$service = Get-Service -Name "LLMServer" -ErrorAction SilentlyContinue
if ($service -and $service.Status -ne "Stopped") {
    try { Stop-Service -Name "LLMServer" -Force -ErrorAction Stop }
    catch { Write-Host "Couldn't stop the LLMServer service (run as administrator): $($_.Exception.Message)" }
}

# A desktop pythonw process has no console. Ask the server to exit normally,
# which also stops its supervisor. Keep the forced fallback for older installs.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
$logs = Join-Path $Data "logs"
if (Test-Path $logs) {
    # Python from a venv runs as two processes, a launcher and the real one, and only the real one looks
    # for its request. So ask both, then wait for both (the launcher ends with the other).
    $ids = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($app) } | ForEach-Object { $_.ProcessId })
    $markers = @($ids | ForEach-Object { Join-Path $logs "stop-$_.request" })
    foreach ($m in $markers) { New-Item -ItemType File -Path $m -Force -ErrorAction SilentlyContinue | Out-Null }
    if ($ids) { Wait-Process -Id $ids -Timeout 20 -ErrorAction SilentlyContinue }
    foreach ($m in $markers) { Remove-Item -LiteralPath $m -ErrorAction SilentlyContinue }
}

# The watchdog first, so it doesn't restart the server we're stopping.
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($supervisor) } |
    ForEach-Object { Stop-Found $_ }
Start-Sleep -Milliseconds 300

Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($app) } |
    ForEach-Object { Stop-Found $_ }

$keep = @()
if ($KeepEngines) {
    try { $keep = @((Get-Content (Join-Path $logs "handover.json") -Raw -ErrorAction Stop | ConvertFrom-Json).engines) } catch { }
}
Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($engine) -and $keep -notcontains $_.ProcessId } |
    ForEach-Object { Stop-Found $_ }

if ($All) {
    $tray = Join-Path $Dir "app\tray.py"
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($tray) } |
        ForEach-Object { Stop-Found $_ }
}

Write-Host "LLM server stopped."
