"""What both installers check before they download or change anything (--check-only / -CheckOnly), and their log."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import IS_WIN, ROOT, free_port
from test_ops import run_powershell

LINUX = pytest.mark.skipif(IS_WIN or not shutil.which("bash"), reason="needs Linux")
POWERSHELL = pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not installed")
SECRET, KEY = "correct-horse-battery", "key-0123456789"


@pytest.fixture(scope="module", autouse=True)
def built():
    for system in ("linux", "windows"):
        subprocess.run([sys.executable, str(ROOT / system / "build.py")], check=True, capture_output=True)


@pytest.fixture
def web(tmp_path):
    """A download server with one 3 MB model."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "m.gguf").write_bytes(b"GGUF" + bytes(3 << 20))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp_path / "web")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_port
    httpd.shutdown()


# ---------------------------------------------------------------- Linux

def linux(tmp_path, *options, path=""):
    return subprocess.run(["bash", str(ROOT / "dist" / "install.sh"), "--cpu", "--install-dir", str(tmp_path / "inst"), *options],
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                          env={"PATH": f"{path}{os.path.dirname(sys.executable)}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path)})


@LINUX
def test_check_rejects_nested_data_and_colliding_office_port(tmp_path, web):
    r = linux(tmp_path, "--check-only", "--data-dir", str(tmp_path / "inst" / "nested"))
    assert r.returncode and "outside the install folder" in r.stderr
    r = linux(tmp_path, "--check-only", "--port", "8002", "--no-embeddings", "--model-url", f"http://127.0.0.1:{web}/m.gguf")
    assert r.returncode and "reserved for the Office worker" in r.stdout
    assert not (tmp_path / "inst").exists()


@LINUX
def test_linux_reports_every_problem_at_once_and_changes_nothing(tmp_path, web):
    missing = f"http://127.0.0.1:{web}/missing.gguf"
    r = linux(tmp_path, "--check-only", "--password", "short", "--port", str(web), "--model-url", missing,
              "--embed-file", str(ROOT / "README.md"), "--engine-file", "/no/engine.tgz")
    assert r.returncode == 1 and "5 problem(s) found" in r.stderr and "nothing was changed" in r.stderr, r.stdout + r.stderr
    problems = [line for line in r.stdout.splitlines() if "PROBLEM" in line]
    for part in ("at least 12 characters", "README.md is not a GGUF file", "/no/engine.tgz doesn't exist",
                 f"port {web} is already used", f"{missing} isn't there (HTTP 404)"):
        assert sum(part in p for p in problems) == 1, (part, problems)
    assert not (tmp_path / "inst").exists()


@LINUX
def test_linux_checks_the_disk_with_the_size_of_the_downloads(tmp_path, web):
    (tmp_path / "bin").mkdir()
    df = tmp_path / "bin" / "df"
    options = ("--check-only", "--port", str(free_port()), "--model-url", f"http://127.0.0.1:{web}/m.gguf", "--no-embeddings")
    needed = 1000 + 100 + 50 + 3      # MB: program, engine, its archive, model
    for free, ok in ((needed, True), (needed - 1, False)):
        df.write_text(f'#!/bin/sh\ncase "$*" in *target*) echo Mounted; echo /;; *) echo Avail; echo {free * 1024};; esac\n')
        df.chmod(0o755)
        r = linux(tmp_path, *options, path=f"{tmp_path / 'bin'}:")
        assert (r.returncode == 0) is ok, r.stdout + r.stderr
        assert ("No problems found" if ok else f"not enough space on the disk of /: {needed} MB needed, {free} MB free") in r.stdout
    assert not (tmp_path / "inst").exists()


@LINUX
def test_linux_log_has_the_errors_but_no_secrets(tmp_path):
    """Stops at the checks: the log stays in /tmp and holds what the screen showed."""
    r = linux(tmp_path, "--password", SECRET, "--api-key", KEY, "--engine-file", "/no/engine.tgz", "--no-embeddings",
              "--port", str(free_port()), "--model-url", "http://127.0.0.1:9/m.gguf?token=not-hex")
    log = re.search(r"Log of this run: (/tmp/llmserver-install-\w+)", r.stdout).group(1)
    try:
        with open(log, encoding="utf-8") as f:
            text = f.read()
        assert oct(os.stat(log).st_mode)[-3:] == "600"
    finally:
        os.remove(log)
    assert "--password (hidden) --api-key (hidden)" in text and "Installation failed: 2 problem(s)" in text
    assert "127.0.0.1:9 can't be reached" in text
    assert not any(s in text for s in (SECRET, KEY, "not-hex")), text


@LINUX
def test_linux_log_lines():
    source = (ROOT / "linux" / "install.template.sh").read_text(encoding="utf-8")
    function = re.search(r"^log_lines\(\) \{.*?^\}", source, re.S | re.M).group()
    shown = f"\x1b[36m==> Step\x1b[0m\n###  10%\r##### 100%\r\nkey={SECRET}\nhttps://a.b/m.gguf?token=x&y=1 failed\nlast"
    r = subprocess.run(["bash", "-c", f"set -euo pipefail; PASSWORD={SECRET}; API_KEY=''\n{function}\nlog_lines"], input=shown,
                       capture_output=True, text=True, check=True)
    assert [re.sub(r"^\d\d:\d\d:\d\d ", "", line) for line in r.stdout.splitlines()] == [
        "==> Step", "##### 100%", "key=(hidden)", "https://a.b/m.gguf failed", "last"]


# ---------------------------------------------------------------- Windows

def windows(tmp_path, web, code, free=100_000, **settings):
    """Runs the checks of install.ps1 with a stand-in for the things that only Windows has."""
    here = {"InstallDir": str(tmp_path / "inst"), "DataDir": str(tmp_path / "data"), "Port": 8000, "ProxyPort": 8001, "Password": "",
            "ApiKey": "", "ModelUrl": f"http://127.0.0.1:{web}/m.gguf", "EmbedUrl": f"http://127.0.0.1:{web}/m.gguf", **settings}
    presets = re.search(r"^\$PRESETS = '[^']*'", (ROOT / "dist" / "install.ps1").read_text(), re.M).group()
    values = "\n".join(f"${k} = " + (f"${str(v).lower()}" if isinstance(v, bool) else str(v) if isinstance(v, int) else f"'{v}'")
                       for k, v in here.items())
    curl = "" if IS_WIN else "function curl.exe { & /usr/bin/curl @args }\n"
    temp = "" if IS_WIN else f"$env:TEMP = '{tmp_path}'\n"
    return run_powershell(tmp_path / "check.ps1", f"""
{presets}
{temp}{curl}$Given = @{{}}
{values}
function Step($text) {{ }}
function Get-NetTCPConnection($LocalPort) {{ if ($LocalPort -eq $BusyPort) {{ @{{ OwningProcess = $PID }} }} }}
function Get-Service {{ }}
function Get-FreeMB {{ {free} }}
{code}
""")


@POWERSHELL
def test_windows_reports_every_problem_at_once_and_changes_nothing(tmp_path, web):
    missing = f"http://127.0.0.1:{web}/missing.gguf"
    r = windows(tmp_path, web, 'try { Test-Machine $null "cpu" 16 8 } catch { "STOPS $_" }', free=1000, Password="short",
                ServerMode=True, Domain="llm.localhost", BusyPort=443, ModelUrl=missing)
    problems = [line for line in r.stdout.splitlines() if "PROBLEM" in line]
    for part in ("at least 12 characters", "Port 443 is already used", f"{missing} isn't there (HTTP 404)", "Not enough space on"):
        assert sum(part in p for p in problems) == 1, (part, r.stdout + r.stderr)
    assert "STOPS 4 problem(s) found" in r.stdout and "nothing was changed" in r.stdout
    assert not (tmp_path / "inst").exists() and not (tmp_path / "data").exists()
    assert not [p.name for p in tmp_path.iterdir() if p.name.startswith(".llmserver-")]


@POWERSHELL
def test_windows_checks_the_disk_with_the_size_of_the_downloads(tmp_path, web):
    needed = 1000 + 100 + 50 + 3 + 3 + 1      # MB: program, engine, its archive, two models; rounded up
    for free, ok in ((needed, True), (needed - 1, False)):
        r = windows(tmp_path, web, 'try { Test-Machine $null "cpu" 16 8 } catch { "STOPS $_" }', free=free)
        assert (f"about {needed} MB needed" if ok else f"{needed} MB needed, {free} MB free") in r.stdout, r.stdout + r.stderr
        assert ("STOPS" not in r.stdout) is ok


@POWERSHELL
def test_windows_update_keeps_its_ports_model_and_password(tmp_path, web):
    for d in ("inst", "data"):
        (tmp_path / d).mkdir()
    (tmp_path / "inst" / "stop.ps1").write_text("")
    model = tmp_path / "data" / "mine.gguf"
    model.write_text("GGUF")
    old = json.dumps({"port": 8123, "proxy_port": 8001, "password_hash": "x", "model": str(model), "embed_model": str(model)})
    r = windows(tmp_path, web, f"""Test-Machine ('{old.replace(os.sep, '/')}' | ConvertFrom-Json) "cpu" 16 8""", BusyPort=8123,
                ServerMode=True, Domain="llm.localhost", ModelUrl="", EmbedUrl="http://127.0.0.1:9/e.gguf")
    assert "No problems found" in r.stdout and "about 450 MB needed" in r.stdout, r.stdout + r.stderr
    assert "Models to download" not in r.stdout


@POWERSHELL
@pytest.mark.parametrize("device,gb,cores", [("gpu", 8, 4), ("gpu", 11.6, 4), ("gpu", 15.9, 4), ("gpu", 24, 4), ("gpu", 80, 4),
                                             ("cpu", 4, 2), ("cpu", 8, 2), ("cpu", 16, 2), ("cpu", 16, 8), ("cpu", 64, 16)])
def test_windows_checks_the_model_that_it_will_install(tmp_path, web, device, gb, cores):
    asked = ["recommend", "--device", device, *(["--vram-mb", str(int(gb * 1024))] if device == "gpu" else
                                                ["--ram-mb", str(int(gb * 1024)), "--cores", str(cores)])]
    rec = json.loads(subprocess.run([sys.executable, str(ROOT / "llm_server.py"), *asked], check=True, capture_output=True).stdout)
    r = windows(tmp_path, web, f"""
$Need = @{{}}
function Add-Download($Url, $Folder) {{ Write-Host "GET $Url"; "" }}
Test-Downloads $null "{device}" {gb} {cores}""", ModelUrl="", NoEmbeddings=True)
    want = [rec["model_url"], rec["vision_urls"][0], *([rec["draft_url"]] if rec["draft_url"] else [])]
    assert [line[4:] for line in r.stdout.splitlines() if line.startswith("GET ")] == want, r.stdout + r.stderr


@POWERSHELL
def test_windows_log_has_the_errors_but_no_secrets(tmp_path, web):
    program = tmp_path / "program.py"
    program.write_text("import sys\nprint('out Thượng', flush=True)\nprint('went wrong', file=sys.stderr)\nsys.exit(3)\n", encoding="utf-8")
    (tmp_path / "logs").mkdir()
    for n in ("install.log", "install.log.1", "install.log.2", "install.log.3"):
        (tmp_path / "logs" / n).write_text(n)
    r = windows(tmp_path, web, f"""
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$Given = @{{ Password = $Password; ApiKey = $ApiKey; Port = 8000 }}
Start-Log
Info "https://a.b/m.gguf?token=not-hex {SECRET} {KEY}"
$caught = ""
$out = try {{ Invoke-Native "{sys.executable}" @("{program}") }} catch {{ $caught = "$_" }}
Move-Log "{tmp_path / 'logs'}"
Info "after"
"CAUGHT $caught"; "ENCODING [$env:PYTHONIOENCODING]"
""", Password=SECRET, ApiKey=KEY)
    log = (tmp_path / "logs" / "install.log").read_text(encoding="utf-8")
    assert "failed (exit code 3)" in r.stdout and "ENCODING []" in r.stdout and "went wrong" in r.stdout, r.stdout + r.stderr
    for part in ("-Password (hidden)", "-Port 8000", "out Thượng", "went wrong", "https://a.b/m.gguf (hidden) (hidden)", "after"):
        assert part in log, (part, log)
    assert not any(s in log for s in (SECRET, KEY, "not-hex")), log
    assert [(tmp_path / "logs" / f"install.log.{i}").read_text() for i in (1, 2, 3)] == ["install.log", "install.log.1", "install.log.2"]


def test_the_password_is_asked_before_the_downloads():
    for text, steps in (((ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii").split("function Install-LLMServer {")[1],
                         ("Test-Machine $earlier", "if ($CheckOnly) { return }", "= Read-Password", "Expand-Archive")),
                        ((ROOT / "linux" / "install.template.sh").read_text(encoding="utf-8").split("\nmain() {")[1],
                         ("    check_machine", '"$CHECK_ONLY" = 0 ] || exit 0', "then ask_password", "apt-get update", "mkdir -p"))):
        at = [text.index(s) for s in steps]
        assert at == sorted(at)
