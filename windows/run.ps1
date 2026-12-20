# Starts the LLM server in the background, through its watchdog (if it is not already running).
# -OpenBrowser also opens the chat page. On a server install it starts the Windows service.
param([switch]$OpenBrowser)

$ErrorActionPreference = "Stop"
$Dir = $PSScriptRoot
# Settings and data may live in another folder (installer -DataDir), named in data-dir.txt.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
$cfg = Get-Content (Join-Path $Data "config.json") -Raw | ConvertFrom-Json
$url = "http://127.0.0.1:$($cfg.port)"

function Test-Up {
    try { (Invoke-WebRequest "$url/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 }
    catch { $false }
}

$service = Get-Service -Name "LLMServer" -ErrorAction SilentlyContinue
if ($service) {
    # Server install: the service runs the watchdog; starting it needs an administrator.
    if ($service.Status -ne "Running") { Start-Service -Name "LLMServer" }
} elseif (-not (Test-Up)) {
    New-Item -ItemType Directory -Force (Join-Path $Data "logs") | Out-Null
    # The supervisor (watchdog) starts the server with the settings in config.json and
    # restarts it if it crashes. pythonw has no console window, so it keeps running after
    # any terminal (like the installer's) is closed. If a supervisor is already running
    # (e.g. started at boot), this one exits by itself.
    $py = Join-Path $Dir "venv\Scripts\pythonw.exe"
    Start-Process -FilePath $py -ArgumentList "`"$(Join-Path $Dir 'app\supervise.py')`"" `
        -WorkingDirectory $Dir | Out-Null
}
# The web page comes up in a few seconds; the model keeps loading after that.
for ($i = 0; $i -lt 60 -and -not (Test-Up); $i++) { Start-Sleep -Milliseconds 500 }

if ($OpenBrowser) {
    if (Test-Up) { Start-Process $url }
    else {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show(
            "The LLM server did not start. See the logs folder:`n$Data\logs",
            "LLM Server") | Out-Null
    }
}
