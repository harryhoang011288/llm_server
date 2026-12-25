# Shares the LLM server with your own devices through Tailscale: private, HTTPS,
# nothing opened to the internet. -Off stops sharing. -Quiet skips the final pause.
param([switch]$Off, [switch]$Quiet)

$ErrorActionPreference = "Stop"
$Dir = $PSScriptRoot
# Settings and data may live in another folder (installer -DataDir), named in data-dir.txt.
$Data = $Dir
$ptr = Join-Path $Dir "data-dir.txt"
if (Test-Path $ptr) { $d = (Get-Content $ptr -Raw).Trim(); if ($d) { $Data = $d } }
$cfgPath = Join-Path $Data "config.json"
$cfgCheck = $null; try { $cfgCheck = Get-Content (Join-Path $Data "config.json") -Raw | ConvertFrom-Json } catch { }
if ($cfgCheck -and $cfgCheck.server_mode) {
    Write-Host "This is a server install: it is reached through its public HTTPS address (Caddy)," -ForegroundColor Yellow
    Write-Host "so this option isn't used here. See README.md, 'Cloud server (Windows Server VM)'." -ForegroundColor Yellow
    if (-not $Quiet) { Read-Host "Press Enter to close" }
    exit 0
}
$py = Join-Path $Dir "venv\Scripts\python.exe"
$app = Join-Path $Dir "app\llm_server.py"

function Find-Tailscale {
    $c = Get-Command tailscale -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $p = Join-Path $env:ProgramFiles "Tailscale\tailscale.exe"
    if (Test-Path $p) { return $p }
    return $null
}

# Runs a program. Read its exit code from $LASTEXITCODE: storing this function's result would also store what
# the program prints, so nobody sees it (such as Tailscale's link) and any text looks like a failure.
function Invoke-Exe {
    param([string]$Exe, [string[]]$ArgList)
    $ErrorActionPreference = "Continue"
    & $Exe @ArgList
}

function Get-TsStatus($ts) {
    $ErrorActionPreference = "Continue"
    $out = & $ts status --json 2>$null
    try { return ($out | Out-String | ConvertFrom-Json) } catch { return $null }
}

function Main {
    $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
    $ts = Find-Tailscale

    if ($Off) {
        if ($ts) { Invoke-Exe $ts @("serve", "--https=443", "off") | Out-Null }
        Write-Host "Phone access is off."
        return
    }

    Write-Host "Phone access setup" -ForegroundColor Green
    Write-Host ""

    # 1. A password, so only you can sign in from other devices.
    if (-not $cfg.password_hash) {
        Write-Host "Step 1: choose a password for the 'admin' account (used to sign in from your phone)." -ForegroundColor Cyan
        Invoke-Exe $py @($app, "set-password", "--config", $cfgPath)
        if ($LASTEXITCODE -ne 0) { throw "The password was not set." }
    } else {
        Write-Host "Step 1: password is already set (change it with 'Set password' in the Start menu)." -ForegroundColor Cyan
    }

    # 2. Tailscale installed?
    Write-Host ""
    Write-Host "Step 2: Tailscale" -ForegroundColor Cyan
    if (-not $ts) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "Installing Tailscale (Windows may ask for permission)..."
            Invoke-Exe winget @("install", "-e", "--id", "Tailscale.Tailscale",
                "--accept-package-agreements", "--accept-source-agreements") | Out-Null
            $ts = Find-Tailscale
        }
        if (-not $ts) {
            Start-Process "https://tailscale.com/download/windows"
            throw "Install Tailscale from the page that just opened, sign in, then run 'Enable phone access' again."
        }
    }
    Write-Host "Tailscale found: $ts"

    # 3. Signed in?
    $st = Get-TsStatus $ts
    if (-not $st -or $st.BackendState -ne "Running") {
        Write-Host "Sign in to Tailscale in the browser window that opens..."
        Invoke-Exe $ts @("up") | Out-Null
        $st = Get-TsStatus $ts
        if (-not $st -or $st.BackendState -ne "Running") {
            throw "Tailscale isn't signed in yet. Sign in from the Tailscale tray icon, then run this again."
        }
    }
    Write-Host "Signed in as $($st.User.PSObject.Properties | ForEach-Object { $_.Value.LoginName } | Select-Object -First 1)"

    # 4. Share the server inside your Tailscale network (survives restarts).
    Write-Host ""
    Write-Host "Step 3: sharing the server privately over HTTPS" -ForegroundColor Cyan
    Write-Host "(If Tailscale shows a link to enable HTTPS, open it and approve; this then continues.)"
    Invoke-Exe $ts @("serve", "--bg", [string]$cfg.port)
    if ($LASTEXITCODE -ne 0) { throw "'tailscale serve' failed (see the message above)." }

    $st = Get-TsStatus $ts
    $url = "https://" + ([string]$st.Self.DNSName).TrimEnd(".")
    Write-Host ""
    Write-Host "Done! To chat from your phone:" -ForegroundColor Green
    Write-Host "  1. Install the Tailscale app on your phone and sign in with the same account."
    Write-Host "  2. Open  $url"
    Write-Host "  3. Sign in as 'admin' with your password (members use the accounts you create in Settings > Users)."
    Write-Host ""
    Write-Host "Tip: Settings in the chat page on this PC shows a QR code for this link."
}

try { Main }
catch { Write-Host ""; Write-Host "Not finished: $($_.Exception.Message)" -ForegroundColor Red }
if (-not $Quiet) { Write-Host ""; Read-Host "Press Enter to close" }
