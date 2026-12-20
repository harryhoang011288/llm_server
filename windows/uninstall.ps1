# Removes the LLM server, its shortcuts, and (optionally) the downloaded models and data.
# On a server install (run as administrator) it also removes the LLMServer and LLMCaddy
# services and the HTTPS firewall rule.
$Dir = $PSScriptRoot
# Settings and data may live in another folder (installer -DataDir), named in data-dir.txt.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
Write-Host "Uninstalling LLM Server from $Dir"
if ($Data -ne $Dir) { Write-Host "Its data folder is $Data" }

$cfg = $null; try { $cfg = Get-Content (Join-Path $Data "config.json") -Raw | ConvertFrom-Json } catch { }
$serverMode = [bool]($cfg -and $cfg.server_mode)
if ($serverMode) {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host "This is a server install: run the uninstaller from PowerShell as administrator." -ForegroundColor Red
        Read-Host "Press Enter to close"
        exit 1
    }
}

& (Join-Path $Dir "stop.ps1") -All

# Windows services (server mode). Each one is a WinSW wrapper exe with its XML next to it.
foreach ($svc in @(@{ Name = "LLMServer"; Exe = "llmserver-service.exe" }, @{ Name = "LLMCaddy"; Exe = "caddy\caddy-service.exe" })) {
    if (Get-Service -Name $svc.Name -ErrorAction SilentlyContinue) {
        Write-Host "Removing the $($svc.Name) service..."
        Stop-Service -Name $svc.Name -Force -ErrorAction SilentlyContinue
        $wrapper = Join-Path $Dir $svc.Exe
        if (Test-Path $wrapper) { & $wrapper uninstall | Out-Null }
        if (Get-Service -Name $svc.Name -ErrorAction SilentlyContinue) { & sc.exe delete $svc.Name | Out-Null }
    }
}
if (Get-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -ErrorAction SilentlyContinue) {
    Remove-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -ErrorAction SilentlyContinue
}

$boot = Join-Path $Dir "enable-boot.ps1"
if ((Test-Path $boot) -and $cfg -and $cfg.start_at_boot -and -not $serverMode) {
    Write-Host "Removing the start-before-login task (Windows will ask for permission)..."
    & $boot -Off -Quiet
}
$phone = Join-Path $Dir "enable-phone.ps1"
if ((Test-Path $phone) -and -not $serverMode) { & $phone -Off -Quiet }   # stop sharing over Tailscale
if (Get-NetFirewallRule -DisplayName "LLM Server (home network)" -ErrorAction SilentlyContinue) {
    Write-Host "Removing the firewall rule (Windows will ask for permission)..."
    try {
        Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden `
            -ArgumentList "-NoProfile -Command `"Remove-NetFirewallRule -DisplayName 'LLM Server (home network)'`""
    } catch { Write-Host "Firewall rule left in place (remove it in Windows Defender Firewall if you like)." }
}
Start-Sleep -Seconds 2

$shell = New-Object -ComObject WScript.Shell
$paths = @(
    (Join-Path $shell.SpecialFolders("Desktop") "LLM Chat.lnk"),
    (Join-Path $shell.SpecialFolders("Startup") "LLM Server.lnk"),
    (Join-Path $shell.SpecialFolders("Programs") "LLM Server")
)
foreach ($p in $paths) { if (Test-Path $p) { Remove-Item $p -Recurse -Force } }

$keepModels = $true
$models = Join-Path $Data "models"
if (Test-Path $models) {
    $ans = Read-Host "Also delete downloaded models in $models ? (y/N)"
    $keepModels = -not ($ans -match '^[yY]')
}

$keepKb = $false
$kb = Join-Path $Data "knowledge"
if (Test-Path (Join-Path $kb "files")) {
    $ans = Read-Host "Also delete the knowledge base (your uploaded documents) in $kb ? (y/N)"
    $keepKb = -not ($ans -match '^[yY]')
}

$keepAccounts = $false
if (Test-Path (Join-Path $Data "accounts.db")) {
    $ans = Read-Host "Also delete user accounts, saved chats, app keys and settings? (y/N)"
    $keepAccounts = -not ($ans -match '^[yY]')
}

$keepBackups = $true
$backups = Join-Path $Data "backups"
if ($cfg -and $cfg.backup_dir) { $backups = [string]$cfg.backup_dir }
if (Test-Path $backups) {
    $ans = Read-Host "Also delete the backups in $backups ? (y/N)"
    $keepBackups = -not ($ans -match '^[yY]')
    if (-not $keepBackups) { Remove-Item $backups -Recurse -Force -ErrorAction SilentlyContinue }
}

Set-Location $env:TEMP
# The data folder (when separate) first, then the install folder.
foreach ($folder in @($Data, $Dir) | Select-Object -Unique) {
    if (-not (Test-Path $folder)) { continue }
    Get-ChildItem $folder -Force | Where-Object {
            -not (($keepModels -and $_.Name -eq "models") -or ($keepKb -and $_.Name -eq "knowledge") -or
                  ($keepAccounts -and $_.Name -in "accounts.db", "config.json") -or
                  ($keepBackups -and $_.Name -eq "backups")) } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem $folder -Force -ErrorAction SilentlyContinue)) { Remove-Item $folder -Force -ErrorAction SilentlyContinue }
}
if ($keepAccounts) { Write-Host "Kept accounts, chats and settings (reinstalling picks them up again)" }

if ($keepModels -and (Test-Path $models)) { Write-Host "Kept models in $models" }
if ($keepKb) { Write-Host "Kept the knowledge base in $kb (reinstalling picks it up again)" }
if ($keepBackups -and (Test-Path $backups)) { Write-Host "Kept backups in $backups" }
Write-Host "LLM Server uninstalled."
Read-Host "Press Enter to close"
