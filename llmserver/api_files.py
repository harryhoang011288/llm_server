"""Files: text from uploads, and each account's kept and made files."""

import asyncio

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from . import state as shared
from .accents import composed
from .api_generation import prepare_input
from .workers import document
from .extract import FileError, NoImageText, NoPdfText, MAX_FILE_CHARS, table_preview
from .raw_files import MAX_FILE_BYTES
from .tokens import count_tokens
from .tool_files import FileStore


def register(app, deps):
    """Adds these endpoints to app; deps holds the shared objects and helpers (see api.build_app)."""
    user_of, enforce = deps.user_of, deps.enforce

    async def tokens_of(text):
        """What the page compares with the context. The engine knows it exactly, unless the text is far too long."""
        tokens = count_tokens(text)
        engine = getattr(deps.backend, "backend", None)
        if hasattr(engine, "count_tokens") and tokens < 2 * (engine.ctx or 0):
            try:
                return await asyncio.to_thread(engine.count_tokens, text)
            except Exception:  # restarting, or an engine without this endpoint
                pass
        return tokens

    # ---------------------------------------------------------- files
    @app.post("/app/v1/files/extract")
    @app.post("/v1/files/extract")
    async def extract(request: Request, file: UploadFile = File(...), keep: bool = Form(False)):
        """Returns the text of an uploaded document, for putting into a chat. With keep=true the
        original is also kept for a few days so server tools can read it (send its id in file_ids)."""
        user, lim = await enforce(request)
        if lim and not lim["uploads"]:
            raise HTTPException(status_code=403, detail="Your account can't upload files")
        data = await file.read(MAX_FILE_BYTES + 1)
        try:
            text = await prepare_input(request, document, file.filename or "file", data)
        except FileError as e:
            operations = shared.TOOLS.office_operations(user) if keep and shared.FILES and shared.TOOLS else {}
            if isinstance(e, NoPdfText) and "pdf_ocr" in operations:
                text = "[PDF without selectable text. Use PDF OCR to read scanned pages.]"
            elif isinstance(e, NoImageText) and ("pdf_ocr" in operations or "invoice_extract" in operations):
                text = "[Image without extracted text. Request OCR or invoice extraction to read it.]"
            else:
                raise HTTPException(status_code=400, detail=str(e))
        truncated = len(text) > MAX_FILE_CHARS
        text = text[:MAX_FILE_CHARS].strip()
        out = {"name": file.filename, "text": text, "chars": len(text),
               "tokens_estimate": await tokens_of(text), "truncated": truncated}
        if keep and shared.FILES:
            try:
                meta = await asyncio.to_thread(shared.FILES.save, user["id"], file.filename or "file", data,
                                               file.content_type or "application/octet-stream", "upload")
                out["id"] = meta["id"]
                # Big spreadsheets: the model gets their first rows, analyze_table reads the whole file.
                preview = table_preview(file.filename or "file", text, tokens=(deps.backend.ctx or 16384) // 4)
                if preview:
                    out.update(preview=preview, preview_tokens=count_tokens(preview))
            except (ValueError, OSError) as e:
                out["keep_error"] = str(e)
        return {**out, "name": file.filename and composed(file.filename)}     # a Mac sends ễ as three characters

    def files_on():
        if not shared.FILES:
            raise HTTPException(status_code=404, detail="File storage is off on this server")
        return shared.FILES

    @app.get("/api/files")
    def my_files(request: Request):
        """Files this account has: attachments kept for tools and files tools made."""
        store = files_on()
        return {"files": [FileStore.public(m) for m in store.list(user_of(request)["id"])],
                "keep_days": round(store.keep / 86400, 2), "quota_mb": round(store.quota / 1048576)}

    @app.get("/api/files/{fid}")
    def get_file(fid: str, request: Request):
        """Downloads one of this account's files (never someone else's). Always as an attachment,
        so a file is never opened as a web page on this site."""
        m = files_on().get(user_of(request)["id"], fid)
        if not m:
            raise HTTPException(status_code=404, detail="No such file (files are kept for a few days)")
        safe_types = {"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                      "application/pdf", "application/zip", "text/csv", "text/calendar", "message/rfc822"}
        mime = m.get("mime") if m.get("mime") in safe_types else "application/octet-stream"
        return FileResponse(m["path"], media_type=mime, filename=m["name"],
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                                     "Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.delete("/api/files/{fid}")
    def delete_file(fid: str, request: Request):
        if not files_on().delete(user_of(request)["id"], fid):
            raise HTTPException(status_code=404, detail="No such file")
        return {"ok": True}
