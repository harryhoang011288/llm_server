"""Build one bounded, flat archive before saving any outputs."""
import io
import zipfile
from pathlib import Path
from typing import Annotated

from pydantic import Field

from llmserver.office_base import tool
from llmserver.tool_files import FileStore
from ._mcp_files import FileId
from ._mcp_tables import require

FileIds = Annotated[list[FileId], Field(min_length=1, max_length=20)]


def archive(store, filename, entries):
    total = 0
    names = set()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            total += len(data)
            require(total <= 60_000_000, "Select up to 60 MB of files.")
            name = FileStore.clean_name(name)
            path = Path(name)
            number = 1
            while name.casefold() in names:
                number += 1
                name = f"{path.stem} ({number}){path.suffix}"
            names.add(name.casefold())
            z.writestr(name, data)
    require(names, "No files to package.")
    return {**store.save(filename, "zip", out.getvalue()), "count": len(names)}


@tool(writes=True)
def office_package_files(store, file_ids: FileIds, filename: str = "Deliverables.zip"):
    """Package 1–20 selected files into a ZIP. Duplicate names receive unique suffixes."""
    require(len(set(file_ids)) == len(file_ids), "Select each file once.")
    files = [store.get(fid) for fid in file_ids]
    return archive(store, filename, ((f["name"], Path(f["path"]).read_bytes()) for f in files))
