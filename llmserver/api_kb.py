"""The knowledge base: collections, documents and search."""

import asyncio
import time
from typing import List, Optional

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .chat_service import json_problem
from . import state as shared
from .extract import MAX_FILE_BYTES, TEXT_EXTS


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

    @app.get("/app/v1/kb")
    @app.get("/api/kb")
    def kb_overview(request: Request, collection: Optional[str] = None):
        k = kb()
        allowed = allowed_collections(request)
        if collection and collection not in allowed:
            raise HTTPException(status_code=403, detail="You don't have access to that collection")
        docs = [d for d in k.docs(collection) if d["collection"] in allowed]
        return {"collections": [c for c in k.collections() if c["name"] in allowed], "docs": docs,
                "can_edit": user_of(request)["role"] == "admin" and request.state.via != "key",
                "embeddings": embedder.status if embedder else "off"}

    @app.post("/app/v1/kb/collections")
    @app.post("/api/kb/collections")
    def kb_create(body: dict, request: Request):
        owner_only(request)
        try:
            request.state.about = kb().create_collection(body.get("name", ""))
            return {"name": request.state.about}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.delete("/app/v1/kb/collections/{name}")
    @app.delete("/api/kb/collections/{name}")
    def kb_delete_collection(name: str, request: Request):
        owner_only(request)
        request.state.about = name
        kb().delete_collection(name)
        return {"ok": True}

    @app.post("/app/v1/kb/upload")
    @app.post("/api/kb/upload")
    async def kb_upload(request: Request, collection: str = Form(...), files: List[UploadFile] = File(...)):
        owner_only(request)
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

    @app.delete("/app/v1/kb/docs/{did}")
    @app.delete("/api/kb/docs/{did}")
    def kb_delete_doc(did: str, request: Request):
        owner_only(request)
        try:
            request.state.about = kb().delete_doc(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.post("/app/v1/kb/docs/{did}/reindex")
    @app.post("/api/kb/docs/{did}/reindex")
    def kb_reindex(did: str, request: Request):
        owner_only(request)
        try:
            request.state.about = kb().reindex(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"ok": True}

    @app.get("/app/v1/kb/file/{did}")
    @app.get("/api/kb/file/{did}")
    def kb_file(did: str, request: Request):
        try:
            path, name = kb().doc_file(did)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        coll = next((d["collection"] for d in kb().docs() if d["id"] == did), None)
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
