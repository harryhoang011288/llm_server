# Lets devices on your home network (Wi-Fi) use the LLM server: web chat with your
# password, apps with an API key. -Off turns it off again. -Quiet skips the final pause.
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
$rule = "LLM Server (home network)"

# Edits config.json with Python so nested settings (keys, passwords) are kept exactly.
function Set-ConfigHost([string]$h) {
    $code = "import json,os,sys;p=sys.argv[1];c=json.load(open(p,encoding='utf-8-sig'));" +
            "c['host']=sys.argv[2];t=p+'.new';f=open(t,'w',encoding='utf-8');json.dump(c,f,indent=2);f.close();os.replace(t,p)"
    & $py -c $code $cfgPath $h
    if ($LASTEXITCODE -ne 0) { throw "Could not update config.json" }
}

function Invoke-Elevated([string]$command) {
    $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command `"$command`""
    return $p.ExitCode
}

function Restart-Server {
    & (Join-Path $Dir "stop.ps1") | Out-Null
    Start-Sleep -Seconds 2
    & (Join-Path $Dir "run.ps1")
}

function Main {
    $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
    $port = [int]$cfg.port

    if ($Off) {
        Set-ConfigHost "127.0.0.1"
        if (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue) {
            Write-Host "Removing the firewall rule (Windows will ask for permission)..."
            try { Invoke-Elevated "Remove-NetFirewallRule -DisplayName '$rule'" | Out-Null }
            catch { Write-Host "The firewall rule was not removed; it's harmless while the server only listens on this PC." }
        }
        Restart-Server
        Write-Host "Home network access is off. Only this PC (and Tailscale, if enabled) can use the server."
        return
    }

    Write-Host "Home network access" -ForegroundColor Green
    Write-Host ""
    Write-Host "This connection isn't encrypted: anybody in the same network could read passwords and chats." -ForegroundColor Yellow
    Write-Host "Use it only in a network you trust. 'Enable phone access' in the Start menu is encrypted."
    Write-Host ""

    # Other devices must sign in, so make sure there's a password (or app keys).
    $hasKeys = $cfg.api_keys -and @($cfg.api_keys).Count -gt 0
    if (-not $cfg.password_hash) {
        Write-Host "First, choose a password for the 'admin' account (used from other devices)." -ForegroundColor Cyan
        if ($hasKeys) { Write-Host "(Your app keys already work; the password is for the web chat.)" }
        & $py $app set-password --config $cfgPath
        if ($LASTEXITCODE -ne 0 -and -not $hasKeys) { throw "No password was set." }
    }

    Write-Host "Allowing port $port through Windows Firewall (Windows will ask for permission)..." -ForegroundColor Cyan
    try {
        $rc = Invoke-Elevated ("Remove-NetFirewallRule -DisplayName '$rule' -ErrorAction SilentlyContinue; " +
            "New-NetFirewallRule -DisplayName '$rule' -Direction Inbound -Action Allow -Protocol TCP " +
            "-LocalPort $port -Profile Private | Out-Null")
        if ($rc -ne 0) { throw "exit code $rc" }
    } catch {
        Write-Host "The firewall rule was not added ($($_.Exception.Message))." -ForegroundColor Yellow
        Write-Host "If Windows asks whether Python may use the network, choose 'Private networks' and Allow."
    }

    $profiles = Get-NetConnectionProfile -ErrorAction SilentlyContinue
    if ($profiles | Where-Object { $_.NetworkCategory -eq "Public" }) {
        Write-Host ""
        Write-Host "Note: your network is set to 'Public', which blocks other devices." -ForegroundColor Yellow
        Write-Host "Change it in Windows Settings > Network & internet > (your network) > Private network."
    }

    Set-ConfigHost "0.0.0.0"
    Restart-Server

    $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.PrefixOrigin -in "Dhcp", "Manual" -and $_.IPAddress -notlike "169.254.*" -and
                       $_.InterfaceAlias -notlike "*Tailscale*" -and $_.InterfaceAlias -notlike "vEthernet*" } |
        Select-Object -First 1 -ExpandProperty IPAddress
    Write-Host ""
    Write-Host "Done! On a phone, tablet or laptop on the same Wi-Fi:" -ForegroundColor Green
    if ($ip) { Write-Host "  Chat:  http://${ip}:$port   (sign in as 'admin', or with a member account)" }
    else { Write-Host "  Chat:  http://<this PC's IP address>:$port" }
    Write-Host "  Apps:  create an API key in the chat page: Settings > Apps and devices."
    Write-Host ""
    Write-Host "Tip: your router may give this PC a new address after a restart; reserve it in the router to keep it."
}

try { Main }
catch { Write-Host ""; Write-Host "Not finished: $($_.Exception.Message)" -ForegroundColor Red }
if (-not $Quiet) { Write-Host ""; Read-Host "Press Enter to close" }
