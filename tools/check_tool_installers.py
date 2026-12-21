"""Verify shipped installer contents against fresh builds before CI overwrites them."""
import base64
import io
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path


def unpack(path):
    text = path.read_text(encoding="utf8")
    payload = re.search(r"(?:^[A-Za-z0-9+/]{100}\n){10,}[A-Za-z0-9+/=]{0,100}", text, re.M)
    if not payload:
        raise ValueError(f"Missing payload in {path}")
    data = io.BytesIO(base64.b64decode(payload.group().replace("\n", ""), validate=True))
    if path.suffix == ".sh":
        with tarfile.open(fileobj=data, mode="r:gz") as archive:
            entries = [(f.name, (f.mode, archive.extractfile(f).read())) for f in archive]
    else:
        with zipfile.ZipFile(data) as archive:
            entries = [(f.filename, archive.read(f)) for f in archive.infolist()]
    if len(dict(entries)) != len(entries):
        raise ValueError(f"Duplicate names in {path}")
    return text[:payload.start()] + text[payload.end():], dict(entries)


if __name__ == "__main__":
    for platform, suffix in [("linux", "sh"), ("windows", "ps1")]:
        path = Path("dist") / f"install.{suffix}"
        original = path.read_bytes()
        template, shipped = unpack(path)
        try:
            subprocess.run([sys.executable, f"{platform}/build.py"], check=True)
            rebuilt, files = unpack(path)
        finally:
            path.write_bytes(original)
        diff = sorted(k for k in files.keys() | shipped.keys() if files.get(k) != shipped.get(k))
        if template != rebuilt or diff:
            raise SystemExit(f"{path} template changed: {template != rebuilt}, different entries: {diff}")
        print(f"{path} verified {len(files)} files")
