#Requires -Version 5.1
<#
  LLM Server - one-file installer for Windows with an NVIDIA GPU (or, without one, on the CPU).

  Two ways to install:
    * PC mode (default): Windows 10/11, for one PC shared at home or over Tailscale.
      No admin rights needed. Tray icon, shortcuts, optional start before login.
    * Server mode (-ServerMode -Domain chat.example.com): Windows Server (or 10/11) on a
      cloud GPU VM, reached at a public HTTPS address. Run as administrator. Installs two
      Windows services (the server and Caddy for HTTPS), no tray and no shortcuts.

  Installs:
    * Python 3.13 (only if no suitable Python 3.10+ is found; from python.org, no winget needed)
    * The LLM server (web chat + OpenAI/Ollama-compatible API + request queue)
    * The official llama.cpp CUDA engine, a tested release (no NVIDIA GPU, or -Cpu: the CPU engine)
    * A model picked for your GPU's memory (8 GB: Qwen3.5 9B; 16 GB: 9B Q8; 24 GB: 27B;
      40 GB+: 35B-A3B; CPU only: Qwen3.5 4B, or 2B with little RAM, or 9B on 12+ cores and 24 GB+)
      + its vision file for images, and a small embedding model (~140 MB)
    * A watchdog that restarts the server/engine if they crash
    * Server mode: Caddy (automatic HTTPS certificates), WinSW service wrappers, daily backups

  Run it (PC):
    Right-click install.ps1 > "Run with PowerShell"
  or from a terminal:
    powershell -ExecutionPolicy Bypass -File install.ps1
  Server (PowerShell as administrator, after pointing the domain's DNS at the VM):
    powershell -ExecutionPolicy Bypass -File install.ps1 -ServerMode -Domain chat.example.com -DataDir D:\LLMData

  Options (all optional):
    -InstallDir <path>   default: %LOCALAPPDATA%\LLMServer (PC) or C:\LLMServer (server)
    -DataDir <path>      settings, accounts, models, knowledge base, logs, backups. Default: the
                         install folder (PC) or C:\LLMData (server). Use a separate data disk on a VM.
    -Port <n>            default: 8000 (on a server only reachable from the VM itself)
    -Ctx <n>             context length. Default: from GPU memory (kept from an earlier install)
    -Parallel <1..4|6|8>   replies at once. Default: from GPU memory (kept from an earlier install)
    -ModelUrl <url>      a different .gguf to download (default: picked from GPU memory)
    -ApiKey <key>        require this key for the API from other devices
    -Password <pw>       admin sign-in password (12+ characters). Server mode asks if none is set.
    -ListenAll           PC only: allow other devices on your network (set -ApiKey too!)
    -NoStartup           PC only: don't start the server at login
    -NoModel             don't download a model (put a .gguf in the models folder)
    -Cpu                 run the engine on the processor even if there is an NVIDIA GPU
                         (chosen automatically when nvidia-smi isn't found). Much slower than a GPU.
    -Threads <n>         CPU threads for the engine (default: llama.cpp's choice, the physical cores)
    -NoVision            don't download the vision file (no image input; saves ~1 GB VRAM)
    -NoDraft             don't download the draft model (GPUs with 12 GB+ get a small one that speeds up replies)
    -NoEmbeddings        don't download the embedding model (no /v1/embeddings for apps)
    -BackupDir <path>    daily backups go here (default: <DataDir>\backups, or the folder set before);
                         "off" turns daily backups off
    -BackupKeep <n>      backups to keep, default 14 on a server and 7 on a PC
    -NoBackup            don't back up the data before an update
    -EngineTag <bNNNN>   a llama.cpp release tag (default: the tested release)
    Server mode:
    -ServerMode          install as Windows services behind Caddy (HTTPS on ports 80/443)
    -Domain <name>       the public name, e.g. chat.example.com (its DNS A record -> this VM)
    -AcmeEmail <email>   optional: for Let's Encrypt expiry notices
    -ProxyPort <n>       internal port Caddy forwards to, default 8001 (127.0.0.1 only)
    -WinSWSha256 <hash>  only for another -WinSWVersion: the SHA-256 its download must have
    -NoPause             don't wait for Enter at the end (scripts, automated tests); a failed
                         install then exits with code 1
    -CheckOnly           only check this machine (disk space, ports, downloads...) and change nothing

  Running it again updates the server and the engine, and keeps your model and data.
  What it prints is kept in <DataDir>\logs\install.log, without the password and the API key.
#>
param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [int]$Port = 8000,
    [int]$Ctx = 16384,
    [ValidateSet(1, 2, 3, 4, 6, 8)][int]$Parallel = 2,
    [string]$ModelUrl = "",
    [string]$ApiKey = "",
    [string]$Password = "",
    [switch]$ListenAll,
    [switch]$NoStartup,
    [switch]$NoModel,
    [switch]$Cpu,
    [int]$Threads = 0,
    [switch]$NoVision,
    [switch]$NoDraft,
    [switch]$NoEmbeddings,
    [string]$EmbedUrl = "https://huggingface.co/hotchpotch/bekko-embedding-v1-a25m-GGUF/resolve/e66a79ccc629ecce20a9c54c55bf3d5a8d7a4b13/bekko-embedding-v1-a25m-Q8_0.gguf",
    [string[]]$VisionUrls = @(),
    [string]$BackupDir = "",
    [int]$BackupKeep = 0,
    [switch]$NoBackup,
    [switch]$ServerMode,
    [string]$Domain = "",
    [string]$AcmeEmail = "",
    [int]$ProxyPort = 8001,
    [string]$EngineTag = "",
    [string]$WinSWVersion = "v2.12.0",
    [string]$WinSWSha256 = "",
    [switch]$NoPause,
    [switch]$CheckOnly
)

$Given = $PSBoundParameters   # the options of this run (inside a function the name means the function's own)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest much faster
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# Default folders: PC mode installs for the current user; server mode for the machine.
if (-not $InstallDir) {
    if ($ServerMode) { $InstallDir = Join-Path $env:SystemDrive "LLMServer" }
    else { $InstallDir = Join-Path $env:LOCALAPPDATA "LLMServer" }
}
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
if (-not $DataDir) {
    $ptrFile = Join-Path $InstallDir "data-dir.txt"   # an earlier install's choice
    if (Test-Path $ptrFile) { $DataDir = (Get-Content $ptrFile -Raw).Trim() }
}
if (-not $DataDir) {
    if ($ServerMode) { $DataDir = Join-Path $env:SystemDrive "LLMData" } else { $DataDir = $InstallDir }
}
$DataDir = [IO.Path]::GetFullPath($DataDir)

$PAYLOAD = @"
__PAYLOAD__
"@
$PRESETS = '__PRESETS__'   # the models for each amount of memory, from llmserver/models.py: Python may not be installed yet

# ------------------------------------------------------------------ helpers

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan; Write-Log "==> $msg" }
function Info($msg) { Write-Host "    $msg"; Write-Log "    $msg" }
function Warn($msg) { Write-Host "    WARNING: $msg" -ForegroundColor Yellow; Write-Log "    WARNING: $msg" }

# One line of the install log, with the time and without the password, the API key and what follows "?" in a link.
# A log that can't be written never stops the installation. (Start-Transcript would write the whole command line,
# with the password, at the top of its file.)
function Write-Log([string]$text) {
    if (-not $script:LogFile) { return }
    foreach ($secret in $Password, $ApiKey) { if ($secret) { $text = $text.Replace($secret, "(hidden)") } }
    $text = $text -replace '(https?://[^\s?]*)\?\S+', '$1'
    try { [IO.File]::AppendAllText($script:LogFile, "$(Get-Date -Format 'HH:mm:ss') $text`r`n") } catch { }
}

# In front of what a program prints, on the way to the screen or to a variable: writes it to the log too.
filter Add-ToLog {
    if ($_ -is [Management.Automation.ErrorRecord]) { Write-Log $_.Exception.Message; Write-Host $_.Exception.Message }
    else { Write-Log "$_"; $_ }
}

# Runs a program, shows its output, and fails if it fails.
function Invoke-Native {
    param([string]$Exe, [string[]]$ArgList)
    $ErrorActionPreference = "Continue"
    # Python would write into the pipe in the old Windows encoding and stop at many Vietnamese letters in a path.
    $before = $env:PYTHONIOENCODING; $env:PYTHONIOENCODING = "utf-8"
    try { & $Exe @ArgList 2>&1 | Add-ToLog } finally { $env:PYTHONIOENCODING = $before }
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed (exit code $LASTEXITCODE)" }
}

# Downloads with resume support (curl.exe ships with Windows 10 1803+).
function Get-File {
    param([string]$Url, [string]$OutFile)
    $part = "$OutFile.part"
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
        $ErrorActionPreference = "Continue"
        & curl.exe -L --fail --retry 3 --retry-delay 2 -C - -o $part $Url
        if ($LASTEXITCODE -ne 0) {
            Info "Download interrupted, retrying from the start..."
            Remove-Item $part -Force -ErrorAction SilentlyContinue
            & curl.exe -L --fail --retry 3 --retry-delay 2 -o $part $Url
            if ($LASTEXITCODE -ne 0) { throw "Download failed: $Url" }
        }
        $ErrorActionPreference = "Stop"
    } else {
        Invoke-WebRequest $Url -OutFile $part -UseBasicParsing
    }
    Move-Item $part $OutFile -Force
}

# Server mode: the services run under their own accounts, which can't use a Python installed for one user.
function Test-OneUser([string]$Path) {
    return $ServerMode -and $Path.StartsWith("$env:SystemDrive\Users\", [StringComparison]::OrdinalIgnoreCase)
}

function Find-Python {
    $cands = New-Object System.Collections.ArrayList
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "-3.13", "-3.12", "-3.11", "-3.10", "-3") { [void]$cands.Add(@("py", $v)) }
    }
    foreach ($c in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($c.Source -and $c.Source -notlike "*WindowsApps*") { [void]$cands.Add(@($c.Source)) }
    }
    foreach ($n in "Python313", "Python312") { [void]$cands.Add(@((Join-Path $env:ProgramFiles "$n\python.exe"))) }
    foreach ($n in "Python313", "Python312") { [void]$cands.Add(@((Join-Path $env:LOCALAPPDATA "Programs\Python\$n\python.exe"))) }
    $check = "import sys;print(sys.executable if sys.version_info>=(3,10) else '')"
    foreach ($c in $cands) {
        $exe = $c[0]
        $rest = @($c | Select-Object -Skip 1)
        if ($exe -ne "py" -and -not (Test-Path $exe)) { continue }
        try {
            $ErrorActionPreference = "Continue"
            $out = & $exe @rest -c $check 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -and -not (Test-OneUser $out)) { return ([string]$out).Trim() }
        } catch { }
    }
    return $null
}

# Runs Python's own installer, from python.org.
function Install-Python([string]$Version, [string]$Options) {
    $file = Join-Path $env:TEMP "python-$Version-amd64.exe"
    Get-File "https://www.python.org/ftp/python/$Version/python-$Version-amd64.exe" $file
    $sig = Get-AuthenticodeSignature $file
    if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
        Remove-Item $file -Force
        throw "The Python installer's signature isn't valid ($($sig.Status)); not running it."
    }
    $p = Start-Process $file -ArgumentList "/quiet $Options Include_test=0" -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "Python installer failed (exit code $($p.ExitCode))" }
    Remove-Item $file -Force -ErrorAction SilentlyContinue
}

function New-Shortcut {
    param([string]$Path, [string]$ArgList, [string]$Description, [int]$Style = 7,
          [string]$Target = (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"))
    $s = $script:Shell.CreateShortcut($Path)
    $s.TargetPath = $Target
    $s.Arguments = $ArgList
    $s.WorkingDirectory = $InstallDir
    $s.WindowStyle = $Style
    $s.Description = $Description
    $s.Save()
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Runs icacls and fails loudly (permissions are what keep the server's data private).
function Set-Acl2 {
    param([string]$Path, [string[]]$ArgList)
    Invoke-Native "icacls.exe" (@($Path) + $ArgList + @("/Q"))
}

# Makes a folder private to the given accounts: the folder itself gets exactly these grants
# (inheritance from its parent removed), and everything inside is reset to inherit them.
# Don't use "/grant:r ...(OI)(CI)... /T" for this: on files, icacls drops (OI)(CI) grants after
# removing inheritance, which leaves the files with an empty access list (nobody can read them).
function Set-PrivateFolder {
    param([string]$Path, [string[]]$Grants)
    Set-Acl2 $Path (@("/inheritance:r", "/grant:r") + $Grants)
    if (Get-ChildItem -LiteralPath $Path -Force | Select-Object -First 1) {
        Set-Acl2 (Join-Path $Path "*") @("/reset", "/T", "/C")
    }
}

# "huggingface.co/<owner>/<repo>/resolve/..." -> "<owner>__<repo>" (the model manager's folder names)
function Get-RepoFolder([string]$Url) {
    if ($Url -match '^https://huggingface\.co/([^/]+)/([^/]+)/resolve/') { return "$($Matches[1])__$($Matches[2])" }
    return ""
}

# Stops if a download isn't the file it should be. No hash: a release chosen with -EngineTag.
function Confirm-Sha256([string]$File, [string]$Want) {
    if (-not $Want) { Info "No known checksum for this engine file; not checked."; return }
    if ((Get-FileHash $File -Algorithm SHA256).Hash -ne $Want.ToUpper()) {
        throw "The engine download failed its checksum; not installing it."
    }
}

# The llama.cpp build to use: the tested one, unless -EngineTag names another or a newer one is installed.
function Select-Engine([string]$Py, [string]$App, [string]$Device, [int]$DriverMajor) {
    $versionFile = Join-Path $InstallDir "engine\VERSION.txt"
    $pickArgs = @($App, "engine-pick", "--os", "windows", "--device", $Device, "--driver-major", "$DriverMajor")
    if ($EngineTag) { $pickArgs += @("--tag", $EngineTag) }
    elseif ((Find-Engine) -and (Test-Path $versionFile)) { $pickArgs += @("--installed", (Get-Content $versionFile -Raw).Trim()) }
    return (Invoke-Native $Py $pickArgs | Out-String) | ConvertFrom-Json
}

function Find-Engine([string]$Dir = (Join-Path $InstallDir "engine")) {
    return Get-ChildItem $Dir -Recurse -Filter "llama-server.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
}

function Test-EngineInstalled([string]$Label) {
    $versionFile = Join-Path $InstallDir "engine\VERSION.txt"
    return [bool]((Find-Engine) -and (Test-Path $versionFile) -and ((Get-Content $versionFile -Raw).Trim() -eq $Label))
}

# NVIDIA's three runtime files of the installed engine, if it was built for the same CUDA version.
# They are 400 MB, and the same files in every llama.cpp release for that version.
function Find-CudaFiles([string]$Label) {
    $exe = Find-Engine; $versionFile = Join-Path $InstallDir "engine\VERSION.txt"
    if (-not $exe -or -not (Test-Path $versionFile)) { return }
    if (((Get-Content $versionFile -Raw).Trim() -split " ")[1] -ne ($Label -split " ")[1]) { return }
    $files = @(Get-ChildItem $exe.DirectoryName -File | Where-Object { $_.Name -match "^(cudart|cublas|cublasLt)64_\d+\.dll$" })
    if ($files.Count -eq 3) { return $files }
}

# Downloads, checks and unpacks an engine into its own folder. The installed one isn't touched.
function Get-Engine($Pick, [string]$Dest) {
    $cuda = @(if ($Pick.cudart) { Find-CudaFiles $Pick.label })
    if ($cuda) { Info "Downloading llama.cpp $($Pick.label) (about 230 MB; NVIDIA's files are already here)..." }
    elseif ($Pick.cudart) { Info "Downloading llama.cpp $($Pick.label) (about 640 MB)..." }
    else { Info "Downloading llama.cpp $($Pick.label) (about 30-60 MB)..." }
    $tmp = Join-Path $env:TEMP "llmserver-engine"
    foreach ($d in $tmp, $Dest) {
        if (Test-Path $d) { Remove-Item $d -Recurse -Force }
        New-Item -ItemType Directory $d | Out-Null
    }
    Get-File $Pick.main (Join-Path $tmp "main.zip")
    Confirm-Sha256 (Join-Path $tmp "main.zip") $Pick.main_sha256
    if ($Pick.cudart -and -not $cuda) {
        Get-File $Pick.cudart (Join-Path $tmp "cudart.zip")
        Confirm-Sha256 (Join-Path $tmp "cudart.zip") $Pick.cudart_sha256
    }
    Expand-Archive (Join-Path $tmp "main.zip") -DestinationPath $Dest -Force
    $exe = Find-Engine $Dest
    if (-not $exe) { throw "llama-server.exe was not found in the downloaded engine." }
    # CUDA runtime DLLs go next to llama-server.exe
    if ($cuda) { $cuda | Copy-Item -Destination $exe.DirectoryName }
    elseif ($Pick.cudart) { Expand-Archive (Join-Path $tmp "cudart.zip") -DestinationPath $exe.DirectoryName -Force }
    Set-Content (Join-Path $Dest "VERSION.txt") $Pick.label
    Remove-Item $tmp -Recurse -Force
}

# Renames a folder. Windows can hold a program's files for a moment after it has ended.
function Move-Folder([string]$From, [string]$To) {
    for ($i = 0; ; $i++) {
        try { [IO.Directory]::Move($From, $To); return }
        catch { if ($i -ge 20) { throw }; Start-Sleep -Milliseconds 500 }
    }
}

# Puts a downloaded engine in place by renaming; the old one comes back if that fails.
function Switch-Engine([string]$New) {
    $dir = Join-Path $InstallDir "engine"; $old = "$dir.replaced"
    if (Test-Path $old) { Remove-Item $old -Recurse -Force }
    if (Test-Path $dir) { Move-Folder $dir $old }
    try { Move-Folder $New $dir }
    catch { if (Test-Path $old) { Move-Folder $old $dir }; throw }
}

# Asks rollback.py about the server: --wait-idle, --wait-page or --wait-healthy.
function Test-Server([string]$Python, [string]$Stage, [string]$Question, [int]$Port, [switch]$Restoring) {
    $ErrorActionPreference = "Continue"
    $options = @("--check-model", $DataDir)
    if ($Restoring) { $options += "--restoring" }
    & $Python -I (Join-Path $Stage "rollback.py") $Question $Port @options 2>&1 | Add-ToLog | Out-Host
    return ($LASTEXITCODE -eq 0)
}

# PC mode: a helper keeps the server's port open during the update, so requests wait for the new version instead
# of failing (llmserver\handover.py; on a server Caddy does this). True once running replies are done too.
function Invoke-Handover([string]$Python, [string]$Stage, [string]$Action, [string]$Logs) {
    $tool = @((Join-Path $Stage "app\llmserver\handover.py"), (Join-Path $InstallDir "app\llmserver\handover.py")) |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $tool -or -not (Test-Path $Logs)) { return $false }
    $ErrorActionPreference = "Continue"
    $kind = if ($ServerMode) { "service" } else { "desktop" }
    & $Python -I $tool $Action $Logs $PID $kind | Out-Host
    return ($LASTEXITCODE -eq 0)
}

# Stops the server and tray. In server mode Caddy keeps running: it holds visitors' requests meanwhile.
# -KeepEngines: the model stays loaded for the new version, if the port's helper has the engines.
function Stop-Running([string]$Stage, [switch]$KeepEngines) {
    if (Get-Service -Name "LLMServer" -ErrorAction SilentlyContinue) {
        Step "Stopping the LLMServer service (updating)"
        Stop-Service -Name "LLMServer" -Force -ErrorAction SilentlyContinue
    }
    $script = Join-Path $InstallDir "stop.ps1"
    if (Test-Path $script) {
        Step "Stopping the running server (updating)"
        $new = Join-Path $Stage "stop.ps1"   # the installed one may be older and slower
        if (Test-Path $new) { Copy-Item $new $script -Force }
        $ErrorActionPreference = "Continue"
        & $script -All -KeepEngines:$KeepEngines | Out-Null
        $ErrorActionPreference = "Stop"
    }
}

function Start-Supervisor {
    Start-Process -FilePath (Join-Path $InstallDir "venv\Scripts\pythonw.exe") `
        -ArgumentList "`"$(Join-Path $InstallDir 'app\supervise.py')`"" -WorkingDirectory $InstallDir
}

function Start-Tray([string]$Options = "") {
    Start-Process -FilePath (Join-Path $InstallDir "venv\Scripts\pythonw.exe") `
        -ArgumentList "`"$(Join-Path $InstallDir 'app\tray.py')`" $Options" -WorkingDirectory $InstallDir
}

# After a failed update: the app, engine, packages and settings from before it, started again.
function Undo-Update([string]$Python, [string]$Stage, [string]$VenvPy) {
    Step "The update failed; going back to the previous version"
    Stop-Running $Stage
    Invoke-Native $Python @("-I", (Join-Path $Stage "rollback.py"), "--undo-staged", $DataDir)
    $tool = Join-Path $Stage "failed\packages.py"
    if (Test-Path $tool) {
        try { Invoke-Native $VenvPy @("-I", $tool, "restore") }
        catch { Warn "The Python packages could not be put back; the previous version runs with the new ones." }
    }
    if ($ServerMode) { Start-Service -Name "LLMServer" } else { Start-Supervisor }
}

# Starts the install log. It moves to the data folder once that exists.
function Start-Log {
    $script:LogFile = Join-Path $env:TEMP "llmserver-install-$PID.log"
    Remove-Item $script:LogFile -Force -ErrorAction SilentlyContinue
    $shown = foreach ($k in $Given.Keys) { "-$k $(if ($k -in 'Password', 'ApiKey') { '(hidden)' } else { $Given[$k] })" }
    Write-Log "$(Get-Date -Format 'yyyy-MM-dd'), Windows $([Environment]::OSVersion.Version), PowerShell $($PSVersionTable.PSVersion)"
    Write-Log "Options: $shown"
    if ($PSCommandPath) { Write-Log "Installer SHA-256: $((Get-FileHash $PSCommandPath -Algorithm SHA256).Hash.ToLower())" }
}

# The last four logs are kept, as install.log, install.log.1 to .3.
function Move-Log([string]$LogsDir) {
    $dest = Join-Path $LogsDir "install.log"
    try {
        foreach ($i in 2, 1) { if (Test-Path "$dest.$i") { Move-Item "$dest.$i" "$dest.$($i + 1)" -Force } }
        if (Test-Path $dest) { Move-Item $dest "$dest.1" -Force }
        Move-Item $script:LogFile $dest -Force
        $script:LogFile = $dest
    } catch { }     # it stays where it is
}

# ------------------------------------------------------------------ checks before anything changes

function Add-Problem($msg) {
    $script:Problems++
    Write-Host "    PROBLEM: $msg" -ForegroundColor Red
    Write-Log "    PROBLEM: $msg"
}

# The folder itself, or the nearest one above it that exists ("" for a drive that isn't there).
function Find-Existing([string]$Path) {
    while ($Path -and -not (Test-Path -LiteralPath $Path -PathType Container)) { $Path = Split-Path $Path -Parent }
    return $Path
}

function Test-CanWrite([string]$Path) {
    $dir = Find-Existing $Path
    if (-not $dir) { return $false }
    $probe = Join-Path $dir (".llmserver-" + [Guid]::NewGuid().ToString("N"))
    try { [IO.File]::Create($probe, 1, [IO.FileOptions]::DeleteOnClose).Close(); return $true } catch { return $false }
}

# Adds up what is needed, per disk. A network folder has no size here.
function Add-Space([string]$Path, [double]$MB) {
    $root = [IO.Path]::GetPathRoot([IO.Path]::GetFullPath($Path))
    if (-not $root.StartsWith("\\")) { $script:Need[$root] = [double]$script:Need[$root] + $MB }
}

function Get-FreeMB([string]$Root) { return [Math]::Floor((New-Object IO.DriveInfo $Root).AvailableFreeSpace / 1MB) }

# Status and size in bytes of a download, 0 where unknown. Status 0: nothing answered.
function Get-UrlInfo([string]$Url) {
    $status = 0; $size = [long]0
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
        $ErrorActionPreference = "Continue"
        foreach ($line in @(& curl.exe -sIL --max-time 20 --retry 2 --retry-delay 1 $Url 2>$null)) {
            if ($line -match '^HTTP/\S+ (\d+)') { $status = [int]$Matches[1]; $size = 0 }     # after a redirect: the last one counts
            elseif ($line -match '^content-length: *(\d+)') { $size = [long]$Matches[1] }
        }
    } else {
        try {
            $r = Invoke-WebRequest $Url -Method Head -UseBasicParsing -TimeoutSec 20
            $status = [int]$r.StatusCode; $size = [long]([string]$r.Headers["Content-Length"])
        } catch { if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode } }
    }
    return @{ Status = $status; Size = $size }
}

# Plans the download of a model file: "" if it can be downloaded or is there already, else the reason why not.
function Add-Download([string]$Url, [string]$Folder) {
    $file = Join-Path $Folder ([IO.Path]::GetFileName(([uri]$Url).AbsolutePath))
    if (Test-Path -LiteralPath $file) { return "" }
    $info = Get-UrlInfo $Url
    if ($info.Status -eq 0) { return "$(([uri]$Url).Host) can't be reached from this machine" }
    if ($info.Status -in 401, 403, 404, 410) { return "$(($Url -split '\?')[0]) isn't there (HTTP $($info.Status))" }
    $size = $info.Size
    if (Test-Path -LiteralPath "$file.part") { $size -= (Get-Item -LiteralPath "$file.part").Length }
    if ($size -gt 0) { Add-Space $Folder ($size / 1MB); $script:Downloads += $size / 1MB }
    return ""
}

function Get-PortUser([int]$PortNow) {
    $busy = @(Get-NetTCPConnection -LocalPort $PortNow -State Listen -ErrorAction SilentlyContinue)
    if (-not $busy) { return "" }
    $name = (Get-Process -Id $busy[0].OwningProcess -ErrorAction SilentlyContinue).ProcessName
    return "$name (process $($busy[0].OwningProcess))"
}

# $Ours: the running copy's port, before this update
function Test-FreePort([int]$PortNow, [int]$Ours, [string]$Advice) {
    if ($PortNow -eq $Ours) { return }
    $user = Get-PortUser $PortNow
    if ($user) { Add-Problem "Port $PortNow is already used by another program: $user. $Advice" }
}

function Test-HasPassword($Config) { return [bool]($Config -and $Config.password_hash) }

# The models: that they are there, and how big they are. The same choices as in Install-LLMServer, 2e to 2h.
function Test-Downloads($Earlier, [string]$Device, [double]$MemoryGB, [int]$Cores) {
    $models = Join-Path $DataDir "models"
    $kept = -not $ModelUrl -and $Earlier -and $Earlier.model -and (Test-Path -LiteralPath ([string]$Earlier.model))
    if (-not $NoModel -and -not $kept) {
        $preset = ($PRESETS | ConvertFrom-Json).$Device |
            Where-Object { $MemoryGB -ge $_.min_gb - 0.5 -and [Math]::Max(1, $Cores) -ge $_.cores } | Select-Object -First 1
        $tries = @($preset.model_url, $preset.fallback_url); $vision = @($preset.vision_urls); $draft = [string]$preset.draft_url
        if ($ModelUrl) { $tries = @($ModelUrl); $vision = @(); $draft = "" }
        if ($VisionUrls) { $vision = $VisionUrls }
        foreach ($u in $tries) {
            $folder = $models
            if (Get-RepoFolder $u) { $folder = Join-Path $models (Get-RepoFolder $u) }
            $why = Add-Download $u $folder
            if (-not $why) { break }
        }
        if ($why) { Add-Problem "The model can't be downloaded: $why."; return }
        if (-not $NoVision) { foreach ($u in $vision) { if (-not (Add-Download $u $folder)) { break } } }
        if (-not $NoDraft -and $draft) { [void](Add-Download $draft (Join-Path $models (Get-RepoFolder $draft))) }
    }
    $embedKept = $Earlier -and $Earlier.embed_model -and (Test-Path -LiteralPath ([string]$Earlier.embed_model))
    if (-not $NoEmbeddings -and -not $embedKept) { [void](Add-Download $EmbedUrl (Join-Path $models "embeddings")) }     # goes on without it
}

# What would only stop the installation after long downloads, or halfway through. Changes nothing.
function Test-Machine($Earlier, [string]$Device, [double]$MemoryGB, [int]$Cores) {
    Step "Checking this machine"
    $script:Problems = 0; $script:Downloads = 0; $script:Need = @{}
    $installed = Test-Path (Join-Path $InstallDir "stop.ps1")

    # --- Password
    if ($Password) { if ($Password.Length -lt 12) { Add-Problem "-Password needs at least 12 characters." } }
    elseif ($ServerMode -and [Console]::IsInputRedirected -and -not (Test-HasPassword $Earlier)) {
        Add-Problem "No terminal to ask for the admin password: add -Password."
    }

    # --- Folders and models
    if ($NoModel -and -not (Get-ChildItem (Join-Path $DataDir "models") -Filter "*.gguf" -Recurse -Depth 1 -ErrorAction SilentlyContinue)) {
        Add-Problem "No .gguf model in $(Join-Path $DataDir 'models'). Copy one there, or leave out -NoModel."
    }
    $backups = $BackupDir
    if (-not $backups -and $Earlier) { $backups = [string]$Earlier.backup_dir }
    foreach ($d in @($InstallDir, $DataDir, $backups, $env:TEMP) | Where-Object { $_ -and $_ -ne "off" } | Select-Object -Unique) {
        if (-not (Test-CanWrite $d)) { Add-Problem "You can't write to $d. Choose another folder, or change who may write there." }
    }

    # --- Ports
    $portNow = $Port; $oldPort = 0; $oldProxy = 0
    if (-not $Given.ContainsKey("Port") -and $Earlier -and $Earlier.port) { $portNow = [int]$Earlier.port }
    if ($installed) { $oldPort = $Port; if ($Earlier) { $oldPort = [int]$Earlier.port; $oldProxy = [int]$Earlier.proxy_port } }
    $worker = 8002
    if ($env:LLM_MCP_WORKER_PORT) { $worker = [int]$env:LLM_MCP_WORKER_PORT }
    if ($Earlier -and $null -ne $Earlier.mcp_worker_port) { $worker = [int]$Earlier.mcp_worker_port }
    if ($worker -lt 0 -or $worker -gt 65535) { Add-Problem "The Office worker port must be between 0 and 65535." }
    if ($worker -and ($worker -eq $portNow -or ($ServerMode -and $worker -eq $ProxyPort))) {
        Add-Problem "Port $worker is reserved for the Office worker. Choose a different API or proxy port."
    }
    Test-FreePort $portNow $oldPort "Stop it, or choose another port with -Port."
    if ($ServerMode) {
        Test-FreePort $ProxyPort $oldProxy "Stop it, or choose another port with -ProxyPort."
        if (-not (Get-Service -Name "LLMCaddy" -ErrorAction SilentlyContinue)) {
            foreach ($p in 80, 443) { Test-FreePort $p 0 "HTTPS (Caddy) needs it: stop that program, e.g. IIS." }
        }
        try { [void][Net.Dns]::GetHostAddresses($Domain) }
        catch { Warn "$Domain doesn't resolve yet. Point its DNS A record at this VM's public IP, or HTTPS won't work." }
    }

    # --- Downloads and disk space. Program files: measured with llama.cpp b13528 and Python 3.12, rounded up.
    Add-Space $InstallDir $(if ($installed) { 300 } else { 1000 })
    Add-Space $InstallDir $(if ($Device -eq "cpu") { 100 } else { 900 })
    Add-Space $env:TEMP $(if ($Device -eq "cpu") { 50 } else { 700 })
    Test-Downloads $Earlier $Device $MemoryGB $Cores
    foreach ($root in @($script:Need.Keys | Sort-Object)) {
        try { $free = Get-FreeMB $root } catch { continue }     # a drive that isn't there is a problem already
        $mb = [Math]::Ceiling($script:Need[$root])
        if ($free -lt $mb) { Add-Problem "Not enough space on ${root}: $mb MB needed, $free MB free." }
        else { Info "Disk ${root}: about $mb MB needed, $free MB free" }
    }
    if ($script:Downloads) { Info "Models to download: $([Math]::Ceiling($script:Downloads)) MB" }
    if ($script:Problems) { throw "$($script:Problems) problem(s) found (see above). If a server was running, it still is: nothing was changed." }
    Info "No problems found."
}

function ConvertFrom-Secure($Secure) { return (New-Object Net.NetworkCredential "", $Secure).Password }

# Asked before the downloads, so nobody has to wait for the question.
function Read-Password {
    Step "Choose the admin password (you sign in as 'admin' with it)"
    Info "At least 12 characters. It isn't shown while you type."
    while ($true) {
        $new = ConvertFrom-Secure (Read-Host "    New password" -AsSecureString)
        if ($new.Length -lt 12) { Info "Too short, try again."; continue }
        if ((ConvertFrom-Secure (Read-Host "    Repeat it" -AsSecureString)) -ceq $new) { return $new }
        Info "They don't match, try again."
    }
}

# A GitHub release's assets ("latest" or a tag).
function Get-Release([string]$Repo, [string]$Tag) {
    $headers = @{ "User-Agent" = "llm-server-installer"; "Accept" = "application/vnd.github+json" }
    $u = "https://api.github.com/repos/$Repo/releases/latest"
    if ($Tag) { $u = "https://api.github.com/repos/$Repo/releases/tags/$Tag" }
    return Invoke-RestMethod $u -Headers $headers
}


# ------------------------------------------------------------------ server mode

# Downloads the WinSW service wrapper (one exe per service, with an XML file of the same name).
# The latest release's tag: from GitHub's API or, if that refuses (it limits requests per address), from
# where its web page redirects to. "" if neither answers.
function Get-LatestTag([string]$Repo) {
    try { return [string](Get-Release $Repo "").tag_name } catch { }
    try {
        $req = [Net.HttpWebRequest]::Create("https://github.com/$Repo/releases/latest")
        $req.AllowAutoRedirect = $false
        $req.UserAgent = "llm-server-installer"
        $req.Timeout = 30000
        $res = $req.GetResponse()
        $to = [string]$res.Headers["Location"]
        $res.Close()
        if ($to -match '/releases/tag/([^/]+)$') { return $Matches[1] }
    } catch { }
    return ""
}

function Get-WinSW([string]$Dest) {
    $known = @($WinSWSha256 | Where-Object { $_ })
    if (-not $known -and $WinSWVersion -eq "v2.12.0") {   # WinSW-x64.exe, WinSW.NET461.exe
        $known = "05b82d46ad331cc16bdc00de5c6332c1ef818df8ceefcd49c726553209b3a0da",
                 "b5066b7bbdfba1293e5d15cda3caaea88fbeab35bd5b38c41c913d492aadfc4f"
    }
    $cache = Join-Path $env:TEMP "llmserver-winsw-$WinSWVersion.exe"
    if ($known -and (Test-Path $cache) -and (Get-FileHash $cache -Algorithm SHA256).Hash -notin $known) { Remove-Item $cache -Force }
    if (-not (Test-Path $cache)) {
        $base = "https://github.com/winsw/winsw/releases/download/$WinSWVersion"
        try { Get-File "$base/WinSW-x64.exe" $cache }
        catch { Get-File "$base/WinSW.NET461.exe" $cache }   # needs .NET Framework 4.6.1 (built in)
    }
    $hash = (Get-FileHash $cache -Algorithm SHA256).Hash
    if ($known -and $hash -notin $known) {
        Remove-Item $cache -Force
        throw "The WinSW download failed its checksum (got $hash); not installing it."
    }
    if ($known) { Info "WinSW $WinSWVersion (checksum ok)" } else { Info "No known checksum for WinSW $WinSWVersion; not checked. SHA-256: $hash" }
    Copy-Item $cache $Dest -Force
}

function Escape-Xml([string]$t) { return [Security.SecurityElement]::Escape($t) }

# Writes a WinSW XML file and (re)installs the service to run as its own virtual account
# ("NT SERVICE\<id>"): no password, and it can only touch what it is given access to.
function Install-WrappedService {
    param([string]$Wrapper, [string]$Id, [string]$DisplayName, [string]$Description,
          [string]$Exe, [string]$Arguments, [string]$WorkDir, [string]$LogDir, [hashtable]$EnvVars)
    $envXml = ""
    foreach ($k in $EnvVars.Keys) { $envXml += "  <env name=`"$(Escape-Xml $k)`" value=`"$(Escape-Xml ([string]$EnvVars[$k]))`"/>`r`n" }
    $xml = @"
<service>
  <id>$Id</id>
  <name>$(Escape-Xml $DisplayName)</name>
  <description>$(Escape-Xml $Description)</description>
  <executable>$(Escape-Xml $Exe)</executable>
  <arguments>$(Escape-Xml $Arguments)</arguments>
  <workingdirectory>$(Escape-Xml $WorkDir)</workingdirectory>
$envXml  <startmode>Automatic</startmode>
  <delayedAutoStart>true</delayedAutoStart>
  <onfailure action="restart" delay="10 sec"/>
  <onfailure action="restart" delay="1 min"/>
  <onfailure action="restart" delay="5 min"/>
  <resetfailure>1 hour</resetfailure>
  <stopparentprocessfirst>true</stopparentprocessfirst>
  <stoptimeout>30 sec</stoptimeout>
  <logpath>$(Escape-Xml $LogDir)</logpath>
  <log mode="roll-by-size">
    <sizeThreshold>10240</sizeThreshold>
    <keepFiles>5</keepFiles>
  </log>
</service>
"@
    $xmlPath = [IO.Path]::ChangeExtension($Wrapper, ".xml")
    if ((Get-Service -Name $Id -ErrorAction SilentlyContinue) -and (Test-Path $xmlPath) -and
        ((Get-Content $xmlPath -Raw).Trim() -eq $xml.Trim())) { return }   # already installed like this
    Set-Content $xmlPath $xml -Encoding UTF8
    if (Get-Service -Name $Id -ErrorAction SilentlyContinue) {
        Stop-Service -Name $Id -Force -ErrorAction SilentlyContinue
        $ErrorActionPreference = "Continue"
        & $Wrapper uninstall | Out-Null
        $ErrorActionPreference = "Stop"
        for ($i = 0; $i -lt 20 -and (Get-Service -Name $Id -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
    }
    Invoke-Native $Wrapper @("install")
    Invoke-Native "sc.exe" @("config", $Id, "obj=", "NT SERVICE\$Id")
}

# Server mode: downloads Caddy and the service wrapper into the staging folder, before the server stops.
function Get-ServerParts([string]$Stage) {
    # --- Caddy (HTTPS with automatic certificates) -------------------------
    Step "Getting Caddy (HTTPS with automatic certificates)"
    $caddyDir = Join-Path $InstallDir "caddy"
    $caddyExe = Join-Path $caddyDir "caddy.exe"
    $caddyVer = Join-Path $caddyDir "VERSION.txt"
    $have = ""
    if ((Test-Path $caddyExe) -and (Test-Path $caddyVer)) { $have = (Get-Content $caddyVer -Raw).Trim() }
    $tag = Get-LatestTag "caddyserver/caddy"
    if (-not $tag -and -not $have) { throw "Could not reach GitHub to find Caddy's latest release. Try again later." }
    if (-not $tag) { Warn "Could not look for a newer Caddy (GitHub didn't answer); keeping $have." }
    elseif ($tag -eq $have) { Info "Caddy $tag is already installed." }
    else {
        $zipName = "caddy_$($tag.TrimStart('v'))_windows_amd64.zip"
        $base = "https://github.com/caddyserver/caddy/releases/download/$tag"
        $tmp = Join-Path $env:TEMP "llmserver-caddy"
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        New-Item -ItemType Directory $tmp | Out-Null
        $zipFile = Join-Path $tmp $zipName
        Get-File "$base/$zipName" $zipFile
        Get-File "$base/caddy_$($tag.TrimStart('v'))_checksums.txt" (Join-Path $tmp "sums.txt")
        $want = $null
        foreach ($line in (Get-Content (Join-Path $tmp "sums.txt"))) {
            $parts = $line -split '\s+'
            if ($parts.Count -ge 2 -and $parts[1] -eq $zipName) { $want = $parts[0] }
        }
        $got = (Get-FileHash $zipFile -Algorithm SHA512).Hash
        if (-not $want -or $got -ne $want.ToUpper()) { throw "Caddy download failed its checksum; not installing it." }
        Expand-Archive $zipFile -DestinationPath $tmp -Force
        New-Item -ItemType Directory -Force (Join-Path $Stage "caddy") | Out-Null
        Copy-Item (Join-Path $tmp "caddy.exe") (Join-Path $Stage "caddy")
        Set-Content (Join-Path $Stage "caddy\VERSION.txt") $tag
        Remove-Item $tmp -Recurse -Force
        Info "Caddy $tag (checksum ok)"
    }
    Get-WinSW (Join-Path $Stage "winsw.exe")
}

function Test-SameFile([string]$A, [string]$B) {
    return (Test-Path $A) -and (Test-Path $B) -and ((Get-FileHash $A).Hash -eq (Get-FileHash $B).Hash)
}

function Install-ServerParts {
    param([string]$Stage, [string]$VenvPy, [int]$Port)

    # --- Caddy: its service only stops if something about it changed ---------
    Step "Setting up HTTPS (Caddy)"
    $caddyDir = Join-Path $InstallDir "caddy"
    New-Item -ItemType Directory -Force $caddyDir | Out-Null
    $caddyExe = Join-Path $caddyDir "caddy.exe"
    $newCaddy = Join-Path $Stage "caddy\caddy.exe"
    $changed = Test-Path $newCaddy

    # Caddyfile: one site, HTTPS only, the server's proxy port behind it.
    $emailLine = ""
    if ($AcmeEmail) { $emailLine = "`temail $AcmeEmail`r`n" }
    $caddyfile = "{`r`n`tadmin off`r`n$emailLine`tservers {`r`n`t`tprotocols h1 h2`r`n`t}`r`n}`r`n`r`n" +
        "$Domain {`r`n" +
        "`tencode zstd gzip`r`n" +
        "`theader {`r`n" +
        "`t`tStrict-Transport-Security `"max-age=31536000`"`r`n" +
        "`t`tX-Content-Type-Options nosniff`r`n" +
        "`t`tReferrer-Policy strict-origin-when-cross-origin`r`n" +
        "`t`t-Server`r`n" +
        "`t}`r`n" +
        "`treverse_proxy 127.0.0.1:$ProxyPort {`r`n" +
        "`t`theader_up X-Forwarded-For {remote_host}`r`n" +
        "`t`tflush_interval -1`r`n" +
        "`t`tlb_try_duration 45s`r`n" +      # an update or restart: visitors wait instead of getting an error
        "`t`tlb_try_interval 500ms`r`n" +
        "`t}`r`n" +
        "}`r`n"
    $caddyfilePath = Join-Path $caddyDir "Caddyfile"
    if (-not (Test-Path $caddyfilePath) -or [IO.File]::ReadAllText($caddyfilePath) -ne $caddyfile) { $changed = $true }
    $check = Join-Path $Stage "Caddyfile"
    [IO.File]::WriteAllText($check, $caddyfile)
    $checkExe = $caddyExe
    if (Test-Path $newCaddy) { $checkExe = $newCaddy }
    Invoke-Native $checkExe @("validate", "--config", $check, "--adapter", "caddyfile")

    # --- Services -----------------------------------------------------------
    Step "Installing the Windows services (LLMServer and LLMCaddy)"
    $caddyData = Join-Path $DataDir "caddy"
    foreach ($d in (Join-Path $caddyData "data"), (Join-Path $caddyData "config"), (Join-Path $caddyData "logs")) {
        New-Item -ItemType Directory -Force $d | Out-Null
    }
    $llmWrapper = Join-Path $InstallDir "llmserver-service.exe"
    $caddyWrapper = Join-Path $caddyDir "caddy-service.exe"
    $newWrapper = Join-Path $Stage "winsw.exe"
    if (-not (Test-SameFile $newWrapper $caddyWrapper)) { $changed = $true }
    if (-not (Get-Service -Name "LLMCaddy" -ErrorAction SilentlyContinue)) { $changed = $true }
    if ($changed) {
        Stop-Service -Name "LLMCaddy" -Force -ErrorAction SilentlyContinue
        if (Test-Path $newCaddy) {
            Copy-Item $newCaddy $caddyExe -Force
            Copy-Item (Join-Path $Stage "caddy\VERSION.txt") $caddyDir -Force
        }
        [IO.File]::WriteAllText($caddyfilePath, $caddyfile)
        Copy-Item $newWrapper $caddyWrapper -Force
    }
    if (-not (Test-SameFile $newWrapper $llmWrapper)) { Copy-Item $newWrapper $llmWrapper -Force }

    Install-WrappedService -Wrapper $llmWrapper -Id "LLMServer" -DisplayName "LLM Server" `
        -Description "Self-hosted LLM server (chat + API) with its llama.cpp engine; watchdog included." `
        -Exe $VenvPy -Arguments "`"$(Join-Path $InstallDir 'app\supervise.py')`"" -WorkDir $DataDir `
        -LogDir (Join-Path $DataDir "logs") -EnvVars @{ "LLM_SERVICE" = "1"; "LLM_DATA_DIR" = $DataDir }
    Install-WrappedService -Wrapper $caddyWrapper -Id "LLMCaddy" -DisplayName "LLM Server HTTPS (Caddy)" `
        -Description "Caddy: HTTPS for https://$Domain with automatic certificates, forwarding to the LLM server." `
        -Exe $caddyExe -Arguments "run --config `"$caddyfilePath`" --adapter caddyfile" -WorkDir $caddyDir `
        -LogDir (Join-Path $caddyData "logs") `
        -EnvVars @{ "XDG_DATA_HOME" = (Join-Path $caddyData "data"); "XDG_CONFIG_HOME" = (Join-Path $caddyData "config") }

    # --- Permissions: the program folder read-only to the services; the data private to them ---
    Step "Setting folder permissions"
    $admins = "*S-1-5-32-544"; $system = "*S-1-5-18"; $users = "*S-1-5-32-545"
    Set-PrivateFolder $InstallDir @("${admins}:(OI)(CI)F", "${system}:(OI)(CI)F",
        "${users}:(OI)(CI)RX", "NT SERVICE\LLMServer:(OI)(CI)RX", "NT SERVICE\LLMCaddy:(OI)(CI)RX")
    Set-PrivateFolder $DataDir @("${admins}:(OI)(CI)F", "${system}:(OI)(CI)F", "NT SERVICE\LLMServer:(OI)(CI)M")
    # Caddy's certificates: also its service account (added on the folder, inherited by what's inside)
    Set-Acl2 $caddyData @("/grant", "NT SERVICE\LLMCaddy:(OI)(CI)M")
    $cfgObj = Get-Content (Join-Path $DataDir "config.json") -Raw | ConvertFrom-Json
    $backups = [string]$cfgObj.backup_dir
    if ($backups -and -not ($backups + "\").StartsWith($DataDir.TrimEnd("\") + "\", [StringComparison]::OrdinalIgnoreCase)) {
        Set-Acl2 $backups @("/inheritance:r", "/grant:r", "${admins}:(OI)(CI)F", "${system}:(OI)(CI)F", "NT SERVICE\LLMServer:(OI)(CI)M")
        # It may hold other files too: only the permissions of ours are set again.
        foreach ($f in Get-ChildItem -LiteralPath $backups -Filter "llm-backup-*" -Force) { Set-Acl2 $f.FullName @("/reset", "/T", "/C") }
    }

    # --- Start: the server first, the rest of the setup doesn't hold it up ---
    Step "Starting the services"
    Start-Service -Name "LLMServer"
    if ($changed) {
        # --- Windows Firewall: HTTPS (443) and the certificate check (80), nothing else ---
        Step "Opening ports 80 and 443 in Windows Firewall (for Caddy only)"
        Remove-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -Direction Inbound -Action Allow -Protocol TCP `
            -LocalPort 80, 443 -Program $caddyExe -Profile Any | Out-Null
        Info "Also allow TCP 80 and 443 in your cloud provider's firewall, and limit Remote Desktop to your own IP."

        $dns = $null
        try { $dns = Resolve-DnsName $Domain -Type A -ErrorAction Stop | Where-Object { $_.Type -eq "A" } } catch { }
        if ($dns) { Info "$Domain points at: $(($dns | ForEach-Object { $_.IPAddress }) -join ', ')" }
        else { Warn "$Domain doesn't resolve yet. Point its DNS A record at this VM's public IP; Caddy keeps retrying the certificate." }
    }
    Start-Service -Name "LLMCaddy"
    if ((Get-Service -Name "LLMCaddy").Status -ne "Running") {
        Warn "HTTPS (the LLMCaddy service) stopped. Is port 80 or 443 used by another program, such as IIS? See $(Join-Path $caddyData 'logs')."
    }
}

function Show-ServerDone([int]$Port) {
    $url = "http://127.0.0.1:$Port"
    $cfgObj = Get-Content (Join-Path $DataDir "config.json") -Raw | ConvertFrom-Json
    Write-Host ""
    Write-Host "Done! Chat at https://$Domain  (sign in as 'admin')" -ForegroundColor Green
    Info "The first visit can take a minute while Caddy gets the HTTPS certificate."
    Info "The model takes about 1-3 minutes to load after each start."
    Info "On this VM itself (Remote Desktop): $url  (admin without signing in)"
    Info "API for apps: https://$Domain/v1  (create a key: Settings > Apps and devices)"
    $backups = "off"
    if ($cfgObj.backup_dir) { $backups = "$($cfgObj.backup_dir) (daily at 03:00, keeps $($cfgObj.backup_keep))" }
    Info "Data: $DataDir   Backups: $backups"
    Info "Services: Get-Service LLMServer, LLMCaddy  (Restart-Service LLMServer after editing config.json)"
}

# ------------------------------------------------------------------ install

# An update keeps the password, app keys and settings, so it must not go on without them.
function Read-EarlierConfig([string]$path) {
    $c = $null
    try { $c = Get-Content $path -Raw -ErrorAction Stop | ConvertFrom-Json } catch { }
    if (-not $c) { throw "The settings file $path can't be read (a typo?). Fix it or restore it from a backup, then run this again. Nothing was changed." }
    return $c
}

# Writes config.json. What an update keeps and what it sets again is decided in llmserver\install_settings.py, the
# same as on Linux. In the environment a key is in no list of processes, and no path needs quotes.
function Write-Settings([string]$VenvPy, [hashtable]$New) {
    foreach ($k in $New.Keys) { [Environment]::SetEnvironmentVariable("LLM_SET_$k", [string]$New[$k]) }
    try { Invoke-Native $VenvPy @((Join-Path $InstallDir "app\llm_server.py"), "write-settings") }
    finally { foreach ($k in $New.Keys) { [Environment]::SetEnvironmentVariable("LLM_SET_$k", $null) } }
}

function Install-LLMServer {
    Write-Host "LLM Server installer" -ForegroundColor Green
    $earlier = $null
    $earlierCfg = Join-Path $DataDir "config.json"
    if (Test-Path $earlierCfg) { $earlier = Read-EarlierConfig $earlierCfg }
    if ($earlier -and $earlier.server_mode -and -not $ServerMode) {
        throw "This is a server install. To update it, run the installer again with -ServerMode (as administrator)."
    }
    if ($earlier -and $earlier.port -and -not $Given.ContainsKey("Port")) { $Port = [int]$earlier.port }
    if ($earlier -and $earlier.proxy_port -and -not $Given.ContainsKey("ProxyPort")) { $ProxyPort = [int]$earlier.proxy_port }
    if ($ServerMode -and -not $Domain -and $earlier -and $earlier.domain) { $script:Domain = [string]$earlier.domain }
    if ($ServerMode -and -not $AcmeEmail -and $earlier -and $earlier.acme_email) { $script:AcmeEmail = [string]$earlier.acme_email }
    if ($ServerMode) {
        Write-Host "Server mode: Windows services + HTTPS with Caddy at https://$Domain" -ForegroundColor Green
        if (-not (Test-Admin)) { throw "Server mode installs Windows services: run PowerShell as administrator." }
        if (-not $Domain) { throw "Server mode needs -Domain, e.g. -Domain chat.example.com (its DNS must point at this VM)." }
        if ($Domain -notmatch '^(?=.{4,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$') {
            throw "-Domain must be a plain host name like chat.example.com (no https://, no port, no path)."
        }
        if ($ListenAll) { throw "-ListenAll isn't used in server mode: Caddy is the only way in from the internet." }
        if ($ProxyPort -eq $Port) { throw "-ProxyPort must differ from -Port." }
    }
    Info "Install folder: $InstallDir"
    Info "Data folder:    $DataDir"

    # --- 1. Check the GPU (or use the CPU) ---------------------------------
    Step "Checking your NVIDIA GPU"
    $device = "gpu"; $vramMB = 0; $driverMajor = 0
    $ramMB = [int]((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1MB)
    $cores = 0
    foreach ($cpuInfo in @(Get-CimInstance Win32_Processor)) { $cores += [int]$cpuInfo.NumberOfCores }
    if ($cores -lt 1) { $cores = [Environment]::ProcessorCount }
    if ($Cpu) {
        $device = "cpu"
        Info "-Cpu: the engine will run on the processor."
    } elseif (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
        $device = "cpu"
        Warn "No NVIDIA GPU found (nvidia-smi missing): installing the CPU engine. Replies will be much slower."
        Warn "If this PC has an NVIDIA GPU, install its driver from nvidia.com and run this installer again."
    } else {
        $gpu = (& nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits |
                Select-Object -First 1).Split(",") | ForEach-Object { $_.Trim() }
        $gpuName = $gpu[0]; $driver = $gpu[1]; $vramMB = [int]$gpu[2]
        Info "$gpuName, driver $driver, $vramMB MB VRAM"
        $driverMajor = [int]($driver.Split(".")[0])
        if ($driverMajor -lt 528) {
            throw "Your NVIDIA driver ($driver) is too old. Please update it from nvidia.com (or run with -Cpu to use the processor)."
        }
        if ($vramMB -lt 7500 -and -not $NoModel) {
            Warn "Less than 8 GB VRAM. The 9B model may not fully fit; it will still run, but slower."
        }
    }
    if ($device -eq "cpu") { Info "CPU: $cores cores, $ramMB MB RAM" }

    $memoryGB = $vramMB / 1024
    if ($device -eq "cpu") { $memoryGB = $ramMB / 1024 }
    Test-Machine $earlier $device $memoryGB $cores
    if ($CheckOnly) { return }
    if ($ServerMode -and -not $Password -and -not (Test-HasPassword $earlier)) { $script:Password = Read-Password }

    # --- 2. Get everything ready while a running copy keeps working ---------
    # Everything slow or likely to fail happens here. A failure leaves the installed server as it was.
    if ($ServerMode -and -not (Test-Path $earlierCfg) -and -not (Test-Path (Join-Path $InstallDir "config.json"))) {
        # Closed to other accounts before anything is put into them. The services are added at the end.
        New-Item -ItemType Directory -Force $InstallDir, $DataDir | Out-Null
        $owners = "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"     # administrators, the system
        Set-PrivateFolder $InstallDir ($owners + "*S-1-5-32-545:(OI)(CI)RX")
        Set-PrivateFolder $DataDir $owners
    }
    $stage = Join-Path $InstallDir (".install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    $script:Unused = @($stage, (Join-Path $InstallDir "engine.install"))   # deleted if we fail before the switch
    $zip = Join-Path $stage "payload.zip"
    [IO.File]::WriteAllBytes($zip, [Convert]::FromBase64String(($PAYLOAD -replace "\s", "")))
    Expand-Archive -Path $zip -DestinationPath $stage -Force
    Remove-Item $zip -Force
    $newApp = Join-Path $stage "app\llm_server.py"
    $newEngine = Join-Path $InstallDir "engine.install"
    if (Test-Path $newEngine) { Remove-Item $newEngine -Recurse -Force }   # an interrupted earlier run
    $venv = Join-Path $InstallDir "venv"
    $venvPy = Join-Path $venv "Scripts\python.exe"
    $movingData = ($DataDir -ne $InstallDir) -and (Test-Path (Join-Path $InstallDir "config.json")) -and
                  -not (Test-Path (Join-Path $DataDir "config.json"))
    foreach ($d in "models", "logs", "knowledge") {
        New-Item -ItemType Directory -Force (Join-Path $DataDir $d) | Out-Null
    }
    Move-Log (Join-Path $DataDir "logs")

    # --- 2a. Python ---------------------------------------------------------
    Step "Checking Python"
    $python = Find-Python
    if (-not $python -and $ServerMode) {
        # Not the version you have for yourself: Python's installer would replace your copy instead of adding one.
        # Both are the last ones of their line that come with an installer for Windows.
        $pyVer = "3.13.17", "3.12.10" | Where-Object { -not (Test-Path "HKCU:\Software\Python\PythonCore\$($_.Substring(0, 4))") } |
            Select-Object -First 1
        if (-not $pyVer) {
            throw "The service needs Python for all users, but 3.12 and 3.13 are both installed for you only. Uninstall one (Settings > Apps) and run this again."
        }
        Info "Installing Python $pyVer for all users from python.org (the service can't use one installed for a single user)..."
        Install-Python $pyVer "InstallAllUsers=1 PrependPath=1"
        $python = Find-Python
        if (-not $python) { throw "Python was installed but could not be found. Open a new PowerShell window and run this again." }
    }
    if (-not $python) {
        Info "No Python 3.10+ found. Installing Python 3.13 for your user..."
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Invoke-Native winget @("install", "-e", "--id", "Python.Python.3.13", "--scope", "user",
                "--silent", "--accept-package-agreements", "--accept-source-agreements")
        } else {
            Install-Python "3.13.17" "InstallAllUsers=0 PrependPath=0"
        }
        $python = Find-Python
        if (-not $python) { throw "Python was installed but could not be found. Restart your PC and run this installer again." }
    }
    Info "Using $python"

    # --- 2b. Microsoft C++ runtime (llama.cpp's programs need it; Windows Server lacks it) ---
    $sys32 = Join-Path $env:SystemRoot "System32"
    if (-not ((Test-Path (Join-Path $sys32 "vcruntime140.dll")) -and (Test-Path (Join-Path $sys32 "msvcp140.dll")) -and
              (Test-Path (Join-Path $sys32 "vcruntime140_1.dll")))) {
        if ($ServerMode -or (Test-Admin)) {
            Step "Installing the Microsoft Visual C++ runtime (needed by the llama.cpp engine)"
            $vc = Join-Path $env:TEMP "vc_redist.x64.exe"
            Get-File "https://aka.ms/vs/17/release/vc_redist.x64.exe" $vc
            $sig = Get-AuthenticodeSignature $vc
            if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "O=Microsoft Corporation") {
                Remove-Item $vc -Force
                throw "The Visual C++ runtime installer's signature isn't valid ($($sig.Status)); not running it."
            }
            $p = Start-Process $vc -ArgumentList "/install /quiet /norestart" -Wait -PassThru
            # 3010 = installed, restart recommended; 1638 = a newer version is already there
            if ($p.ExitCode -notin 0, 1638, 3010) { throw "Visual C++ runtime install failed (exit code $($p.ExitCode))" }
            Remove-Item $vc -Force -ErrorAction SilentlyContinue
        } else {
            Warn "The Microsoft Visual C++ runtime seems to be missing. If the engine doesn't start, install it from"
            Warn "https://aka.ms/vs/17/release/vc_redist.x64.exe and run this installer again."
        }
    }

    # --- 2c. Python packages -----------------------------------------------
    Step "Getting the Python packages"
    # The service can't start with an environment made from one user's Python. If it runs, it was given access to it.
    $madeFrom = @(Get-Content (Join-Path $venv "pyvenv.cfg") -ErrorAction SilentlyContinue) -match "^home\s*="
    $useless = $madeFrom -and (Test-OneUser ($madeFrom[0] -replace "^home\s*=\s*")) -and
               (Get-Service -Name "LLMServer" -ErrorAction SilentlyContinue).Status -ne "Running"
    if ((Test-Path $venvPy) -and -not $useless) {
        Invoke-Native $venvPy @("-I", (Join-Path $stage "app\packages.py"), "get")
    } else {
        Info "Creating Python environment..."
        Invoke-Native $python @("-m", "venv", "--clear", $venv)
        Invoke-Native $venvPy @("-I", (Join-Path $stage "app\packages.py"), "install")
    }
    # Compiled now, the new version starts a second sooner.
    try { Invoke-Native $venvPy @("-m", "compileall", "-q", (Join-Path $stage "app")) } catch { }
    try { Invoke-Native $venvPy @("-I", (Join-Path $stage "rollback.py"), "--try-staged") }
    catch { throw "The new version failed its trial start (see above)." }

    # --- 2d. llama.cpp engine ----------------------------------------------
    Step "Getting the llama.cpp engine"
    $pick = Select-Engine $python $newApp $device $driverMajor
    if (Test-EngineInstalled $pick.label) { Info "Engine $($pick.label) is already installed." }
    else { Get-Engine $pick $newEngine }

    # --- 2e. Model (picked from the GPU's memory unless -ModelUrl is given) ---
    $modelsDir = Join-Path $DataDir "models"
    $rec = $null
    try {
        $ErrorActionPreference = "Continue"
        if ($device -eq "cpu") {
            $recJson = & $python $newApp recommend --device cpu --ram-mb $ramMB --cores $cores
        } else {
            $recJson = & $python $newApp recommend --vram-mb $vramMB
        }
        $ErrorActionPreference = "Stop"
        $rec = ($recJson | Out-String) | ConvertFrom-Json
    } catch { $ErrorActionPreference = "Stop" }
    if (-not $rec) { throw "Could not work out settings for this GPU (llm_server.py recommend failed)." }
    if ($device -eq "cpu") { Info "Settings for $($rec.label): context $($rec.ctx), $($rec.parallel) replies at once" }
    else { Info "Settings for a $($rec.label) GPU: context $($rec.ctx), $($rec.parallel) replies at once" }

    $cfgPath = Join-Path $DataDir "config.json"
    $old = $null
    if ($movingData) { $old = Read-EarlierConfig (Join-Path $InstallDir "config.json") }
    elseif (Test-Path $cfgPath) { $old = Read-EarlierConfig $cfgPath }
    $explicitModel = [bool]$ModelUrl
    $keepOld = (-not $explicitModel) -and $old -and $old.model -and (Test-Path ([string]$old.model))
    $modelUrlNow = $ModelUrl
    if (-not $modelUrlNow) { $modelUrlNow = [string]$rec.model_url }
    $mmprojPath = ""

    if ($NoModel) {
        Step "Skipping model download (-NoModel)"
        $model = Get-ChildItem $modelsDir -Filter "*.gguf" -Recurse -Depth 1 -ErrorAction SilentlyContinue |
                 Where-Object { $_.Name -notlike "mmproj*" -and $_.DirectoryName -notlike "*\embeddings" -and
                                -not ($old -and $old.draft_model -and $_.FullName -eq [string]$old.draft_model) } |
                 Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (-not $model) { throw "No .gguf model in $modelsDir. Copy one there and run this again." }
        $modelPath = $model.FullName
    } elseif ($keepOld) {
        Step "Keeping your current model"
        $modelPath = [string]$old.model
        if ($old.mmproj -and (Test-Path ([string]$old.mmproj))) { $mmprojPath = [string]$old.mmproj }
    } else {
        $tries = @($modelUrlNow)
        if (-not $explicitModel -and $rec.fallback_url -ne $modelUrlNow) { $tries += [string]$rec.fallback_url }
        $modelPath = ""
        foreach ($u in $tries) {
            $fileName = [IO.Path]::GetFileName(([uri]$u).AbsolutePath)
            $folder = $modelsDir
            $repoFolder = Get-RepoFolder $u
            if ($repoFolder) { $folder = Join-Path $modelsDir $repoFolder }
            New-Item -ItemType Directory -Force $folder | Out-Null
            $dest = Join-Path $folder $fileName
            Step "Getting the model $fileName"
            if (Test-Path $dest) { Info "Already downloaded." }
            else {
                Info "Downloading (several GB; you can re-run the installer to resume if it stops)..."
                try { Get-File $u $dest }
                catch {
                    if ($u -ne $tries[-1]) { Warn "Could not download $u; trying the smaller default model instead."; continue }
                    throw
                }
            }
            $fs = [IO.File]::OpenRead($dest)
            $magic = New-Object byte[] 4
            [void]$fs.Read($magic, 0, 4); $fs.Close()
            if ([Text.Encoding]::ASCII.GetString($magic) -ne "GGUF") {
                Remove-Item $dest -Force
                throw "The downloaded model file is not a valid GGUF file. Check -ModelUrl and try again."
            }
            $modelPath = $dest
            $modelUrlNow = $u
            break
        }
        if (-not $modelPath) { throw "No model could be downloaded." }
    }
    Info "Model: $modelPath"

    # --- 2f. Vision file (image input), in the model's own folder -------------
    if ($NoVision) {
        Step "Skipping the vision file (-NoVision)"
        $mmprojPath = ""
    } elseif (-not $mmprojPath) {
        Step "Getting the vision file (lets the model read images)"
        # Only this model's own file: the engine does not start with the one of another model.
        $ask = @($newApp, "vision", "--model", $modelPath)
        $newModel = -not $NoModel -and -not $keepOld
        if ($newModel) { $ask += @("--url", $modelUrlNow) }
        $own = (Invoke-Native $python $ask | Out-String) | ConvertFrom-Json
        $urls = $VisionUrls
        if (-not $urls -or $urls.Count -eq 0) { $urls = @($own.urls) }
        if ($own.file) {
            $mmprojPath = [string]$own.file
            Info "Already downloaded."
        } else {
            foreach ($u in $urls) {
                $dest = Join-Path (Split-Path $modelPath -Parent) ([IO.Path]::GetFileName(([uri]$u).AbsolutePath))
                try { Get-File $u $dest; $mmprojPath = $dest; break }
                catch { Info "Not available: $u" }
            }
            if ($newModel -and -not $mmprojPath) { Warn "Could not download a vision file; image input will be off. Everything else works." }
            elseif (-not $mmprojPath) { Info "No vision file for this model, so image input stays off." }
        }
    }
    if ($mmprojPath) { Info "Vision: $mmprojPath" }

    # --- 2g. Draft model (GPU presets with room for it): a small model of the same family guesses a
    # few words ahead and the main model checks them at once, so replies come faster. Only with the
    # preset's own model, and never again once Settings has set or cleared it (draft_model in config).
    $draftPath = ""
    $draftKnown = $old -and ($old.PSObject.Properties.Name -contains "draft_model")
    $presetFile = ""
    if ($rec.model_url) { $presetFile = [IO.Path]::GetFileName(([uri][string]$rec.model_url).AbsolutePath) }
    if (-not $NoDraft -and -not $draftKnown -and $rec.draft_url -and ((Split-Path $modelPath -Leaf) -eq $presetFile)) {
        Step "Getting the draft model (makes replies faster on the GPU)"
        $du = [string]$rec.draft_url
        $dFolder = $modelsDir
        $dRepo = Get-RepoFolder $du
        if ($dRepo) { $dFolder = Join-Path $modelsDir $dRepo }
        New-Item -ItemType Directory -Force $dFolder | Out-Null
        $dDest = Join-Path $dFolder ([IO.Path]::GetFileName(([uri]$du).AbsolutePath))
        try {
            if (-not (Test-Path $dDest)) { Get-File $du $dDest }
            $draftPath = $dDest
            Info "Draft model: $draftPath"
        } catch {
            Warn "Could not download the draft model; replies work as before, just without the speed-up."
        }
    }

    # --- 2h. Embedding model (for apps that index documents) ----------------
    $embedPath = ""
    if ($NoEmbeddings) {
        Step "Skipping the embedding model (-NoEmbeddings)"
    } else {
        Step "Getting the embedding model (for apps that search documents)"
        $embedDir = Join-Path $modelsDir "embeddings"
        New-Item -ItemType Directory -Force $embedDir | Out-Null
        $embedPath = Join-Path $embedDir ([IO.Path]::GetFileName(([uri]$EmbedUrl).AbsolutePath))
        if ((-not $Given.ContainsKey("EmbedUrl")) -and $old -and $old.embed_model -and (Test-Path ([string]$old.embed_model))) {
            # An update keeps the embedding model in use, unless it is the default from before December 2026 (mainly for English).
            $oldEmbed = [string]$old.embed_model
            if ($old.embed_chosen -or ([IO.Path]::GetFileName($oldEmbed) -ne "nomic-embed-text-v1.5.Q8_0.gguf")) { $embedPath = $oldEmbed }
            elseif (-not (Test-Path $embedPath)) {
                try { Get-File $EmbedUrl $embedPath; Info "Changed to one that knows Vietnamese and other languages. Your documents are indexed again by themselves." }
                catch { Warn "Could not download the new embedding model; keeping the current one."; $embedPath = $oldEmbed }
            }
        }
        if (Test-Path $embedPath) { Info "Already downloaded." }
        else {
            try { Get-File $EmbedUrl $embedPath }
            catch { Warn "Could not download the embedding model; /v1/embeddings will be off. Everything else works."; $embedPath = "" }
        }
    }

    if ($ServerMode) { Get-ServerParts $stage }

    # --- 3. Switch to the new version ---------------------------------------
    # From here the server is stopped. If something fails, an update goes back to the version that worked.
    $dataNow = $DataDir
    if ($movingData) { $dataNow = $InstallDir }
    if (-not $NoBackup) {
        try { Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--backup-running", $dataNow) }
        catch { throw "The backup before the update failed (see above). Free some disk space, or use -NoBackup." }
    }
    $cfgPort = $Port
    if ($old -and $old.port) { $cfgPort = [int]$old.port }
    # Going back is only possible to the same kind of install with the same data folder.
    $oldData = $InstallDir
    $ptr = Join-Path $InstallDir "data-dir.txt"
    if (Test-Path $ptr) { $oldData = [IO.Path]::GetFullPath((Get-Content $ptr -Raw).Trim()) }
    $sameKind = $old -and ($oldData -eq $DataDir) -and ([bool]$old.server_mode -eq [bool]$ServerMode)
    $logsDir = Join-Path $DataDir "logs"
    $samePorts = ($Port -eq $cfgPort) -and (-not $ServerMode -or ($old -and $ProxyPort -eq $old.proxy_port)) -and
        (-not $ListenAll -or ($old -and $old.host -eq "0.0.0.0"))
    $held = $sameKind -and $samePorts -and (Invoke-Handover $python $stage "hold" $logsDir)
    if (-not $held) {
        Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--wait-idle", $cfgPort, "--require-stopped", (Join-Path $oldData "logs"))
    }
    $wasUp = $held
    $canUndo = $wasUp -and $sameKind
    $script:Unused = @()
    try {
        # A new engine replaces the files of the running one, so that one has to end.
        Stop-Running $stage -KeepEngines:($held -and -not $ServerMode -and -not (Test-Path $newEngine))
        if (-not $NoBackup) { Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--backup-stopped", $dataNow) }
        # Moving to a separate data folder: bring over what an earlier install kept in the install folder.
        # (Models stay where they are: config.json keeps pointing at them.)
        if ($DataDir -ne $InstallDir) {
            foreach ($f in "config.json", "accounts.db", "accounts.db-journal", "logs\stats.db-wal", "logs\stats.db") {
                $src = Join-Path $InstallDir $f; $dst = Join-Path $DataDir $f
                if ((Test-Path $src) -and -not (Test-Path $dst)) { Info "Moving $f to the data folder"; Move-Item $src $dst }
            }
            $oldKb = Join-Path $InstallDir "knowledge"
            if ((Test-Path (Join-Path $oldKb "knowledge.db")) -and -not (Test-Path (Join-Path $DataDir "knowledge\knowledge.db"))) {
                Info "Moving the knowledge base to the data folder"
                Get-ChildItem $oldKb -Force | Move-Item -Destination (Join-Path $DataDir "knowledge") -Force
            }
        }

        # --- 4. Server files, packages, engine
        Step "Installing the server files"
        Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--install-staged")
        # Tells supervise.py, the tray and the scripts where the data lives.
        if ($DataDir -ne $InstallDir) { Set-Content $ptr $DataDir -Encoding UTF8 }
        elseif (Test-Path $ptr) { Remove-Item $ptr -Force }
        Invoke-Native $venvPy @("-I", (Join-Path $InstallDir "app\packages.py"), "install")
        if (Test-Path $newEngine) { Switch-Engine $newEngine }
        $exe = Find-Engine
        $llamaServer = $exe.FullName
        Info "Engine: $llamaServer"

        # --- 5. Config ---------------------------------------------------------
        Step "Writing settings"
        # Other devices never get in without signing in (a password) or an app key: only this PC has free access.
        if ($ListenAll -and -not $ApiKey) { Info "-ListenAll: other devices on your network can reach the server once you set a password or create an app key." }
        if ($ListenAll) { Warn "This connection isn't encrypted: use it only in a network you trust." }
        $values = @{
            DATA_DIR = $DataDir; SERVER_MODE = [int][bool]$ServerMode; LISTEN_ALL = [int][bool]$ListenAll
            DEVICE = $device; PRESET_CTX = $rec.ctx; PRESET_PARALLEL = $rec.parallel
            LLAMA_SERVER = $llamaServer; MODEL = $modelPath; MMPROJ = $mmprojPath; KEEP_MODEL = [int]($keepOld -and -not $NoModel)
            NO_VISION = [int][bool]$NoVision; DRAFT_MODEL = $draftPath
            EMBED_MODEL = $embedPath; EMBED_CHOSEN = [int]$Given.ContainsKey("EmbedUrl")
            API_KEY = $ApiKey; API_KEY_SET = [int][bool]$ApiKey; BACKUP_DIR = $BackupDir
            DOMAIN = $Domain; PROXY_PORT = $ProxyPort; ACME_EMAIL = $AcmeEmail
        }
        if ($Given.ContainsKey("Port")) { $values.PORT = $Port }
        if ($Given.ContainsKey("Ctx")) { $values.CTX = $Ctx }
        if ($Given.ContainsKey("Parallel")) { $values.PARALLEL = $Parallel }
        if ($Given.ContainsKey("Threads")) { $values.THREADS = $Threads }
        if ($Given.ContainsKey("BackupKeep")) { $values.BACKUP_KEEP = $BackupKeep }
        Write-Settings $venvPy $values
        $Port = [int](Read-EarlierConfig $cfgPath).port
        if ($Password) {
            $env:LLM_NEW_PASSWORD = $Password
            Invoke-Native $venvPy @((Join-Path $InstallDir "app\llm_server.py"), "set-password", "--config", $cfgPath)
            Remove-Item Env:\LLM_NEW_PASSWORD
        }
        Info "Saved $cfgPath (edit it to change settings, then restart the server)"

        # --- 6. Start ----------------------------------------------------------
        if ($ServerMode) { Install-ServerParts -Stage $stage -VenvPy $venvPy -Port $Port }
        else {
            Step "Starting the server"
            Start-Supervisor
        }
        Info "Checking the configured model with a short reply..."
        if (-not (Test-Server $python $stage "--wait-healthy" $Port)) {
            throw "The model didn't pass its startup check. See $(Join-Path $DataDir 'logs') (server.err.log, watchdog.log)."
        }
    } catch {
        if (-not $canUndo) { throw }
        $reason = $_.Exception.Message
        try { Undo-Update $python $stage $venvPy }
        catch {   # refused (e.g. a new data format): leave a server that at least tries to run
            if ($ServerMode) { Start-Service -Name "LLMServer" -ErrorAction SilentlyContinue } else { Start-Supervisor }
            throw "$reason The previous version could not be put back ($($_.Exception.Message)); its files are in $stage."
        }
        if (-not (Test-Server $python $stage "--wait-healthy" $cfgPort -Restoring)) {
            throw "$reason Going back to the previous version didn't work either; its files are in $stage. See $(Join-Path $DataDir 'logs')."
        }
        Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--finish-staged", $DataDir)
        if (-not $ServerMode) { Start-Tray }
        throw "$reason The previous version is running again, with your settings and data."
    } finally {
        if ($held) { Invoke-Handover $python $stage "release" $logsDir | Out-Null }
    }
    Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--finish-staged", $DataDir)
    if ($ServerMode) { Show-ServerDone $Port; return }

    # --- 7. Shortcuts and tray icon ------------------------------------------------------
    Step "Creating shortcuts"
    $script:Shell = New-Object -ComObject WScript.Shell
    $run = Join-Path $InstallDir "run.ps1"
    $ps = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File"
    $menu = Join-Path $script:Shell.SpecialFolders("Programs") "LLM Server"
    New-Item -ItemType Directory -Force $menu | Out-Null

    # "LLM Chat" starts the tray icon (and the server) and opens the chat page.
    $pyw = Join-Path $InstallDir "venv\Scripts\pythonw.exe"
    $tray = "`"$(Join-Path $InstallDir 'app\tray.py')`""
    New-Shortcut (Join-Path $script:Shell.SpecialFolders("Desktop") "LLM Chat.lnk") "$tray --open" "Open LLM Chat" 1 $pyw
    New-Shortcut (Join-Path $menu "LLM Chat.lnk") "$tray --open" "Open LLM Chat" 1 $pyw
    $old = Join-Path $menu "LLM Server Tray.lnk"; if (Test-Path $old) { Remove-Item $old -Force }
    New-Shortcut (Join-Path $menu "Stop LLM Server.lnk") "$ps `"$(Join-Path $InstallDir 'stop.ps1')`"" "Stop the LLM server"
    New-Shortcut (Join-Path $menu "Enable phone access.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-phone.ps1')`"" "Use the chat from your phone (Tailscale)" 1
    New-Shortcut (Join-Path $menu "Turn off phone access.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-phone.ps1')`" -Off" "Stop sharing with your phone" 1
    New-Shortcut (Join-Path $menu "Allow home network access.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-lan.ps1')`"" "Use the chat and API from devices on your Wi-Fi" 1
    New-Shortcut (Join-Path $menu "Turn off home network access.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-lan.ps1')`" -Off" "Only this PC" 1
    New-Shortcut (Join-Path $menu "Start before login - on.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-boot.ps1')`"" "Start the server when the PC boots, before anyone logs in" 1
    New-Shortcut (Join-Path $menu "Start before login - off.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'enable-boot.ps1')`" -Off" "Only start the server when you log in" 1
    New-Shortcut (Join-Path $menu "Set password.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'set-password.ps1')`"" "Password for signing in from other devices" 1
    New-Shortcut (Join-Path $menu "Uninstall LLM Server.lnk") "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $InstallDir 'uninstall.ps1')`"" "Uninstall" 1

    $startup = Join-Path $script:Shell.SpecialFolders("Startup") "LLM Server.lnk"
    if ($NoStartup) {
        if (Test-Path $startup) { Remove-Item $startup -Force }
        Info "Not starting at login (-NoStartup)."
    } else {
        New-Shortcut $startup $tray "LLM Server tray icon (starts the server)" 1 $pyw
        Info "The tray icon and server will start automatically when you log in."
    }

    Start-Tray "--open"

    Write-Host ""
    Write-Host "Done! Chat at http://127.0.0.1:$Port  (or use the 'LLM Chat' desktop shortcut)" -ForegroundColor Green
    Info "The model takes about 10-60 seconds to load; the page shows when it's ready."
    Info "API for apps: http://127.0.0.1:$Port/v1  (OpenAI-compatible)"
    Info "Logs: $(Join-Path $DataDir 'logs')"
    $backups = [string](Get-Content (Join-Path $DataDir "config.json") -Raw | ConvertFrom-Json).backup_dir
    if ($backups) { Info "Daily backups: $backups" } else { Info "Daily backups are off (-BackupDir <folder> turns them on)." }
    Info "Look for the chat-bubble icon in the taskbar tray (it may be under the ^ arrow)."
    Info "To use the chat from your phone: Start menu > LLM Server > Enable phone access."
    Info "To connect other apps: chat page > Settings > Apps and devices."
    Info "To keep it running after reboots without logging in: tray menu > Start before login."
}

$failed = $false
if (-not $CheckOnly) { Start-Log }
$encoding = [Console]::OutputEncoding
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }     # see Invoke-Native
try {
    Install-LLMServer
} catch {
    $failed = $true
    Write-Log "Installation failed: $($_.Exception.Message)"
    Write-Host ""
    Write-Host "Installation failed: $($_.Exception.Message)" -ForegroundColor Red
    if ($script:Unused) {
        foreach ($d in $script:Unused) { if (Test-Path $d) { Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue } }
        Write-Host "If a server was running, it still is: nothing was changed." -ForegroundColor Red
    }
    Write-Host "Fix the problem above and run the installer again; finished steps are skipped." -ForegroundColor Red
}
try { [Console]::OutputEncoding = $encoding } catch { }
if ($LogFile) { Info "Log of this run: $LogFile" }
Write-Host ""
if (-not $NoPause) { Read-Host "Press Enter to close" }
if ($failed) { exit 1 }
