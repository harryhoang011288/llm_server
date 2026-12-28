"""One private job. Only JSON and explicitly staged file bytes cross the boundary."""
import base64
import hashlib
import json
from pathlib import Path
import secrets
import sys

from .accents import composed
from .extract import extract_text, page_picture, web_pdf, MAX_FILE_CHARS, NoImageText, NoPdfText
from .raw_files import MAX_FILE_BYTES
from .workers import MEMORY


def run(folder, request):
    if request.get("web_pdf"):
        return {"value": list(web_pdf((folder / "input").read_bytes()))}
    if "filename" in request:
        data = (folder / "input").read_bytes()
        if request.get("picture"):
            return {"value": base64.b64encode(page_picture(request["filename"], data, request["picture"])).decode()}
        if request["index"]:
            from .passages import index
            return {"value": index(request["filename"], data, {int(n): text for n, text in (request.get("read") or {}).items()})}
        return {"value": composed(extract_text(request["filename"], data))[:MAX_FILE_CHARS + 1]}

    from .tool_registry import load_plugin, format_result
    from .tools import ToolContext
    from .tool_files import FileStore
    path = request["path"]
    source = Path(path).read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    if "digest" in request and request["digest"] != digest:
        raise ValueError("Plugin changed. Reload tools before using it.")
    tools = load_plugin(path, source)
    if "name" not in request:
        return {"value": [digest, [{k: v for k, v in vars(t).items() if k != "func"} for t in tools]]}
    tool = next(t for t in tools if t.name == request["name"])
    ctx = ToolContext(**request["context"])
    files = []

    def stage(name, data, mime="application/octet-stream", *, preserve_existing=False):
        if len(files) >= 20 or len(data) + sum(f["size"] for f in files) > MAX_FILE_BYTES:
            raise ValueError("Plugin file output too large")
        (folder / str(len(files))).write_bytes(data)
        meta = dict(id=secrets.token_hex(16), name=FileStore.clean_name(name), size=len(data),
                    mime=mime, kind="made", preserve=preserve_existing)
        files.append(meta)
        return FileStore.public(meta)

    ctx.save_file = stage
    value = format_result(tool, tool.func(request["args"], ctx))
    return {"value": value, "files": files}


if __name__ == "__main__":
    if sys.stdin.buffer.read(1) != b"1":
        sys.exit(1)
    if sys.platform.startswith("linux"):
        import resource
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = MEMORY if hard == resource.RLIM_INFINITY else min(hard, MEMORY)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    folder = Path(sys.argv[1])
    try:
        response = run(folder, json.loads((folder / "request").read_bytes()))
    except BaseException as exc:
        response = {"error": str(exc)[:500] or type(exc).__name__, "ocr": isinstance(exc, NoPdfText),
                    "image_ocr": isinstance(exc, NoImageText)}
    (folder / "response").write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
