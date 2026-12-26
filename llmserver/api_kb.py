"""The knowledge base: collections, documents and search."""

import asyncio
import time
from typing import List, Optional

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .chat_service import json_problem
from . import state as shared
from .raw_files import MAX_FILE_BYTES, TEXT_EXTS


async def find_passages(deps, request, query, collections, k, floor=None):
    """One search for an app, within its limits and recorded as usage. The caller has checked `collections`."""
    cost = len(query) // 4 + 1
    await deps.enforce(request)
    await deps.reserve(request, cost=cost, endpoint="kb search")
    t0 = time.time()
    try:
        found = await asyncio.to_thread(shared.KB.search, query, collections, k, floor)
    except BaseException:
        await deps.rec(request, "knowledge base", "kb search", ok=False)
        raise
    await deps.rec(request, "knowledge base", "kb search", cost, 0, int((time.time() - t0) * 1000))
    return found


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    embedder, user_of = deps.embedder, deps.user_of
    allowed_collections, owner_only = deps.allowed_collections, deps.owner_only

    # ---------------------------------------------------------- knowledge base
    def kb():
        if not shared.KB:
            raise HTTPException(status_code=404, detail="The knowledge base is not enabled")
        return shared.KB

    def may_edit(request, collection):
        """The documents of a collection: for an admin, and for members whose role manages it."""
        owner_only(request)
        u = user_of(request)
        if u["role"] != "admin" and collection not in u["manages"]["documents"]:
            raise HTTPException(status_code=403, detail="Your role doesn't manage this collection. Ask an admin.")

    @app.get("/api/kb")
    def kb_overview(request: Request, collection: Optional[str] = None):
        k = kb()
        allowed = allowed_collections(request)
        if collection and collection not in allowed:
            raise HTTPException(status_code=403, detail="You don't have access to that collection")
        docs = [d for d in k.docs(collection) if d["collection"] in allowed]
        u, page = user_of(request), request.state.via != "key"
        can_edit = page and u["role"] == "admin"
        collections = [{**c, "can_add": can_edit or page and c["name"] in u["manages"]["documents"],
                        "folder": can_edit and c["folder"] and {"path": c["folder"], **k.folder_state.get(c["name"], {})} or None}
                       for c in k.collections() if c["name"] in allowed]
        return {"collections": collections, "docs": docs, "can_edit": can_edit, "can_watch": can_edit and request.state.via == "local",
                "embeddings": embedder.status if embedder else "off"}

    @app.post("/api/kb/collections")
    def kb_create(body: dict, request: Request):
        owner_only(request)
        try:
            name = request.state.about = kb().create_collection(body.get("name", ""), body.get("shared") is True)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        deps.auth.accounts.forget_collection(name)      # picked for an earlier one, which an older version deleted
        return {"name": name}

    @app.patch("/api/kb/collections/{name}")
    def kb_change_collection(name: str, body: dict, request: Request):
        """{shared?: whether members may search it, folder?: a path to keep it in step with, or null}"""
        owner_only(request)
        settings = {k: body[k] for k in ("shared", "folder") if k in body}
        if type(settings.get("shared", True)) is not bool or not isinstance(settings.get("folder"), (str, type(None))):
            raise HTTPException(status_code=400, detail="shared must be true or false, and folder a path or null")
        if settings.get("folder") and request.state.via != "local":
            # The server reads it with its own rights, so someone who only has the page's password must not choose it.
            raise HTTPException(status_code=403, detail="Choose the folder on the server's own machine, at http://127.0.0.1")
        try:
            kb().change_collection(name, **settings)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        done = [name]
        if "shared" in settings:
            done.append("shared with members" if settings["shared"] else "hidden from members")
        if "folder" in settings:
            done.append(f"follows {settings['folder']}" if settings["folder"] else "follows no folder")
        request.state.about = ": ".join(done)
        return {"ok": True}

    @app.delete("/api/kb/collections/{name}")
    def kb_delete_collection(name: str, request: Request):
        owner_only(request)
        request.state.about = name
        kb().delete_collection(name)
        deps.auth.accounts.forget_collection(name)
        return {"ok": True}

    @app.post("/api/kb/upload")
    async def kb_upload(request: Request, collection: str = Form(...), files: List[UploadFile] = File(...)):
        may_edit(request, collection)
        added, names, errors = [], [], []
        for f in files:
            try:
                data = await f.read(MAX_FILE_BYTES + 1)
                added.append(await asyncio.to_thread(kb().add_file, collection, f.filename, data))
                names.append(f.filename)
            except ValueError as e:
                errors.append(f"{f.filename}: {e}")
        request.state.about = f"{collection}: {', '.join(names)}" if names else None
        return {"added": added, "errors": errors}

    @app.delete("/api/kb/docs/{did}")
    def kb_delete_doc(did: str, request: Request):
        may_edit(request, kb().collection_of(did))
        try:
            request.state.about = kb().delete_doc(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.post("/api/kb/docs/{did}/reindex")
    def kb_reindex(did: str, request: Request):
        may_edit(request, kb().collection_of(did))
        try:
            request.state.about = kb().reindex(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.get("/api/kb/file/{did}")
    def kb_file(did: str, request: Request):
        try:
            name, coll, path = kb().find_doc(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        if coll not in allowed_collections(request):
            raise HTTPException(status_code=403, detail="You don't have access to this document")
        # Opened from a chat's sources, on this site: a PDF opens in the browser, text files show as
        # plain text (an .html or .xml document must never run as a page here), the rest downloads.
        ext = name.rsplit(".", 1)[-1].lower()
        media = "application/pdf" if ext == "pdf" else "text/plain; charset=utf-8" if ext in TEXT_EXTS else None
        return FileResponse(path, filename=name, media_type=media or "application/octet-stream",
                            content_disposition_type="inline" if media else "attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/v1/kb/search")
    async def kb_search(body: dict, request: Request):
        """For apps: the passages that best match a query, with their sources."""
        q = str(body.get("query", "")).strip()
        if not q:
            raise HTTPException(status_code=400, detail="'query' is required")
        if problem := json_problem(body):
            raise HTTPException(status_code=400, detail=problem)
        floor = body.get("min_similarity")
        if floor is not None and (type(floor) not in (int, float) or not -1 <= floor <= 1):
            raise HTTPException(status_code=400, detail="min_similarity must be between -1 and 1")
        k = body.get("k") or 5
        if type(k) is not int:
            raise HTTPException(status_code=400, detail="k must be a whole number")
        k = max(1, min(k, 20))
        allowed = await asyncio.to_thread(allowed_collections, request)
        colls = body.get("collections")
        colls = [c for c in colls if c in allowed] if isinstance(colls, list) else allowed
        if not colls:
            return {"query": q, "results": []}
        return {"query": q, "results": await find_passages(deps, request, q, colls, k, floor)}
