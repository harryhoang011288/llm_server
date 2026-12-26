"""Reading a request: its files, tools, collections and pictures."""
from typing import List, Optional

from fastapi import HTTPException

from . import state as shared
from .backends import text_only
from .tools import Tool


def allowed_collections(u) -> List[str]:
    """An admin may use all of them, a member the ones picked for them, or else the shared ones, and those their role manages."""
    found = shared.KB.collections() if shared.KB else []
    names = [c["name"] for c in found]
    if u["role"] == "admin":
        return names
    lim = u["limits"]
    if not lim.get("docs"):
        return []
    own = u.get("manages", {}).get("documents", ())
    return [c["name"] for c in found if c["name"] in own or
            (c["shared"] if lim.get("collections") is None else c["name"] in lim["collections"])]


def server_tools_for(user, wanted) -> List[Tool]:
    """The server tools a request asked for (True = all) that this user may use."""
    if not wanted or not shared.TOOLS:
        return []
    mine = shared.TOOLS.for_user(user)
    return mine if wanted is True else [t for t in mine if t.name in wanted]


def attached_files(user, ids) -> List[dict]:
    """The kept files a request names (only this user's, at most 20)."""
    if not ids or not shared.FILES:
        return []
    out = []
    for fid in list(dict.fromkeys(i for i in ids if isinstance(i, str)))[-20:]:
        m = shared.FILES.get(user["id"], fid)
        if m and m.get("kind") == "upload":
            out.append(m)
    return out


def user_text(messages) -> str:
    return "\n".join(str(m.get("content") or "") for m in text_only(
        [m for m in messages if m.get("role") == "user"]))


def clean_client_tools(tools) -> Optional[List[dict]]:
    if not tools:
        return None
    if not isinstance(tools, list) or len(tools) > 128:
        raise HTTPException(status_code=400, detail="tools must be a list of at most 128 tools")
    out = []
    for t in tools:
        fn = t.get("function") if isinstance(t, dict) else None
        if (not isinstance(fn, dict) or t.get("type", "function") != "function"
                or not isinstance(fn.get("name"), str) or not fn["name"].strip()
                or (fn.get("parameters") is not None and not isinstance(fn["parameters"], dict))):
            raise HTTPException(status_code=400, detail="each tool needs {\"type\": \"function\", "
                                "\"function\": {\"name\": ..., \"parameters\": {...}}}")
        out.append({"type": "function", "function": fn})
    return out


def has_images(messages) -> bool:
    return any(isinstance(m, dict) and (m.get("images") or (isinstance(m.get("content"), list) and
               any(p.get("type") == "image_url" for p in m["content"]))) for m in messages)
