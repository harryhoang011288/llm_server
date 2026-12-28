"""CPU-only engine mode (no NVIDIA GPU), llama.cpp release choice for Linux/Windows, and the
Linux installer (dist/install.sh): payload, scripts, and a full desktop-mode install with fakes."""
import gzip
import io
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from conftest import FAKE_ENGINE, IS_WIN, ROOT, SERVER, free_port, wait_http, write_gguf

sys.path.insert(0, str(ROOT / "windows"))


def load_server_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("llm_server_cpu_mod", SERVER)
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def engine_args(log_text: str) -> list:
    return json.loads(log_text.splitlines()[0].split("args: ", 1)[1])


# ---------------------------------------------------------------- CPU engine mode

def test_cpu_device_runs_both_engines_without_gpu_layers(make_server, tmp_path):
    (tmp_path / "e.gguf").write_bytes(b"GGUF")
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--device", "cpu", "--threads", "3",
                    "--embed-model", tmp_path / "e.gguf", "--parallel", "1")
    h = s.get("/health").json()
    assert h["device"] == "cpu" and h["status"] == "ok"
    args = engine_args(s.engine_log())
    assert args[args.index("-ngl") + 1] == "0" and args[args.index("-t") + 1] == "3"
    assert args[args.index("-np") + 1] == "1" and "--kv-unified" not in args
    assert 256 <= int(args[args.index("--cache-ram") + 1]) <= 2048          # prompt cache capped on CPU
    wait_http(s.url + "/health", ok_status=("ok",))
    emb_log = s.dir / "logs" / "llama-server-embeddings.log"
    end = time.time() + 20
    while time.time() < end and not emb_log.exists():
        time.sleep(0.2)
    eargs = engine_args(emb_log.read_text())
    assert eargs[eargs.index("-ngl") + 1] == "0" and eargs[eargs.index("-t") + 1] == "3" and "--embeddings" in eargs
    assert eargs[eargs.index("--cache-ram") + 1] == "0"
    assert "-ctk" not in eargs  # the embedding engine's cache is tiny: left at f16
    text, _ = s.stream("hi")
    assert text.endswith("engine.")


def test_gpu_default_keeps_all_layers_and_no_thread_flag(make_server):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf")
    args = engine_args(s.engine_log())
    assert args[args.index("-ngl") + 1] == "999" and "-t" not in args
    assert s.get("/health").json()["device"] == "gpu"


def test_models_page_reports_cpu_and_ram(make_server, fake_hf):
    s = make_server("--llama-server", FAKE_ENGINE, "--model", "m.gguf", "--device", "cpu",
                    env={"HF_ENDPOINT": fake_hf.url})
    j = s.get("/api/models").json()
    assert j["device"] == "cpu" and j["vram_gb"] is None and j["ram_gb"] and j["ram_gb"] > 0


def test_cpu_presets_and_fit_labels():
    m = load_server_module()
    r = m.recommend_cpu_settings(4 * 1024, 2)
    assert r["device"] == "cpu" and r["gpu_layers"] == 0 and "Qwen3.5-2B" in r["model_url"] and r["parallel"] == 1
    r = m.recommend_cpu_settings(8 * 1024, 4)
    assert "Qwen3.5-4B" in r["model_url"] and r["ctx"] == 8192 and r["parallel"] == 1
    r = m.recommend_cpu_settings(16 * 1024, 4)
    assert "Qwen3.5-4B" in r["model_url"] and r["ctx"] == 16384 and r["parallel"] == 2
    assert "Qwen3.5-4B" in m.recommend_cpu_settings(64 * 1024, 8)["model_url"]       # RAM alone isn't enough
    assert "Qwen3.5-9B" in m.recommend_cpu_settings(32 * 1024, 16)["model_url"]       # many cores too
    assert "Qwen3.5-2B" in r["fallback_url"] and r["vision_urls"][0].endswith("mmproj-BF16.gguf")
    assert m.recommend_settings(8192)["device"] == "gpu"
    gb = 1024 ** 3
    assert m.fit_label(int(2.7 * gb), 16, device="cpu") == "fits"
    assert m.fit_label(int(12 * gb), 16, device="cpu") == "tight"
    assert m.fit_label(int(20 * gb), 16, device="cpu") == "too big"
    assert m.prompt_cache_mb("cpu", 16) == 2048 and m.prompt_cache_mb("cpu", 4) == 512 and m.prompt_cache_mb("cpu", 1) == 256
    assert m.prompt_cache_mb("gpu", 64) == 8192 and m.prompt_cache_mb("gpu", 16) == 4096
    hw = m.detect_hardware()
    assert hw["device"] in ("gpu", "cpu") and hw["cores"] >= 1 and hw["logical_cpus"] >= hw["cores"]


def test_recommend_and_hardware_cli():
    out = subprocess.run([sys.executable, str(SERVER), "recommend", "--device", "cpu", "--ram-mb", "16000",
                          "--cores", "4"], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    assert j["device"] == "cpu" and j["ctx"] == 16384 and j["label"].startswith("CPU")
    hw = json.loads(subprocess.run([sys.executable, str(SERVER), "hardware"], capture_output=True, text=True,
                                   check=True).stdout)
    assert {"device", "vram_mb", "ram_mb", "cores"} <= set(hw)


def test_supervisor_passes_device_and_threads(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_DATA_DIR", str(tmp_path))
    import importlib
    import supervise
    importlib.reload(supervise)
    base = {"model": "m.gguf", "llama_server": "x"}
    cmd = supervise.server_command({**base, "device": "cpu", "threads": 6})
    assert cmd[cmd.index("--device") + 1] == "cpu" and cmd[cmd.index("--threads") + 1] == "6"
    cmd = supervise.server_command({**base, "device": "gpu", "gpu_layers": 20})
    assert cmd[cmd.index("--device") + 1] == "gpu" and cmd[cmd.index("--gpu-layers") + 1] == "20" and "--threads" not in cmd
    assert "--gpu-layers" not in supervise.server_command(base)
    cmd = supervise.server_command({**base, "first_token_timeout": 300, "idle_timeout": 45.5})
    assert cmd[cmd.index("--first-token-timeout") + 1] == "300"
    assert cmd[cmd.index("--idle-timeout") + 1] == "45.5"
    cmd = supervise.server_command({**base, "prompt_cache_mb": 0, "embed_batch_ms": 2.5})
    assert cmd[cmd.index("--prompt-cache-mb") + 1] == "0"
    assert cmd[cmd.index("--embed-batch-ms") + 1] == "2.5"
    cmd = supervise.server_command({**base, "adaptive_gpu": True, "shutdown_grace": 8})
    assert "--adaptive-gpu" in cmd and cmd[cmd.index("--shutdown-grace") + 1] == "8"
    assert "--no-adaptive-gpu" in supervise.server_command({**base, "adaptive_gpu": False})
    assert "--kv-cache" not in supervise.server_command(base)            # the server's default (q8_0)
    cmd = supervise.server_command({**base, "kv_cache": "f16"})
    assert cmd[cmd.index("--kv-cache") + 1] == "f16"


# ---------------------------------------------------------------- llama.cpp releases

def _release(tag, names, draft=False, prerelease=True):  # llama.cpp marks every build as a pre-release
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease,
            "assets": [{"name": n, "browser_download_url": f"https://dl/{tag}/{n}"} for n in names]}


RELEASES = [
    _release("b9001", ["llama-b9001-bin-ubuntu-x64.tar.gz"], draft=True),
    _release("b9000", ["llama-b9000-bin-macos-arm64.tar.gz"]),  # a release without Linux/Windows files
    _release("b8999", [
        "llama-b8999-bin-ubuntu-x64.tar.gz", "llama-b8999-bin-ubuntu-arm64.tar.gz",
        "llama-b8999-bin-ubuntu-cuda-12.8-x64.tar.gz", "cudart-llama-b8999-bin-ubuntu-cuda-12.8-x64.tar.gz",
        "llama-b8999-bin-ubuntu-cuda-13.5-x64.tar.gz", "cudart-llama-b8999-bin-ubuntu-cuda-13.5-x64.tar.gz",
        "llama-b8999-bin-ubuntu-vulkan-x64.tar.gz",
        "llama-b8999-bin-win-cpu-x64.zip", "llama-b8999-bin-win-cuda-12.4-x64.zip",
        "cudart-llama-bin-win-cuda-12.4-x64.zip", "llama-b8999-bin-win-cuda-13.5-x64.zip",
        "cudart-llama-bin-win-cuda-13.5-x64.zip"]),
]


def test_engine_build_for_every_platform():
    m = load_server_module()
    names = {a["name"] for a in RELEASES[2]["assets"]}  # as the real releases name them
    for system in ("linux", "windows"):
        for dev, drv in (("cpu", 0), ("gpu", 560), ("gpu", 590)):
            t = m.engine_for_tag("b8999", system, dev, drv)
            assert t["main"].rsplit("/", 1)[1] in names and (t["cudart"] is None or t["cudart"].rsplit("/", 1)[1] in names)
            assert t["main_sha256"] == t["cudart_sha256"] == ""  # a release chosen by hand: hash unknown
            # The default release: every file it can choose has a known hash.
            p = m.engine_for_tag(None, system, dev, drv)
            assert p["tag"] == m.ENGINE_TAG and len(p["main_sha256"]) == 64
            assert len(p["cudart_sha256"]) == (64 if p["cudart"] else 0)
    assert len(m.engine_for_tag("", "linux", "cpu", arch="arm64")["main_sha256"]) == 64


def test_engine_pick_cli_keeps_a_newer_engine():
    def pick(*a):
        out = subprocess.run([sys.executable, str(SERVER), "engine-pick", "--os", "windows", *a],
                             capture_output=True, text=True, check=True)
        return json.loads(out.stdout)["label"]
    tag = load_server_module().ENGINE_TAG
    gpu = ("--device", "gpu", "--driver-major", "590", "--installed")
    assert pick(*gpu, "") == pick(*gpu, "b100 cuda-13.5") == f"{tag} cuda-13.5"
    assert pick(*gpu, "b99999 cuda-13.6") == "b99999 cuda-13.6"          # updated from the tray: kept
    assert pick(*gpu, "b99999 cuda-12.4") == "b99999 cuda-12.4"          # the driver runs older CUDA builds too
    assert pick("--device", "gpu", "--driver-major", "560", "--installed", "b99999 cuda-13.5") == f"{tag} cuda-12.4"
    assert pick(*gpu, "b99999 cpu") == f"{tag} cuda-13.5"                # another kind of build
    assert pick("--device", "cpu", "--installed", "b99999 cuda-13.5") == f"{tag} cpu"
    assert pick("--device", "cpu", "--installed", "b99999 cpu") == "b99999 cpu"
    assert pick(*gpu, "file engine.tar.gz") == f"{tag} cuda-13.5"
    assert pick("--device", "cpu", "--tag", "b8999", "--installed", "b99999 cpu") == "b8999 cpu"


def test_tray_picks_windows_cpu_build(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["tray"])
    import tray
    p = tray.pick_release(RELEASES, 12, cpu=True)
    assert p["label"] == "b8999 cpu" and p["cudart"] is None and p["main"].endswith("win-cpu-x64.zip")
    assert tray.pick_release(RELEASES, 13)["label"] == "b8999 cuda-13.5"


# ---------------------------------------------------------------- Linux installer

LINUX_ONLY = pytest.mark.skipif(IS_WIN or not shutil.which("bash"), reason="Linux installer tests need Linux + bash")
INSTALL_SH = ROOT / "dist" / "install.sh"


def build_linux():
    subprocess.run([sys.executable, str(ROOT / "linux" / "build.py")], check=True, capture_output=True)


def payload_members() -> dict:
    text = INSTALL_SH.read_text()
    b64 = text.split("<<'__LLM_PAYLOAD__'\n", 1)[1].split("\n__LLM_PAYLOAD__", 1)[0]
    data = gzip.decompress(base64.b64decode(b64))
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        return {m.name: (m, t.extractfile(m).read()) for m in t.getmembers()}


def test_linux_installer_payload():
    build_linux()
    members = payload_members()
    for need in ("app/llm_server.py", "app/supervise.py", "app/static/index.html", "app/static/vendor/marked.min.js",
                 "app/static/app.css", "app/static/app-core.js", "app/static/app-main.js",
                 "run.sh", "stop.sh", "set-password.sh", "measure.sh", "uninstall.sh", "README.md"):
        assert need in members, need
    assert members["app/llm_server.py"][1] == SERVER.read_bytes().replace(b"\r\n", b"\n")
    for name in ("app/VERSION", "app/DATA_FORMAT", "rollback.py", "app/requirements.txt", "app/constraints.txt", "app/packages.py"):
        assert name in members
    for f in sorted((ROOT / "llmserver").glob("*.py")):              # the whole application package
        assert members[f"app/llmserver/{f.name}"][1] == f.read_bytes().replace(b"\r\n", b"\n"), f.name
    for sh in ("run.sh", "stop.sh", "set-password.sh", "measure.sh", "uninstall.sh"):
        assert members[sh][0].mode & stat.S_IXUSR and b"\r\n" not in members[sh][1]
    text = INSTALL_SH.read_text()
    assert "\r\n" not in text and text.startswith("#!/usr/bin/env bash")
    for need in ("--server-mode", "llm-server.service", "llm-caddy.service", "User=llmserver", "User=llmcaddy",
                 "CAP_NET_BIND_SERVICE", "KillMode=mixed", "StartLimitIntervalSec=0", "LLM_SERVICE=1",
                 "sha512sum", "engine-pick", "recommend --device cpu", "flush_interval -1",
                 "header_up X-Forwarded-For {remote_host}", "ProtectSystem=strict",
                 'LLM_SET_TLS_INTERNAL="$TLS_INTERNAL"', 'json_get "$cfg_path" tls_internal'):
        assert need in text, need


@LINUX_ONLY
def test_linux_scripts_parse_and_lint():
    build_linux()
    files = sorted((ROOT / "linux").glob("*.sh")) + [INSTALL_SH]
    for f in files:
        r = subprocess.run(["bash", "-n", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, (f.name, r.stderr)
    if shutil.which("shellcheck"):
        r = subprocess.run(["shellcheck", "-S", "warning"] + [str(f) for f in files[:-1]], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout


def make_fake_engine_tgz(tmp_path: Path, name="engine", works=True) -> Path:
    """A 'llama.cpp build' whose llama-server runs the test fake (same layout as the real tarball)."""
    top = tmp_path / name / "llama-b1"
    top.mkdir(parents=True)
    exe = top / "llama-server"
    exe.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo "version: 1 (fake)"; exit 0; fi\n'
                   + (f'exec "{sys.executable}" "{FAKE_ENGINE}" "$@"\n' if works else "exit 1\n"))
    exe.chmod(0o755)
    tgz = tmp_path / f"{name}.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(top, arcname="llama-b1")
    return tgz


@LINUX_ONLY
@pytest.mark.parametrize("layout", ["default", "sibling", "nested", "link", "backup"])
def test_keep_data_preserves_nested_and_aliased_folders(tmp_path, layout):
    inst = tmp_path / "inst"
    data = inst if layout == "default" else inst / "data" if layout == "nested" else tmp_path / "data"
    (inst / "venv/bin").mkdir(parents=True)
    (inst / "venv/bin/python").symlink_to(sys.executable)
    shutil.copy(ROOT / "linux/uninstall.sh", inst)
    if layout == "link":
        data.symlink_to(inst / "app", target_is_directory=True)
        (inst / "app").mkdir()
    data.mkdir(exist_ok=True)
    if layout != "default":
        (inst / "data-dir.txt").write_text(str(data))
    backups = inst / "engine/copies" if layout == "backup" else data / "backups"
    backups.mkdir(parents=True)
    (data / "config.json").write_text(json.dumps({"backup_dir": str(backups)}))
    saved = [data / "accounts.db", backups / "llm-backup-day.zip", backups / "llm-backup-documents/file", inst / "mine.sh"]
    for path in saved:
        path.parent.mkdir(exist_ok=True)
        path.write_text("saved")
    subprocess.run(["bash", str(inst / "uninstall.sh")], env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path)},
                   stdin=subprocess.DEVNULL, check=True, timeout=20)
    assert all(p.read_text() == "saved" for p in saved)
    assert not (inst / "venv").exists()


@LINUX_ONLY
@pytest.mark.parametrize("shared", [False, True])
def test_linux_uninstall_deletes_only_its_own_files(tmp_path, shared):
    """--data-dir and the backup folder may be folders that hold the user's other files."""
    inst, data, backups = tmp_path / "inst", tmp_path / "data", tmp_path / "nas"
    for d in (inst, data / "models", data / "logs", data / "files", data / "search", backups):
        d.mkdir(parents=True)
    shutil.copy(INSTALL_SH.parent.parent / "linux" / "uninstall.sh", inst)
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "venv" / "bin" / "python").symlink_to(sys.executable)
    (inst / "data-dir.txt").write_text(f"{data}\n")
    (data / "config.json").write_text(json.dumps({"backup_dir": str(backups)}))
    (data / "accounts.db").write_text("x")
    (backups / "llm-backup-20260101-030000.zip").write_text("x")
    (backups / "llm-backup-documents/ab").mkdir(parents=True)
    (backups / "llm-backup-documents/ab/abc").write_text("x")
    if shared:
        (data / "thesis.docx").write_text("mine")
        (data / "files" / "photo.jpg").write_text("mine")
        (backups / "photos.zip").write_text("mine")
    r = subprocess.run(["bash", str(inst / "uninstall.sh"), "--yes-delete-data"], capture_output=True, text=True,
                       env={**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}, timeout=60)
    assert r.returncode == 0 and not inst.exists(), r.stderr
    if shared:
        assert sorted(p.name for p in data.iterdir()) == ["files", "logs", "models", "search", "thesis.docx"]
        assert (data / "files" / "photo.jpg").exists() and "left for you" in r.stdout
        assert [p.name for p in backups.iterdir()] == ["photos.zip"]
    else:
        assert not data.exists() and not backups.exists()


@LINUX_ONLY
@pytest.mark.slow
def test_linux_desktop_install_run_update_uninstall(tmp_path):
    """The real install.sh in desktop mode (no root, no systemd user service), with a fake engine
    and model files: venv, config, CPU settings, run.sh/stop.sh, update keeps data, uninstall."""
    build_linux()
    inst, data = tmp_path / "inst", tmp_path / "data"
    write_gguf(tmp_path / "m.gguf", width=4096)     # not a preset's model: no vision file to download
    (tmp_path / "e.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    port = free_port()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": str(tmp_path / "home" / ".config"),
           "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "LLM_PASSWORD": "a-long-admin-pass"}
    common = ["bash", str(INSTALL_SH), "--install-dir", str(inst), "--data-dir", str(data), "--port", str(port),
              "--engine-file", str(make_fake_engine_tgz(tmp_path)), "--no-service"]
    # settings that can't be read stop the installer before anything changes (they hold the password and keys)
    data.mkdir()
    (data / "config.json").write_text('{"password_hash": "keep-me",')
    r = subprocess.run(common, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode and "Nothing was changed" in r.stderr + r.stdout and not inst.exists()
    assert (data / "config.json").read_text() == '{"password_hash": "keep-me",'
    (data / "config.json").unlink()
    r = subprocess.run(common + ["--model-file", str(tmp_path / "m.gguf"), "--embed-file", str(tmp_path / "e.gguf"),
                                 "--cpu", "--threads", "2"],
                       env=env, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    try:
        cfg = json.loads((data / "config.json").read_text())
        assert cfg["device"] == "cpu" and cfg["threads"] == 2 and cfg["port"] == port and cfg["host"] == "127.0.0.1"
        assert cfg["model"] == str(data / "models" / "m.gguf") and cfg["llama_server"] == str(inst / "engine" / "llama-server")
        assert cfg["password_hash"] and oct((data / "config.json").stat().st_mode)[-3:] == "600"
        assert (inst / "data-dir.txt").read_text().strip() == str(data)
        h = wait_http(f"http://127.0.0.1:{port}/health", timeout=60)
        # Chats and passwords are for nobody else on the machine, wherever the backups go
        assert {oct((data / name).stat().st_mode)[-3:] for name in (".", "accounts.db")} == {"700", "600"}
        assert h["device"] == "cpu" and h["embeddings"] in ("ok", "loading")
        args = engine_args((data / "logs" / "llama-server.log").read_text())
        assert args[args.index("-ngl") + 1] == "0" and args[args.index("-t") + 1] == "2"
        c = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        assert "engine." in c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}).text
        assert cfg["mmproj"] == ""
        write_gguf(data / "models" / "mmproj-BF16.gguf", arch="clip", made_for=2560)    # of another model
        # Update: settings kept (Settings changes too), server restarted
        assert cfg["backup_dir"] == str(data / "backups") and cfg["backup_keep"] == 7     # on by default
        cfg["ctx"] = 4096
        cfg["backup_dir"], cfg["backup_keep"] = str(tmp_path / "nas"), 3
        # The default embedding model from before December 2026 is replaced, one that was asked for isn't.
        assert cfg.pop("embed_chosen") and cfg["embed_model"] == str(data / "models" / "embeddings" / "e.gguf")
        cfg["embed_model"], new_embed = (str(shutil.copy(tmp_path / "e.gguf", data / "models" / "embeddings" / name)) for name in (
            "nomic-embed-text-v1.5.Q8_0.gguf", "bekko-embedding-v1-a25m-Q8_0.gguf"))
        (data / "config.json").write_text(json.dumps(cfg))
        env.pop("LLM_PASSWORD")  # no new password: the old one is kept
        refused, done = [], threading.Event()

        def knock():
            while not done.wait(0.05):
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=5).close()
                except OSError as e:
                    refused.append(repr(e))
        knocking = threading.Thread(target=knock)
        knocking.start()
        try:
            r = subprocess.run(common + ["--cpu"], env=env, capture_output=True, text=True, timeout=300)
        finally:
            done.set()
            knocking.join()
        assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
        assert not refused, refused[:3]     # the port stayed open (llmserver/handover.py)
        assert not (data / "logs" / "handover.json").exists()
        assert "Keeping your current model" in r.stdout and "Python packages are up to date" in r.stdout
        assert "Trying the new version" in r.stdout and list((tmp_path / "nas").glob("llm-backup-*.zip"))
        cfg2 = json.loads((data / "config.json").read_text())
        assert cfg2["backup_dir"] == str(tmp_path / "nas") and cfg2["backup_keep"] == 3
        assert cfg2["mmproj"] == "" and "image input stays off" in r.stdout
        assert cfg2["ctx"] == 4096 and cfg2["password_hash"] == cfg["password_hash"] and cfg2["threads"] == 2
        assert cfg2["embed_model"] == new_embed and "indexed again by themselves" in r.stdout
        wait_http(f"http://127.0.0.1:{port}/health", timeout=60)
        # A new engine that can't load the model: back to the version that worked, with its settings
        broken = ["--engine-file", str(make_fake_engine_tgz(tmp_path, "broken", works=False)), "--ctx", "2048"]
        r = subprocess.run(common + broken + ["--cpu"], env=env, capture_output=True, text=True, timeout=900)
        out = r.stdout[-3000:] + r.stderr[-3000:]
        assert r.returncode and "The previous version is running again" in r.stderr, out
        assert "Keeping your current embedding model" in r.stdout, out
        assert httpx.get(f"http://127.0.0.1:{port}/health", timeout=5).json()["status"] == "ok"
        assert json.loads((data / "config.json").read_text()) == cfg2
        assert (inst / "engine" / "VERSION.txt").read_text().strip() == "file engine.tar.gz"
        # A download that fails: the server is never stopped
        pid = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5).json()["engine_pid"]
        class Broken(BaseHTTPRequestHandler):       # there when the installer checks it, but it can't be downloaded
            def do_HEAD(self, status=200):
                self.send_response(status)
                self.end_headers()

            def do_GET(self):
                self.do_HEAD(500)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Broken)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        r = subprocess.run(common + ["--cpu", "--model-url", f"http://127.0.0.1:{httpd.server_port}/broken.gguf"], env=env,
                           capture_output=True, text=True, timeout=900)
        httpd.shutdown()
        assert r.returncode and "nothing was changed" in r.stderr, r.stdout[-3000:] + r.stderr[-3000:]
        log = (data / "logs" / "install.log").read_text()
        assert "model download failed" in log and "nothing was changed" in log and (data / "logs" / "install.log.3").exists()
        # Ctrl+C: the same
        (tmp_path / "slow" / "llama-b1").mkdir(parents=True)
        (tmp_path / "slow" / "llama-b1" / "llama-server").write_text("#!/bin/sh\ntouch \"$0.started\"; exec sleep 60\n")
        (tmp_path / "slow" / "llama-b1" / "llama-server").chmod(0o755)
        with tarfile.open(tmp_path / "slow.tar.gz", "w:gz") as t:
            t.add(tmp_path / "slow" / "llama-b1", arcname="llama-b1")
        p = subprocess.Popen(common + ["--cpu", "--engine-file", str(tmp_path / "slow.tar.gz")], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        for _ in range(600):
            if (inst / "engine.new" / "llama-server.started").exists():
                break
            time.sleep(0.2)
        os.killpg(p.pid, signal.SIGINT)
        out = p.communicate(timeout=60)[0]
        assert p.returncode == 130 and "nothing was changed" in out, out[-3000:]
        assert httpx.get(f"http://127.0.0.1:{port}/health", timeout=5).json()["engine_pid"] == pid
        assert not [p.name for p in inst.iterdir() if p.name.startswith(".install-") or p.name.startswith("engine.")]
    finally:
        subprocess.run(["bash", str(inst / "stop.sh")], env=env, capture_output=True, timeout=120)
    with pytest.raises(httpx.HTTPError):
        httpx.get(f"http://127.0.0.1:{port}/health", timeout=2)
    left = subprocess.run(["pgrep", "-f", str(inst)], capture_output=True, text=True).stdout.split()
    assert not left, f"processes left behind: {left}"
    r = subprocess.run(["bash", str(inst / "uninstall.sh")], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and not inst.exists() and (data / "config.json").exists()


@pytest.mark.skipif(not IS_WIN, reason="job objects are Windows-only (POSIX: the test below)")
def test_windows_engines_end_with_a_killed_server(tmp_path):
    """Windows: the engines are in a job object that closes when the server dies, however it dies."""
    port = free_port()
    (tmp_path / "e.gguf").write_bytes(b"GGUF")
    srv = subprocess.Popen([sys.executable, str(SERVER), "serve", "--llama-server", str(FAKE_ENGINE),
                            "--model", "m.gguf", "--port", str(port), "--embed-model", str(tmp_path / "e.gguf"),
                            "--config", str(tmp_path / "config.json"), "--log-dir", str(tmp_path / "logs")],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        engine = wait_http(f"http://127.0.0.1:{port}/health")["engine_pid"]
        srv.kill()  # TerminateProcess: no clean shutdown, no atexit
        end = time.time() + 30
        while time.time() < end:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {engine}", "/NH"], capture_output=True, text=True)
            if str(engine) not in r.stdout:
                break
            time.sleep(0.5)
        else:
            pytest.fail("the killed server's engine is still running")
    finally:
        srv.kill()
        srv.wait(30)


@pytest.mark.skipif(IS_WIN, reason="process groups are POSIX-only")
def test_supervisor_cleans_up_engines_of_a_crashed_server(tmp_path):
    """kill -9 on the server can't stop its engines; the supervisor removes them before restarting."""
    d = tmp_path / "install"
    (d / "app").mkdir(parents=True)
    shutil.copy(SERVER, d / "app")
    shutil.copy(ROOT / "VERSION", d / "app")
    shutil.copytree(ROOT / "static", d / "app" / "static")
    shutil.copytree(ROOT / "llmserver", d / "app" / "llmserver",   # the application package, as installed
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "windows" / "supervise.py", d / "app")
    port = free_port()
    (d / "config.json").write_text(json.dumps({"port": port, "model": "m.gguf", "llama_server": str(FAKE_ENGINE),
                                               "device": "cpu", "parallel": 1}))
    sup = subprocess.Popen([sys.executable, str(d / "app" / "supervise.py")],
                           env={**os.environ, "LLM_WATCHDOG_BACKOFF": "0.3"},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        engine = wait_http(f"http://127.0.0.1:{port}/health")["engine_pid"]
        server = json.loads((d / "logs" / "watchdog-state.json").read_text())["server_pid"]
        os.kill(server, 9)
        end = time.time() + 30
        while time.time() < end:
            try:
                os.kill(engine, 0)
            except ProcessLookupError:
                break
            time.sleep(0.2)
        else:
            pytest.fail("the crashed server's engine is still running")
        h = wait_http(f"http://127.0.0.1:{port}/health")
        assert h["engine_pid"] != engine and h["device"] == "cpu"
    finally:
        sup.terminate()
        sup.wait(30)


def test_automatic_thread_limit_respects_affinity_and_parent_quota(monkeypatch, tmp_path):
    from llmserver import models

    monkeypatch.setattr(models, "physical_cores", lambda: 8)
    monkeypatch.setattr(models.os, "sched_getaffinity", lambda pid: set(range(16)), raising=False)
    membership = tmp_path / "membership"
    membership.write_text("0::/parent/child\n")
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    (child / "cpu.max").write_text("max 100000")
    assert models.cpu_thread_limit(tmp_path, membership) == 0
    (parent / "cpu.max").write_text("400000 100000")
    assert models.cpu_thread_limit(tmp_path, membership) == 4
    (parent / "cpu.max").write_text("450000 100000")
    assert models.cpu_thread_limit(tmp_path, membership) == 4
    monkeypatch.setattr(models.os, "sched_getaffinity", lambda pid: {1, 2})
    assert models.cpu_thread_limit(tmp_path, membership) == 2
    (tmp_path / "cpu.max").write_text("50000 100000")
    assert models.cpu_thread_limit(tmp_path, membership) == 1
    (tmp_path / "cpu.max").write_text("invalid")
    assert models.cpu_thread_limit(tmp_path, membership) == 2


@pytest.mark.parametrize("threads, expected", [(0, 2), (3, 3)])
def test_engine_thread_override_and_stream_client_setup(tmp_path, monkeypatch, threads, expected):
    import threading
    from llmserver import backends

    monkeypatch.setattr(backends, "cpu_thread_limit", lambda: 2)
    monkeypatch.setenv("FAKE_LOAD_SECONDS", "0.01")
    engine = backends.LlamaServerBackend(str(FAKE_ENGINE), "m.gguf", 4096, 0,
                                         log_dir=str(tmp_path), threads=threads)
    try:
        args = engine.proc.args
        assert args[args.index("-t") + 1] == str(expected)
        create = httpx.AsyncClient
        contexts = []

        def client(**options):
            contexts.append(options.get("verify"))
            return create(**options)

        monkeypatch.setattr(httpx, "AsyncClient", client)
        for _ in range(2):
            parts = list(engine.stream([{"role": "user", "content": "hello"}], threading.Event()))
            assert parts[-1]["finish_reason"] == "stop"
        assert len(contexts) == 2 and contexts[0] is contexts[1] is engine._ssl_context
    finally:
        engine.close()
