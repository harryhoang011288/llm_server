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
    if (-not $keepBackups) {   # only our own files: -BackupDir may be a folder that holds other things too
        Get-ChildItem -LiteralPath $backups -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like "llm-backup-*.zip" -or $_.Name -like "llm-backup-*.zip.part" -or $_.Name -eq "llm-backup-documents" } |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Get-ChildItem -LiteralPath $backups -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $backups -Force -ErrorAction SilentlyContinue }
    }
}

Set-Location $env:TEMP
function Test-Kept($item) {
    ($keepModels -and $item.Name -eq "models") -or ($keepKb -and $item.Name -eq "knowledge") -or
    ($keepAccounts -and ($item.Name -like "accounts.db*" -or $item.Name -in "config.json", "tools")) -or
    ($keepBackups -and ($item.Name -eq "backups" -or ($backups.TrimEnd("\") + "\").StartsWith($item.FullName + "\", [StringComparison]::OrdinalIgnoreCase)))
}
# A separate data folder can be any folder the user named, even a whole drive (-DataDir D:\), so only
# our own names go. If it holds other things, "logs" or "files" may be theirs: leave those and say so.
$left = @()
if ($Data -ne $Dir -and (Test-Path -LiteralPath $Data)) {
    $always = "config.json", "config.json.*", "accounts.db", "accounts.db-*", "before-restore-*", "models"
    $common = "logs", "tools", "files", "search", "caddy", "backups"
    if (Test-Path (Join-Path $kb "files")) { $always += "knowledge" } else { $common += "knowledge" }   # asked about, or not
    $items = @(Get-ChildItem -LiteralPath $Data -Force)
    $isAlways = { param($n) @($always | Where-Object { $n -like $_ }).Count -gt 0 }
    $shared = @($items | Where-Object { -not (& $isAlways $_.Name) -and $_.Name -notin $common }).Count -gt 0
    foreach ($item in $items) {
        if (Test-Kept $item) { continue }
        if ((& $isAlways $item.Name) -or ($item.Name -in $common -and -not $shared)) {
            Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction SilentlyContinue
        } elseif ($item.Name -in $common) { $left += $item.FullName }
    }
    if (-not (Get-ChildItem -LiteralPath $Data -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $Data -Force -ErrorAction SilentlyContinue }
}
if (Test-Path -LiteralPath $Dir) {
    Get-ChildItem -LiteralPath $Dir -Force | Where-Object { -not (Test-Kept $_) } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $Dir -Force -ErrorAction SilentlyContinue }
}
if ($left) { Write-Host "$Data also holds other files, so these were left for you to check and delete: $($left -join ', ')" }
if ($keepAccounts) { Write-Host "Kept accounts, chats, tool plugins and settings (reinstalling picks them up again)" }

if ($keepModels -and (Test-Path $models)) { Write-Host "Kept models in $models" }
if ($keepKb) { Write-Host "Kept the knowledge base in $kb (reinstalling picks it up again)" }
if ($keepBackups -and (Test-Path $backups)) { Write-Host "Kept backups in $backups" }
Write-Host "LLM Server uninstalled."
Read-Host "Press Enter to close"
