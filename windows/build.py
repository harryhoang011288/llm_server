#!/usr/bin/env python3
"""Builds dist/install.ps1: the installer template with all app files embedded."""
import base64, io, json, os, sys, textwrap, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from llmserver import models  # noqa: E402  (standard library only)

FILES = {  # path inside install folder -> source
    "OFFICE_MCP.md": os.path.join(ROOT, "OFFICE_MCP.md"),
    "app/VERSION": os.path.join(ROOT, "VERSION"),
    "app/DATA_FORMAT": os.path.join(ROOT, "DATA_FORMAT"),
    "rollback.py": os.path.join(ROOT, "tools", "rollback.py"),
    "app/requirements.txt": os.path.join(ROOT, "requirements.txt"),
    "app/constraints.txt": os.path.join(ROOT, "constraints.txt"),
    "app/packages.py": os.path.join(ROOT, "tools", "packages.py"),
    "app/llm_server.py": os.path.join(ROOT, "llm_server.py"),
    **{f"app/static/{n}": os.path.join(ROOT, "static", n)   # index.html, login.html, app.css, app-*.js
       for n in sorted(os.listdir(os.path.join(ROOT, "static"))) if os.path.isfile(os.path.join(ROOT, "static", n))},
    "enable-phone.ps1": os.path.join(HERE, "enable-phone.ps1"),
    "set-password.ps1": os.path.join(HERE, "set-password.ps1"),
    "measure.ps1": os.path.join(HERE, "measure.ps1"),
    "enable-lan.ps1": os.path.join(HERE, "enable-lan.ps1"),
    **{f"app/static/vendor/{n}": os.path.join(ROOT, "static", "vendor", n)
       for n in sorted(os.listdir(os.path.join(ROOT, "static", "vendor")))},
    **{f"app/llmserver/{n}": os.path.join(ROOT, "llmserver", n)   # the application package
       for n in sorted(os.listdir(os.path.join(ROOT, "llmserver"))) if n.endswith(".py")},
    **{f"app/office_tools/{n}": os.path.join(ROOT, "office_tools", n)   # bundled office tools
       for n in sorted(os.listdir(os.path.join(ROOT, "office_tools"))) if n.endswith(".py")},
    "app/tray.py": os.path.join(HERE, "tray.py"),
    "app/supervise.py": os.path.join(HERE, "supervise.py"),
    "enable-boot.ps1": os.path.join(HERE, "enable-boot.ps1"),
    "run.ps1": os.path.join(HERE, "run.ps1"),
    "stop.ps1": os.path.join(HERE, "stop.ps1"),
    "uninstall.ps1": os.path.join(HERE, "uninstall.ps1"),
}

def presets(rows, recommend):
    keep = ("model_url", "fallback_url", "vision_urls", "draft_url")
    return [{"min_gb": gb, "cores": cores, **{k: v for k, v in recommend(gb, cores).items() if k in keep}} for gb, cores in rows]


buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for arc, src in FILES.items():
        data = open(src, "rb").read()
        if arc.endswith(".ps1"):  # Windows line endings for PowerShell scripts
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        info = zipfile.ZipInfo(arc)     # without the time, so the same files always give the same installer
        info.create_system, info.compress_type = 0, zipfile.ZIP_DEFLATED
        z.writestr(info, data)

b64 = "\n".join(textwrap.wrap(base64.b64encode(buf.getvalue()).decode(), 100))

# For the installer's checks, which run before there is a Python to ask.
known = {"gpu": presets([(gb, 0) for gb, _ in models.VRAM_PRESETS], lambda gb, _: models.recommend_settings(gb * 1024)),
         "cpu": presets([row[:2] for row in models.CPU_PRESETS], lambda gb, cores: models.recommend_cpu_settings(gb * 1024, cores))}

template = open(os.path.join(HERE, "install.template.ps1"), encoding="ascii").read()
out = template.replace("__PRESETS__", json.dumps(known)).replace("__PAYLOAD__", b64).replace("\r\n", "\n").replace("\n", "\r\n")

os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
dest = os.path.join(ROOT, "dist", "install.ps1")
part = f"{dest}.{os.getpid()}"      # then in one step: a test may be reading the old one
with open(part, "w", encoding="ascii", newline="") as f:
    f.write(out)
os.replace(part, dest)
print(f"Wrote {dest} ({len(out) // 1024} KB)")
