"""What an installer writes into config.json: the rules, and both installers' own step with the same answer."""
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from conftest import IS_WIN, ROOT, SERVER
from llmserver.install_settings import apply

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
INSTALLERS = [pytest.param("linux", marks=pytest.mark.skipif(IS_WIN or not shutil.which("bash"), reason="needs Linux + bash")),
              pytest.param("windows", marks=pytest.mark.skipif(not POWERSHELL, reason="PowerShell not installed"))]
# An earlier install on a graphics card, with what its owner chose.
EARLIER = {"host": "0.0.0.0", "port": 8100, "ctx": 32768, "parallel": 4, "max_tokens": 2000, "device": "gpu", "threads": 6,
           "password_hash": "keep", "api_key": "old-key", "api_keys": [{"id": "k1", "name": "Zoë"}], "backup_keep": 3,
           "backup_hour": 5, "brave_api_key": "b", "tool_settings": {"make_file": {"enabled": False}}, "draft_model": ""}


def test_an_update_keeps_what_was_chosen():
    cfg = dict(EARLIER, backup_dir="", model="old.gguf")
    apply(cfg, {"data_dir": "/data", "device": "gpu", "preset_ctx": "16384", "preset_parallel": "2", "llama_server": "engine",
                "model": "old.gguf", "embed_model": "e.gguf", "server_mode": "0", "listen_all": "0", "keep_model": "1"})
    assert {k: cfg[k] for k in EARLIER} == EARLIER and cfg["backup_dir"] == ""
    assert (cfg["llama_server"], cfg["model"], cfg["mmproj"], cfg["embed_model"]) == ("engine", "old.gguf", "", "e.gguf")


@pytest.fixture(params=INSTALLERS)
def install(request, tmp_path):
    """Runs the installer's own step with these options and returns the settings it wrote."""
    data, inst = tmp_path / "Dữ liệu", tmp_path / "inst"
    data.mkdir()
    (inst / "app").mkdir(parents=True)
    (inst / "app" / "llm_server.py").write_text(
        f"import runpy, sys\nsys.argv[0] = r'{SERVER}'\nsys.path.insert(0, r'{ROOT}')\nrunpy.run_path(r'{SERVER}', run_name='__main__')\n")
    models = {name: str(tmp_path / name) for name in ("new.gguf", "old.gguf", "vision.gguf")}
    for path in models.values():
        open(path, "w").close()
    path = data / "config.json"

    def linux(device, keep, options):
        source = (ROOT / "linux" / "install.template.sh").read_text(encoding="utf-8")
        defaults = source[source.index('SERVER_MODE=0; DOMAIN=""'):source.index('ENGINE_TAG=""')]
        step = source[source.index("    # --- 5. Settings"):source.index('    if [ -n "$PASSWORD" ]; then\n')]
        given = {"BackupDir": "BACKUP_DIR", "BackupKeep": "BACKUP_KEEP", "ApiKey": "API_KEY", "AcmeEmail": "ACME_EMAIL",
                 "ServerMode": "SERVER_MODE", "ListenAll": "LISTEN_ALL"}
        script = "\n".join([
            "set -eu", defaults, re.search(r"^json_get\(\).*?^}", source, re.S | re.M).group(),
            "step() { :; }; info() { :; }; warn() { :; }; die() { echo \"FAILED $*\"; exit 1; }", "main() {",
            f"local SYS_PY='{sys.executable}' VENV_PY='{sys.executable}' APP='{inst}/app/llm_server.py' DATA_DIR='{data}'",
            f"local cfg_path='{path}' DEVICE={device} LLAMA_SERVER=engine MODEL_PATH='{models['new.gguf']}' MMPROJ_PATH=''",
            f"local EMBED_PATH='' DRAFT_PATH='' PROXY_PORT=8001 keep_model={int(keep)}",
            """rec_get() { case "$1" in *ctx*) echo 8192 ;; *) echo 1 ;; esac; }""",
            *(f"{given.get(k, k.upper())}='{int(v) if v is True else v}'" for k, v in options.items() if k != "NoModel"),
            *(f"{k}=1" for k, option in (("PORT_SET", "Port"), ("API_KEY_SET", "ApiKey")) if option in options),
            step, 'echo "PORT=$PORT BACKUPS=$BACKUP_DIR"', "}", "main"])
        return ["bash", "-c", script]

    def windows(device, keep, options):
        source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
        step = source[source.index("        # --- 5. Config"):source.index("        if ($Password) {\n")]
        functions = [re.search(rf"^(?:function|filter) {name}\b.*?^}}", source, re.S | re.M).group()
                     for name in ("Write-Log", "Add-ToLog", "Invoke-Native", "Read-EarlierConfig", "Write-Settings")]
        given = {k: "$true" if v is True else v if isinstance(v, int) else f"'{v}'" for k, v in options.items()}
        script = tmp_path / "step.ps1"
        script.write_text("\n".join([
            '$ErrorActionPreference = "Stop"', "function Step($t) { }", "function Info($t) { }", "function Warn($t) { }", *functions,
            "$Port = 8000; $Ctx = 16384; $Parallel = 2; $Threads = 0; $BackupKeep = 0; $ProxyPort = 8001; $ApiKey = ''; $BackupDir = ''",
            "$Domain = ''; $AcmeEmail = ''; $ServerMode = $false; $ListenAll = $false; $NoVision = $false; $NoModel = $false",
            f"$InstallDir = '{inst}'; $DataDir = '{data}'; $cfgPath = '{path}'; $venvPy = '{sys.executable}'; $device = '{device}'",
            "$rec = '{\"ctx\": 8192, \"parallel\": 1}' | ConvertFrom-Json; $llamaServer = 'engine'; $embedPath = ''; $draftPath = ''",
            f"$modelPath = '{models['new.gguf']}'; $mmprojPath = ''; $keepOld = ${str(keep).lower()}",
            "$Given = @{ " + "; ".join(f"{k} = {v}" for k, v in given.items()) + " }", *(f"${k} = {v}" for k, v in given.items()),
            step, '"PORT=$Port BACKUPS=$((Read-EarlierConfig $cfgPath).backup_dir)"',
            'if ($env:LLM_SET_API_KEY) { throw "a key was left in the environment" }']), encoding="utf-8-sig")
        return [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]

    def run(earlier=None, device="gpu", keep=False, **options):
        if earlier is not None:
            path.write_text(json.dumps(earlier), encoding="utf-8")
        command = {"linux": linux, "windows": windows}[request.param](device, keep, options)
        r = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        cfg = json.loads(path.read_text(encoding="utf-8"))
        assert f"PORT={cfg['port']} " in r.stdout
        return SimpleNamespace(cfg=cfg, output=r.stdout, data=data, models=models)
    return run


def picked(cfg, names):
    return {name: cfg.get(name) for name in names}


def test_new_install(install):
    got = install()
    assert got.cfg == {"host": "127.0.0.1", "port": 8000, "ctx": 8192, "parallel": 1, "device": "gpu", "max_tokens": 4096,
                       "llama_server": "engine", "model": got.models["new.gguf"], "mmproj": "", "embed_model": "", "api_key": "",
                       "backup_dir": str(got.data / "backups"), "backup_keep": 7, "backup_hour": 3}
    assert (got.data / "backups").is_dir() and [p.name for p in got.data.iterdir() if p.is_file()] == ["config.json"]
    if os.name == "posix":
        assert (got.data / "config.json").stat().st_mode & 0o777 == 0o600


def test_ordinary_update(install):
    got = install(EARLIER)
    assert picked(got.cfg, EARLIER) == EARLIER and "The engine runs on" not in got.output
    assert json.loads((got.data / "config.json.before-update").read_text(encoding="utf-8")) == EARLIER


def test_from_the_graphics_card_to_the_processor_and_back(install):
    """Windows kept 32768 and 4 on a processor. What isn't sized for the graphics card stays."""
    got = install(EARLIER, device="cpu")
    assert picked(got.cfg, EARLIER) == {**EARLIER, "device": "cpu", "ctx": 8192, "parallel": 1}
    assert "runs on the processor now: context 8192, replies at once 1 (before: 32768, 4)" in got.output
    got = install(dict(got.cfg, ctx=4096), device="gpu", Parallel=3)       # what is given now wins
    assert picked(got.cfg, ("device", "ctx", "parallel")) == {"device": "gpu", "ctx": 8192, "parallel": 3}


def test_options_of_this_run(install):
    got = install(EARLIER, Port=9000, Ctx=4096, Parallel=2, Threads=3, ApiKey="new key", BackupDir="off", BackupKeep=9, ListenAll=True)
    assert picked(got.cfg, ("port", "ctx", "parallel", "threads", "api_key", "backup_dir", "backup_keep", "host", "password_hash")) == {
        "port": 9000, "ctx": 4096, "parallel": 2, "threads": 3, "api_key": "new key", "backup_dir": "", "backup_keep": 9,
        "host": "0.0.0.0", "password_hash": "keep"}
    assert install(got.cfg).cfg["backup_dir"] == ""        # stays off


def test_server_mode(install):
    got = install(EARLIER, ServerMode=True, Domain="chat.example.com", AcmeEmail="me@example.com")
    server = {"host": "127.0.0.1", "server_mode": True, "domain": "chat.example.com", "public_url": "https://chat.example.com",
              "proxy_port": 8001, "acme_email": "me@example.com", "start_at_boot": True, "backup_keep": 3}
    assert picked(got.cfg, server) == server
    assert "server_mode" not in install(got.cfg).cfg and install({}, ServerMode=True, Domain="a.example.com").cfg["backup_keep"] == 14


def run_part(tmp_path, installer, begin, part, end):
    """Runs a few lines of an installer, with what they need before and after them."""
    if installer == "linux":
        command = ["bash", "-c", f"set -euo pipefail\n{begin}\nrun() {{\n{part}\n}}\nrun\n{end}"]
    else:
        (tmp_path / "part.ps1").write_text(f'$ErrorActionPreference = "Stop"\n{begin}\n{part}\n{end}\n', encoding="utf-8-sig")
        command = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "part.ps1")]
    r = subprocess.run(command, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines()


def cut(source, start, end):
    return source[source.index(start):source.index(end, source.index(start))]


TEMPLATES = {"linux": "linux/install.template.sh", "windows": "windows/install.template.ps1"}


@pytest.mark.parametrize("installer", INSTALLERS)
@pytest.mark.parametrize("earlier,given,wanted", [
    (None, None, "8001  False"), ({"proxy_port": 9001, "tls_internal": True, "acme_email": "me@example.com"}, None, "9001 me@example.com True"),
    ({"proxy_port": 9001}, 9002, "9002  False")])
def test_an_update_keeps_the_choices_for_https(tmp_path, installer, earlier, given, wanted):
    """Another program may have 8001, so the owner chose another port. The update went back to 8001, or stopped because it was used."""
    source = (ROOT / TEMPLATES[installer]).read_text(encoding="utf-8")
    if earlier:
        (tmp_path / "config.json").write_text(json.dumps({"server_mode": True, "domain": "chat.example.com", **earlier}))
    if installer == "linux":
        out = run_part(tmp_path, installer, "\n".join([
            cut(source, 'SERVER_MODE=0; DOMAIN=""', "usage()"), cut(source, "json_get() {", "# ---"), 'die() { echo "$*" >&2; exit 1; }',
            f'DATA_DIR="{tmp_path}"; SYS_PY="{sys.executable}"; SERVER_MODE=1; PROXY_PORT="{given or ""}"']),
            cut(source, '    local cfg_path="$DATA_DIR/config.json" earlier_server', '    if [ "$earlier_server" = "true" ]'),
            'echo "$PROXY_PORT $ACME_EMAIL $([ "$TLS_INTERNAL" = 1 ] && echo True || echo False)"')
    else:
        out = run_part(tmp_path, installer, "\n".join([
            cut(source, "function Read-EarlierConfig", "\n}") + "\n}", f"$DataDir = '{tmp_path}'; $ServerMode = $true; $Domain = ''; $AcmeEmail = ''",
            f"$ProxyPort = {given or 8001}; $Given = @{{ {f'ProxyPort = {given}' if given else ''} }}"]),
            cut(source, "    $earlier = $null", "    if ($ServerMode) {\n        Write-Host"),
            '"$ProxyPort $AcmeEmail $([bool]($earlier -and $earlier.tls_internal))"')
    assert out == [wanted]


@pytest.mark.parametrize("installer", INSTALLERS)
def test_other_files_in_the_backup_folder_keep_their_rights(tmp_path, installer):
    """The folder may be one for the backups of several programs: only ours get a new owner or new permissions."""
    source = (ROOT / TEMPLATES[installer]).read_text(encoding="utf-8")
    folder = tmp_path / "data-backups"      # its name starts like that of the data folder: it is another one all the same
    for name in ("llm-backup-20261226-030000.zip", "llm-backup-documents/ab/abcd", "accounting.bak", "photos/one.jpg"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")
    if installer == "linux":
        out = run_part(tmp_path, installer, "\n".join([
            f'DATA_DIR="{tmp_path}/data"; BACKUP_DIR="{folder}"', 'chown() { echo "$1 ${*: -1}"; }', "chmod() { :; }"]),
            cut(source, '    if [ -n "$BACKUP_DIR" ]; then case "$BACKUP_DIR/" in "$DATA_DIR/"*) ;; *)\n        chown', "    # --- systemd services"), "")
        assert out == [f"llmserver:llmserver {folder}", f"-R {folder}/llm-backup-20261226-030000.zip", f"-R {folder}/llm-backup-documents"]
    else:
        out = run_part(tmp_path, installer, "\n".join([
            f"$DataDir = '{tmp_path / 'data'}'; $cfgObj = @{{ backup_dir = '{folder}' }}; $admins = 'A'; $system = 'S'",
            'function Set-Acl2($Path, $ArgList) { "$($ArgList[0]) $Path" }', 'function Set-PrivateFolder($Path) { "everything in $Path" }']),
            cut(source, "    $backups = [string]$cfgObj.backup_dir", "    # --- Start: the server first"), "")
        assert sorted(out) == [f"/inheritance:r {folder}", *(f"/reset {folder / n}" for n in ("llm-backup-20261226-030000.zip", "llm-backup-documents"))]


def test_model_switched_in_settings_during_the_download(install):
    paths = install().models
    earlier = dict(EARLIER, model=paths["old.gguf"], mmproj=paths["vision.gguf"])
    kept = install(earlier, keep=True).cfg
    assert (kept["model"], kept["mmproj"]) == (paths["old.gguf"], paths["vision.gguf"])
    assert install(earlier).cfg["model"] == paths["new.gguf"]                               # another model was asked for
    if "windows" in os.environ.get("PYTEST_CURRENT_TEST", ""):
        # -NoModel uses the newest file in the models folder. Windows went back to the model before.
        assert install(earlier, keep=True, NoModel=True).cfg["model"] == paths["new.gguf"]


@pytest.mark.parametrize("content", ['{"password_hash": "keep-me",', "[]", ""])
def test_unreadable_settings_are_left_alone(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_text(content)
    env = {**os.environ, "LLM_SET_DATA_DIR": str(tmp_path), "LLM_SET_DEVICE": "cpu"}
    r = subprocess.run([sys.executable, str(SERVER), "write-settings"], env=env, capture_output=True, text=True)
    assert r.returncode and "can't be read" in r.stderr and path.read_text() == content and len(list(tmp_path.iterdir())) == 1
