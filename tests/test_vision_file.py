"""A model only gets its own vision file: the engine doesn't start with the one of another model."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import FAKE_ENGINE, SERVER, wait_http, write_gguf
from llmserver.models import vision_file, vision_urls

ROOT = Path(SERVER).parent
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
RECOMMENDED = "https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf"


def repo(name):
    return [f"https://huggingface.co/{name}/resolve/main/mmproj-{kind}.gguf" for kind in ("BF16", "F16")]


@pytest.fixture
def text_only(tmp_path):
    """A text-only model, next to the vision file that an earlier update downloaded for another model."""
    folder = tmp_path / "models" / "someone__TextOnly-8B-GGUF"
    folder.mkdir(parents=True)
    write_gguf(folder / "mmproj-BF16.gguf", arch="clip", made_for=2560)
    return write_gguf(folder / "TextOnly-8B-Q4_K_M.gguf", arch="llama", width=4096)


def test_vision_file_of_another_model_is_skipped(text_only):
    assert vision_file(str(text_only)) is None
    fits = write_gguf(text_only.with_name("mmproj-F16.gguf"), arch="clip", made_for=4096)
    assert vision_file(str(text_only)) == str(fits)
    # Older files and unreadable ones don't say which model they are for: used as before.
    old = text_only.with_name("mmproj-0-old.gguf")
    old.write_bytes(b"GGUF")
    assert vision_file(str(text_only)) == str(old)


def test_vision_file_comes_from_the_models_own_repository(tmp_path):
    models = tmp_path / "models"
    assert vision_urls(str(models / "someone__Some__Model-GGUF" / "m.gguf")) == repo("someone/Some__Model-GGUF")
    assert vision_urls(str(models / "Qwen3.5-9B-Q4_K_M.gguf")) == repo("unsloth/Qwen3.5-9B-GGUF")   # a preset, copied here
    assert vision_urls(str(models / "mine.gguf")) == vision_urls(str(models / "mine.gguf"), "http://localhost/mine.gguf") == []
    at = "https://huggingface.co/a/b/resolve/v2/"
    assert vision_urls(str(models / "x__y" / "b.gguf"), at + "b.gguf")[0] == at + "mmproj-BF16.gguf"


def test_installers_ask_for_the_vision_file(text_only):
    out = subprocess.run([sys.executable, str(SERVER), "vision", "--model", str(text_only), "--url", ""],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == {"file": "", "urls": repo("someone/TextOnly-8B-GGUF")}


def test_models_page_starts_a_text_only_model_without_it(make_server, text_only):
    models = text_only.parent.parent
    first = write_gguf(models / "first.gguf")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", first, "--models-dir", models)
    listed = {m["name"]: m["vision"] for m in s.get("/api/models").json()["models"]}
    assert listed == {"first.gguf": False, text_only.name: False}
    s.post("/api/models/activate", json={"path": f"{text_only.parent.name}/{text_only.name}"}).raise_for_status()
    health = wait_http(s.url + "/health")
    assert health["model"].startswith("TextOnly") and health["vision"] is False and "--mmproj" not in s.engine_log()


@pytest.mark.skipif(not POWERSHELL, reason="PowerShell not installed")
@pytest.mark.parametrize("kept", [True, False])
def test_windows_installer_step(tmp_path, text_only, kept):
    source = (ROOT / "windows" / "install.template.ps1").read_text(encoding="ascii")
    step = source[source.index("    # --- 2f. Vision file"):source.index("    # --- 2g. Draft model")]
    native = "\n".join(re.search(rf"^(?:function|filter) {name}\b.*?^}}", source, re.S | re.M).group()
                       for name in ("Write-Log", "Add-ToLog", "Invoke-Native"))
    script = tmp_path / "step.ps1"
    script.write_text(f'''$ErrorActionPreference = "Stop"
function Step($t) {{ }}
function Info($t) {{ "INFO $t" }}
function Warn($t) {{ "WARN $t" }}
function Get-File($Url, $OutFile) {{ "GET $Url"; throw "404" }}
{native}
$NoVision = $false; $NoModel = $false; $VisionUrls = @(); $mmprojPath = ""; $modelUrlNow = "{RECOMMENDED}"
$python = "{sys.executable}"; $newApp = "{SERVER}"; $modelPath = "{text_only}"; $keepOld = ${str(kept).lower()}
{step}
"PATH [$mmprojPath]"''', encoding="utf-8-sig")
    r = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                       capture_output=True, text=True, timeout=120)
    lines = r.stdout.split("\n")
    assert r.returncode == 0 and "PATH []" in r.stdout, r.stdout + r.stderr
    assert [x[4:].strip() for x in lines if x.startswith("GET ")] == repo(
        "someone/TextOnly-8B-GGUF" if kept else "unsloth/Qwen3.5-9B-GGUF")
    assert ("WARN" in r.stdout) != kept
