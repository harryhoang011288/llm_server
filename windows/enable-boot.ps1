# Starts the LLM server when the PC boots, before anyone logs in: a Windows scheduled
# task that runs as your account without storing your password ("S4U").
#   -Off     remove it again
#   -Quiet   no pause at the end (used by the tray icon)
# Registering or removing the task needs admin approval once (Windows will ask).
param([switch]$Off, [switch]$Quiet, [string]$User = "")

$ErrorActionPreference = "Stop"
$Dir = $PSScriptRoot
$TaskName = "LLM Server (start before login)"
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

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Remembers the choice in config.json (the tray reads it to show the checkmark).
function Set-BootFlag([bool]$on) {
    $code = "import json,os,sys;p=sys.argv[1];c=json.load(open(p,encoding='utf-8-sig'));" +
            "c['start_at_boot']=sys.argv[2]=='1';t=p+'.new';f=open(t,'w',encoding='utf-8');json.dump(c,f,indent=2);f.close();os.replace(t,p)"
    & $py -c $code $cfgPath $(if ($on) { "1" } else { "0" })
}

function Main {
    if (-not $User) { $User = "$env:USERDOMAIN\$env:USERNAME" }

    if (-not (Test-Admin)) {
        # Re-run elevated, passing who the task is for (the approving admin may be someone else).
        $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Quiet -User `"$User`""
        if ($Off) { $argList += " -Off" }
        try {
            $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -WindowStyle Hidden -ArgumentList $argList
        } catch {
            throw "Windows didn't give permission, so nothing was changed."
        }
        if ($p.ExitCode -ne 0) { throw "Setting up the task failed (see logs\watchdog.log)." }
        if ($Off) { Write-Host "Start before login is off." }
        else { Write-Host "Start before login is on. From the next restart, the server starts with Windows." }
        return
    }

    if ($Off) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Set-BootFlag $false
        return
    }

    $pyw = Join-Path $Dir "venv\Scripts\pythonw.exe"
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$(Join-Path $Dir 'app\supervise.py')`"" `
        -WorkingDirectory $Dir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $trigger.Delay = "PT30S"   # give the GPU driver and network a moment
    $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType S4U -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Force `
        -Description "Starts the LLM server when the PC boots, before anyone logs in." | Out-Null
    Set-BootFlag $true
}

$code = 0
try { Main }
catch {
    Write-Host "Not changed: $($_.Exception.Message)" -ForegroundColor Red
    $logs = Join-Path $Data "logs"; New-Item -ItemType Directory -Force $logs | Out-Null
    Add-Content (Join-Path $logs "watchdog.log") "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') enable-boot: $($_.Exception.Message)"
    $code = 1
}
if (-not $Quiet) { Write-Host ""; Read-Host "Press Enter to close" }
exit $code
