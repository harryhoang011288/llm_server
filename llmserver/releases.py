"""Application releases are independent of the Ollama compatibility version."""
import os
import hashlib
import re
from pathlib import Path

from .paths import HERE

REPO = "harryhoang011288/llm_server"
VERSION = (Path(HERE) / "VERSION").read_text(encoding="ascii").strip()


def build_id(root=Path(HERE)):
    """Compare the runnable payload independently of Git and Windows line endings."""
    digest = hashlib.sha256()
    files = [root / name for name in ("VERSION", "DATA_FORMAT", "llm_server.py")]
    for folder in ("llmserver", "office_tools"):
        files.extend((root / folder).glob("*.py"))
    files.extend(p for p in (root / "static").rglob("*") if p.is_file())
    for path in sorted(files, key=lambda p: p.relative_to(root).as_posix()):
        data = path.read_bytes()
        if path.suffix != ".png":
            data = data.replace(b"\r\n", b"\n")
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()[:20]


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError("Expected a stable major.minor.patch version")
    return tuple(map(int, value.split(".")))


def check_update():
    """Only called on explicit admin request. Never install or follow remote URLs."""
    import httpx

    headers = {"Accept": "application/vnd.github+json"}
    token = os.getenv("LLM_RELEASE_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    response = httpx.get(f"https://api.github.com/repos/{REPO}/releases/latest", headers=headers,
                         timeout=5, follow_redirects=False)
    response.raise_for_status()
    release = response.json()
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not isinstance(tag, str) or not tag.startswith("v") or release.get("draft") or release.get("prerelease"):
        raise ValueError("Expected a published release")
    latest = tag[1:]
    return {"current": VERSION, "latest": latest, "available": version_tuple(latest) > version_tuple(VERSION)}
