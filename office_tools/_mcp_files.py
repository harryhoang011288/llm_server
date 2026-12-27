"""Account-scoped files shared by the Office MCP tools."""

from pathlib import Path

from llmserver.office_base import OfficeError, tool
from llmserver.accents import composed, composed_office
from llmserver.raw_files import TEXT_EXTS, decode_text
from llmserver.tool_files import FileStore
from ._fields import Chars, FileId, Offset, PageSize
from ._mcp_ppt import load

MIME = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "pdf": "application/pdf", "png": "image/png", "txt": "text/plain", "zip": "application/zip",
}


def public(meta):
    info = FileStore.public(meta)
    info["file_id"] = info.pop("id")
    return info


class Store:
    def __init__(self, files, user):
        self.files, self.user = files, user

    def get(self, file_id):
        meta = self.files.get(self.user, file_id)
        if not meta:
            raise OfficeError("FILE_NOT_FOUND", "Use find_files to find a current file_id.")
        return meta

    def read(self, file_id, extensions):
        meta = self.get(file_id)
        ext = Path(meta["name"]).suffix.lower().lstrip(".")
        if ext not in extensions:
            raise OfficeError("WRONG_FORMAT", "Expected " + ", ".join(sorted(extensions)))
        data = Path(meta["path"]).read_bytes()
        return composed_office(data) if ext in ("docx", "xlsx", "pptx") else data

    def save(self, filename, ext, data):
        name = FileStore.clean_name(filename)
        if name.lower().endswith("." + ext):
            name = name[:-len(ext)-1]
        try:
            return public(self.files.save(self.user, name + "." + ext, data, MIME[ext], preserve_existing=True))
        except ValueError as exc:
            raise OfficeError("SAVE_FAILED", str(exc)) from exc

    def find(self, query, offset, limit):
        files = [public(m) for m in reversed(self.files.list(self.user)) if query.casefold() in m["name"].casefold()]
        end = offset + limit
        return {"files": files[offset:end], "total": len(files), "next_offset": end if end < len(files) else None}


def page(text, offset, limit):
    end = offset + limit
    return {"text": text[offset:end], "characters": len(text), "next_offset": end if end < len(text) else None}


@tool
def file_list(store, offset: Offset = 0, limit: PageSize = 10):
    """List my kept uploads and generated files newest first, including file_id and download URL."""
    return store.find("", offset, limit)


@tool
def file_search(store, query: str, offset: Offset = 0, limit: PageSize = 10):
    """Find files by case-insensitive filename substring or extension, e.g. sales or .xlsx."""
    return store.find(query, offset, limit)


@tool
def file_info(store, file_id: FileId):
    """Get a file's name, size in bytes, kind, timestamp and download URL."""
    info = public(store.get(file_id))
    if info["name"].lower().endswith(".pptx"):
        info["slide_count"] = len(load(store, file_id).slides)
    return info


@tool
def file_read_text(store, file_id: FileId, offset: Offset = 0, limit: Chars = 4000):
    """Read plain text, Markdown, CSV or source files by character offset. Use next_offset for more."""
    return page(composed(decode_text(store.read(file_id, TEXT_EXTS))), offset, limit)
