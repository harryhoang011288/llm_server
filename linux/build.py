#!/usr/bin/env python3
"""Builds dist/install.sh: the Linux installer template with all app files embedded
(a gzip'd tar, base64, in a here-document). Run after any change to llm_server.py, llmserver/, static/,
windows/supervise.py or linux/."""
import base64, gzip, io, os, tarfile, textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

FILES = {  # path inside the install folder -> source
    "OFFICE_MCP.md": os.path.join(ROOT, "OFFICE_MCP.md"),
    "app/VERSION": os.path.join(ROOT, "VERSION"),
    "app/DATA_FORMAT": os.path.join(ROOT, "DATA_FORMAT"),
    "rollback.py": os.path.join(ROOT, "tools", "rollback.py"),
    "app/requirements.txt": os.path.join(ROOT, "requirements.txt"),
    "app/constraints.txt": os.path.join(ROOT, "constraints.txt"),
    "app/packages.py": os.path.join(ROOT, "tools", "packages.py"),
    "app/llm_server.py": os.path.join(ROOT, "llm_server.py"),
    "app/supervise.py": os.path.join(ROOT, "windows", "supervise.py"),   # shared by both systems
    **{f"app/static/{n}": os.path.join(ROOT, "static", n)   # index.html, login.html, app.css, app-*.js
       for n in sorted(os.listdir(os.path.join(ROOT, "static"))) if os.path.isfile(os.path.join(ROOT, "static", n))},
    **{f"app/static/vendor/{n}": os.path.join(ROOT, "static", "vendor", n)
       for n in sorted(os.listdir(os.path.join(ROOT, "static", "vendor")))},
    **{f"app/llmserver/{n}": os.path.join(ROOT, "llmserver", n)   # the application package
       for n in sorted(os.listdir(os.path.join(ROOT, "llmserver"))) if n.endswith(".py")},
    **{f"app/office_tools/{n}": os.path.join(ROOT, "office_tools", n)   # bundled office tools
       for n in sorted(os.listdir(os.path.join(ROOT, "office_tools"))) if n.endswith(".py")},
    "README.md": os.path.join(ROOT, "README.md"),
    "run.sh": os.path.join(HERE, "run.sh"),
    "stop.sh": os.path.join(HERE, "stop.sh"),
    "set-password.sh": os.path.join(HERE, "set-password.sh"),
    "measure.sh": os.path.join(HERE, "measure.sh"),
    "uninstall.sh": os.path.join(HERE, "uninstall.sh"),
}


def build() -> str:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for arc, src in FILES.items():
            data = open(src, "rb").read().replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(arc)
            info.size, info.mtime, info.uid, info.gid = len(data), 0, 0, 0
            info.mode = 0o755 if arc.endswith(".sh") else 0o644
            tar.addfile(info, io.BytesIO(data))
    gz = gzip.compress(raw.getvalue(), 9, mtime=0)
    gz = gz[:9] + b"\xff" + gz[10:]     # "unknown system": Python versions differ here, and the same commit must give the same file
    b64 = "\n".join(textwrap.wrap(base64.b64encode(gz).decode(), 100))
    template = open(os.path.join(HERE, "install.template.sh"), encoding="utf-8").read()
    assert template.count("__PAYLOAD__") == 1
    out = template.replace("__PAYLOAD__", b64).replace("\r\n", "\n")
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    dest = os.path.join(ROOT, "dist", "install.sh")
    part = f"{dest}.{os.getpid()}"      # then in one step: a test may be running the old one
    with open(part, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    os.chmod(part, 0o755)
    os.replace(part, dest)
    return dest


if __name__ == "__main__":
    d = build()
    print(f"Wrote {d} ({os.path.getsize(d) // 1024} KB)")
