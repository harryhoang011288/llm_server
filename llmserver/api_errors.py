"""Public client error formats, including failures before a route starts."""
from fastapi import HTTPException
from fastapi.responses import JSONResponse


# Other /api/ endpoints belong to the web app and use FastAPI's detail field.
OLLAMA_PATHS = {"/api/version", "/api/tags", "/api/ps", "/api/show", "/api/chat",
                "/api/generate", "/api/embed", "/api/embeddings"}


def public_api(path):
    return path.startswith("/v1/") or path.rstrip("/") in OLLAMA_PATHS


class AdmissionError(HTTPException):
    """An explicit refusal before generation, with guidance for retrying clients."""

    def __init__(self, status, detail, code, *, retry_after=None):
        self.code = code
        headers = ({"Retry-After": str(retry_after)} if retry_after is not None
                   else {"X-Should-Retry": "false"})
        super().__init__(status, detail, headers=headers)


def openai_error(status, message, *, param=None, kind=None, code=None):
    if not kind:
        kind = {401: "authentication_error", 403: "permission_error", 404: "not_found_error",
                429: "rate_limit_error"}.get(status, "server_error" if status >= 500 else "invalid_request_error")
    return {"message": message, "type": kind, "param": param, "code": code}


def validation_response(exc):
    """Keep field locations without echoing prompts, files or invalid JSON values."""
    errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
    first = errors[0]
    # Only the top-level field is stable. Deeper locations can include union
    # type labels, and a JSON parse error has a byte offset instead of a name.
    loc = first["loc"]
    param = loc[1] if len(loc) > 1 and isinstance(loc[1], str) else None
    message = (f"{param}: " if param else "") + first["msg"]
    return JSONResponse({"detail": errors, "error": openai_error(422, message, param=param)}, status_code=422)


def error_response(path, status, detail, *, headers=None, code=None, **fields):
    """Keep detail for existing clients alongside the protocol-specific error."""
    body = {"detail": detail, **fields}
    if path.startswith("/v1/"):
        body["error"] = openai_error(status, detail, code=code)
    elif path.rstrip("/") in OLLAMA_PATHS:
        body["error"] = detail
    return JSONResponse(body, status_code=status, headers=headers)
