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
    * Python 3.12 (only if no suitable Python 3.10+ is found; from python.org, no winget needed)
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
    -Parallel <1|2|3|4>    replies at once. Default: from GPU memory (kept from an earlier install)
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
    -BackupDir <path>    daily backups go here (server default: <DataDir>\backups; PC: off unless set)
    -BackupKeep <n>      backups to keep, default 14
    -EngineTag <bNNNN>   a llama.cpp release tag (default: the tested release)
    Server mode:
    -ServerMode          install as Windows services behind Caddy (HTTPS on ports 80/443)
    -Domain <name>       the public name, e.g. chat.example.com (its DNS A record -> this VM)
    -AcmeEmail <email>   optional: for Let's Encrypt expiry notices
    -ProxyPort <n>       internal port Caddy forwards to, default 8001 (127.0.0.1 only)
    -WinSWSha256 <hash>  optional: expected SHA-256 of the WinSW service wrapper download
    -NoPause             don't wait for Enter at the end (scripts, automated tests); a failed
                         install then exits with code 1

  Running it again updates the server and the engine, and keeps your model and data.
#>
param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [int]$Port = 8000,
    [int]$Ctx = 16384,
    [ValidateSet(1, 2, 3, 4)][int]$Parallel = 2,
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
    [string]$EmbedUrl = "https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/resolve/main/nomic-embed-text-v1.5.Q8_0.gguf",
    [string[]]$VisionUrls = @(),
    [string]$BackupDir = "",
    [int]$BackupKeep = 14,
    [switch]$ServerMode,
    [string]$Domain = "",
    [string]$AcmeEmail = "",
    [int]$ProxyPort = 8001,
    [string]$EngineTag = "",
    [string]$WinSWVersion = "v2.12.0",
    [string]$WinSWSha256 = "",
    [switch]$NoPause
)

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

# ------------------------------------------------------------------ helpers

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Info($msg) { Write-Host "    $msg" }
function Warn($msg) { Write-Host "    WARNING: $msg" -ForegroundColor Yellow }

# Runs a program, shows its output, and fails if it fails.
function Invoke-Native {
    param([string]$Exe, [string[]]$ArgList)
    $ErrorActionPreference = "Continue"
    & $Exe @ArgList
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

function Find-Python {
    $cands = New-Object System.Collections.ArrayList
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "-3.13", "-3.12", "-3.11", "-3.10", "-3") { [void]$cands.Add(@("py", $v)) }
    }
    foreach ($c in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($c.Source -and $c.Source -notlike "*WindowsApps*") { [void]$cands.Add(@($c.Source)) }
    }
    [void]$cands.Add(@((Join-Path $env:ProgramFiles "Python312\python.exe")))
    [void]$cands.Add(@((Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe")))
    $check = "import sys;print(sys.executable if sys.version_info>=(3,10) else '')"
    foreach ($c in $cands) {
        $exe = $c[0]
        $rest = @($c | Select-Object -Skip 1)
        if ($exe -ne "py" -and -not (Test-Path $exe)) { continue }
        try {
            $ErrorActionPreference = "Continue"
            $out = & $exe @rest -c $check 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return ([string]$out).Trim() }
        } catch { }
    }
    return $null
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

# Downloads, checks and unpacks an engine into its own folder. The installed one isn't touched.
function Get-Engine($Pick, [string]$Dest) {
    if ($Pick.cudart) { Info "Downloading llama.cpp $($Pick.label) (about 600 MB)..." }
    else { Info "Downloading llama.cpp $($Pick.label) (about 30-60 MB)..." }
    $tmp = Join-Path $env:TEMP "llmserver-engine"
    foreach ($d in $tmp, $Dest) {
        if (Test-Path $d) { Remove-Item $d -Recurse -Force }
        New-Item -ItemType Directory $d | Out-Null
    }
    Get-File $Pick.main (Join-Path $tmp "main.zip")
    Confirm-Sha256 (Join-Path $tmp "main.zip") $Pick.main_sha256
    if ($Pick.cudart) {
        Get-File $Pick.cudart (Join-Path $tmp "cudart.zip")
        Confirm-Sha256 (Join-Path $tmp "cudart.zip") $Pick.cudart_sha256
    }
    Expand-Archive (Join-Path $tmp "main.zip") -DestinationPath $Dest -Force
    $exe = Find-Engine $Dest
    if (-not $exe) { throw "llama-server.exe was not found in the downloaded engine." }
    # CUDA runtime DLLs go next to llama-server.exe
    if ($Pick.cudart) { Expand-Archive (Join-Path $tmp "cudart.zip") -DestinationPath $exe.DirectoryName -Force }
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
    if (Test-Path $old) { Remove-Item $old -Recurse -Force -ErrorAction SilentlyContinue }
}

# True if this list of packages was installed in the last 30 days and every one is still there.
# (After 30 days an update looks for newer versions again, for their security fixes.)
function Test-Packages([string]$Py, [string]$Stamp, [string[]]$Packages) {
    if (-not (Test-Path $Stamp)) { return $false }
    if ((Get-Item $Stamp).LastWriteTime -lt (Get-Date).AddDays(-30)) { return $false }
    if ((Get-Content $Stamp -Raw).Trim() -ne ($Packages -join " ")) { return $false }
    $names = $Packages | ForEach-Object { ($_ -split "[<>=]")[0] }
    $ErrorActionPreference = "Continue"
    & $Py -c "import sys, importlib.metadata as m; [m.version(n) for n in sys.argv[1:]]" @names 2>$null
    return ($LASTEXITCODE -eq 0)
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
function Get-WinSW([string]$Dest) {
    $cache = Join-Path $env:TEMP "llmserver-winsw-$WinSWVersion.exe"
    if (-not (Test-Path $cache)) {
        $base = "https://github.com/winsw/winsw/releases/download/$WinSWVersion"
        try { Get-File "$base/WinSW-x64.exe" $cache }
        catch { Get-File "$base/WinSW.NET461.exe" $cache }   # needs .NET Framework 4.6.1 (built in)
    }
    $hash = (Get-FileHash $cache -Algorithm SHA256).Hash
    if ($WinSWSha256 -and $hash -ne $WinSWSha256.ToUpper()) {
        Remove-Item $cache -Force
        throw "WinSW download doesn't match -WinSWSha256 (got $hash)."
    }
    Info "WinSW $WinSWVersion SHA-256: $hash"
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

function Install-ServerParts {
    param([string]$VenvPy, [int]$Port)

    # --- Caddy (HTTPS with automatic certificates) -------------------------
    Step "Getting Caddy (HTTPS with automatic certificates)"
    $caddyDir = Join-Path $InstallDir "caddy"
    New-Item -ItemType Directory -Force $caddyDir | Out-Null
    $rel = Get-Release "caddyserver/caddy" ""
    $zipAsset = $rel.assets | Where-Object { $_.name -match '^caddy_[\d.]+_windows_amd64\.zip$' } | Select-Object -First 1
    $sumAsset = $rel.assets | Where-Object { $_.name -match '^caddy_[\d.]+_checksums\.txt$' } | Select-Object -First 1
    if (-not $zipAsset -or -not $sumAsset) { throw "Could not find Caddy's Windows download in its latest release." }
    $caddyExe = Join-Path $caddyDir "caddy.exe"
    $caddyVer = Join-Path $caddyDir "VERSION.txt"
    if ((Test-Path $caddyExe) -and (Test-Path $caddyVer) -and ((Get-Content $caddyVer -Raw).Trim() -eq $rel.tag_name)) {
        Info "Caddy $($rel.tag_name) is already installed."
    } else {
        $tmp = Join-Path $env:TEMP "llmserver-caddy"
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        New-Item -ItemType Directory $tmp | Out-Null
        $zipFile = Join-Path $tmp $zipAsset.name
        Get-File $zipAsset.browser_download_url $zipFile
        Get-File $sumAsset.browser_download_url (Join-Path $tmp "sums.txt")
        $want = $null
        foreach ($line in (Get-Content (Join-Path $tmp "sums.txt"))) {
            $parts = $line -split '\s+'
            if ($parts.Count -ge 2 -and $parts[1] -eq $zipAsset.name) { $want = $parts[0] }
        }
        $got = (Get-FileHash $zipFile -Algorithm SHA512).Hash
        if (-not $want -or $got -ne $want.ToUpper()) { throw "Caddy download failed its checksum; not installing it." }
        Expand-Archive $zipFile -DestinationPath $tmp -Force
        Copy-Item (Join-Path $tmp "caddy.exe") $caddyExe -Force
        Set-Content $caddyVer $rel.tag_name
        Remove-Item $tmp -Recurse -Force
        Info "Caddy $($rel.tag_name) (checksum ok)"
    }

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
        "`t}`r`n" +
        "}`r`n"
    $caddyfilePath = Join-Path $caddyDir "Caddyfile"
    [IO.File]::WriteAllText($caddyfilePath, $caddyfile)
    Invoke-Native $caddyExe @("validate", "--config", $caddyfilePath, "--adapter", "caddyfile")

    # --- Services -----------------------------------------------------------
    Step "Installing the Windows services (LLMServer and LLMCaddy)"
    $caddyData = Join-Path $DataDir "caddy"
    foreach ($d in (Join-Path $caddyData "data"), (Join-Path $caddyData "config"), (Join-Path $caddyData "logs")) {
        New-Item -ItemType Directory -Force $d | Out-Null
    }
    $llmWrapper = Join-Path $InstallDir "llmserver-service.exe"
    $caddyWrapper = Join-Path $caddyDir "caddy-service.exe"
    Get-WinSW $llmWrapper
    Copy-Item $llmWrapper $caddyWrapper -Force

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
    if ($cfgObj.backup_dir -and -not ([string]$cfgObj.backup_dir).StartsWith($DataDir, [StringComparison]::OrdinalIgnoreCase)) {
        Set-PrivateFolder ([string]$cfgObj.backup_dir) @("${admins}:(OI)(CI)F", "${system}:(OI)(CI)F",
            "NT SERVICE\LLMServer:(OI)(CI)M")
    }

    # --- Windows Firewall: HTTPS (443) and the certificate check (80), nothing else ---
    Step "Opening ports 80 and 443 in Windows Firewall (for Caddy only)"
    Remove-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName "LLM Server HTTPS (Caddy)" -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort 80, 443 -Program $caddyExe -Profile Any | Out-Null
    Info "Also allow TCP 80 and 443 in your cloud provider's firewall, and limit Remote Desktop to your own IP."

    foreach ($portNow in 80, 443) {
        $busy = Get-NetTCPConnection -LocalPort $portNow -State Listen -ErrorAction SilentlyContinue
        if ($busy) { Warn "Port $portNow is already used by another program (process $($busy[0].OwningProcess)), e.g. IIS. Caddy needs it." }
    }
    $dns = $null
    try { $dns = Resolve-DnsName $Domain -Type A -ErrorAction Stop | Where-Object { $_.Type -eq "A" } } catch { }
    if ($dns) { Info "$Domain points at: $(($dns | ForEach-Object { $_.IPAddress }) -join ', ')" }
    else { Warn "$Domain doesn't resolve yet. Point its DNS A record at this VM's public IP; Caddy keeps retrying the certificate." }

    # --- Start ----------------------------------------------------------------
    Step "Starting the services"
    Start-Service -Name "LLMServer"
    Start-Service -Name "LLMCaddy"
    $url = "http://127.0.0.1:$Port"
    $up = $false
    for ($i = 0; $i -lt 60 -and -not $up; $i++) {
        try { $up = (Invoke-WebRequest "$url/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $up) { Warn "The server didn't answer yet; see $(Join-Path $DataDir 'logs') (server.err.log, llmserver-service*.log)." }
    if ((Get-Service -Name "LLMCaddy").Status -ne "Running") {
        Warn "HTTPS (the LLMCaddy service) stopped. Is port 80 or 443 used by another program, such as IIS? See $(Join-Path $caddyData 'logs')."
    }

    Write-Host ""
    Write-Host "Done! Chat at https://$Domain  (sign in as 'admin')" -ForegroundColor Green
    Info "The first visit can take a minute while Caddy gets the HTTPS certificate."
    Info "The model takes about 1-3 minutes to load after each start."
    Info "On this VM itself (Remote Desktop): $url  (admin without signing in)"
    Info "API for apps: https://$Domain/v1  (create a key: Settings > Connect an app)"
    Info "Data: $DataDir   Backups: $($cfgObj.backup_dir) (daily at 03:00, keeps $($cfgObj.backup_keep))"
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

function Install-LLMServer {
    Write-Host "LLM Server installer" -ForegroundColor Green
    $earlier = $null
    $earlierCfg = Join-Path $DataDir "config.json"
    if (Test-Path $earlierCfg) { $earlier = Read-EarlierConfig $earlierCfg }
    if ($earlier -and $earlier.server_mode -and -not $ServerMode) {
        throw "This is a server install. To update it, run the installer again with -ServerMode (as administrator)."
    }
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

    # --- 2. Get everything ready while a running copy keeps working ---------
    $stage = Join-Path $InstallDir (".install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    $zip = Join-Path $stage "payload.zip"
    [IO.File]::WriteAllBytes($zip, [Convert]::FromBase64String(($PAYLOAD -replace "\s", "")))
    Expand-Archive -Path $zip -DestinationPath $stage -Force
    Remove-Item $zip -Force
    $newEngine = Join-Path $InstallDir "engine.install"
    if (Test-Path $newEngine) { Remove-Item $newEngine -Recurse -Force }   # an interrupted earlier run
    $venvPy = Join-Path $InstallDir "venv\Scripts\python.exe"
    $pick = $null
    if ((Test-Path $venvPy) -and (Find-Engine)) {
        # The new app chooses the engine. If it needs a package this install doesn't have yet, that waits until step 5.
        try { $pick = Select-Engine $venvPy (Join-Path $stage "app\llm_server.py") $device $driverMajor 2>$null } catch { }
        if ($pick -and -not (Test-EngineInstalled $pick.label)) {
            Step "Getting the llama.cpp engine (the server keeps running meanwhile)"
            try { Get-Engine $pick $newEngine }
            catch {
                Remove-Item $stage, $newEngine -Recurse -Force -ErrorAction SilentlyContinue
                throw "$($_.Exception.Message) The installed server was not changed or stopped."
            }
        }
    }

    # --- 2b. Stop a running copy (when updating) ---------------------------
    $stopScript = Join-Path $InstallDir "stop.ps1"
    foreach ($svc in "LLMServer", "LLMCaddy") {
        if (Get-Service -Name $svc -ErrorAction SilentlyContinue) {
            if (-not (Test-Admin)) { throw "The $svc service is installed: run the installer as administrator (with -ServerMode)." }
            Step "Stopping the $svc service (updating)"
            Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
        }
    }
    if (Test-Path $stopScript) {
        Step "Stopping the running server (updating)"
        # This is the installed copy, maybe an older one that fails when a process exits by itself first.
        $ErrorActionPreference = "Continue"
        & $stopScript -All | Out-Null
        $ErrorActionPreference = "Stop"
        Start-Sleep -Seconds 2
    }
    foreach ($d in "app", "engine") {
        New-Item -ItemType Directory -Force (Join-Path $InstallDir $d) | Out-Null
    }
    foreach ($d in "models", "logs", "knowledge") {
        New-Item -ItemType Directory -Force (Join-Path $DataDir $d) | Out-Null
    }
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

    # --- 3. Python ---------------------------------------------------------
    Step "Checking Python"
    $python = Find-Python
    if ($python -and $ServerMode -and $python.StartsWith((Join-Path $env:SystemDrive "Users"), [StringComparison]::OrdinalIgnoreCase)) {
        # The services run under their own accounts, which can't use a Python installed for one user.
        Info "Found $python, but it's installed for one user only; the service needs Python for all users."
        $python = $null
    }
    if (-not $python -and $ServerMode) {
        Info "Installing Python 3.12 for all users from python.org (Windows Server has no winget)..."
        $pyInst = Join-Path $env:TEMP "python-3.12.8-amd64.exe"
        Get-File "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" $pyInst
        $sig = Get-AuthenticodeSignature $pyInst
        if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
            Remove-Item $pyInst -Force
            throw "The Python installer's signature isn't valid ($($sig.Status)); not running it."
        }
        $p = Start-Process $pyInst -ArgumentList "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0" -Wait -PassThru
        if ($p.ExitCode -ne 0) { throw "Python installer failed (exit code $($p.ExitCode))" }
        Remove-Item $pyInst -Force -ErrorAction SilentlyContinue
        $python = Find-Python
        if (-not $python) { throw "Python was installed but could not be found. Open a new PowerShell window and run this again." }
    }
    if (-not $python) {
        Info "No Python 3.10+ found. Installing Python 3.12 for your user..."
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Invoke-Native winget @("install", "-e", "--id", "Python.Python.3.12", "--scope", "user",
                "--silent", "--accept-package-agreements", "--accept-source-agreements")
        } else {
            $pyInst = Join-Path $env:TEMP "python-3.12.8-amd64.exe"
            Get-File "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" $pyInst
            $p = Start-Process $pyInst -ArgumentList "/quiet InstallAllUsers=0 PrependPath=0 Include_test=0" -Wait -PassThru
            if ($p.ExitCode -ne 0) { throw "Python installer failed (exit code $($p.ExitCode))" }
        }
        $python = Find-Python
        if (-not $python) { throw "Python was installed but could not be found. Restart your PC and run this installer again." }
    }
    Info "Using $python"

    # --- 3b. Microsoft C++ runtime (llama.cpp's programs need it; Windows Server lacks it) ---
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

    # --- 4. Server files ---------------------------------------------------
    Step "Installing the server files"
    Invoke-Native $python @("-I", (Join-Path $stage "rollback.py"), "--install-staged")
    Remove-Item $stage -Recurse -Force
    # Tells supervise.py, the tray and the scripts where the data lives.
    $ptr = Join-Path $InstallDir "data-dir.txt"
    if ($DataDir -ne $InstallDir) { Set-Content $ptr $DataDir -Encoding UTF8 }
    elseif (Test-Path $ptr) { Remove-Item $ptr -Force }

    $venv = Join-Path $InstallDir "venv"
    if (-not (Test-Path $venvPy)) {
        Info "Creating Python environment..."
        Invoke-Native $python @("-m", "venv", $venv)
    }
    $packages = @(
        "fastapi>=0.110", "uvicorn>=0.29", "httpx>=0.27", "pydantic>=2", "python-multipart",
        "mcp>=1.30,<2", "reportlab>=4", "defusedxml>=0.7", "beautifulsoup4>=4.12,<5", "pdfplumber>=0.11.6", "pypdfium2>=4.30,<6", "pypdf>=6", "python-docx>=1.2", "openpyxl>=3.1", "pystray>=0.19", "pillow>=10", "numpy>=1.26",
        "tzdata", "python-pptx>=1.0", "pint>=0.24")
    $stamp = Join-Path $venv "llmserver-packages.txt"
    if (Test-Packages $venvPy $stamp $packages) {
        Info "Python packages are up to date."
    } else {
        Info "Installing Python packages..."
        if (Test-Path $stamp) { Remove-Item $stamp -Force }
        Invoke-Native $venvPy @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
        Invoke-Native $venvPy (@("-m", "pip", "install", "--quiet", "--upgrade") + $packages)
        Set-Content $stamp ($packages -join " ")
    }

    # --- 5. llama.cpp engine -----------------------------------------------
    Step "Installing the llama.cpp engine"
    if (-not $pick) { $pick = Select-Engine $venvPy (Join-Path $InstallDir "app\llm_server.py") $device $driverMajor }
    if (Test-EngineInstalled $pick.label) {
        Info "Engine $($pick.label) is already installed."
    } else {
        if (-not (Test-Path $newEngine)) { Get-Engine $pick $newEngine }   # a first install
        Switch-Engine $newEngine
    }
    $exe = Find-Engine
    $llamaServer = $exe.FullName
    Info "Engine: $llamaServer"

    # --- 6. Model (picked from the GPU's memory unless -ModelUrl is given) ---
    $modelsDir = Join-Path $DataDir "models"
    $rec = $null
    try {
        $ErrorActionPreference = "Continue"
        if ($device -eq "cpu") {
            $recJson = & $venvPy (Join-Path $InstallDir "app\llm_server.py") recommend --device cpu --ram-mb $ramMB --cores $cores
        } else {
            $recJson = & $venvPy (Join-Path $InstallDir "app\llm_server.py") recommend --vram-mb $vramMB
        }
        $ErrorActionPreference = "Stop"
        $rec = ($recJson | Out-String) | ConvertFrom-Json
    } catch { $ErrorActionPreference = "Stop" }
    if (-not $rec) { throw "Could not work out settings for this GPU (llm_server.py recommend failed)." }
    if ($device -eq "cpu") { Info "Settings for $($rec.label): context $($rec.ctx), $($rec.parallel) replies at once" }
    else { Info "Settings for a $($rec.label) GPU: context $($rec.ctx), $($rec.parallel) replies at once" }

    $cfgPath = Join-Path $DataDir "config.json"
    $old = $null
    if (Test-Path $cfgPath) { $old = Read-EarlierConfig $cfgPath }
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

    # --- 6b. Vision file (image input), in the model's own folder -------------
    if ($NoVision) {
        Step "Skipping the vision file (-NoVision)"
        $mmprojPath = ""
    } elseif (-not $mmprojPath) {
        Step "Getting the vision file (lets the model read images)"
        $modelFolder = Split-Path $modelPath -Parent
        $existing = Get-ChildItem $modelFolder -Filter "mmproj*.gguf" -ErrorAction SilentlyContinue | Select-Object -First 1
        $urls = $VisionUrls
        if (-not $urls -or $urls.Count -eq 0) {
            # Vision files sit next to the model in its Hugging Face repo.
            $urls = @()
            if ($modelUrlNow -match '^(https://huggingface\.co/[^/]+/[^/]+/resolve/[^/]+/)') {
                $urls = @("$($Matches[1])mmproj-BF16.gguf", "$($Matches[1])mmproj-F16.gguf")
            }
        }
        if ($existing) {
            $mmprojPath = $existing.FullName
            Info "Already downloaded."
        } else {
            foreach ($u in $urls) {
                $dest = Join-Path $modelFolder ([IO.Path]::GetFileName(([uri]$u).AbsolutePath))
                try { Get-File $u $dest; $mmprojPath = $dest; break }
                catch { Info "Not available: $u" }
            }
            if (-not $mmprojPath) { Warn "Could not download a vision file; image input will be off. Everything else works." }
        }
    }
    if ($mmprojPath) { Info "Vision: $mmprojPath" }

    # --- 6b2. Draft model (GPU presets with room for it): a small model of the same family guesses a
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

    # --- 6c. Embedding model (for apps that index documents) ----------------
    $embedPath = ""
    if ($NoEmbeddings) {
        Step "Skipping the embedding model (-NoEmbeddings)"
    } else {
        Step "Getting the embedding model (for apps that search documents)"
        $embedDir = Join-Path $modelsDir "embeddings"
        New-Item -ItemType Directory -Force $embedDir | Out-Null
        $embedPath = Join-Path $embedDir ([IO.Path]::GetFileName(([uri]$EmbedUrl).AbsolutePath))
        if ((-not $PSBoundParameters.ContainsKey("EmbedUrl")) -and $old -and $old.embed_model -and (Test-Path ([string]$old.embed_model))) {
            $embedPath = [string]$old.embed_model   # an update keeps the embedding model in use
        }
        if (Test-Path $embedPath) { Info "Already downloaded." }
        else {
            try { Get-File $EmbedUrl $embedPath }
            catch { Warn "Could not download the embedding model; /v1/embeddings will be off. Everything else works."; $embedPath = "" }
        }
    }

    # --- 7. Config ---------------------------------------------------------
    Step "Writing settings"
    $bindHost = "127.0.0.1"
    if ($ListenAll) {
        $bindHost = "0.0.0.0"
        # Other devices never get in without signing in (a password) or an app key: only this PC has free access.
        if (-not $ApiKey) { Info "-ListenAll: other devices on your network can reach the server once you set a password or create an app key." }
    }
    # Keep everything from an earlier install (password, app keys, search key, chosen
    # model, home-network setting...) and only update what the installer manages.
    $cfg = [ordered]@{}
    if ($old) { foreach ($p in $old.PSObject.Properties) { $cfg[$p.Name] = $p.Value } }
    if (-not $ListenAll -and $old -and $old.host) { $bindHost = $old.host }
    if ($ServerMode) { $bindHost = "127.0.0.1" }   # behind Caddy the server is never reachable directly
    $cfg["host"] = $bindHost
    # Port, context and replies-at-once: keep what was chosen before (e.g. in Settings)
    # unless given on the command line now; a new install starts from the GPU's preset.
    if ($PSBoundParameters.ContainsKey("Port") -or -not $cfg.Contains("port")) { $cfg["port"] = $Port }
    if ($PSBoundParameters.ContainsKey("Ctx")) { $cfg["ctx"] = $Ctx }
    elseif (-not $cfg.Contains("ctx")) { $cfg["ctx"] = [int]$rec.ctx }
    if ($PSBoundParameters.ContainsKey("Parallel")) { $cfg["parallel"] = $Parallel }
    elseif (-not $cfg.Contains("parallel")) { $cfg["parallel"] = [int]$rec.parallel }
    $Port = [int]$cfg["port"]
    if (-not $cfg.Contains("max_tokens")) { $cfg["max_tokens"] = 4096 }
    $cfg["llama_server"] = $llamaServer
    $cfg["device"] = $device
    if ($PSBoundParameters.ContainsKey("Threads")) { $cfg["threads"] = $Threads }
    $cfg["model"] = $modelPath; $cfg["mmproj"] = $mmprojPath; $cfg["embed_model"] = $embedPath
    if ($draftPath) { $cfg["draft_model"] = $draftPath }
    if ($ApiKey -or -not $cfg.Contains("api_key")) { $cfg["api_key"] = $ApiKey }
    if (-not $BackupDir -and $ServerMode) { $BackupDir = Join-Path $DataDir "backups" }
    if ($BackupDir) {
        $cfg["backup_dir"] = $BackupDir
        if ($PSBoundParameters.ContainsKey("BackupKeep") -or -not $cfg.Contains("backup_keep")) { $cfg["backup_keep"] = $BackupKeep }
        if (-not $cfg.Contains("backup_hour")) { $cfg["backup_hour"] = 3 }
        New-Item -ItemType Directory -Force $BackupDir | Out-Null
    }
    if ($ServerMode) {
        $cfg["server_mode"] = $true
        $cfg["proxy_port"] = $ProxyPort
        $cfg["public_url"] = "https://$Domain"
        $cfg["domain"] = $Domain
        $cfg["start_at_boot"] = $true
        if ($AcmeEmail) { $cfg["acme_email"] = $AcmeEmail }
    } else {
        foreach ($k in "server_mode", "proxy_port", "public_url", "domain", "acme_email") { if ($cfg.Contains($k)) { $cfg.Remove($k) } }
    }
    $cfg | ConvertTo-Json -Depth 10 | Set-Content $cfgPath -Encoding UTF8
    if ($Password) {
        if ($Password.Length -lt 12) { throw "-Password needs at least 12 characters." }
        $env:LLM_NEW_PASSWORD = $Password
        Invoke-Native $venvPy @((Join-Path $InstallDir "app\llm_server.py"), "set-password", "--config", $cfgPath)
        Remove-Item Env:\LLM_NEW_PASSWORD
    } elseif ($ServerMode) {
        $hasPw = $false
        try { $hasPw = [bool]((Get-Content $cfgPath -Raw | ConvertFrom-Json).password_hash) } catch { }
        if (-not $hasPw) {
            Step "Choose the admin password (you sign in as 'admin' with it)"
            Info "At least 12 characters. It isn't shown while you type."
            Invoke-Native $venvPy @((Join-Path $InstallDir "app\llm_server.py"), "set-password", "--config", $cfgPath)
        }
    }
    Info "Saved $cfgPath (edit it to change settings, then restart the server)"

    if ($ServerMode) {
        Install-ServerParts -VenvPy $venvPy -Port $Port
        return
    }

    # --- 8. Shortcuts ------------------------------------------------------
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

    # --- 9. Start ----------------------------------------------------------
    Step "Starting the server and tray icon"
    Start-Process -FilePath $pyw -ArgumentList "$tray --open" -WorkingDirectory $InstallDir

    Write-Host ""
    Write-Host "Done! Chat at http://127.0.0.1:$Port  (or use the 'LLM Chat' desktop shortcut)" -ForegroundColor Green
    Info "The model takes about 10-60 seconds to load; the page shows when it's ready."
    Info "API for apps: http://127.0.0.1:$Port/v1  (OpenAI-compatible)"
    Info "Logs: $(Join-Path $DataDir 'logs')"
    Info "Look for the chat-bubble icon in the taskbar tray (it may be under the ^ arrow)."
    Info "To use the chat from your phone: Start menu > LLM Server > Enable phone access."
    Info "To connect other apps: chat page > Settings > Connect an app."
    Info "To keep it running after reboots without logging in: tray menu > Start before login."
}

$failed = $false
try {
    Install-LLMServer
} catch {
    $failed = $true
    Write-Host ""
    Write-Host "Installation failed: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Fix the problem above and run the installer again; finished steps are skipped." -ForegroundColor Red
}
Write-Host ""
if (-not $NoPause) { Read-Host "Press Enter to close" }
if ($failed) { exit 1 }
