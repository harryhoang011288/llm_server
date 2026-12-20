# Stops the watchdog, the LLM server and its llama.cpp engines. -All also closes the tray icon.
# On a server install it stops the LLMServer service (not Caddy).
param([switch]$All)
$Dir = $PSScriptRoot
$app = Join-Path $Dir "app\llm_server.py"
$supervisor = Join-Path $Dir "app\supervise.py"
$engine = Join-Path $Dir "engine"

# Server install: stop the Windows service first, or its wrapper starts the server again.
# (Needs an administrator; the installer and uninstaller run elevated.)
$service = Get-Service -Name "LLMServer" -ErrorAction SilentlyContinue
if ($service -and $service.Status -ne "Stopped") {
    try { Stop-Service -Name "LLMServer" -Force -ErrorAction Stop }
    catch { Write-Host "Couldn't stop the LLMServer service (run as administrator): $($_.Exception.Message)" }
}

# The watchdog first, so it doesn't restart the server we're stopping.
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($supervisor) } |
    ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
Start-Sleep -Milliseconds 300

Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($app) } |
    ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($engine) } |
    ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

if ($All) {
    $tray = Join-Path $Dir "app\tray.py"
    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($tray) } |
        ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
}

Write-Host "LLM server stopped."
